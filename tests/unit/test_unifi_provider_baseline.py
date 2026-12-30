"""Static contracts for the community modules and the legacy rehearsal baseline."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UNIFI_MAIN = ROOT / "terraform/modules/unifi-dns/main.tf"
UNIFI_VERSIONS = ROOT / "terraform/modules/unifi-dns/versions.tf"
GLUE_VERSIONS = ROOT / "terraform/modules/glue/versions.tf"
FIXTURE = ROOT / "terraform/fixtures/unifi-provider-baseline"
DAGGER_MAIN = ROOT / "src/main/main.py"
DAGGER_TYPES = ROOT / "sdk/entrypoint/types.dang"


def _hcl_block(source: str, kind: str, type_name: str, name: str) -> str:
    pattern = re.compile(
        rf'{kind}\s+"{re.escape(type_name)}"\s+"{re.escape(name)}"\s*\{{(.*?)\n\}}',
        re.DOTALL,
    )
    match = pattern.search(source)
    assert match is not None, f"missing {kind} {type_name}.{name}"
    return match.group(1)


def test_mac_values_are_normalized_before_provider_use() -> None:
    source = UNIFI_MAIN.read_text()

    assert 'join(":", regexall("[0-9a-fA-F]{2}", nic.mac_address))' in source
    assert 'replace(lower(nic.mac_address), "-", ":")' in source
    assert "lookup.mac_normalized => lookup.key..." in source
    assert "local.client_keys[lookup.mac_normalized] == key" in source


def test_clients_are_adopted_and_retained_on_destroy() -> None:
    source = UNIFI_MAIN.read_text()
    resource = _hcl_block(source, "resource", "unifi_client", "device")

    assert "for_each = local.clients" in resource
    assert re.search(r"\bmac\s*=\s*each\.value\.mac_normalized", resource)
    for setting in ("allow_existing", "skip_forget_on_destroy", "dns_registration_only"):
        assert re.search(rf"\b{setting}\s*=\s*true", resource)


def test_client_address_comes_from_guarded_registration() -> None:
    source = UNIFI_MAIN.read_text()

    assert "unifi_client.device[key].last_ip" in source
    assert '"unifi_user"' not in source


def test_dns_keys_remain_static_while_value_uses_client_ip() -> None:
    source = UNIFI_MAIN.read_text()
    record = _hcl_block(source, "resource", "unifi_dns_record", "dns_record")

    assert "for device in local.effective_config.devices : device.friendly_hostname => {" in source
    assert 'local.mac_lookup_map["${device.friendly_hostname}-0"].mac_normalized' in source
    assert "for_each = local.dns_records" in record
    assert re.search(r"\bvalue\s*=\s*local\.client_ips\[each\.value\.mac\]", record)


def test_both_module_roots_pin_the_published_community_provider() -> None:
    for path in (UNIFI_VERSIONS, GLUE_VERSIONS):
        source = path.read_text()
        assert 'source  = "ubiquiti-community/unifi"' in source
        assert 'version = "= 0.70.2-dns-registration.1"' in source

    legacy = (FIXTURE / "versions.tf").read_text()
    assert 'source  = "filipowm/unifi"' in legacy
    assert 'version = "~> 1.1.0"' in legacy


def test_disposable_fixture_is_confined_to_safe_namespace() -> None:
    source = "\n".join(path.read_text() for path in sorted(FIXTURE.glob("*.tf")))

    assert 'sandbox_zone = "unifi-poc-${var.run_id}.solomonhd.ai"' in source
    assert 'cidrhost("10.255.0.0/16", index + 10)' in source
    assert '"10.255.255.254"' in source
    assert 'resource "unifi_dns_record" "a"' in source
    assert 'resource "unifi_dns_record" "cname"' in source
    assert 'endswith(each.value.name, ".${local.sandbox_zone}")' in source
    assert "sghd.io" not in source
    assert "mac_address" not in source
    assert "cloudflare" not in source.lower()


def test_disposable_fixture_defaults_to_representative_cardinality() -> None:
    variables = (FIXTURE / "variables.tf").read_text()

    assert 'variable "a_record_count"' in variables
    assert 'variable "cname_record_count"' in variables
    assert variables.count("default     = 64") == 2


def test_dagger_baseline_lifecycle_keeps_cleanup_mandatory() -> None:
    source = DAGGER_MAIN.read_text()

    assert "async def test_unifi_dns_baseline(" in source
    assert '.with_secret_variable("UNIFI_API_KEY", unifi_api_key)' in source
    assert '"plan",\n                    "-detailed-exitcode"' in source
    assert '"destroy",' in source
    assert "async def _unifi_dns_prefix_count(" in source
    assert "API absence verification found {remaining} records" in source


def test_dagger_entrypoint_exposes_provider_package() -> None:
    entrypoint = DAGGER_TYPES.read_text()
    registered = {
        match.group(1)
        for block in entrypoint.split(".withFunction(")
        if '.withArg("unifi_provider_package"' in block
        and (match := re.search(r'function\("([a-z_]+)"', block))
    }
    assert registered == {"deploy", "destroy", "get_tunnel_secrets", "plan", "test_integration"}
