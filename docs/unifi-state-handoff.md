# UniFi provider state handoff

The handoff moves Terraform bindings for the existing UniFi clients and DNS
records. The legacy and community roots share one state under exclusive
maintenance ownership. DNS and remembered clients stay on the controller.
Cloudflare ownership and reviewed functional state must agree before and after.

## Disposable rehearsal

Use the separately authorized controller, site and run-owned DNS records.
Create the objects with the legacy fixture and keep that root. Initialize the
community fixture in a separate directory with the qualified provider mirror,
lock file and Terraform executable. Configure both local backends to use the
same absolute state path in the private rehearsal workspace. Use mode
`0700` for the workspace and arrange for Terraform to create state with umask
`077`. Keep `TF_WORKSPACE` at `default`.

Build the expected targets independently from the approved generated UniFi
configuration or the enumerated rehearsal configuration. Initialize an
`AgeCheckpoint` with the rehearsal recipient and its mode-`0600` identity.
Retain that identity under separate access control when retaining the
encrypted checkpoint. Existing credentials enter Terraform through the
approved runtime environment. Keep provider diagnostics, raw state and plans
inside the private workspace.

The coordinator is a Python API for the supervised rehearsal runner. Import
`DisposableLocalBackend`, `Handoff`, `Journal` and `AgeCheckpoint` from
`main.unifi_migration_handoff`. Use `build_manifest`, `inspect_state`,
`read_remote_inventory` and `verify_remote_identity` from
`main.unifi_migration_inventory`.

1. Enter `DisposableLocalBackend` with the two initialized roots, shared
   local state, qualified Terraform executable and runtime environment. The
   handler verifies the backend settings and acquires a private maintenance
   lock. Keep the workspace reserved for the full rehearsal.
2. Take `snapshot = backend.snapshot()` and keep its state in memory.
   Build the manifest with `build_manifest(snapshot.state(), expected_targets,
   controller_site=site)`. Independently verify it against controller
   inventory. Client handles have the form `dns-registration:<normalized MAC>`.
   DNS handles use `site:id`.
3. Give `Handoff` a `preflight(entry)` callback that reads the authorized
   controller and checks the expected site ID and exact object against the
   original source inventory. Return the fresh verification result for
   that address using `verify_remote_identity(...).get(entry.source_address)`.
   Ordinary entries return `None`. The coordinator calls preflight for all
   entries before effectful work and again before each remove or import.
   A mismatch, missing object or uncertain inventory stops the next command.
4. Run `handoff.run(manifest, expected_targets=expected_targets,
   controller_site=site)`. The coordinator regenerates the expected manifest,
   saves an encrypted copy of the exact starting bytes and decrypts it in
   memory to verify the checksum. It removes the allowlisted legacy managed
   bindings, then retires each paired `data.unifi_user.device` lookup before
   importing the same remote objects with the community root. Each lookup
   retirement has its own locked state command and receipt. The state command
   removes the dependency left by the cached lookup without running the legacy
   provider.
5. Check the full Terraform plan through the qualified runtime. Any change
   blocks acceptance. The rehearsal controller operation can proceed to the
   approved benign update and scoped cleanup after the zero-drift plan.

The local backend requests Terraform's native state lock with
`-lock=true -lock-timeout=0s` on every state command. The intent and result
receipts bound each command. Its native lock ends with that command. The
workspace maintenance lock governs the gaps and the coordinator rechecks the
state generation at each boundary. The local adapter discards Terraform's
extra plaintext backups because the exact encrypted checkpoint is already
verified. It suppresses Terraform command output.

## Reviewed client ID aliases

The coordinator normally requires the same controller client ID in the
legacy managed binding, cached lookup and target import. A controller can
retain a direct-read alias for an old client ID after changing its canonical
ID. Review each proposed old-ID and canonical-ID pair for the exact site
and normalized MAC before allowing a handoff with that difference.

Use the explicitly reviewed `ClientAliasRequest` tuples in
`read_remote_inventory(..., client_aliases=...)`. The inventory must prove
that a scoped direct read of the old ID resolves to the canonical client at
the approved controller and site, and independently confirm the canonical
address. The old ID must still match the legacy managed binding in the
starting snapshot. The canonical ID must match the cached legacy lookup.
An unproven ID difference stops the handoff before any state effects.

Retain the accepted `VerifiedClientAlias` values from
`verify_remote_identity` in the reviewed run evidence. Pass them as
`verified_client_aliases=tuple(verified.values())` to `handoff.run`. The
same preflight callback must read fresh evidence on each invocation. It
returns the new proof for the affected source address and uses the
original source inventory for comparison. Missing or changed proof stops
the next command. Import still uses the guarded MAC handle, and the
resulting client binding must have the reviewed canonical ID. The exact
checkpoint keeps both original legacy bindings for guarded recovery.

## Recovery after interruption or drift

Keep maintenance ownership, preserve the receipts, and stop further writes.
A pending intent means that the prior command may have run. Check the
authoritative generation, prove that Terraform and provider processes have
ended, and independently reconcile the controller/site/object inventory.
The prior intent and the last successful phase receipt provide the starting
point for this reconciliation.

`Handoff.restore(reconcile)` requires a recovery callback that proves the
previous process stopped and reconciles remote effects. The coordinator
compares current state with the last verified generation before and after
that callback, verifies the encrypted checkpoint checksum, and restores the
exact bytes with the backend's qualified lock and version precondition.
For disposable local state it uses Terraform's native POSIX state-file lock
and atomic file replacement under the workspace maintenance lock. The
rollback receipt confirms the exact restored bytes. Use the immutable legacy
root to check a zero-drift plan after restoration.

A newer or unrecognized generation requires operator reconciliation and
blocks automated restoration. An unresolved remote effect also blocks it.
The checkpoint restores state ownership. Remote DNS or client changes
require separate authorization and reconciliation. Keep the private
workspace and receipts until the operator accepts recovery or assumes
ownership of any unresolved effects.

## Production qualification

Production requires a separately authorized backend adapter implementing the
same ownership, version and lock contracts. It must prove writer exclusion
across invocations, use authoritative backend version identifiers, qualify
each command's actual lock, and fence restoration against newer versions.
The Wasabi adapter pairs the current production ETag with the exact state
digest, lineage and serial. Use it only during a confirmed operator window
excluding every other writer, including Terraform state commands and direct
S3 writes. Its private workstation lock serializes cooperating invocations.
Each remove or import takes the native Terraform lock. An exact restore
acquires the native lock and requires a matching current ETag.

Before normalization, encrypt the exact original snapshot and verify the
controller identities against the approved configuration. The adapter
accepts only the canonical IDs already verified by the cached lookups and
DNS-only settings on the managed and cached legacy pairs. Check the
full published legacy consumer plan after normalization, and retain an
encrypted checkpoint of the qualified legacy generation before removing any
legacy bindings. An unexpected delta stops the provider handoff.

The matched full post-import consumer plan is the acceptance gate. Keep
the window open until the provider/state and consumer pins agree or the
operator has a reconciled recovery handoff.
