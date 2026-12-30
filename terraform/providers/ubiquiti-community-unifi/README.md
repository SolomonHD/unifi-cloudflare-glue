# UniFi community DNS registration provider

The candidate adds `dns_registration_only` to `unifi_client`.
The mode defaults to false for ordinary clients. In DNS registration mode,
the provider manages the optional `name` and reports `last_ip` for DNS.
The schema rejects configured DHCP and other controller-owned attributes.

- Adoption verifies the site and a unique remembered MAC against the
  controller ID. An existing client keeps its ID. An absent MAC is eligible
  for registration only when the controller reports one active client with
  usable IPv4 and no indication of a fixed reservation.
- Registration uses the existing UniFi group/user endpoint with only MAC
  and optional name. Rename uses a name-only PUT. Both reconcile the returned
  or prior ID against a fresh lookup after the write. The identity reads and
  write are separate requests, so concurrent identity changes can still
  require reconciliation.
- Use `dns-registration:<normalized MAC>` as the client import ID and set an
  explicit provider site. Import cannot read resource configuration, so the
  prefix selects the guarded lookup before the first refresh. A plain MAC
  retains the upstream import behavior, which can create a missing client.
- Refresh is read-only in this mode. A missing or ambiguous client stops
  execution. Removing the Terraform resource retains the controller entry.

## Published package

GitHub Packages hosts the private Linux amd64 distribution for Terraform
`registry.terraform.io/ubiquiti-community/unifi = 0.70.2-dns-registration.1`.
The OCI bundle contains the provider ZIP, the provider-only Terraform dependency
lock, both source patches with upstream licenses, and a checksum manifest.
[GitHub package](https://github.com/users/SolomonHD/packages/container/package/unifi-cloudflare-glue-provider)

| Artifact | SHA-256 |
| --- | --- |
| GHCR manifest | `28f9ac111ebf726ce9b28d1b365c28c9ba42f2944bf374f2b52ef06f998a04f4` |
| Linux amd64 provider ZIP | `2061a0ef980609717c7e662443aea119dd0ec59b5855562e551bc404d247351f` |
| Linux amd64 executable | `60cdc7a1d47c83cbc32e60b4c22d9280824afe344bbc44f44216457527a0fd0b` |

With ORAS authenticated for package read access, pull by digest and stage the
verified ZIP in a Terraform filesystem mirror.

```bash
unifi_bundle=$(mktemp -d)
oras pull --output "$unifi_bundle" \
  ghcr.io/solomonhd/unifi-cloudflare-glue-provider@sha256:28f9ac111ebf726ce9b28d1b365c28c9ba42f2944bf374f2b52ef06f998a04f4
(
  set -eu
  cd "$unifi_bundle"
  sha256sum -c SHA256SUMS
  install -D -m 0644 terraform-provider-unifi_0.70.2-dns-registration.1_linux_amd64.zip \
    mirror/registry.terraform.io/ubiquiti-community/unifi/terraform-provider-unifi_0.70.2-dns-registration.1_linux_amd64.zip
)
```

For the consuming root, configure `filesystem_mirror` with the absolute
`mirror` path and include `registry.terraform.io/ubiquiti-community/unifi`.
Exclude that source from `direct` installation when direct installation is
configured for other providers. Use `provider.terraform.lock.hcl` as the
dependency lock for a root containing only UniFi. In a combined root, use
`terraform providers lock -fs-mirror=<mirror> -platform=linux_amd64
registry.terraform.io/ubiquiti-community/unifi` to lock the package while
keeping the other provider entries.

The digest-pulled bundle passed checksum verification, a clean Terraform
1.13.5 init with a read-only dependency lock, validation and schema inspection.
The installed executable matched the [live-qualified binary](../../../openspec/changes/archive/2026-12-30-migrate-to-ubiquiti-community-unifi/design.md#isolated-controller-qualification).

## Build and verify locally

The patch base is `ubiquiti-community/unifi` v0.70.2
(`ec34a860c18c172d44ad9bc8e530118505b98218`) and its pinned Go SDK v1.44.0
(`01866ea65599763d21d08486586642cbed21bad4`). Use Go 1.26.3 and run from this
repository's root. Terraform and OpenSSL are required for the synthetic
controller fixture.

```bash
(
  set -eu
  community_repo=$(pwd)
  community_patch_dir="$community_repo/terraform/providers/ubiquiti-community-unifi"
  community_candidate=$(mktemp -d)
  git clone --quiet --depth 1 --branch v0.70.2 \
    https://github.com/ubiquiti-community/terraform-provider-unifi.git "$community_candidate/provider"
  git clone --quiet --depth 1 --branch v1.44.0 \
    https://github.com/ubiquiti-community/go-unifi.git "$community_candidate/sdk"
  test "$(git -C "$community_candidate/provider" rev-parse HEAD)" = \
    ec34a860c18c172d44ad9bc8e530118505b98218
  test "$(git -C "$community_candidate/sdk" rev-parse HEAD)" = \
    01866ea65599763d21d08486586642cbed21bad4
  git -C "$community_candidate/sdk" apply \
    "$community_patch_dir/go-unifi-dns-registration-only.patch"
  git -C "$community_candidate/provider" apply \
    "$community_patch_dir/dns-registration-only.patch"
  cd "$community_candidate/sdk"
  GOTOOLCHAIN=local go test ./unifi -run '^TestDNSRegistration' -count=1
  cd "$community_candidate/provider"
  go mod edit -replace "github.com/ubiquiti-community/go-unifi=$community_candidate/sdk"
  CGO_ENABLED=0 GOTOOLCHAIN=local go build -trimpath -buildvcs=false \
    -ldflags '-X main.version=0.70.2-dns-registration.1' \
    -o "$community_candidate/terraform-provider-unifi" .
  python3 "$community_repo/terraform/fixtures/unifi-community-registration/check.py" \
    "$community_candidate"
)
```

The Go replacement and Terraform development override are limited to the
temporary build and test directories. Use the published mirror package and
dependency lock for the state-handoff rehearsal.
