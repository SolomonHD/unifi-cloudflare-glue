"""Read-only projections and fail-closed import identities for the UniFi handoff."""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import ssl
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING or __package__:
    from .execution import api_result
else:
    from execution import api_result

LEGACY = "registry.terraform.io/filipowm/unifi"
COMMUNITY = "registry.terraform.io/ubiquiti-community/unifi"
CLOUDFLARE = "registry.terraform.io/cloudflare/cloudflare"
RANDOM = "registry.terraform.io/hashicorp/random"
NULL = "registry.terraform.io/hashicorp/null"
IMPORT_PREFIX = "dns-registration:"
MAX_RESPONSE = 8 * 1024 * 1024
MAX_INSTANCES = 10_000

_OBJECT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_KEY = re.compile(r"[a-zA-Z0-9_.:-]{1,512}")
_MAC = re.compile(
    r"(?:[0-9a-f]{12}|[0-9a-f]{2}(?P<sep>[:-])(?:[0-9a-f]{2}(?P=sep)){4}[0-9a-f]{2})", re.I
)
_UNIFI_ADDRESS = re.compile(
    r"(?P<module>module\.unifi_dns\[0\]\.)?"
    r"(?P<resource>unifi_user\.device|unifi_client\.device|unifi_dns_record\.(?:dns_record|cname_record))"
    r'\["(?P<key>[a-zA-Z0-9_.:-]{1,512})"\]'
)
_DURATION = re.compile(r"(?:(\d{1,10})h)?(?:(\d{1,10})m)?(?:(\d{1,10})s)?")
_FQDN = re.compile(r"(?=.{1,254}$)[a-z0-9_-]+(?:\.[a-z0-9_-]+)+\.?", re.I)
_PROVIDER = re.compile(r'provider\["(registry\.terraform\.io/[a-z0-9_-]+/[a-z0-9_-]+)"\]')
_CLOUDFLARE_RESOURCES = {
    ("data", "cloudflare_zone", "this"): CLOUDFLARE,
    ("managed", "cloudflare_zero_trust_tunnel_cloudflared", "this"): CLOUDFLARE,
    ("managed", "cloudflare_zero_trust_tunnel_cloudflared_config", "this"): CLOUDFLARE,
    ("managed", "cloudflare_dns_record", "tunnel"): CLOUDFLARE,
    ("managed", "random_password", "tunnel_secret"): RANDOM,
}


class InventoryError(ValueError):
    """An inventory cannot establish the required handoff invariants."""


@dataclass(frozen=True)
class ManifestEntry:
    source_address: str
    target_address: str
    import_id: str
    site: str
    mac: str | None = None


@dataclass(frozen=True)
class DNSValue:
    name: str
    record_type: str
    value: str
    enabled: bool
    ttl_seconds: int


@dataclass(frozen=True)
class UniFiBinding:
    address: str
    provider: str
    site: str
    object_id: str
    mac: str | None = None
    ip: str | None = None
    dns: DNSValue | None = None


@dataclass(frozen=True)
class CloudflareBinding:
    address: str
    provider: str
    object_id: str | None
    functional_digest: str


@dataclass(frozen=True)
class StateInventory:
    lineage: str
    serial: int
    unifi_objects: tuple[UniFiBinding, ...]
    cloudflare: tuple[CloudflareBinding, ...]
    auxiliary_addresses: tuple[str, ...]


@dataclass(frozen=True)
class RemoteClient:
    object_id: str
    mac: str
    last_ip: str | None
    active: bool = False
    active_ip: str | None = None


@dataclass(frozen=True)
class RemoteDNS:
    object_id: str
    dns: DNSValue


@dataclass(frozen=True)
class ClientAliasRequest:
    mac: str
    legacy_managed_id: str
    canonical_id: str


@dataclass(frozen=True)
class VerifiedClientAlias:
    controller: str
    site: str
    site_id: str
    mac: str
    legacy_managed_id: str
    canonical_id: str


@dataclass(frozen=True)
class RemoteInventory:
    controller: str
    site: str
    site_id: str
    clients: tuple[RemoteClient, ...]
    records: tuple[RemoteDNS, ...]
    verified_client_aliases: tuple[VerifiedClientAlias, ...] = ()


