# UniFi state handoff mapping

The migration transfers the managed bindings from `filipowm/unifi` 1.1.x
to the qualified `ubiquiti-community/unifi` `0.70.2-dns-registration.1`
package. Use the same Terraform lock and verified mirror package in rehearsal
and handoff. The published package implements an explicit DNS-registration
import path that requires a remembered client.

## Address and attribute mapping

The standalone addresses below gain the `module.unifi_dns[0].` prefix in
glue. The generated hostname and NIC index determine client keys. Device
hostnames determine A keys. Device-level CNAME keys combine hostname and
alias, and NIC-level CNAME keys also include the NIC name.

| Legacy binding | Community binding | Identity and behavior |
| --- | --- | --- |
| `unifi_user.device["<host>-<index>"]` | `unifi_client.device["<host>-<index>"]` | Import as `dns-registration:<normalized MAC>`. Match `id` to the same remembered client, normalize `mac`, retain the configured `name` and `site`, and preserve `allow_existing` and `skip_forget_on_destroy`. Set `dns_registration_only` to true. |
| `data.unifi_user.device["<host>-<index>"]` | `unifi_client.device["<host>-<index>"].last_ip` | Legacy `ip` is the comparison baseline, and the first NIC's IP feeds its device A record. Check all configured clients, including secondary NICs. Discard the obsolete lookup binding during handoff. |
| `unifi_dns_record.dns_record["<host>"]` | Same address | Import as `<site>:<record-id>`. Keep `id`, `site`, `name`, and `enabled`. Translate `type` to `record_type` and `record` to `value` using IPv4. |
| `unifi_dns_record.cname_record["<host>-<alias>"]` and NIC equivalents | Same address | Import as `<site>:<record-id>`. Use the same schema mapping with the device A-record name as the CNAME value. |
| `unifi_dns_record.ttl` | `unifi_dns_record.ttl` | Translate positive seconds to an equivalent duration using `dns_ttl_seconds`. The zero or missing legacy TTL maps to null. Use the observed DNS name for each explicit override. |
| DNS `port`, `priority`, and `weight` | Available in community DNS schema | The glue and UniFi modules create A and CNAME records and do not set these attributes. The allowlist rejects other managed record types. |
| Client `hostname` | Read-only `hostname` | The controller remains the source for the observed hostname. DNS names come from generated configuration. |
| Client `fixed_ip`, `network_id`, `local_dns_record`, `user_group_id`, `blocked`, `note`, and `dev_id_override` | Controller-owned settings | The controller retains ownership of these attributes. Client adoption and reads preserve the controller's current settings. Client display-name writes are sparse and must never replay a prior reservation. |
| `null_resource.strict_mode_check[0]`, if present | DNS A-resource precondition | The legacy guard has no remote object or import identity. Its presence remains visible as an auxiliary binding and any post-import plan change requires reconciliation. |

The caller supplies the approved site both as the generated resource site and
as the runtime provider site. The client import resolves its site through the
provider's `UNIFI_SITE` configuration. The DNS import ID carries its site
explicitly. For provider execution use `UNIFI_API`, `UNIFI_SITE`, and the
runtime Secret path for `UNIFI_API_KEY` or the compatibility pair
`UNIFI_USERNAME` and `UNIFI_PASSWORD`.

| UniFi output | Source after handoff |
| --- | --- |
| `dns_records` | Device hostname to managed A-record name. |
| `cname_records` | Legacy `name`, `type`, and `target` output keys from `name`, `record_type`, and `value`. |
| `device_ips` | Normalized MAC to usable `last_ip`. |
| `missing_devices` | Configured normalized MACs without a usable address. |
| `duplicate_macs` | Repeated normalized MACs from input. Migration stops before transferring duplicate legacy claims. |
| `summary` | Counts of managed A and CNAME records, found and missing clients, duplicate MACs, and warnings. |
| `service_cnames_created` | Generated device and NIC aliases. |

Glue exposes these outputs under its existing `unifi_` prefix. The
Cloudflare outputs and unprefixed tunnel aliases retain their existing
sources and sensitivity. Tunnel credentials and tokens never enter the
migration inventory.

