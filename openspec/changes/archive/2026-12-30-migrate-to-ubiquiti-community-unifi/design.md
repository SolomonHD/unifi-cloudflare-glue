## Context

The historical production inventory contains approximately 5 `filipowm/unifi` managed clients, 5 client reads, and 57 UniFi DNS records alongside Cloudflare resources. Rediscover exact counts before acceptance. The migration target is the published `ubiquiti-community/unifi` `0.70.2-dns-registration.1` build. Provider-address replacement alone cannot translate the differing schemas.

| Current | Target |
|---|---|
| `filipowm/unifi` v1.1.x | `ubiquiti-community/unifi` = 0.70.2-dns-registration.1 |
| `unifi_user` | `unifi_client` |
| `data.unifi_user.ip` | `unifi_client.last_ip` |
| `unifi_dns_record.type` | `unifi_dns_record.record_type` |
| `unifi_dns_record.record` | `unifi_dns_record.value` |
| positive numeric TTL | Canonical Go duration such as `5m0s` for 300 seconds |
| zero/default TTL | Qualified null/omission semantics, not automatically `0s` |

The migration imports DNS records by `site:id` and clients by the patched `dns-registration:<normalized MAC>` handle. Because the provider source, resource type, and schemas change, `terraform state replace-provider` alone is insufficient. Deleting production records merely to simplify state is unacceptable.

Implementation follows the repaired current-contract test baseline and accepted `modernize-dagger-execution-contracts` foundation. The parent first qualifies an exact Dagger 1.0 beta CLI/engine/Python SDK tuple and records any fallback to 0.21.11; this change consumes its selected tuple rather than guessing a beta version. The canary branch is independent.

## Exact Provider Compatibility Evidence

