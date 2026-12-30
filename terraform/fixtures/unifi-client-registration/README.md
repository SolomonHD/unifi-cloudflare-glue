# UniFi client registration fixtures

Both fixtures run Terraform against a controller served over HTTPS on loopback. They use synthetic MACs, a generated TLS certificate, and fresh temporary state. They do not need UniFi or Cloudflare credentials.

- `regression.py` initializes the signed v1.1.0 provider from the existing baseline lock and reproduces the original adoption and rename payloads.
- `candidate.py` takes the candidate and locked `hashicorp/null` binary directories. It exercises fixed and dynamic clients, failed or ambiguous reads, and the DNS module's existing client addresses and record mapping.

From the project root, build the candidate against the exact upstream v1.1.0 source with Go 1.26.3:

```bash
unifi_fixture_tmp=$(mktemp -d)
(
  set -eu
  git clone --depth 1 --branch v1.1.0 \
    https://github.com/filipowm/terraform-provider-unifi.git "$unifi_fixture_tmp/provider"
  test "$(git -C "$unifi_fixture_tmp/provider" rev-parse HEAD)" = \
    00cf727bee7486f8e7dbf3ebb4dd2a4ae46e8d82
  git -C "$unifi_fixture_tmp/provider" apply \
    "$PWD/terraform/providers/filipowm-unifi/dns-registration-only.patch"
  mkdir "$unifi_fixture_tmp/plugin"
  cd "$unifi_fixture_tmp/provider"
  CGO_ENABLED=0 GOTOOLCHAIN=local go build -trimpath -buildvcs=false \
    -ldflags '-X main.version=1.1.0-dns-registration.1' \
    -o ../plugin/terraform-provider-unifi .
)
```

If you do not already have the locked `hashicorp/null` binary, initialize a copy of the module with its dependency lock. This step installs providers from the public registry.

```bash
mkdir "$unifi_fixture_tmp/unifi-dns"
cp terraform/modules/unifi-dns/*.tf terraform/modules/unifi-dns/.terraform.lock.hcl \
  "$unifi_fixture_tmp/unifi-dns/"
terraform -chdir="$unifi_fixture_tmp/unifi-dns" init -backend=false -lockfile=readonly &&
  python3 terraform/fixtures/unifi-client-registration/candidate.py \
  "$unifi_fixture_tmp/plugin" \
  "$unifi_fixture_tmp/unifi-dns/.terraform/providers/registry.terraform.io/hashicorp/null/3.2.4/linux_amd64"
```

The command above uses Linux amd64. Terraform, Python 3 and OpenSSL must be available on `PATH`. The candidate fixture creates its own Terraform CLI override in temporary storage. Limit provider overrides to isolated test runs. A public candidate for deployment still requires a released provider, final locks, and the real-controller qualification described in the OpenSpec change.
