# Register one DNS-only UniFi client per normalized MAC and manage local DNS.

locals {
  effective_config = var.config_file != "" ? jsondecode(file(var.config_file)) : var.config
  site             = coalesce(try(local.effective_config.site, null), "default")

  mac_lookups = flatten([
    for device in local.effective_config.devices : [
      for idx, nic in device.nics : {
        key = "${device.friendly_hostname}-${idx}"
        mac_normalized = lower(
          length(regexall("^[0-9a-fA-F]{12}$", nic.mac_address)) > 0
          ? join(":", regexall("[0-9a-fA-F]{2}", nic.mac_address))
          : replace(lower(nic.mac_address), "-", ":")
        )
        device_name = device.friendly_hostname
      }
    ]
  ])
  mac_lookup_map = { for lookup in local.mac_lookups : lookup.key => lookup }
  keys_by_mac    = { for lookup in local.mac_lookups : lookup.mac_normalized => lookup.key... }

  # Preserve the existing hostname/NIC-index addresses for unique clients.
  # When multiple configured NICs share a MAC, the first occurrence owns it.
  client_keys = { for mac, keys in local.keys_by_mac : mac => keys[0] }
  clients = {
    for key, lookup in local.mac_lookup_map : key => lookup
    if local.client_keys[lookup.mac_normalized] == key
  }
  duplicate_macs = [for mac, keys in local.keys_by_mac : mac if length(keys) > 1]

  # Native imports evaluate this map while other client instances can be
  # absent from state. A normal plan can still carry unknown IPs for new clients.
  client_ips = { for mac, key in local.client_keys : mac => try(unifi_client.device[key].last_ip, null) }
  usable_client_ips = {
    for mac, ip in local.client_ips : mac => (
      can(cidrnetmask("${ip}/32")) && ip != "0.0.0.0" && ip != "255.255.255.255"
    )
  }
  found_macs          = { for mac, ip in local.client_ips : mac => ip if local.usable_client_ips[mac] }
  missing_macs_unique = [for mac, usable in local.usable_client_ips : mac if !usable]

  # A/CNAME addresses are derived solely from configuration. A-record values
  # can remain unknown until the corresponding client has been registered.
  dns_records = {
    for device in local.effective_config.devices : device.friendly_hostname => {
      name = "${device.friendly_hostname}.${coalesce(try(device.domain, null), local.effective_config.default_domain)}"
      mac  = local.mac_lookup_map["${device.friendly_hostname}-0"].mac_normalized
    }
  }
  cname_records = flatten([
    for device in local.effective_config.devices : concat(
      [
        for cname in try(coalesce(device.service_cnames, []), []) : {
          key         = "${device.friendly_hostname}-${cname}"
          name        = cname
          device_name = device.friendly_hostname
        }
      ],
      flatten([
        for nic in device.nics : [
          for cname in try(coalesce(nic.service_cnames, []), []) : {
            key         = "${device.friendly_hostname}-${nic.nic_name}-${cname}"
            name        = cname
            device_name = device.friendly_hostname
          }
        ]
      ])
    )
  ])
  cname_records_map = { for record in local.cname_records : record.key => record }
  # Provider reads format positive TTLs as canonical Go durations.
  ttl_by_name = {
    for name, seconds in var.dns_ttl_seconds : lower(trimsuffix(name, ".")) =>
    coalesce(seconds, 0) == 0 ? null : (
      seconds >= 3600 ? format("%dh%dm%ds", floor(seconds / 3600), floor(seconds % 3600 / 60), seconds % 60) :
      seconds >= 60 ? format("%dm%ds", floor(seconds / 60), seconds % 60) :
      format("%ds", seconds)
    )
  }
}

resource "unifi_client" "device" {
  for_each = local.clients

  mac                    = each.value.mac_normalized
  name                   = each.value.device_name
  site                   = local.site
  allow_existing         = true
  skip_forget_on_destroy = true
  dns_registration_only  = true
}

resource "unifi_dns_record" "dns_record" {
  for_each = local.dns_records

  site        = local.site
  name        = each.value.name
  record_type = "A"
  value       = local.client_ips[each.value.mac]
  enabled     = true
  ttl         = lookup(local.ttl_by_name, lower(trimsuffix(each.value.name, ".")), null)

  lifecycle {
    precondition {
      condition = local.usable_client_ips[each.value.mac] && (
        !var.strict_mode || length(local.missing_macs_unique) == 0
      )
      error_message = var.strict_mode ? (
        "Strict mode requires a usable UniFi last_ip for every configured MAC. Unavailable MACs: ${join(", ", local.missing_macs_unique)}."
        ) : (
        "UniFi client ${each.value.mac} has no usable last_ip for its primary A record."
      )
    }
  }
}

resource "unifi_dns_record" "cname_record" {
  for_each = local.cname_records_map

  site        = local.site
  name        = each.value.name
  record_type = "CNAME"
  value       = try(unifi_dns_record.dns_record[each.value.device_name].name, local.dns_records[each.value.device_name].name)
  enabled     = true
  ttl         = lookup(local.ttl_by_name, lower(trimsuffix(each.value.name, ".")), null)
}