Terraform 1.15.8 on Linux amd64 initialized a disposable root using
`ubiquiti-community/unifi = 0.65.0` and `-backend=false`. Terraform verified
the publisher signature (key ID `AE9E9DE1F45A6C0D`). The Registry lists the
Linux amd64 archive SHA-256 as
`a5a8f8d3810d93f98a07d281cf69cf52283ae642e3d897a0e710b4fc92fb09b1`.
The release tag resolves to provider commit
`8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715`, which pins go-unifi v1.43.2.
`terraform providers schema -json` loaded the installed binary without
controller credentials. This used the workstation CLI for schema inspection.
The migration execution tuple remains the one in
[Execution Contracts](../../../../docs/execution-contracts.md#independent-downstream-dependencies).
[Registry release](https://registry.terraform.io/v1/providers/ubiquiti-community/unifi/0.65.0/download/linux/amd64)

| Surface | Exact schema and source findings |
| --- | --- |
| Authentication | Optional sensitive `api_key`, `username` and `password`. Provider configuration accepts `UNIFI_API_KEY` or both `UNIFI_USERNAME` and `UNIFI_PASSWORD`. Controller URL, TLS and site are available through `UNIFI_API`, `UNIFI_INSECURE` and `UNIFI_SITE`. Prefer the API-key secret channel. [Provider configuration](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/provider.go#L202-L323) |
| Client and IP | `unifi_client` requires `mac` and exposes optional/computed site, name, display name, existing-client adoption and no-forget flags. Its computed `last_ip` comes from the returned client and is null for an empty IP. The `unifi_client_info` data source exposes `ip`. Neither resource nor data-source schema contains `unifi_user`. IP freshness, active/offline behavior and usable addresses still need qualification. [Client schema](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/client_resource.go#L154), [IP mapping](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/client_resource.go#L1165-L1169) |
| Client import and refresh | String import takes a MAC and seeds only that MAC. Read uses the provider site when state has no site, so the provider must select the intended site explicitly for import. The no-ID Read branch calls `CreateClient` when MAC lookup returns not found. Ordinary refresh with an ID reads by ID and removes missing identity from Terraform state. [Import](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/client_resource.go#L874-L907), [Read](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/client_resource.go#L516-L565) |
| DNS | The resource requires `name`, `record_type` and `value`. `ttl` is an optional Go-duration string. Source converts a specified duration to whole seconds and maps a returned zero to null. Import accepts `site:id` or uses the provider site for a bare ID. Exact controller TTL round trips remain open. [DNS schema](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/dns_record_resource.go#L139-L216), [Import](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/dns_record_resource.go#L553-L577), [TTL read](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/dns_record_resource.go#L680-L684) |

### DHCP reservation compatibility hold

The release's `allow_existing` path sends a create request before checking
for an existing MAC. When the controller returns `MacUsed`, the provider
fetches the client and reconciles it with a whole-client update. With no
configured fixed IP, the update carries `use_fixedip: false`; a missing
planned network override can also disable an active override. The SDK always
serializes the fixed-mode flag, even when it omits an empty fixed IP.
[Adoption](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/client_resource.go#L410-L458),
[Reconciliation](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/client_resource.go#L1033-L1040),
[SDK request body](https://github.com/ubiquiti-community/go-unifi/blob/v1.43.2/unifi/client.generated.go#L40-L55)

Update fetches the current client by ID but overwrites its reservation
fields with plan values before the PUT. A metadata update from a saved plan
can therefore replay a previous reservation. `ignore_changes` cannot
protect adoption or change what that PUT sends.
`skip_forget_on_destroy = true` returns before forgetting the client.
[Update](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/client_resource.go#L677-L741),
[Merge](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/client_resource.go#L1189-L1204),
[No-forget path](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/8e3ea0f6501b99f7bd0af25ba0ab7a02ac8b8715/unifi/client_resource.go#L843-L849)

The DHCP preservation requirement blocks conversion to the released 0.65.0
client implementation. A provider correction would need a DNS-only write
path, authoritative site/MAC/ID checks, and safe handling of absent or
inconclusive identities. The separate `preserve-unifi-dhcp-reservations`
change exercised that approach for a local legacy-provider build at
`ca88a77c0799460b78b9bc36162553a5e1161c77`. Its result provides a regression
reference for the community provider. A corrected community build would
require a reviewed pin and its own exact-provider fixture and controller
qualification before handoff.

### Newer releases and other providers reviewed on December 29, 2026

The Registry lists `ubiquiti-community/unifi` **0.70.2** as the latest
release. The client resource source is identical in 0.70.0, 0.70.1 and
0.70.2. The 0.70 series adds `fixed_ip_network_id` for the reservation's
network, distinct from a client's network override, and improves DNS record
identity recovery on UniFi Network 11. Adoption and metadata updates still
send the planned fixed IP and derived `use_fixedip` in a whole-client
request. Import's no-ID Read still creates a missing MAC. The newer releases
therefore fail the same DHCP preservation requirement.
[Registry](https://registry.terraform.io/v1/providers/ubiquiti-community/unifi/0.70.2),
[0.70.0 release](https://github.com/ubiquiti-community/terraform-provider-unifi/releases/tag/v0.70.0),
[0.70.2 client import Read](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/ec34a860c18c172d44ad9bc8e530118505b98218/unifi/client_resource.go#L579-L605),
[0.70.2 client merge](https://github.com/ubiquiti-community/terraform-provider-unifi/blob/ec34a860c18c172d44ad9bc8e530118505b98218/unifi/client_resource.go#L1229-L1267)

| Released provider | Fit for this migration |
| --- | --- |
| `oddparts/unifi` 0.118.3 | Closest fork. It has API-key and password auth, A/CNAME records, `last_ip`, no-forget removal, and a MAC import path that fails if lookup fails. Its client update mask always includes `use_fixedip` and the network-override flag, computed from Terraform's effective state after merging plan values. That can send stale reservation flags during a metadata update. Its create path POSTs the client. [Registry](https://registry.terraform.io/v1/providers/oddparts/unifi/0.118.3), [import](https://github.com/oddparts/terraform-provider-unifi/blob/v0.118.3/unifi/client_kit_resource.go#L202-L227), [client write mask](https://github.com/oddparts/terraform-provider-unifi/blob/v0.118.3/unifi/client_descriptor.go#L509-L523), [update merge](https://github.com/oddparts/terraform-provider-unifi/blob/v0.118.3/internal/resourcekit/resource.go#L672-L729) |
| `alexklibisz/terrifi` 0.13.0 | Independent implementation with hardware acceptance coverage, both auth modes and importable A/CNAME records. The client schema has no current IP output, and removal clears client bindings and forgets the MAC. The 0.13.1-RC1 client implementation is identical. [OpenTofu Registry](https://search.opentofu.org/provider/alexklibisz/terrifi/0.13.0), [client schema](https://github.com/alexklibisz/terraform-provider-terrifi/blob/v0.13.0/docs/resources/client_device.md#schema), [removal](https://github.com/alexklibisz/terraform-provider-terrifi/blob/v0.13.0/internal/provider/client_device_resource.go#L419-L449) |
| `BadgerOps/unifi` 0.7.0 and `PjSalty/unifi` 0.6.2 | API-key Integration API providers with importable A/CNAME DNS policies. BadgerOps provides DHCP reservation ownership rather than DNS-only client registration. PjSalty exposes IPs only for currently connected clients and has no remembered-client registration resource. Either would require a separate DHCP-safe registration and offline IP lookup design. DNS policy import parity for the existing records also needs qualification. [BadgerOps provider](https://github.com/BadgerOps/terraform-provider-unifi/blob/v0.7.0/docs/index.md), [BadgerOps DNS](https://github.com/BadgerOps/terraform-provider-unifi/blob/v0.7.0/docs/resources/dns_policy.md), [PjSalty client lookup](https://github.com/PjSalty/terraform-provider-unifi/blob/v0.6.2/docs/data-sources/clients.md), [PjSalty DNS import](https://github.com/PjSalty/terraform-provider-unifi/blob/v0.6.2/internal/resources/dnspolicies.go#L313-L315) |
| `dovys/unifi` 0.9.1 | Recent local UniFi OS provider with importable A/CNAME records and a documented omitted or zero TTL default. It requires a local administrator username and password, which fails the primary API-key requirement. [Provider configuration](https://github.com/dovys/terraform-provider-unifi/blob/v0.9.1/docs/index.md), [DNS schema](https://github.com/dovys/terraform-provider-unifi/blob/v0.9.1/docs/resources/network_dns_record.md) |
| `resnickio/unifi` 0.10.2 and `svilendotorg/unifi` 0.41.30 | Both had their latest releases in May 2026. Resnickio supports both auth modes, static A/CNAME records and client IP lookup, but its managed client update sends plan values and deletion calls `DeleteUser`. The Svilen fork merges the planned fixed IP and mode into the client update. [Resnickio DNS](https://github.com/resnickio/terraform-provider-unifi/blob/v0.10.2/docs/resources/static_dns.md), [Resnickio client writes](https://github.com/resnickio/terraform-provider-unifi/blob/v0.10.2/internal/provider/user_resource.go#L281-L347), [Svilen client merge](https://github.com/svilendotorg/terraform-provider-unifi/blob/v0.41.30/unifi/client_resource.go#L983-L1013) |

`filipowm/unifi` 1.1.0 remains the latest published release of the existing
provider. The local legacy correction still has its own acceptance and
publication path. `paultyng/unifi` is archived.
[Filipowm Registry](https://registry.terraform.io/v1/providers/filipowm/unifi),
[Paultyng repository](https://github.com/paultyng/terraform-provider-unifi)

No reviewed release satisfies the whole client lifecycle contract. The
closest path to the existing migration design is a provider correction that
omits DHCP-owned fields from metadata writes and fails closed on client
identity. Choosing a corrected build or a DNS-only provider with a separate
client component requires a design decision before implementation.

### Approved DNS registration candidate

The approved correction uses the 0.70.2 source as the candidate base. It adds
the opt-in `dns_registration_only` client attribute and two narrow SDK write
methods. KCL inputs continue to describe MACs and hostnames. The provider
rejects configured controller-owned client fields in this mode and checks the
configured site, remembered MAC, and object ID before metadata writes.
Adoption reuses the same ID. Confirmed active, unremembered clients can be
registered with MAC and optional name. Rename sends only `name`. Removal
retains the remembered client.

Use `dns-registration:<normalized MAC>` for the candidate's read-only import
path. Terraform does not pass resource configuration to the import hook.
The prefix selects the guarded path before the first refresh and uses the
explicit provider site. A bare MAC still uses upstream import behavior.
Any later manifest implementation must use the guarded import identity for
this mode and check the intended controller and site before handoff.

The [build instructions and patches](../../../../terraform/providers/ubiquiti-community-unifi/README.md)
pin both upstream source revisions. The local candidate binary
`0.70.2-dns-registration.1` on Linux amd64 had SHA-256
`60cdc7a1d47c83cbc32e60b4c22d9280824afe344bbc44f44216457527a0fd0b`.
The SDK loopback tests verify the exact write bodies, rejection of incomplete
inventory, and a single write attempt on failure. The
[Terraform fixture](../../../../terraform/fixtures/unifi-community-registration/check.py)
passed on Terraform 1.13.5 and 1.15.8. It verifies fixed-client adoption, a
reservation changed after a saved rename plan, zero drift after rename,
dynamic A-record updates, guarded import and refresh, no-forget removal,
and refusal before writes when identity cannot be verified. The upstream
site's UUID re-key test fails both on the unmodified release and in the
candidate's full provider package test run.

#### Isolated controller qualification

Run `unifi-poc-39f8185a` used the exact candidate binary above with Terraform
1.13.5 on UniFi Network 11.1.65, site `default`. Two fresh diskless DHCP guests
on `pve01` and `vmbr20` provided isolated client identities. The run started
with both MACs absent from remembered and active inventories and both
run-specific DNS names available. The Terraform roots used separate local
state files.

| Check | Observed result |
| --- | --- |
| Fixed adoption and saved rename | The candidate adopted the same client with its fixed-mode flag, address and network intact. After a rename plan was saved, an independent controller edit moved the reservation from `192.168.20.230` to `192.168.20.231`. Applying the saved plan changed the name and preserved the new reservation, network and client ID. The guest obtained the new fixed lease. A fresh plan had zero changes. The exact binary's loopback test provides request evidence that only the name was sent. |
| Dynamic DNS | The controller automatically remembered the dynamic guest. The provider adopted it and created the run's A and CNAME records. The guest released `192.168.20.122` and obtained `192.168.20.190` without a reservation. The provider updated the existing A record in place and preserved the CNAME and controller-reported default TTL of zero. A fresh plan had zero changes. |
| Guarded import and detach | Detaching the fixed resource left the remote client and reservation intact. Reimport with `dns-registration:<MAC>` preserved the same remote identity and produced zero drift. The second fixed detach and dynamic teardown retained both clients. Both Terraform states were empty and independent DNS inventory confirmed the two test records were absent. |
| Cleanup | Both guests released DHCP before shutdown. Proxmox confirmed that both VM configs, sockets, processes, forwarding entries and the run's RAM image were absent. The first fixed-client cleanup removed its test reservation, then the stale wired session recreated the remembered client. After both MACs aged out of the legacy and v2 active inventories, the task-local MCP removed both remembered entries. Repeated reads found neither MAC and neither DNS record. The empty local state files and saved plans were removed, and no task-local cleanup container remained. |

First-time registration of an active unremembered MAC remains covered by the
exact-binary loopback fixture. Network 11.1.65 automatically remembered both
live clients. This run exercised the provider's client lifecycle and dynamic
DNS with disposable identities. The original 0.65.0 inspection remains
historical evidence.

#### Published rehearsal target

The private package `ghcr.io/solomonhd/unifi-cloudflare-glue-provider` provides
version `0.70.2-dns-registration.1` at immutable manifest digest
`sha256:28f9ac111ebf726ce9b28d1b365c28c9ba42f2944bf374f2b52ef06f998a04f4`.
Retrieval by digest and installation from the Terraform mirror succeeded on
Linux amd64 with Terraform 1.13.5 and the bundled read-only lock. The installed
binary matched the live-qualified executable checksum. Use the same digest
and locked provider in the production-scale legacy-to-community rehearsal and
subsequent handoff. [Package and mirror instructions](../../../../terraform/providers/ubiquiti-community-unifi/README.md#published-package)

#### State-handoff rehearsal

Run `unifi-poc-5d486297` used UniFi Network 11.1.65, site `default`,
Terraform 1.13.5, the signed legacy `filipowm/unifi` 1.1.0 provider and
the digest-pulled community package. Two Terraform roots shared one
private local state. The fixture was one disposable DHCP client on
`pve01/vmbr20`, one A record and 56 CNAMEs in the run's `solomonhd.ai`
namespace. The controller verified the A record's 300-second TTL, a
CNAME's 180-second TTL and zero/default TTLs for the other 55 CNAMEs.

Two interrupted attempts exercised checkpoint recovery. The first stopped
after ten removals when an unrelated remembered client returned an invalid
address. The reader now checks IPs for the approved MACs and still validates
site and identity across the inventory. The second detached all 58 managed
bindings, then the first import stopped with its generation unchanged.
A copy of that state reproduced the read-only lock failure because one
cached lookup still required the legacy provider. The coordinator now
retires the exact paired lookup under lock before importing. Both attempts
reconciled the controller roster and restored the original state bytes and
ownership from the encrypted checkpoint. The legacy live plan later
reported an empty A value while the active session was absent. The guest
still held its lease and the remembered client still reported the same IP.

The completed handoff recorded 58 managed removals, one lookup removal and
58 imports. Each command recorded its own generation and result. The
first community plan had zero additions, changes and deletions. Terraform
then changed one CNAME's TTL from 180 to 240 seconds. Independent
controller reads verified the same record ID and unchanged sibling records.
A second plan had zero changes. The scoped destroy removed all 57 DNS
records, emptied the private state and retained the remembered client for
explicit cleanup.

The guest released its lease. Proxmox verified absence of its configuration,
process, local tap, sockets and run-specific RAM files. Once both controller
active inventories excluded the disposable MAC, the task-local UniFi MCP
forgot its remembered entry. Two independent reads confirmed the MAC absent
from remembered and active inventories and found zero records in the run's
DNS namespace. The cleanup container, empty state, plaintext backup and
saved plans were removed. The protected checkpoints and receipts were
retained.

The offline suite passed 676 tests and all seven KCL checks. The exact
beta27 CLI and engine digest passed module discovery and Dagger
`verify-offline` with 675 tests and the same KCL checks. The generated
entrypoint exposes the verified package input on all five supported commands.
The container lacked
`age`, so the native age test ran on the workstation with age 1.3.2.
The engine's bundled cache entries failed during startup. The successful
checks used a disposable engine container and an empty mount over the bundled
cache entries, with the original CLI and engine pins.

The supervised rehearsal used local state. Production still requires
qualification of writer exclusion and version-fenced recovery for its
remote backend, along with the matched consumer plan.

### Production preflight, December 30, 2026

The operator authorized the production ownership handoff. Its target is the
existing Wasabi-backed full `glue` state and the UniFi `default` site for
`sghd.io`. The intended effects are state removal and import of the approved
UniFi bindings. A provider read can act on the wrong client if identity
changes or is ambiguous, so the handoff checks site, MAC and remote object
identity and requires the guarded import path.

The deployed consumer input was verified on `change/deploy-homelab-dagger-engine`
at `747ee70a67a0d77ef9c0321e40d5f5538f123cb9`. Local source preflight resolved
both Dagger and KCL to `614c6aea5e2c92417e4e7d08882ccdcb4113eb33`. Native
KCL 0.12.4 generated six devices. The generated addresses matched all 73
managed UniFi bindings in state exactly.
[Deployed consumer receipt](https://github.com/SolomonHD/portainer-docker-compose/blob/747ee70a67a0d77ef9c0321e40d5f5538f123cb9/openspec/changes/archive/2026-12-29-deploy-homelab-dagger-engine/verification.md#L429)

Protected reads from Wasabi observed state serial 88 and 104 instances
throughout. The manifest repeated exactly for six managed clients and 67
DNS records, with six cached legacy lookups to retire separately. All 25
Cloudflare and associated bindings passed the reviewed projection. The
native lockfile is configured and the live lock object was absent during
the read. Bucket versioning returned no status and the state object had no
version ID. The reads established a stable ETag for observation.

Independent TLS-verified controller reads reconciled all 67 DNS records,
all with default TTLs. All six client MACs were remembered at the approved
site. Their live `last_ip` values matched the cached legacy lookup values,
and the active session IPs agreed when present. The pilot reservation was
enabled at the approved address and had a network assigned. One managed
client ID matched the remembered ID. For the other five, a direct GET using
the ID saved in the managed binding returned the same MAC and site with the
canonical ID. A GET by that canonical ID returned the same identity, and
the legacy data lookup used that ID. The original exact-ID guard stopped
those five entries. After the operator approved alias qualification, the
new guard reconciled all 73 targets against the same state and controller.
For each reviewed alias it requires both direct, authenticated detail
reads, canonical remembered ownership and agreement with the cached
lookup. It preserves the original binding in the checkpoint, requires
fresh identical proof before each affected command, and checks that the
import binds the canonical ID.

A disposable Wasabi run with Terraform 1.13.5 demonstrated native lock
contention and release. A tampered checkpoint stopped before writing.
A restore with a stale `If-Match` returned HTTP 412 and preserved the
newer object. A restore using the current ETag recovered the exact bytes.
The restored object reused its original ETag. Both disposable objects
were removed and their prefix was verified empty. This qualifies the
observed conditional-write behavior. Production still needs a maintenance
fence that excludes every other writer across commands, authoritative
generation checks and an adapter that enforces those boundaries.

The latest recorded full legacy plan after restoring the pilot reservation
proposed seven updates, including clearing that reservation. The earlier
zero-change plan observed the lease after it had already been cleared.
The detached preparation used the qualified legacy binary
`1.1.0-dns-registration.1` from the separate DHCP preservation change.
It staged the five canonical IDs and DNS-only opt-ins for all six clients
in a private copy of the UniFi portion of state. A local proxy forwarded
105 allowed controller GETs and no write methods. The legacy plan showed
zero managed-resource changes and four output-only updates with identical
JSON values. This isolated result supports the proposed baseline, while
the full current consumer zero-drift plan with approved pins remains a gate.
All production checks used state and controller GETs. Production remains
at the observed legacy generation.
[Legacy plan and restored reservation](https://github.com/SolomonHD/portainer-docker-compose/blob/747ee70a67a0d77ef9c0321e40d5f5538f123cb9/hosts/dagger-engine/dns-reconciliation.md)

The follow-up regression passed all 701 local tests and seven KCL checks
with Terraform 1.13.5 and age 1.3.2 available.

### Reservation-safe legacy staging

The operator approved staging during a window with no other production
applies. A preview against a detached copy of the untouched UniFi state
with the patched legacy binary still proposed six client updates, six
deferred lookups and six A-record updates. The proposed client changes
included the DNS-only opt-ins and lease-related fields. This confirms
that the staged normalization has to precede a zero-drift legacy preview.

The local fallback bundle contains the exact qualified executable
`1.1.0-dns-registration.1` in a Linux amd64 ZIP with SHA-256
`d86a033320dd6238d5e793ca96c60e147a772f570abefc6840ad98990bc9d590`.
Its lock, source patch, license and checksum manifest accompany the ZIP.
The staged runtime patch builds on `ca88a77c0799460b78b9bc36162553a5e1161c77`,
pins that provider in both Terraform roots, and exposes the verified ZIP
as a Dagger File input. Terraform 1.13.5 initialized both roots with
read-only locks. Cloudflare, random and null lock entries retain their
original identities.

The staged full `glue` preview retained all 104 bindings in a detached
copy of serial 88. The copy used the five verified canonical client IDs
and enabled DNS-only mode on the six client bindings and their paired
lookups. The plan ran with Terraform 1.13.5, the staged runtime source,
the locked provider package, and the deployed consumer configuration.
Live refresh passed through two authenticated, bounded GET-only relays.
UniFi returned 105 successful reads and Cloudflare returned 23. Terraform
exited 0 with no resource or output changes. A follow-up read confirmed
the same production generation and all 73 approved controller targets.
The staged source passed 620 local tests, seven KCL checks and the pinned
beta28 Dagger CLI check for its package input.

Publication and the production normalization remain separate from this
staging result. The production write window must cover Terraform state
commands and direct Wasabi writes as well as applies. The exact published
consumer pins, an exclusive production checkpoint and a fresh full-root
baseline remain required before the community-provider handoff.

### First published pins and recovery

The operator confirmed a two-hour freeze for all other production state
writes and authorized publication and cutover. The published consumer
inputs were verified against the unchanged deployed KCL configuration.
Both Dagger and KCL acquired each exact revision, and the real Dagger
generators reproduced both deployed provider inputs byte for byte.

| Candidate | Provider package | Immutable Dagger and KCL source |
| --- | --- | --- |
| Reservation-safe legacy fallback | `filipowm/unifi` `1.1.0-dns-registration.1`, GHCR `sha256:20683c0b43c871ca25d4f574301c0bb5aa20d43fdd310c77ddf24d44350c058b` | `7d4dc735a828c02989735751900daaa9629d71e4` |
| Community handoff | `ubiquiti-community/unifi` `0.70.2-dns-registration.1`, GHCR `sha256:28f9ac111ebf726ce9b28d1b365c28c9ba42f2944bf374f2b52ef06f998a04f4` | `abdef02779efe26f9c6f58ae443fa3accb060e33` |

Terraform 1.13.5 native state removal and import each advanced the serial
by one on a disposable Wasabi key. Both commands released their state locks
and the synthetic prefix was empty after cleanup. The production roots
initialized against the exact existing backend without changing its
generation. The Wasabi adapter uses the operator's write freeze and an
exclusive local orchestrator, native command locks, and SHA-256 and ETag
generation checks. All 709 local tests and seven KCL checks passed.

Published legacy preview `928b2148-2ff3-4053-866a-0c1eb3603d26b` reproduced
12 updates at serial 88 and released the Terraform lock. With the original
bytes checkpointed and checksum verified, the guarded state-only
normalization rebound five historical IDs to their verified canonical IDs
and enabled DNS-only mode on six managed and cached legacy pairs, yielding
serial 89. The full registered legacy preview
`d4f58be3-ecc3-492b-acdc-c1eb3603d26b` returned one update. The coordinator
reconciled all live objects and the fixed pilot lease, then restored the
exact original serial-88 bytes under the owned native lock with a
conditional write. No community remove or import command ran.

A detached registered-consumer replay isolated the change to the A record
for `dagger.sghd.io`. The controller still reported the approved enabled
reservation and the same remembered IPv4 address. The pilot's active
client row was absent and the legacy `stat/user` result had no IPv4 value.
Its active-only lookup therefore lost the A-record input. Another cutover
requires either an actual zero-drift baseline with that legacy lookup or
a separately reviewed fallback read change. The production state was
verified at serial 88 after the restore.

The operator approved a narrower legacy read correction for clients whose
verified active lookup has an empty IP. Legacy `1.1.0-dns-registration.2`
uses the usable IPv4 from the exact canonical remembered-client detail in
that case. It requires the same client ID, MAC and site and rejects
conflicting listing data. A usable active IP takes precedence. The binary
was rebuilt byte-for-byte, passed 22 TLS cases, and produced a zero-drift
Terraform plan in an offline-client fixture. It is published at
`ghcr.io/solomonhd/unifi-cloudflare-glue-provider@sha256:1dc18148f6e7edd52731f32e84312d776515ac7f2a7c27bbe939d0cec03bd8c4`
with matched consumer feature source
`d799eaa6f3a78aafe69f23bcee3a0121bd05067b`. The full published legacy
preview of the normalized detached production generation showed zero
drift with this source.

The production-shaped read-only rehearsal exposed a community import graph
edge when other configured client instances had yet to be imported.
The module now permits a missing sibling during import while retaining
the usable-IP precondition for an ordinary A-record plan. A staged CNAME
keeps its configuration-derived FQDN when its corresponding A record is
absent from the intermediate state. A detached native rehearsal used the
full consumer root to import a client, its A record and a CNAME whose
corresponding A record had not yet been imported. The 25 Cloudflare and
associated bindings were identical. The relays recorded 14 UniFi and 6
Cloudflare GETs, with zero write requests.

The final matched community source is
`bb9b477863056f416ca636500da071be8eda8a29` with the same published
`0.70.2-dns-registration.1` GHCR digest. Native Dagger and KCL acquired that
exact source, and the four remote generator outputs repeated the deployed
intent byte for byte. The staged consumer passed source, generation and
synthetic Secret checks.

The full registered legacy preview `f4c12486-0c25-421a-9940-9959ffd77a2c`
rechecked live Wasabi serial 89 with the `.2` fallback. It reported zero
changes for both components and for outputs. The controller again confirmed
the enabled pilot reservation, fixed address and assigned network. The
[execution receipt](../../../../docs/dagger-runtime-qualification.md#unifi-community-migration-baseline)
records the exact consumer runtime.

### Production ownership handoff

On 2026-12-30, the operator's time-bounded write freeze and the coordinator's
exclusive workstation lock covered normalization and ownership transfer. The
coordinator verified the encrypted serial-89 checkpoint by decrypting it and
checking the exact bytes. The private receipts retain the checkpoint checksum,
lineage and backend generation identity. The adapter required native locks and
checked lock release and generation at each command boundary.

The reconciled receipt contains 73 legacy binding removals, six cached lookup
removals and 73 community imports. Each command advanced the validated state
generation by one. Wasabi serial 241 contains community bindings for all six
clients and 67 UniFi DNS records. The 25 Cloudflare and associated addresses,
object IDs, provider ownership and reviewed functional fields matched their
pre-handoff projections. The native relays recorded 249 UniFi GETs and 146
Cloudflare GETs and received zero requests outside their read allowlists.

The full feature-consumer Dagger preview
`055665d5-9491-484c-ab23-623b7dadcb4b` used the published community source
and provider package. It returned zero additions, updates, destroys and
output changes for the combined root. The coordinator rechecked the
controller identities and the pilot's enabled reservation, address and
network after the plan. The earlier failed legacy gate was recovered by
restoring serial 88 exactly, before any community transfer. The separate
sandbox fault injections exercised checkpoint restoration during all handoff
phases.

The matched Dagger and KCL inputs were published on the deployed downstream
branch in [consumer commit 45030e9](https://github.com/SolomonHD/portainer-docker-compose/commit/45030e980f50a3eedd0388191b10a9905d4d2629).
The consumer's 21 source, generation and synthetic Secret checks passed and
preserved the deployed KCL intent. A separate full-root production preview
`b1b8ed52-7135-41e2-96d8-63e20bef2658` from that exact commit reported zero
additions, changes, destroys and output differences. Serial 241 and its
backend generation matched the final import receipt before and after this
preview. The native lock was absent at both checks.

## Goals / Non-Goals

**Goals:**

- Migrate module configuration and production state ownership to the published and qualified `ubiquiti-community/unifi` `0.70.2-dns-registration.1` package.
- Preserve API-key authentication, Network 10.x client adoption, MAC normalization, DNS names/values, and strict-mode behavior.
- Rehearse the exact state handoff on disposable resources before touching production state.
- Preserve Cloudflare addresses, IDs, provider ownership, and reviewed functional state fields with no remote Cloudflare change; explain benign metadata/serialization differences instead of requiring byte equality.
- Produce a deterministic, secret-free import manifest and rollback checkpoint.

**Non-Goals:**

- Destroy or recreate production UniFi DNS records or clients.
- Rotate the UniFi API key or the two MCP sidecar accounts.
- Change KCL service/domain semantics or Cloudflare resources.
- Use `solomonhd.ai` sandbox results as a substitute for the final production zero-drift plan.

## Decisions

### 1. Use explicit remove-and-import instead of provider-address replacement

The migration removes only legacy UniFi resource bindings from state and imports the same remote objects under community-provider resource addresses. Data-source state is disposable and refreshes from configuration. `terraform state replace-provider` is not used because it cannot translate `unifi_user` to `unifi_client` or rename DNS attributes.

Use the patched DNS-registration mode and guarded import handle throughout the handoff. The upstream bare-MAC path can call `CreateClient` for a missing client. Before provider execution, independently verify exact controller/site identity and object existence using a bounded read-only inventory path. Qualify explicit provider-site configuration, guarded MAC import site resolution, and DNS `site:id` behavior. A missing object, wrong site, or uncertain check stops the handoff. Recheck near each effect and preserve the residual race and side-effect risk in production authorization.

Alternative considered: targeted destroy followed by apply. Rejected because it creates DNS downtime and turns a provider/schema defect into a production outage.

### 2. Read current client IP from the managed community client

Each normalized MAC maps to `unifi_client.device` with `dns_registration_only = true`, `allow_existing = true`, and `skip_forget_on_destroy = true`. DNS A-record values use qualified `last_ip`. Static `for_each` keys avoid computed-key expansion. Qualification covers active, remembered offline, missing, null, and stale-IP cases against the legacy behavior. Verify whether each offline client's last known IP meets the migration policy. Strict mode retains actionable missing-IP diagnostics, and production transfer stops on null, unexpected, or unexplained changed values.

Alternative considered: replace the legacy data source with active-only `unifi_client_info`. Rejected as the sole source because inactive but remembered clients may not appear in the active-client surface. The sandbox and production plan must confirm `last_ip` behavior before migration proceeds.

### 3. Preserve logical DNS addresses while re-importing physical IDs

The Terraform logical keys for A and CNAME maps remain stable. Their HCL schema changes to `record_type` and `value`; positive explicit TTLs use qualified duration syntax, while zero/default is mapped to null/omission if the exact provider/controller contract requires it. Verify both null and explicit values round-trip without default drift. The manifest maps each logical address to its observed site and remote ID, permitting import into the same logical address after its old binding is removed.

### 4. Rehearse the actual handoff, not two independent CRUD tests

The normalized legacy provider creates a unique `unifi-poc-<run>.solomonhd.ai` record set and an isolated test client where supported, under explicit sandbox authorization. Rehearse a production-scale A/CNAME set, exact guarded handoff, zero drift, one benign update, and community cleanup. Exercise missing-client Read/creation and wrong-site behavior only in isolated fixtures or specifically authorized sandbox cases; never deliberately test these failures against production. Document how retained remembered clients under `skip_forget_on_destroy` are distinguished from removable test clients; cleanup acceptance includes absence of all run-owned records and any removable test clients, not a false promise of automatic forgetting.

### 5. Treat the production state snapshot and manifest as sensitive operational data

The full state snapshot is encrypted and access-restricted because Terraform state can contain secrets. The generated migration manifest contains only resource addresses, normalized MACs, sites, and remote IDs; it is scanned before being retained. Backend version identity/checksum is recorded so rollback targets the exact pre-handoff generation.

### 6. Gate every state phase on invariants

Before handoff, the manifest must account for all expected UniFi managed resources and no Cloudflare addresses. After import, the plan must show 0 add, 0 change, and 0 destroy for both components. Any mismatch stops before apply. No production `terraform apply` is needed merely to complete an import-only ownership migration.

### 7. Serialize the maintenance handoff without claiming a continuous CLI lock

Establish one authorized maintenance owner and exclude all other state writers across the whole handoff. Each state command acquires its actual supported backend lock; record its lifetime and reconcile the resulting state generation before the next phase. A backend lock released when one CLI command exits is not held across later commands. Qualify writer exclusion/fencing and backend version preconditions, retain phase intent/results and the last known generation, and fail closed if ownership or generation changes. Do not leave parallel active states claiming the same objects. After interruption, prove prior work stopped and reconcile authoritative state and remote identity before resuming or restoring; never blindly retry an uncertain import or overwrite a newer state generation.

Alternative considered: describe many Terraform invocations as one locked transaction. Rejected because ordinary CLI locks do not establish that guarantee. If maintenance writer exclusion cannot be established, production handoff remains blocked.

## Risks / Trade-offs

- [Community `last_ip` differs from legacy lookup behavior] -> Qualify active/offline behavior with fixtures and guarded authorized production evidence before state removal; stop on unusable or unexplained differences.
- [Import ID or address generation is wrong] → Generate and validate the manifest twice from state and provider API inventory, then rehearse the same tooling in the sandbox.
- [Two writers or states claim an object] -> Enforce one maintenance owner, actual per-command locks, phase receipts, and generation checks; fail closed on drift.
- [State commands accidentally include Cloudflare] -> Enforce a UniFi address allowlist and compare reviewed Cloudflare functional projections and identity before and after, not raw serialized state.
- [Import refresh proposes defaults] → Normalize HCL values and require a zero-drift plan; do not apply to silence unexplained changes.
- [Read/import unexpectedly mutates a client] -> Treat this as a possible remote effect, stop and reconcile; state restoration alone cannot undo it or prove rollback. No unapproved remote repair.

## Migration Plan

1. Confirm hardening, normalized-provider evidence, the repaired offline baseline, and accepted execution foundation; record the selected exact runtime tuple.
2. Implement the community provider/resource mapping and offline tests on a feature branch.
3. Run the complete legacy-to-community sandbox handoff below `solomonhd.ai`; verify cleanup.
4. Obtain separate production authorization, establish maintenance writer exclusion, and capture an encrypted snapshot, backend version/checksum, state inventory, and secret-free import manifest using qualified lock boundaries.
5. Rediscover counts, verify controller/site/object existence, and prove the manifest contains only UniFi addresses before any provider read/import or state removal.
6. Remove the legacy UniFi managed-resource bindings from state; allow obsolete data-source entries to refresh away.
7. Initialize the locked community provider from the published digest and import clients with `dns-registration:<normalized MAC>` and DNS records with `site:id` into their target logical addresses.
8. Reconcile each phase's state generation and compare Cloudflare identity/functional projections, then run the full authorized Dagger plan under the qualified read-risk contract.
9. Proceed only if UniFi and Cloudflare both show 0 add, 0 change, and 0 destroy.
10. Record qualified feature acceptance from the consumer's matched Dagger/KCL feature pins before merge, coordinated with `adopt-modernized-dns-dagger-workspace`.

If authoritative evidence confirms no remote mutation and no conflicting state writer, restore the exact pre-handoff checkpoint through the tested guarded procedure and repin the immutable normalized legacy revision, then verify zero drift. An unknown or observed remote effect requires explicit reconciliation and, if necessary, separately authorized repair; do not claim state restoration rolls back remote changes. Retain maintenance ownership until reconciled or explicitly handed over to the operator, without pretending a CLI lock survives process death.

## Closeout

- Retain exact package identity, guarded import behavior, TTL zero/null, site resolution, and offline `last_ip` qualification evidence for acceptance.
- After qualified feature acceptance, separately review commit/push/merge/release, publish the accepted revision, and coordinate matched downstream Dagger/KCL production pins. Repeat guarded production plan acceptance from the published pin and retain sanitized evidence; do not merge unverified code.
- Update the Portainer `rotate-high-risk-credentials` dependency only after the published provider revision is accepted by its consumer; preserve the two MCP sidecar break-outs and keep UniFi API-key rotation out of scope. Specification sync and archive remain separate lifecycle actions.