## Protected inventory and manifest

The handoff captures Terraform state inside its protected process and
projects the v4 state with `inspect_state`. A `state pull` capture reads the current Terraform state directly. Keep raw state, outputs, and plans out of
operator diagnostics. Retain the backend generation and separately governed
encrypted checkpoint according to the handoff procedure.

`expected_unifi_targets` builds the exact address map from reviewed generated
UniFi configuration. `build_manifest` compares that set with the protected
legacy inventory, including the legacy client lookup address set. The
manifest contains only source address, target address, import identity, site
and normalized MAC where applicable. It rejects missing, unrelated, duplicate,
malformed, mixed-root, and mixed-site entries. The order is deterministic and
places clients before A records and CNAMEs. Generate it again from a fresh
capture before handoff and reconcile it with independent controller observations.

Cloudflare state is compared using address, reviewed provider ownership, remote
object identity and a digest over permitted functional fields. The zone lookup
preserves identity and zone name. Tunnels preserve account, name and
configuration source. Tunnel configuration preserves account, tunnel identity
and ordered ingress hostname, service, path and TLS verification setting.
DNS preserves zone, name, type, target, proxy mode and TTL. The local
`random_password` binding preserves address, provider, and configured length
and character mode. Random results, tunnel credentials, provider private
state and computed connection metadata stay in their protected sources. The
full Cloudflare zero-change plan remains required.
[Cloudflare tunnel schema source](https://github.com/cloudflare/terraform-provider-cloudflare/blob/v5.16.0/internal/services/zero_trust_tunnel_cloudflared/model.go) ·
[Cloudflare ingress schema source](https://github.com/cloudflare/terraform-provider-cloudflare/blob/v5.16.0/internal/services/zero_trust_tunnel_cloudflared_config/model.go)

## Controller check

Read the intended controller through its approved TLS-verified HTTPS origin
and reviewed site name and stable site ID. The independent inventory uses
bounded GETs against the site directory and the selected site's remembered
clients, active clients, and static DNS records. The GET client rejects
redirects, incomplete responses, wrong site IDs and ambiguous identities.
The controller API key comes from the runtime secret channel. A controller
using a private CA requires the approved CA for certificate verification.

Before each effect, match the approved remembered MAC and object ID to
legacy state and confirm a usable `last_ip` against the legacy lookup.
For active clients, independently compare the current IPv4 address. Pass the
approved manifest MACs as `client_macs` to scope IP evaluation to the affected
clients. The reader still validates the full site's client identities and
rejects ambiguous inventory. Leaving the scope unspecified evaluates IPs
for every observed client.
The default comparison requires the remembered object ID to equal the saved
managed ID. When the operator explicitly approves a client alias, pass the
reviewed normalized MAC, saved managed ID, and canonical ID to
`read_remote_inventory` as a `ClientAliasRequest`. Both direct detail GETs
on the approved TLS origin and site must return exactly one record with the
canonical ID, the same MAC, and the same stable site ID. The canonical ID
must also match the unique remembered client and the saved legacy data lookup.
The verify step returns that proof for the matching source address. Retain the
original managed ID and checkpoint. After import, accept the canonical ID on
that address only with the matching proof. Missing detail, conflicting
identity, or a legacy ID still owned by a remembered object stops the handoff.

For offline clients, an IP matching the legacy value establishes continuity
of the planned DNS value. The last active lease time requires separate
evidence. Match each A record to the legacy primary NIC and confirm
every DNS record's ID, name, type, target, enabled state, and TTL.
Unexpected or unprovable results block the handoff. Keep the same site scoped
in the provider after this check. The controller can still change between a
GET and an import, so the provider's guarded read and phase reconciliation
remain required.

Run the initial provider and handoff work on isolated fixtures. Production
preflight and handoff require their own authorization and maintenance window.
Use the exact-path rehearsal and an independently approved read-only inventory
to establish that the target controller serves the reviewed endpoint shapes
before relying on them for production.
