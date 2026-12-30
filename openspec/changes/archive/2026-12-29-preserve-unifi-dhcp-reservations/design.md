# Design

## Context

In `terraform/modules/unifi-dns/main.tf`, the client key combines the friendly hostname and NIC index. Registration supplies the normalized MAC, display name and site with `allow_existing` and `skip_forget_on_destroy`. Address lookup depends on registration because an active, unremembered client can otherwise return `UnknownUser`. The first NIC supplies the primary DNS address. Neither KCL nor the module asks callers for a DHCP reservation.

The consumer reported a lost reservation at `614c6aea5e2c92417e4e7d08882ccdcb4113eb33`. The same registration block exists on the planning base `342f75b9`. The scaffold in `terraform-modules` still describes `paultyng/unifi ~> 0.41`. The actual module, glue root and baseline tests use `filipowm/unifi ~> 1.1.0` with 1.1.0 locked in the baseline. Qualify the actual resolved binary. Keep historical constraint reconciliation and the proposed community provider migration separate.

## Goals / Non-Goals

**Goal** — Make DNS registration safe for existing and new callers with their current MAC declarations and resource addresses. A caller must be able to remove DNS management without losing the remembered client.

**Non-goals** — Managing DHCP in KCL, allocating addresses, changing provider families, moving Terraform state, changing tunnel routing or repairing a production reservation.

## Decisions

1. **Separate ownership at the write boundary.** Trace the resolved provider's existing-client create path, read, update and delete through to the controller request. Identify how the fixed-mode flag, `fixed_ip` and `network_id` are serialized, including omitted, null and default values. Prefer an operation restricted to DNS-owned metadata that leaves DHCP untouched. Prove omission preserves settings at the controller. A whole-client write with defaults is unsafe.
2. **Keep refresh honest.** Use provider-supported preservation semantics for initial adoption and later writes. Exclude externally owned settings from reconciliation only after verifying the write path. Terraform `ignore_changes` alone cannot protect the initial registration or prove what a subsequent rename sends. Copying plan-time lease values into a later write risks reverting an operator edit. Reject an ambiguous site/MAC match, failed read or insufficient information for a safe write. Only confirmed absence justifies new registration. If the current provider cannot guarantee preservation, block delivery pending a reviewed provider correction and repeat qualification on the exact corrected build.
3. **Keep the graph stable.** Preserve normalized MACs, existing per-NIC keys, explicit registration dependency, primary NIC lookup and no-forget removal. A lookup-only rewrite would break active clients that UniFi has yet to remember. Exercise display name updates with the same resource key, for example by starting with a different controller display name. Changing the friendly hostname also changes the key and would test a different path.
4. **Use disposable identities.** Extend the existing provider regression coverage with a bounded client lifecycle separate from the DNS-only `terraform/fixtures/unifi-provider-baseline`. Observe authoritative controller settings after each action and inspect sanitized write semantics or sufficiently detailed events for transient changes. No raw requests, state or credentials belong in the receipt.

## Locked provider trace

