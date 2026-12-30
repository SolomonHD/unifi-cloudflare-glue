# Output values for UniFi DNS module
# These expose useful information after apply

# ==============================================================================
# DNS Records Output
# ==============================================================================

output "dns_records" {
  description = "Map of device hostname to DNS record FQDN"
  value = {
    for name, record in unifi_dns_record.dns_record : name => record.name
  }
}

# ==============================================================================
# CNAME Records Output
# ==============================================================================

output "cname_records" {
  description = "Map of CNAME record name to target FQDN"
  value = {
    for key, record in unifi_dns_record.cname_record : key => {
      name   = record.name
      type   = record.record_type
      target = record.value
    }
  }
}

# ==============================================================================
# Device IPs Output
# ==============================================================================

output "device_ips" {
  description = "Map of normalized MAC address to usable last-known IPv4 address"
  value       = local.found_macs
}

# ==============================================================================
# Missing Devices Output
# ==============================================================================

output "missing_devices" {
  description = "List of normalized MAC addresses with an unavailable or unusable last_ip"
  value       = local.missing_macs_unique
}

# ==============================================================================
# Duplicate MACs Warning Output
# ==============================================================================

output "duplicate_macs" {
  description = "List of MAC addresses that appear multiple times in the configuration (warning)"
  value       = length(local.duplicate_macs) > 0 ? local.duplicate_macs : []
}

# ==============================================================================
# Summary Output
# ==============================================================================

output "summary" {
  description = "Summary of DNS records created and any issues"
  value = {
    records_created = length(unifi_dns_record.dns_record)
    cnames_created  = length(unifi_dns_record.cname_record)
    devices_found   = length(local.found_macs)
    devices_missing = length(local.missing_macs_unique)
    duplicate_macs  = length(local.duplicate_macs) > 0 ? local.duplicate_macs : []
    warnings        = length(local.missing_macs_unique) > 0 ? ["Some UniFi clients have no usable last_ip"] : []
  }
}

# ==============================================================================
# Service CNAMEs Reference
# ==============================================================================
output "service_cnames_created" {
  description = "Service CNAMEs from configuration managed as DNS records"
  value       = [for record in local.cname_records : record.name]
}
