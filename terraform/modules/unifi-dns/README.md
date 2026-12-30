# UniFi DNS Terraform Module

This module manages local A and CNAME records from KCL-generated device and
service configuration. Each normalized MAC has one DNS-only UniFi client
registration. The first NIC supplies the primary A-record address. Device
and NIC aliases point to that record.

## Requirements

- Terraform 1.5 or later.
- Exact provider `ubiquiti-community/unifi = 0.70.2-dns-registration.1`.
  Install it from the locked Linux amd64 filesystem mirror.
  [Published package instructions](../../providers/ubiquiti-community-unifi/README.md#published-package)

## Provider configuration

Set `UNIFI_API` to the controller base URL and `UNIFI_SITE` to the intended
site. Supply `UNIFI_API_KEY` through your runtime secret channel. For
username/password compatibility, use `UNIFI_USERNAME` and `UNIFI_PASSWORD`
through the same channel. Set `UNIFI_INSECURE=true` only for a controller with
a deliberately accepted self-signed certificate. Guarded imports use the
provider's site, so set it explicitly even though normal resources carry
their site from configuration.

## Usage

```hcl
module "unifi_dns" {
  source = "./terraform/modules/unifi-dns"

  unifi_url = "https://unifi.example.test"
  config = {
    site           = "default"
    default_domain = "internal.lan"
    devices = [{
      friendly_hostname = "storage"
      service_cnames    = ["files.internal.lan"]
      nics = [{
        mac_address = "02:00:00:00:00:01"
        nic_name    = "eth0"
      }]
    }]
  }

  dns_ttl_seconds = {
    "storage.internal.lan" = 300
  }
  strict_mode = true
}
```

You can pass the generated UniFi JSON through `config_file` in place of
`config`. The file takes precedence if both are supplied. The module accepts
the optional device domain override and device and NIC CNAME lists.
Always name a NIC that has CNAME aliases because the name is part of its
record key.

Use `dns_ttl_seconds` for explicit TTLs by DNS record FQDN. Positive whole
seconds become canonical provider durations. An omitted, null, or zero entry
leaves the TTL unset for the controller default. Existing positive TTLs that
must survive migration need an explicit entry in this map.

## Client and record behavior

Colon-separated, hyphen-separated, and compact MACs normalize to lowercase
colon form. The module keeps its existing hostname/NIC-index client keys for
unique MACs. If several NIC declarations use the same normalized MAC, their
first occurrence owns the client registration, and `duplicate_macs`
reports the shared MAC.

The guarded provider adopts existing remembered clients and reports
`last_ip` for both active and remembered devices. For a new active client,
it registers the MAC before observing its remembered address. The module
manages the display name and leaves DHCP settings with the controller.
Unavailable or unusable secondary addresses are reported in non-strict mode.
Strict mode reports their normalized MACs and stops the DNS plan. A primary
A record always requires a usable IPv4 address.

| Output | Value |
| --- | --- |
| `dns_records` | Device hostname to primary DNS record FQDN |
| `cname_records` | Stable alias key to name, type, and target |
| `device_ips` | Normalized MAC to usable last-known IPv4 address |
| `missing_devices` | Normalized MACs without a usable address |
| `duplicate_macs` | Normalized MACs declared more than once |
| `summary` | Record counts and client diagnostics |
| `service_cnames_created` | Configured aliases managed as CNAME records |

## Provider migration

The source-address change replaces legacy `unifi_user` bindings with
`unifi_client` and uses the community DNS schema. The handoff transfers
ownership of existing objects. Use a versioned encrypted checkpoint, verify
site and object identity, and use the guarded `dns-registration:<MAC>` and
`site:id` import handles under the authorized maintenance workflow. Bare-MAC
import uses the upstream path and can create a missing client. Complete the
sandbox rehearsal and require a fresh zero-drift plan before accepting a
production handoff.
[Migration design](../../../openspec/changes/archive/2026-12-30-migrate-to-ubiquiti-community-unifi/design.md)