The [standalone lock](../../../terraform/modules/unifi-dns/.terraform.lock.hcl) and [glue lock](../../../terraform/modules/glue/.terraform.lock.hcl) both resolved `registry.terraform.io/filipowm/unifi` 1.1.0 under `~> 1.1.0`. Terraform 1.15.8 on Linux amd64 initialized both with `-backend=false -lockfile=readonly` and validated them in scratch roots. Both locks include the [Registry archive checksum](https://registry.terraform.io/v1/providers/filipowm/unifi/1.1.0/download/linux/amd64) beginning `zh:26509d87427f`. The v1.1.0 tag points to `00cf727bee7486f8e7dbf3ebb4dd2a4ae46e8d82` and uses go-unifi 1.9.3. [Provider source](https://github.com/filipowm/terraform-provider-unifi/blob/00cf727bee7486f8e7dbf3ebb4dd2a4ae46e8d82/internal/provider/user/resource_user.go), [client serialization](https://github.com/filipowm/go-unifi/blob/fa73d3cbd56d864d4f310c79ba006a7fbbf4cee0/unifi/user.generated.go)

| Operation | Observed request or state behavior |
| --- | --- |
| First adoption | The provider sends a create POST before looking up the MAC. On `MacUsed` it looks up the existing client and sends a PUT with the same lease fields. Omitting Terraform lease inputs emits `use_fixedip: false` and `network_id: ""`. The JSON omits the empty `fixed_ip`. |
| Refresh and IP lookup | GET by ID supplies saved settings and GET by MAC supplies current IP. Refresh copies the fixed IP when the flag is set and copies the network into state. The resource and data source do not expose the fixed-mode flag. The MAC lookup treats zero and multiple matches as the same not-found error. |
| Display-name update | The provider builds another PUT from Terraform data. Absent lease configuration sends the same defaults. A populated lease in the plan can be replayed by a later PUT. |
| Removal | With `skip_forget_on_destroy = true`, the provider returns before a controller delete or forget request. |

The [loopback reproduction](../../../terraform/fixtures/unifi-client-registration/regression.py) uses the installed 1.1.0 provider, a synthetic remembered client and disposable local state. It asserts the lease fields on the create and both PUT requests, including after the fixture's external reservation edit. Refresh and removal issue no fixture mutations. This establishes provider request behavior. Controller handling of a metadata-only write still requires isolated qualification.

### Delivery hold

Keep live UniFi client registration and updates suspended until a corrected provider has been published, pinned and qualified against the controller. Terraform lifecycle ignores leave initial adoption unsafe and can carry prior lease values into a later update. Both Terraform roots reject the released v1.1.0 schema before apply because it lacks `dns_registration_only`.

### Local candidate evidence

The [provider patch](../../../terraform/providers/filipowm-unifi/dns-registration-only.patch) applies to upstream `00cf727bee7486f8e7dbf3ebb4dd2a4ae46e8d82` and keeps the `filipowm/unifi` provider address. The module enables the new mode at the existing resource and data addresses. The provider consults the remembered list and verifies the site/MAC and ID before updating. Registration uses only MAC and name after confirmed absence. Existing-client PUTs carry only the display name. The provider verifies the resulting identity after a write and reports an uncertain outcome for reconciliation if it cannot confirm success.

| Candidate identity | Value |
| --- | --- |
| Patch SHA-256 | `8a3f992ec22709a3f10832d52fd5fa22e3cc50e5b1456326e7ee770919964ba4` |
| Linux amd64 binary SHA-256 | `1e5afe85f2c2127a5f31831562c48f58604296a095754bc53e4b0dbd605f9dc7` |
| Build | Go 1.26.3, `1.1.0-dns-registration.1` |
| Tested module Git blob | `fc711810197e7f596a13ba2ee942cf1ff5c49fd1` |

With Terraform 1.15.8, the [candidate fixture](../../../terraform/fixtures/unifi-client-registration/candidate.py) passed fixed-client adoption, refresh, rename, a lease edit after the saved plan, zero-change replan and no-forget removal. It opted in from legacy state with an in-place update and the same client ID. The module registered an unremembered NIC before lookup, followed a changed dynamic address, preserved both NIC keys across equivalent MAC spellings and mapped primary A and device and NIC aliases. Duplicate identities and failed or incomplete reads produced sanitized errors and zero affected-client writes, including a failed lookup after a saved rename plan.

Both Terraform roots validated under a scratch override for the candidate. OpenSpec strict validation and the offline verification suite passed, including 613 unit tests and seven KCL checks. The candidate used loopback, synthetic clients and temporary local state. The actual controller's sparse-write behavior, live cleanup and the Dagger integration in the approved `solomonhd.ai` namespace remain unverified. The previous controller evidence covers disposable DNS records only. Live client qualification still needs two verified disposable identities whose starting conditions can be restored.

### Isolated controller run

Run `unifiq-846ylzjq` used the exact candidate binary above with Terraform 1.15.8 and UniFi Network 11.1.65, site `default`. Two diskless Proxmox guests on `pve01` used the existing `vmbr20` bridge with a RAM-only image that runs a DHCP client, a serial console and no network listeners. The guests installed no default route. The two test MACs were absent from both remembered and active inventory before attachment. There were two separate disposable Terraform states. The cleanup policy was enabled only in a task-local stdio UniFi MCP container using the same pinned image as the shared service.

| Check | Observed result |
| --- | --- |
| Remembered fixed client | Independent reads tracked the same client ID, enabled fixed mode and the same network through adoption, refresh and rename. The operator-path lease edit moved the reservation from `192.168.20.230` to `192.168.20.231` after the second rename plan was saved. Refresh planning and applying the saved rename preserved the new reservation. DHCP supplied the new address, a repeat plan had zero changes, and Terraform removal left the client and reservation intact. The exact candidate's loopback trace captured only the display name in existing-client writes. |
| Dynamic DNS on Network 11.1.65 | DHCP caused this controller to remember the guest automatically. When the remembered entry was forgotten while the guest was online, the controller created another entry. Terraform adopted the dynamic client and moved its A record from `192.168.20.163` to `192.168.20.190` after the guest obtained the new lease. Independent reads confirmed the new A target, the CNAME target, and no reservation. The follow-up plan had zero changes. Terraform removed both DNS records and retained the client. |
| Cleanup | Both guests sent DHCPRELEASE before power-off. Proxmox confirmed VMs 101 and 102, their serial sockets, and the temporary RAM image were gone. UniFi recreated the remembered entries from its stale wired-session cache after the first forget calls. The task-local MCP cleared both entries on the reconciled cleanup pass. Repeated independent reads confirmed zero remembered and active test clients and no test DNS records. Both disposable Terraform states were empty and then removed. The task-local MCP containers were absent, and the shared MCP still denied the client-deletion preview. |
| Initial Dagger preflight | The workstation token could not list `solomonhd.ai` at the time. Dagger beta.27 also failed at engine startup because its bundled cache entries had expired. This preflight made no Cloudflare changes. [Dagger startup issue](https://github.com/dagger/dagger/issues/15242) |

For task 3.3, the operator accepted exact-provider loopback evidence for first registration of an active unremembered client. That scenario's live check was unperformed because Network 11.1.65 automatically remembered the disposable guests after DHCP. The loopback fixture proves registration precedes lookup with the same provider binary, and the real-controller test proves dynamic address changes and no reservation. A released provider and final locks are required for downstream production deployment.

### Cloudflare credential follow-up

The Cloudflare credential used by the DNS canary under the 1Password field `GitHub Actions API Token` is an active account token. Read-only calls found exactly one `solomonhd.ai` zone, confirmed its owner matches the configured Cloudflare account, and read DNS and tunnel inventory. The earlier canary receipt records Zone Read and DNS Edit for that zone. Both the canary token and the workstation token could list tunnels, but Cloudflare denied reads of their current token policies. Tunnel inventory access does not establish the Tunnel Write permission needed for the combined integration. No Cloudflare resources were changed during these checks.

The separately qualified Dagger beta.28 launcher started its pinned engine and passed credential-free Terraform validation with the exact candidate binary. The integration entry point used the disposable workspace's generated schema. The tracked launcher and generated SDK files stayed as they were.

### Live Dagger integration receipt

After the operator granted the deployer token access to `solomonhd.ai`, preflight verified one matching zone in the configured account and confirmed both run names were clear. The first run, `test-846ylzjqr2`, stopped before resource creation because the tunnel list omitted `total_pages`. An independent reconciliation found no Cloudflare records, active tunnels, or UniFi records for that run. The [preflight parser](../../../src/main/execution.py) now accepts the tunnel API's first-page format only when the page number, capacity, returned count and total count establish completeness. Both valid and incomplete responses have regression coverage. All 620 unit tests and seven KCL checks passed. [Cloudflare pagination fields](https://developers.cloudflare.com/api/resources/zero_trust/subresources/tunnels/subresources/cloudflared/methods/list/)

Run `test-846ylzjqr3` exited 0 on the pinned Dagger beta.28 engine `sha256:06d04ebed5f4042a0aad7fcff7dd3734bc06f9f994a7338e0138326c9605fb5c` with Terraform 1.13.5 and the exact provider SHA-256 listed above. The disposable overlay used `src/main/execution.py` at SHA-256 `cb9098e59aa9affce86d414f831543bbe45d1ad8309211c0a7f8f61168219ee3`. Its orchestration and generated schema used SHA-256 values `a30615bb76b1446b14666a7f3c12865078708e0cbb63bc87f514550ec50d1112` and `6cb343ba53fe7eee167eb215a8f15d835e8f4fc78c1e0b58de9663bd2071b4c9`. The overlay required the explicit fixture MAC, provider binary and run ID, and used the same provider snapshot for apply and destroy.

Dagger created and verified the temporary Cloudflare tunnel, Cloudflare DNS record and UniFi DNS record. It exercised tunnel-secret retrieval through its existing protected path and reported completed cleanup. Independent reads after the run found zero Cloudflare DNS records, zero active tunnels and zero UniFi DNS records at the exact run names. Cloudflare's deleted tunnel inventory contained one match for the run name. The dynamic VM kept its ordinary DHCP lease without a reservation. The controller automatically remembered it before Terraform started, so the live run does not qualify registration of an active unremembered client.

The guest sent DHCPRELEASE before shutdown. Proxmox verified the VM, serial socket and RAM image were absent. The task-local UniFi MCP removed the disposable entry once the stale wired session had aged. Repeated independent reads found both test MACs absent from remembered and active inventory, and found neither run's test DNS records or active tunnels. The task-local MCP containers were absent and the shared cleanup policy still denied forget previews.

## Risks / Trade-offs

- A clean replan can reflect settings already lost → Capture the enabled flag, IP and exact network independently before first registration. Compare against the latest deliberate external edit at every subsequent stage.
- A controller read may have side effects → Confirm read behavior in isolation before permitting any downstream preview. Stop on an uncertain result and reconcile the disposable identities before retrying.
- Provider or lock work may overlap `normalize-current-unifi-provider-baseline` or `migrate-to-ubiquiti-community-unifi` → Record the tested revision and resolved dependency. Requalify changed inputs and route a provider migration through its own acceptance process.

## Verification scope

Estimates assume existing test access. One isolated window requires explicit approval for the disposable client identities, controller, test records, state and cleanup, including any Cloudflare effects of Dagger integration. No production clients participate.

| Priority and check | Impact and likelihood | Evidence gained | Effort and interruption |
| --- | --- | --- | --- |
| Required · fixed lifecycle | Critical, observed loss | Actual provider adoption, refresh, name update, external change, second update, replan and removal. Independent reads and write evidence catch temporary loss. | ½–1 day to author, moderate upkeep, 10–30 min isolated |
| Required · dynamic and unsafe cases | High, known lookup dependency, uncertain failure frequency | Live DNS follows the changed DHCP address. The accepted exact-provider loopback fixture covers first registration of an unremembered client and verifies no mutation on ambiguous or incomplete input. | 2–4 h to author, low upkeep, 5–10 min in same window |
| Required · regression | High, shared graph, likelihood unknown | KCL first, static baseline, Terraform validation and one coordinated Dagger integration for provider changes. Check both generators if touched. | Existing checks, low upkeep, 5–20 min plus setup |
| Recommended · passive renewal | Medium, unknown | Observe next natural renewal if persistence needs further confirmation. | Minutes of work, potentially hours elapsed, no forced renewal |
| Deferred · broader matrix | Medium, unknown | Revisit with a new supported controller or provider family. | Days plus recurring maintenance |

## Migration Plan

Qualify the standalone module and composed root without changing resource addresses. Record the tested commit, provider identity, controller version, sanitized lifecycle observations and cleanup status for `portainer-docker-compose/adopt-unifi-dhcp-reservation-fix`. Stop if a destructive plan, unstable mapping, ambiguous write, lost reservation or incomplete cleanup appears. Withdraw the candidate on failure and keep consumer DNS writes suspended. Reverting source alone cannot restore a lost lease.
