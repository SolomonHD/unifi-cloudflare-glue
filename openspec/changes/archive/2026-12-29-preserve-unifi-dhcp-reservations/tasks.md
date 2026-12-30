# Tasks

## 1. Establish the client ownership boundary

- [x] 1.1 Validate the existing KCL schemas and examples before changing Terraform. Run the KCL entries in `scripts/verify-offline.sh` and confirm the current device declarations require no lease inputs.
- [x] 1.2 Record the resolved provider source, version and lock evidence for the child and glue roots. Trace first adoption, refresh, metadata update and removal against that version and document which operations can send fixed-mode, IP or network fields. Block unsafe write paths and flag any required provider correction.
- [x] 1.3 Add a focused regression for the reported lease loss using a controlled client fixture. Demonstrate the old behavior through the resolved provider's request semantics or an isolated reproduction and confirm that the DNS-only baseline fixture still contains no client registrations.

## 2. Preserve DHCP ownership during registration

- [x] 2.1 Implement the preservation path in `terraform/modules/unifi-dns`. Verify that adoption and metadata updates cannot clear, pin or replay stale lease settings, and that ambiguous identity, failed reads and insufficient lease information produce a sanitized error with no affected-client write.
- [x] 2.2 Extend `tests/unit/test_unifi_provider_baseline.py` or adjacent tests for the affected graph. Check equivalent MAC forms, existing per-NIC addresses, register-before-lookup ordering, primary A and alias mapping, and no-forget removal. Validate formatting and Terraform configuration in both child and glue roots without production state.
- [x] 2.3 Document DHCP ownership, dynamic lookup, failure behavior and isolated fixture preparation in the module guidance. Run `scripts/verify-offline.sh` and confirm unchanged caller inputs work. Compare both UniFi and Cloudflare outputs and loop rejection if a generator changes.

## 3. Qualify the resolved provider in isolation

- [x] 3.1 Obtain separate authorization for the isolated target, disposable identities, test DNS namespace, state and cleanup. Confirm site, controller version, unique MACs, starting reservations and permitted effects before any live action. Stop if the scope cannot be isolated.
- [x] 3.2 Exercise fixed-client adoption, refresh, metadata update, an external lease edit, another refresh and update, unchanged replan and removal. Compare independent controller settings at every step against the latest external values, inspect sanitized write evidence for transient resets, and verify a zero-change replan and a retained client after removal.
- [x] 3.3 Verify registration-before-lookup for an active unremembered client using the exact provider on loopback. Verify live DNS follows the dynamic client's changing address without a reservation. Run the qualified Dagger integration with an explicitly selected disposable MAC and approved test records. Verify cleanup and reconcile unknown outcomes before retrying.
- [x] 3.4 Deliver a sanitized qualification receipt covering the tested source, resolved provider, read safety, both lifecycles, plan result and cleanup. Verify the downstream owner can match the evidence to the exact candidate without raw API data, credentials or Terraform state.
