# Preserve UniFi DHCP reservations during DNS registration

## Why

Registering an existing UniFi client for private DNS disabled its fixed lease and cleared its network selection. After the operator restored the reservation, Terraform proposed removing it again, blocking safe use of the shared DNS root.

## What Changes

- Keep DHCP settings under controller ownership. Preserve the enabled flag, address and network throughout first adoption, refresh, name updates and removal from DNS management.
- Preserve later operator changes and stop before an unsafe write if identity or lease state cannot be established.
- Retain normalized MAC keys, registration before lookup for unremembered clients, dynamic address discovery and existing DNS outputs.
- Demonstrate the behavior with the resolved provider and disposable clients. Supply evidence tied to the revision that consumers can pin.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `terraform-modules` — Define how UniFi client registration and lookup coexist with externally managed DHCP reservations.

## Impact

The affected resource is `unifi_user.device` in `terraform/modules/unifi-dns`, also used through `terraform/modules/glue`. Existing callers should need no new lease inputs or state migration. Cloudflare routing and loop protections stay unchanged. The downstream change `portainer-docker-compose/adopt-unifi-dhcp-reservation-fix` will qualify the published fix against its own DNS root. Production reconciliation is outside this change.