def _object(value: object, reason: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InventoryError(reason)
    return value


def _array(value: object, reason: str) -> list[Any]:
    if not isinstance(value, list) or len(value) > MAX_INSTANCES:
        raise InventoryError(reason)
    return value


def _match(value: object, pattern: re.Pattern[str], reason: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise InventoryError(reason)
    return value


def normalize_mac(value: object) -> str:
    mac = _match(value, _MAC, "Client MAC is invalid").lower().replace("-", "").replace(":", "")
    return ":".join(mac[index : index + 2] for index in range(0, 12, 2))


def _ipv4(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise InventoryError("Client IPv4 attribute is invalid")
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError:
        raise InventoryError("Client IPv4 attribute is invalid") from None
    if (
        address.is_unspecified
        or address.is_multicast
        or address.is_loopback
        or int(address) == 0xFFFFFFFF
    ):
        return None
    return str(address)


def _ttl(value: object, *, duration: bool = False) -> int:
    if value is None:
        return 0
    if duration:
        match = _DURATION.fullmatch(value) if isinstance(value, str) else None
        if not match or not any(match.groups()):
            raise InventoryError("DNS duration is invalid")
        hours, minutes, seconds = (int(part or 0) for part in match.groups())
        value = hours * 3600 + minutes * 60 + seconds
    if type(value) is not int or not 0 <= value <= 2147483647:
        raise InventoryError("DNS TTL seconds are invalid")
    return value


def _dns_value(
    attributes: Mapping[str, Any],
    record_type: str,
    *,
    remote: bool = False,
    community: bool = False,
) -> DNSValue:
    observed_type = attributes.get("record_type" if remote or community else "type")
    enabled = attributes.get("enabled")
    if observed_type != record_type or type(enabled) is not bool:
        raise InventoryError("DNS record type or enabled setting is invalid")
    name = _match(attributes.get("key" if remote else "name"), _FQDN, "DNS name is invalid")
    value = attributes.get("value" if remote or community else "record")
    if record_type == "A":
        value = _ipv4(value)
        if value is None:
            raise InventoryError("DNS A record has no usable IPv4 value")
    else:
        value = _match(value, _FQDN, "DNS CNAME value is invalid").lower().rstrip(".")
    return DNSValue(
        name.lower().rstrip("."),
        record_type,
        value,
        enabled,
        _ttl(attributes.get("ttl"), duration=community),
    )


def _cloudflare_projection(
    address: str, provider: str, resource: str, attributes: dict[str, Any]
) -> CloudflareBinding:
    # Project only fields explicitly used by the shared module. Secret/token values,
    # provider metadata, status, private state and unreviewed API output stay private.
    object_id = (
        None
        if provider == RANDOM
        else _match(attributes.get("id"), _OBJECT_ID, "Cloudflare object ID is invalid")
    )
    fields: tuple[object, ...]
    if resource == "cloudflare_zero_trust_tunnel_cloudflared_config":
        config = _object(attributes.get("config"), "Cloudflare config is missing")
        ingress = _array(config.get("ingress"), "Cloudflare ingress rules are missing")
        rules = []
        for item in ingress:
            rule = _object(item, "Cloudflare ingress rule is invalid")
            origin = rule.get("origin_request")
            origin = (
                {} if origin is None else _object(origin, "Cloudflare origin settings are invalid")
            )
            no_tls_verify = origin.get("no_tls_verify")
            if no_tls_verify is not None and type(no_tls_verify) is not bool:
                raise InventoryError("Cloudflare TLS verification setting is invalid")
            hostname, service, path = (rule.get(key) for key in ("hostname", "service", "path"))
            if (
                not isinstance(service, str)
                or not service
                or any(
                    value is not None and not isinstance(value, str) for value in (hostname, path)
                )
            ):
                raise InventoryError("Cloudflare ingress routing fields are invalid")
            rules.append((hostname or None, service, path or None, no_tls_verify is True))
        fields = (
            _match(attributes.get("account_id"), _OBJECT_ID, "Cloudflare account ID is invalid"),
            _match(attributes.get("tunnel_id"), _OBJECT_ID, "Cloudflare tunnel ID is invalid"),
            tuple(rules),
        )
    else:
        keys = {
            "cloudflare_zone": ("name",),
            "cloudflare_zero_trust_tunnel_cloudflared": ("account_id", "name", "config_src"),
            "cloudflare_dns_record": ("zone_id", "name", "type", "content", "proxied", "ttl"),
            "random_password": ("length", "special"),
        }[resource]
        fields = tuple(attributes.get(key) for key in keys)
        for key, value in zip(keys, fields):
            if key in ("proxied", "special"):
                valid = type(value) is bool
            elif key in ("ttl", "length"):
                valid = type(value) is int
            else:
                valid = (
                    isinstance(value, str)
                    and bool(value)
                    or (key == "config_src" and value in (None, ""))
                )
            if not valid:
                raise InventoryError("Cloudflare functional field is missing or invalid")
        if resource == "cloudflare_zero_trust_tunnel_cloudflared":
            fields = fields[:2] + (fields[2] or None,)
    # A digest keeps even reviewed routing details out of inventory diagnostics.
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    return CloudflareBinding(address, provider, object_id, hashlib.sha256(payload).hexdigest())


def _address(
    module: object, mode: object, resource: str, name: str, instance: dict[str, Any]
) -> str:
    if module not in ("", "module.unifi_dns[0]", "module.cloudflare_tunnel[0]"):
        raise InventoryError("Terraform state contains an unreviewed module")
    address = f"{module}." if module else ""
    address += "data." if mode == "data" else ""
    address += f"{resource}.{name}"
    if "index_key" not in instance:
        return address
    key = instance["index_key"]
    if type(key) is int and key == 0:
        return f"{address}[0]"
    return f'{address}["{_match(key, _KEY, "Terraform instance key is invalid")}"]'


def inspect_state(state: object) -> StateInventory:
    """Project a protected Terraform v4 `state pull` result without running refresh."""
    document = _object(state, "Terraform state is invalid")
    if (
        document.get("version") != 4
        or type(document.get("serial")) is not int
        or document["serial"] < 0
    ):
        raise InventoryError("Terraform state version or serial is invalid")
    lineage = _match(document.get("lineage"), _OBJECT_ID, "Terraform state lineage is invalid")
    resources = _array(document.get("resources"), "Terraform state resource list is invalid")
    unifi = []
    cloudflare = []
    auxiliary = []
    addresses: set[str] = set()
    for item in resources:
        resource = _object(item, "Terraform resource is invalid")
        module = resource.get("module", "")
        mode = resource.get("mode")
        if mode not in ("managed", "data"):
            raise InventoryError("Terraform state contains an invalid resource mode")
        kind = _match(resource.get("type"), _OBJECT_ID, "Terraform resource type is invalid")
        name = _match(resource.get("name"), _OBJECT_ID, "Terraform resource name is invalid")
        provider_field = resource.get("provider")
        provider_match = (
            _PROVIDER.fullmatch(provider_field) if isinstance(provider_field, str) else None
        )
        if provider_match is None:
            raise InventoryError("Terraform provider is unreviewed")
        provider = provider_match[1]
        instances = _array(resource.get("instances"), "Terraform resource instances are invalid")
        for item in instances:
            instance = _object(item, "Terraform resource instance is invalid")
            if instance.get("deposed") is not None or instance.get("status") not in (None, "ready"):
                raise InventoryError("Terraform state contains an unsettled resource instance")
            address = _address(module, mode, kind, name, instance)
            if address in addresses or len(addresses) >= MAX_INSTANCES:
                raise InventoryError("Terraform state address inventory is duplicate or oversized")
            addresses.add(address)
            attributes = _object(
                instance.get("attributes"), "Terraform instance attributes are missing"
            )
            project = _CLOUDFLARE_RESOURCES.get((mode, kind, name))
            if project == provider and module in ("", "module.cloudflare_tunnel[0]"):
                if (mode == "managed") != ("index_key" in instance) or type(
                    instance.get("index_key")
                ) is int:
                    raise InventoryError("Cloudflare resource instance key is invalid")
                cloudflare.append(_cloudflare_projection(address, provider, kind, attributes))
                continue
            if (
                kind == "null_resource"
                and name == "strict_mode_check"
                and provider == NULL
                and mode == "managed"
                and type(instance.get("index_key")) is int
                and module in ("", "module.unifi_dns[0]")
            ):
                auxiliary.append(address)
                continue
            binding = _unifi_binding(address, provider, attributes, mode)
            unifi.append(binding)
    return StateInventory(
        lineage,
        document["serial"],
        tuple(sorted(unifi, key=lambda binding: binding.address)),
        tuple(sorted(cloudflare, key=lambda binding: binding.address)),
        tuple(sorted(auxiliary)),
    )


def _unifi_binding(
    address: str, provider: str, attributes: dict[str, Any], mode: object
) -> UniFiBinding:
    bare_address = address.replace("data.unifi_user.device", "unifi_user.device", 1)
    match = _UNIFI_ADDRESS.fullmatch(bare_address)
    if not match or provider not in (LEGACY, COMMUNITY):
        raise InventoryError("Terraform state contains an unreviewed resource instance")
    resource = match["resource"]
    if (
        (mode == "data" and (resource != "unifi_user.device" or provider != LEGACY))
        or (resource == "unifi_user.device" and provider != LEGACY)
        or (resource == "unifi_client.device" and provider != COMMUNITY)
    ):
        raise InventoryError("Terraform UniFi resource uses an unexpected provider or mode")
    binding = UniFiBinding(
        address,
        provider,
        _match(attributes.get("site"), _OBJECT_ID, "UniFi state site is invalid"),
        _match(attributes.get("id"), _OBJECT_ID, "UniFi state object ID is invalid"),
    )
    if resource in ("unifi_user.device", "unifi_client.device"):
        return replace(
            binding,
            mac=normalize_mac(attributes.get("mac")),
            ip=_ipv4(attributes.get("last_ip" if provider == COMMUNITY else "ip")),
        )
    record_type = "CNAME" if resource.endswith("cname_record") else "A"
    return replace(
        binding, dns=_dns_value(attributes, record_type, community=provider == COMMUNITY)
    )


def expected_unifi_targets(config: object, root: str) -> dict[str, str]:
    """Build the address map independently from the approved generated UniFi input."""
    prefixes = {"unifi-dns": "", "glue": "module.unifi_dns[0]."}
    if root not in prefixes:
        raise InventoryError("UniFi migration root is unreviewed")
    data = _object(config, "Generated UniFi configuration is invalid")
    devices = _array(data.get("devices"), "Generated UniFi device list is invalid")
    targets: dict[str, str] = {}
    macs: set[str] = set()

    def add(kind: str, key: str) -> None:
        _match(key, _KEY, "Generated UniFi instance key is invalid")
        address = f'{prefixes[root]}{kind}["{key}"]'
        if address in targets or len(targets) >= MAX_INSTANCES:
            raise InventoryError("Generated UniFi address inventory is duplicate or oversized")
        targets[address] = address.replace("unifi_user.device", "unifi_client.device", 1)

    def add_aliases(parent: dict[str, Any], key: str) -> None:
        aliases = parent.get("service_cnames")
        if aliases is not None:
            for alias in _array(aliases, "Generated UniFi alias list is invalid"):
                fqdn = _match(alias, _FQDN, "Generated UniFi alias is invalid")
                add("unifi_dns_record.cname_record", f"{key}-{fqdn}")

    for item in devices:
        device = _object(item, "Generated UniFi device is invalid")
        name = _match(
            device.get("friendly_hostname"), _OBJECT_ID, "Generated device name is invalid"
        )
        nics = _array(device.get("nics"), "Generated UniFi NIC list is invalid")
        if not nics:
            raise InventoryError("Generated UniFi device has no primary NIC")
        add("unifi_dns_record.dns_record", name)
        add_aliases(device, name)
        for index, item in enumerate(nics):
            nic = _object(item, "Generated UniFi NIC is invalid")
            mac = normalize_mac(nic.get("mac_address"))
            if mac in macs:
                raise InventoryError(f"Configured client {mac} has duplicate Terraform ownership")
            macs.add(mac)
            add("unifi_user.device", f"{name}-{index}")
            if nic.get("service_cnames"):
                nic_name = _match(nic.get("nic_name"), _OBJECT_ID, "Generated NIC name is invalid")
                add_aliases(nic, f"{name}-{nic_name}")
    return targets


def parse_manifest(value: object) -> tuple[ManifestEntry, ...]:
    """Validate a serialized manifest against the exact migration allowlist."""
    result = []
    sources: set[str] = set()
    targets: set[str] = set()
    identities: set[tuple[str, str]] = set()
    roots: set[str] = set()
    sites: set[str] = set()
    for row in _array(value, "Import manifest must be a list"):
        entry = _object(row, "Import manifest entry is invalid")
        required = {"source_address", "target_address", "import_id", "site"}
        if set(entry) - {"mac"} != required:
            raise InventoryError("Import manifest fields are invalid")
        source = _match(
            entry["source_address"], _UNIFI_ADDRESS, "Source address is not allowlisted"
        )
        match = _UNIFI_ADDRESS.fullmatch(source)
        assert match is not None
        if match["resource"] == "unifi_client.device":
            raise InventoryError("Source address must use the legacy provider resource")
        target = source.replace("unifi_user.device", "unifi_client.device", 1)
        if entry["target_address"] != target:
            raise InventoryError("Target address does not match the reviewed source mapping")
        site = _match(entry["site"], _OBJECT_ID, "Manifest site is invalid")
        mac = None
        if match["resource"] == "unifi_user.device":
            mac = normalize_mac(entry.get("mac"))
            import_id = IMPORT_PREFIX + mac
            if entry.get("mac") != mac or entry["import_id"] != import_id:
                raise InventoryError("Manifest client identity is invalid")
        else:
            import_id = entry["import_id"]
            if (
                not isinstance(import_id, str)
                or not import_id.startswith(f"{site}:")
                or entry.get("mac") is not None
            ):
                raise InventoryError("Manifest DNS import identity is invalid")
            _match(import_id[len(site) + 1 :], _OBJECT_ID, "Manifest DNS object ID is invalid")
        identity = (site, import_id)
        if source in sources or target in targets or identity in identities:
            raise InventoryError("Manifest contains duplicate binding or object ownership")
        sources.add(source)
        targets.add(target)
        identities.add(identity)
        roots.add(match["module"] or "")
        sites.add(site)
        result.append(ManifestEntry(source, target, import_id, site, mac))
    if not result or len(roots) != 1 or len(sites) != 1:
        raise InventoryError("Manifest must contain one nonempty site and Terraform root")
    return tuple(
        sorted(
            result,
            key=lambda entry: (
                entry.mac is None,
                ".cname_record[" in entry.source_address,
                entry.source_address,
            ),
        )
    )


def build_manifest(
    legacy_state: object, expected_targets: Mapping[str, str], *, controller_site: str
) -> tuple[ManifestEntry, ...]:
    site = _match(controller_site, _OBJECT_ID, "Approved migration site is invalid")
    state = inspect_state(legacy_state)
    managed = {}
    managed_identities: set[tuple[bool, str]] = set()
    lookup_addresses = set()
    for binding in state.unifi_objects:
        if binding.provider != LEGACY or binding.site != site:
            raise InventoryError("Source inventory has unexpected UniFi provider or site ownership")
        if "data.unifi_user.device" in binding.address:
            lookup_addresses.add(binding.address)
        else:
            physical_identity = (binding.mac is not None, binding.object_id)
            if physical_identity in managed_identities:
                raise InventoryError("Source inventory contains duplicate object ownership")
            managed_identities.add(physical_identity)
            managed[binding.address] = binding
    if managed.keys() != expected_targets.keys():
        raise InventoryError("Source inventory and approved Terraform addresses differ")
    expected_lookups = {
        binding.address.replace("unifi_user.device", "data.unifi_user.device", 1)
        for binding in managed.values()
        if binding.mac is not None
    }
    if lookup_addresses != expected_lookups:
        raise InventoryError("Legacy client lookup inventory and approved clients differ")
    rows = [
        {
            "source_address": address,
            "target_address": expected_targets[address],
            "import_id": (
                IMPORT_PREFIX + binding.mac if binding.mac else f"{site}:{binding.object_id}"
            ),
            "site": site,
            "mac": binding.mac,
        }
        for address, binding in managed.items()
    ]
    return parse_manifest(rows)


def _controller_endpoint(value: str) -> tuple[str, str, int]:
    try:
        endpoint = urlsplit(value)
        port = 443 if endpoint.port is None else endpoint.port
    except (AttributeError, ValueError):
        raise InventoryError("Controller endpoint is invalid") from None
    host = endpoint.hostname
    if (
        endpoint.scheme != "https"
        or not host
        or port == 0
        or endpoint.username is not None
        or endpoint.password is not None
        or endpoint.path not in ("", "/")
        or endpoint.query
        or endpoint.fragment
        or any(character.isspace() for character in value)
    ):
        raise InventoryError("Controller endpoint is not an approved HTTPS origin")
    authority = f"[{host}]" if ":" in host else host
    return f"https://{authority}:{port}", host, port


def _api_items(payload: object, provider: str) -> list[dict]:
    try:
        items = api_result(payload, provider)
    except ValueError:
        raise InventoryError("Controller inventory is incomplete or unavailable") from None
    if len(items) > MAX_INSTANCES:
        raise InventoryError("Controller inventory exceeded its object limit")
    if isinstance(payload, dict):
        metadata = payload.get("meta", {})
        for envelope in (payload, metadata):
            if (
                any(envelope.get(key) for key in ("next", "cursor", "pagination", "has_more"))
                or ("total" in envelope and envelope["total"] != len(items))
                or ("total_count" in envelope and envelope["total_count"] != len(items))
            ):
                raise InventoryError("Controller inventory is partial")
    return items


def _verify_site(sites: object, site: str, site_id: str) -> None:
    matching_sites = [
        item
        for item in _api_items(sites, "unifi")
        if item.get("name") == site or item.get("_id") == site_id
    ]
    if len(matching_sites) != 1 or (
        matching_sites[0].get("name"),
        matching_sites[0].get("_id"),
    ) != (site, site_id):
        raise InventoryError("Controller does not uniquely identify the approved site")


def project_remote_inventory(
    controller: str,
    site: str,
    site_id: str,
    *,
    sites: object,
    clients: object,
    records: object,
    active_clients: object,
    client_macs: Collection[str] | None = None,
) -> RemoteInventory:
    """Verify all client identities and project IPs for the requested clients."""
    selected_macs = None if client_macs is None else {normalize_mac(mac) for mac in client_macs}
    origin, _, _ = _controller_endpoint(controller)
    _match(site, _OBJECT_ID, "Approved controller site name is invalid")
    _match(site_id, _OBJECT_ID, "Approved controller site ID is invalid")
    _verify_site(sites, site, site_id)
    active_ips: dict[str, str | None] = {}
    for item in _api_items(active_clients, "unifi-v2"):
        mac = normalize_mac(item.get("mac"))
        if mac in active_ips or item.get("site_id") != site_id:
            raise InventoryError(f"Active client {mac} lacks a unique approved-site identity")
        try:
            active_ips[mac] = (
                _ipv4(item.get("ip")) if selected_macs is None or mac in selected_macs else None
            )
        except InventoryError:
            raise InventoryError(f"Active client {mac} has an invalid current IP") from None
    remote_clients = {}
    remote_client_ids: set[str] = set()
    for item in _api_items(clients, "unifi"):
        mac = normalize_mac(item.get("mac"))
        object_id = _match(item.get("_id"), _OBJECT_ID, "Remembered client object ID is invalid")
        if (
            mac in remote_clients
            or object_id in remote_client_ids
            or item.get("site_id") != site_id
        ):
            raise InventoryError(f"Remembered client {mac} lacks a unique approved-site identity")
        try:
            last_ip = (
                _ipv4(item.get("last_ip"))
                if selected_macs is None or mac in selected_macs
                else None
            )
        except InventoryError:
            raise InventoryError(f"Remembered client {mac} has an invalid last_ip") from None
        remote_clients[mac] = RemoteClient(
            object_id, mac, last_ip, mac in active_ips, active_ips.get(mac)
        )
        remote_client_ids.add(object_id)
    remote_records = []
    remote_dns_ids: set[str] = set()
    for item in _api_items(records, "unifi-v2"):
        object_id = _match(item.get("_id"), _OBJECT_ID, "DNS object ID is invalid")
        if (
            item.get("site_id") != site_id
            or item.get("siteId", site_id) != site_id
            or item.get("site", site) not in (site, site_id)
            or object_id in remote_dns_ids
        ):
            raise InventoryError("DNS object lacks a unique approved-site identity")
        remote_dns_ids.add(object_id)
        record_type = item.get("record_type")
        if record_type in ("A", "CNAME"):
            # The controller may serialize numeric TTLs as JSON strings.
            ttl = item.get("ttl")
            if isinstance(ttl, str) and re.fullmatch(r"[0-9]{1,10}", ttl):
                item = item | {"ttl": int(ttl)}
            remote_records.append(RemoteDNS(object_id, _dns_value(item, record_type, remote=True)))
    selected_clients = tuple(
        client
        for mac, client in remote_clients.items()
        if selected_macs is None or mac in selected_macs
    )
    return RemoteInventory(origin, site, site_id, selected_clients, tuple(remote_records))


def _reviewed_client_aliases(
    requests: Collection[ClientAliasRequest], client_macs: Collection[str] | None
) -> tuple[ClientAliasRequest, ...]:
    if len(requests) > MAX_INSTANCES:
        raise InventoryError("Approved client alias list exceeded its object limit")
    selected_macs = None if client_macs is None else {normalize_mac(mac) for mac in client_macs}
    reviewed = []
    seen_macs: set[str] = set()
    seen_ids: set[str] = set()
    for request in requests:
        if not isinstance(request, ClientAliasRequest):
            raise InventoryError("Approved client alias request is invalid")
        mac = normalize_mac(request.mac)
        legacy = _match(
            request.legacy_managed_id, _OBJECT_ID, "Approved legacy client ID is invalid"
        )
        canonical = _match(
            request.canonical_id, _OBJECT_ID, "Approved canonical client ID is invalid"
        )
        if selected_macs is not None and mac not in selected_macs:
            raise InventoryError(f"Client {mac} alias is outside the approved inventory scope")
        if mac in seen_macs or legacy == canonical or seen_ids.intersection((legacy, canonical)):
            raise InventoryError(f"Client {mac} alias lacks unique approved ownership")
        reviewed.append(ClientAliasRequest(mac, legacy, canonical))
        seen_macs.add(mac)
        seen_ids.update((legacy, canonical))
    return tuple(reviewed)


def _verify_client_alias_detail(
    payload: object,
    request: ClientAliasRequest,
    inventory: RemoteInventory,
    lookup: str,
) -> None:
    reason = f"Client {request.mac} {lookup} ID detail response"
    try:
        rows = _api_items(payload, "unifi")
    except InventoryError:
        raise InventoryError(f"{reason} has an invalid or incomplete envelope") from None
    if not rows:
        raise InventoryError(f"{reason} is empty")
    if len(rows) != 1:
        raise InventoryError(f"{reason} is ambiguous")
    row = rows[0]
    try:
        mac = normalize_mac(row.get("mac"))
    except InventoryError:
        raise InventoryError(f"{reason} contains an invalid MAC") from None
    if (
        mac != request.mac
        or row.get("_id") != request.canonical_id
        or row.get("site_id") != inventory.site_id
        or row.get("siteId", inventory.site_id) != inventory.site_id
        or row.get("site", inventory.site) not in (inventory.site, inventory.site_id)
    ):
        raise InventoryError(f"{reason} differs from the approved identity")


def read_remote_inventory(
    controller: str,
    site: str,
    site_id: str,
    *,
    api_key: str,
    unifi_os: bool = True,
    ca_file: str | None = None,
    client_macs: Collection[str] | None = None,
    client_aliases: Collection[ClientAliasRequest] = (),
) -> RemoteInventory:
    """Read complete site inventories and prove any explicitly reviewed client aliases."""
    aliases = _reviewed_client_aliases(client_aliases, client_macs)
    _, host, port = _controller_endpoint(controller)
    _match(site, _OBJECT_ID, "Approved controller site name is invalid")
    _match(site_id, _OBJECT_ID, "Approved controller site ID is invalid")
    if not api_key:
        raise InventoryError("UniFi API key was not supplied through the runtime secret channel")
    prefix = "/proxy/network" if unifi_os else ""
    try:
        context = ssl.create_default_context(cafile=ca_file)
    except (OSError, ValueError):
        raise InventoryError("Controller TLS trust could not be configured") from None

    def get(path: str) -> object:
        connection = http.client.HTTPSConnection(host, port, context=context, timeout=20)
        try:
            connection.request("GET", prefix + path, headers={"X-API-KEY": api_key})
            with connection.getresponse() as response:
                if (
                    response.status != 200
                    or response.headers.get("Content-Range")
                    or response.headers.get("Link")
                ):
                    raise InventoryError("Controller GET was unsuccessful or paginated")
                body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise InventoryError("Controller response exceeded its byte limit")
            return json.loads(body)
        except (OSError, ValueError, http.client.HTTPException):
            raise InventoryError("Controller inventory GET could not be verified") from None
        finally:
            connection.close()

    sites = get("/api/self/sites")
    _verify_site(sites, site, site_id)
    clients = get(f"/api/s/{site}/rest/user")
    records = _api_items(get(f"/v2/api/site/{site}/static-dns"), "unifi-v2")
    # Network 11.1.65 omits per-row site metadata from this site-scoped GET.
    # Use the site verified on the same authenticated HTTPS origin only for
    # those rows. Preserve any explicit fields for the consistency checks.
    scoped_records = [
        record if {"site_id", "siteId", "site"} & record.keys() else record | {"site_id": site_id}
        for record in records
    ]
    inventory = project_remote_inventory(
        controller,
        site,
        site_id,
        sites=sites,
        clients=clients,
        records=scoped_records,
        active_clients=get(f"/v2/api/site/{site}/clients/active?includeUnifiDevices=true"),
        client_macs=client_macs,
    )
    if not aliases:
        return inventory

    remembered = {client.mac: client.object_id for client in inventory.clients}
    listed_client_ids = {record["_id"] for record in _api_items(clients, "unifi")}
    verified = []
    for alias in aliases:
        if remembered.get(alias.mac) != alias.canonical_id:
            raise InventoryError(
                f"Client {alias.mac} canonical ID differs from remembered inventory"
            )
        if alias.legacy_managed_id in listed_client_ids:
            raise InventoryError(f"Client {alias.mac} legacy ID still claims a remembered object")
        for lookup, object_id in (
            ("legacy", alias.legacy_managed_id),
            ("canonical", alias.canonical_id),
        ):
            try:
                detail = get(f"/api/s/{site}/rest/user/{object_id}")
            except InventoryError:
                raise InventoryError(f"Client {alias.mac} {lookup} ID detail GET failed") from None
            _verify_client_alias_detail(detail, alias, inventory, lookup)
        verified.append(
            VerifiedClientAlias(
                inventory.controller,
                site,
                site_id,
                alias.mac,
                alias.legacy_managed_id,
                alias.canonical_id,
            )
        )
    return replace(inventory, verified_client_aliases=tuple(verified))


def verify_remote_identity(
    entries: tuple[ManifestEntry, ...],
    observed: RemoteInventory,
    expected_controller: str,
    expected_site: str,
    source: StateInventory,
    *,
    expected_site_id: str,
) -> dict[str, VerifiedClientAlias]:
    """Require existing objects to agree and return any approved alias proof by address."""
    expected_origin, _, _ = _controller_endpoint(expected_controller)
    if (observed.controller, observed.site, observed.site_id) != (
        expected_origin,
        expected_site,
        expected_site_id,
    ):
        raise InventoryError("Controller origin or site differs from the approved target")
    bindings = {binding.address: binding for binding in source.unifi_objects}
    clients = {client.mac: client for client in observed.clients}
    records = {record.object_id: record for record in observed.records}
    aliases = {alias.mac: alias for alias in observed.verified_client_aliases}
    verified: dict[str, VerifiedClientAlias] = {}
    record_locations: dict[tuple[str, str], int] = {}
    for item in observed.records:
        location = (item.dns.name, item.dns.record_type)
        record_locations[location] = record_locations.get(location, 0) + 1
    if (
        not entries
        or len(clients) != len(observed.clients)
        or len(records) != len(observed.records)
        or len(aliases) != len(observed.verified_client_aliases)
    ):
        raise InventoryError("Controller preflight inventory is empty or ambiguous")
    for entry in entries:
        binding = bindings.get(entry.source_address)
        if (
            binding is None
            or binding.provider != LEGACY
            or binding.site != expected_site
            or entry.site != expected_site
        ):
            raise InventoryError("Import identity could not be matched to the approved legacy site")
        if binding.mac is None:
            record = records.get(binding.object_id)
            if binding.dns is not None and binding.dns.record_type == "A":
                primary = (
                    entry.source_address.replace(
                        "unifi_dns_record.dns_record", "data.unifi_user.device", 1
                    ).removesuffix('"]')
                    + '-0"]'
                )
                legacy_lookup = bindings.get(primary)
                if legacy_lookup is None or legacy_lookup.ip != binding.dns.value:
                    raise InventoryError(
                        "Legacy DNS A value differs from the primary client address"
                    )
            if (
                record is None
                or entry.import_id != f"{expected_site}:{binding.object_id}"
                or binding.dns != record.dns
                or record_locations[(record.dns.name, record.dns.record_type)] != 1
            ):
                raise InventoryError(
                    "Expected DNS record was missing or changed at the approved site"
                )
            continue
        mac = binding.mac
        client = clients.get(mac)
        alias = aliases.get(mac)
        if (
            client is None
            or entry.mac != mac
            or entry.import_id != IMPORT_PREFIX + mac
            or (alias is None and client.object_id != binding.object_id)
        ):
            raise InventoryError(
                f"Client {mac} has no matching remembered identity at the approved site"
            )
        if alias is not None:
            expected_alias = VerifiedClientAlias(
                expected_origin,
                expected_site,
                expected_site_id,
                mac,
                binding.object_id,
                client.object_id,
            )
            if alias != expected_alias or alias.legacy_managed_id == alias.canonical_id:
                raise InventoryError(f"Client {mac} alias proof differs from the approved binding")
        data_address = entry.source_address.replace(
            "unifi_user.device", "data.unifi_user.device", 1
        )
        legacy_lookup = bindings.get(data_address)
        if (
            legacy_lookup is None
            or legacy_lookup.mac != mac
            or legacy_lookup.site != expected_site
            or legacy_lookup.object_id != client.object_id
            or legacy_lookup.ip is None
            or client.last_ip is None
        ):
            raise InventoryError(f"Client {mac} has an unqualified legacy or last_ip address")
        if client.last_ip != legacy_lookup.ip or (
            client.active and client.active_ip != client.last_ip
        ):
            raise InventoryError(f"Client {mac} has an unexpected or stale last_ip")
        if alias is not None:
            verified[entry.source_address] = alias
    return verified
