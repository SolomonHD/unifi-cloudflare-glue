"""Exercise protected, read-only migration projections with synthetic identities."""

import copy
import json
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "main"))

import unifi_migration_inventory as migration

MAC = "02:00:00:00:00:01"
SITE = "default"
SITE_ID = "fixture-site-id"
ORIGIN = "https://controller.example"
CANARY = "synthetic-private-output"


def resource(provider, mode, kind, name, attrs, key=None, module=None):
    instance = {"attributes": attrs, "private": CANARY, "schema_version": 1}
    if key is not None:
        instance["index_key"] = key
    result = {
        "mode": mode,
        "type": kind,
        "name": name,
        "provider": f'provider["{provider}"]',
        "instances": [instance],
    }
    if module:
        result["module"] = module
    return result


def state_document(combined=True):
    unifi = "module.unifi_dns[0]" if combined else None
    cloudflare = "module.cloudflare_tunnel[0]" if combined else None
    client = {"id": "client-1", "site": SITE, "mac": MAC, "ip": "192.0.2.10"}
    a = {
        "id": "dns-a",
        "site": SITE,
        "name": "server.example",
        "type": "A",
        "record": "192.0.2.10",
        "enabled": True,
        "ttl": 300,
    }
    cname = {
        "id": "dns-cname",
        "site": SITE,
        "name": "alias.example",
        "type": "CNAME",
        "record": "server.example.",
        "enabled": True,
        "ttl": 0,
    }
    return {
        "version": 4,
        "serial": 7,
        "lineage": "fixture-lineage",
        "outputs": {"credentials_json": {"value": CANARY}},
        "resources": [
            resource(
                migration.LEGACY,
                "managed",
                "unifi_user",
                "device",
                client.copy(),
                "server-0",
                unifi,
            ),
            resource(
                migration.LEGACY, "data", "unifi_user", "device", client.copy(), "server-0", unifi
            ),
            resource(
                migration.LEGACY, "managed", "unifi_dns_record", "dns_record", a, "server", unifi
            ),
            resource(
                migration.LEGACY,
                "managed",
                "unifi_dns_record",
                "cname_record",
                cname,
                "server-alias.example",
                unifi,
            ),
            resource(
                migration.CLOUDFLARE,
                "data",
                "cloudflare_zone",
                "this",
                {"id": "zone-id", "name": "example.test"},
                module=cloudflare,
            ),
            resource(
                migration.CLOUDFLARE,
                "managed",
                "cloudflare_zero_trust_tunnel_cloudflared",
                "this",
                {
                    "id": "tunnel-id",
                    "name": "example-tunnel",
                    "account_id": "account-id",
                    "tunnel_secret": CANARY,
                },
                MAC,
                cloudflare,
            ),
            resource(
                migration.CLOUDFLARE,
                "managed",
                "cloudflare_zero_trust_tunnel_cloudflared_config",
                "this",
                {
                    "id": "tunnel-id",
                    "tunnel_id": "tunnel-id",
                    "account_id": "account-id",
                    "config": {
                        "ingress": [
                            {
                                "hostname": "service.example",
                                "service": "http://internal.example",
                                "origin_request": {},
                            },
                            {"service": "http_status:404"},
                        ]
                    },
                },
                MAC,
                cloudflare,
            ),
            resource(
                migration.CLOUDFLARE,
                "managed",
                "cloudflare_dns_record",
                "tunnel",
                {
                    "id": "record-id",
                    "name": "service.example",
                    "zone_id": "zone-id",
                    "type": "CNAME",
                    "content": "tunnel-id.cfargotunnel.com",
                    "ttl": 1,
                    "proxied": True,
                },
                f"{MAC}-0",
                cloudflare,
            ),
            resource(
                migration.RANDOM,
                "managed",
                "random_password",
                "tunnel_secret",
                {"id": "none", "length": 32, "special": False, "result": CANARY},
                MAC,
                cloudflare,
            ),
        ],
    }


def approved_targets(root="glue"):
    return migration.expected_unifi_targets(
        {
            "site": SITE,
            "default_domain": "example",
            "devices": [
                {
                    "friendly_hostname": "server",
                    "service_cnames": ["alias.example"],
                    "nics": [{"mac_address": "020000000001"}],
                }
            ],
        },
        root,
    )


def create_manifest(state):
    return migration.build_manifest(state, approved_targets(), controller_site=SITE)


def legacy_envelope(*items):
    return {"meta": {"rc": "ok"}, "data": list(items)}


def controller_payloads():
    return {
        "sites": legacy_envelope({"_id": SITE_ID, "name": SITE}),
        "clients": legacy_envelope(
            {
                "_id": "client-1",
                "site_id": SITE_ID,
                "mac": "02-00-00-00-00-01",
                "last_ip": "192.0.2.10",
            }
        ),
        "active_clients": [{"site_id": SITE_ID, "mac": MAC, "ip": "192.0.2.10"}],
        "records": [
            {
                "_id": "dns-a",
                "site_id": SITE_ID,
                "key": "Server.example",
                "record_type": "A",
                "value": "192.0.2.10",
                "enabled": True,
                "ttl": "300",
            },
            {
                "_id": "dns-cname",
                "site_id": SITE_ID,
                "key": "alias.example",
                "record_type": "CNAME",
                "value": "server.example",
                "enabled": True,
            },
        ],
    }


def preflight(state, payloads, *, controller=ORIGIN, site_id=SITE_ID):
    observed = migration.project_remote_inventory(controller, SITE, site_id, **payloads)
    migration.verify_remote_identity(
        create_manifest(state),
        observed,
        ORIGIN,
        SITE,
        migration.inspect_state(state),
        expected_site_id=SITE_ID,
    )


@pytest.mark.parametrize("root", ["glue", "unifi-dns"])
def test_manifest_contains_exact_import_only_fields(root):
    state = state_document(combined=root == "glue")
    entries = migration.build_manifest(state, approved_targets(root), controller_site=SITE)
    assert len(entries) == 3
    assert entries[0].source_address.endswith('unifi_user.device["server-0"]')
    assert entries[0].target_address.endswith('unifi_client.device["server-0"]')
    assert entries[0].import_id == f"dns-registration:{MAC}"
    assert {entry.import_id for entry in entries[1:]} == {"default:dns-a", "default:dns-cname"}
    assert all(entry.source_address == entry.target_address for entry in entries[1:])
    serialized = json.dumps([asdict(entry) for entry in entries])
    assert CANARY not in serialized
    assert "cloudflare" not in serialized
    assert migration.parse_manifest(json.loads(serialized)) == entries


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("target_address", 'module.cloudflare_tunnel[0].cloudflare_dns_record.tunnel["x"]'),
        ("source_address", 'unifi_user.device["another-root"]'),
        ("source_address", 'data.unifi_user.device["server-0"]'),
        ("target_address", 'unifi_client.device["different-key"]'),
        ("import_id", "02:00:00:00:00:01"),
        ("site", "default/another-site"),
        ("mac", "02:00-00:00-00:01"),
        ("provider_configuration", CANARY),
    ],
)
def test_manifest_rejects_unknown_fields_and_nonallowlisted_entries(field, value):
    rows = [asdict(entry) for entry in create_manifest(state_document())]
    rows[0][field] = value
    with pytest.raises(migration.InventoryError) as caught:
        migration.parse_manifest(rows)
    assert CANARY not in str(caught.value)


def test_manifest_rejects_duplicate_identity_and_incomplete_state():
    state = state_document()
    rows = [asdict(entry) for entry in create_manifest(state)]
    duplicate = dict(rows[0])
    duplicate["source_address"] = duplicate["source_address"].replace("server-0", "server-1")
    duplicate["target_address"] = duplicate["target_address"].replace("server-0", "server-1")
    with pytest.raises(migration.InventoryError, match="duplicate"):
        migration.parse_manifest(rows + [duplicate])
    state["resources"].pop(1)
    with pytest.raises(migration.InventoryError, match="lookup inventory"):
        create_manifest(state)
    state["resources"].pop(0)
    with pytest.raises(migration.InventoryError, match="approved Terraform addresses"):
        create_manifest(state)


def test_fixture_rejects_unknown_state_binding_and_tainted_instance():
    state = state_document()
    state["resources"].append(resource(migration.NULL, "managed", "null_resource", "unrelated", {}))
    with pytest.raises(migration.InventoryError, match="unreviewed resource"):
        migration.inspect_state(state)
    state["resources"].pop()
    state["resources"][0]["instances"][0]["deposed"] = CANARY
    with pytest.raises(migration.InventoryError, match="unsettled") as caught:
        migration.inspect_state(state)
    assert CANARY not in str(caught.value)


def test_state_projection_compares_functional_fields_and_excludes_secrets():
    state = state_document()
    before = migration.inspect_state(state)
    assert CANARY not in repr(before)
    assert len(before.cloudflare) == 5
    state["outputs"]["credentials_json"]["value"] = "different-synthetic-secret"
    state["resources"][5]["instances"][0]["attributes"]["tunnel_secret"] = "sensitive-field"
    state["resources"][5]["instances"][0]["attributes"]["status"] = "healthy"
    state["resources"][8]["instances"][0]["attributes"]["result"] = "private-rotation"
    state["resources"].reverse()
    after = migration.inspect_state(state)
    assert before.cloudflare == after.cloudflare
    config = state["resources"][2]["instances"][0]["attributes"]["config"]
    config["ingress"][0]["origin_request"]["no_tls_verify"] = True
    assert before.cloudflare != migration.inspect_state(state).cloudflare
    config["ingress"][0]["origin_request"]["no_tls_verify"] = False
    config["ingress"].reverse()
    assert before.cloudflare != migration.inspect_state(state).cloudflare


def test_community_projection_compares_duration_and_null_ttl_semantics():
    state = state_document()
    legacy = migration.inspect_state(state)
    for index, ttl in ((2, "5m0s"), (3, None)):
        record = state["resources"][index]
        record["provider"] = f'provider["{migration.COMMUNITY}"]'
        attributes = record["instances"][0]["attributes"]
        attributes["record_type"] = attributes.pop("type")
        attributes["value"] = attributes.pop("record")
        attributes["ttl"] = ttl
    assert [item.dns for item in migration.inspect_state(state).unifi_objects] == [
        item.dns for item in legacy.unifi_objects
    ]


def test_guard_accepts_active_and_remembered_offline_addresses():
    payloads = controller_payloads()
    preflight(state_document(), payloads)
    payloads["active_clients"] = []
    preflight(state_document(), payloads)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (("clients", "data", []), "no matching remembered identity"),
        (
            (
                "clients",
                "data",
                [{"_id": "wrong", "site_id": SITE_ID, "mac": MAC, "last_ip": "192.0.2.10"}],
            ),
            "no matching remembered identity",
        ),
        (("clients", "data", CANARY), "incomplete or unavailable"),
        (("clients", "meta", {"rc": "ok", "total_count": 2}), "inventory is partial"),
        (("sites", "data", [{"_id": "another-site", "name": SITE}]), "does not uniquely identify"),
        (
            ("active_clients", 0, {"site_id": SITE_ID, "mac": MAC, "ip": "192.0.2.99"}),
            "stale last_ip",
        ),
        (
            ("records", 0, {"_id": "unexpected", "site_id": SITE_ID, "record_type": "TXT"}),
            "DNS record was missing or changed",
        ),
    ],
)
def test_guard_stops_on_missing_ambiguous_or_different_observations(change, reason):
    payloads = controller_payloads()
    field, index, value = change
    payloads[field][index] = value
    with pytest.raises(migration.InventoryError, match=reason) as caught:
        preflight(state_document(), payloads)
    assert CANARY not in str(caught.value)


@pytest.mark.parametrize("last_ip", [None, "", "0.0.0.0", "192.0.2.99"])
def test_offline_client_unusable_or_stale_last_ip_names_mac(last_ip):
    payloads = controller_payloads()
    payloads["active_clients"] = []
    payloads["clients"]["data"][0]["last_ip"] = last_ip
    with pytest.raises(migration.InventoryError, match=MAC):
        preflight(state_document(), payloads)


def test_wrong_controller_site_and_duplicate_remote_objects_fail_closed():
    payloads = controller_payloads()
    with pytest.raises(migration.InventoryError, match="origin or site"):
        preflight(state_document(), payloads, controller="https://wrong-controller.example")
    payloads["clients"]["data"].append(copy.copy(payloads["clients"]["data"][0]))
    with pytest.raises(migration.InventoryError, match=f"{MAC} lacks a unique"):
        preflight(state_document(), payloads)
    payloads = controller_payloads()
    payloads["records"].append(copy.copy(payloads["records"][0]))
    with pytest.raises(migration.InventoryError, match="DNS object lacks a unique"):
        preflight(state_document(), payloads)


def test_guard_checks_legacy_a_value_against_primary_nic():
    state = state_document()
    state["resources"][2]["instances"][0]["attributes"]["record"] = "192.0.2.99"
    payloads = controller_payloads()
    payloads["records"][0]["value"] = "192.0.2.99"
    with pytest.raises(migration.InventoryError, match="primary client"):
        preflight(state, payloads)


def test_controller_gets_use_pinned_origin_and_no_follow_up_after_wrong_site(monkeypatch):
    payloads = controller_payloads()
    for row in payloads["records"]:
        del row["site_id"]
    requests = []
    responses = iter(
        (payloads["sites"], payloads["clients"], payloads["records"], payloads["active_clients"])
    )

    class Response:
        status = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, limit):
            assert limit == migration.MAX_RESPONSE + 1
            return json.dumps(next(responses)).encode()

    class Connection:
        def __init__(self, host, port, *, context, timeout):
            assert (host, port, timeout) == ("controller.example", 443, 20)
            assert context.check_hostname

        def request(self, method, path, headers):
            requests.append((method, path))
            assert headers["X-API-KEY"] == CANARY

        def getresponse(self):
            return Response()

        def close(self):
            return None

    monkeypatch.setattr(migration.http.client, "HTTPSConnection", Connection)
    observed = migration.read_remote_inventory(ORIGIN, SITE, SITE_ID, api_key=CANARY)
    assert observed.controller == f"{ORIGIN}:443"
    assert {record.object_id for record in observed.records} == {"dns-a", "dns-cname"}
    assert requests == [
        ("GET", "/proxy/network/api/self/sites"),
        ("GET", "/proxy/network/api/s/default/rest/user"),
        ("GET", "/proxy/network/v2/api/site/default/static-dns"),
        ("GET", "/proxy/network/v2/api/site/default/clients/active?includeUnifiDevices=true"),
    ]
    requests.clear()
    responses = iter((payloads["sites"],))
    with pytest.raises(migration.InventoryError, match="approved site") as caught:
        migration.read_remote_inventory(ORIGIN, SITE, "wrong-site-id", api_key=CANARY)
    assert requests == [("GET", "/proxy/network/api/self/sites")]
    assert CANARY not in str(caught.value)

    for field in ("site_id", "siteId", "site"):
        wrong_site_row = payloads["records"][0] | {"site_id": SITE_ID, field: "wrong-site"}
        responses = iter(
            (payloads["sites"], payloads["clients"], [wrong_site_row], payloads["active_clients"])
        )
        with pytest.raises(
            migration.InventoryError, match="DNS object lacks a unique approved-site"
        ):
            migration.read_remote_inventory(ORIGIN, SITE, SITE_ID, api_key=CANARY)


def test_projection_requires_explicit_site_for_dns_without_authenticated_get():
    payloads = controller_payloads()
    del payloads["records"][0]["site_id"]
    with pytest.raises(migration.InventoryError, match="DNS object lacks a unique approved-site"):
        migration.project_remote_inventory(ORIGIN, SITE, SITE_ID, **payloads)


def test_remote_duplicate_dns_name_with_distinct_ids_is_ambiguous():
    payloads = controller_payloads()
    payloads["records"].append(payloads["records"][0] | {"_id": "duplicate-a"})
    with pytest.raises(migration.InventoryError, match="DNS record was missing or changed"):
        preflight(state_document(), payloads)


def test_manifest_rejects_two_state_addresses_claiming_the_same_dns_id():
    state = state_document()
    state["resources"][3]["instances"][0]["attributes"]["id"] = "dns-a"
    with pytest.raises(migration.InventoryError, match="duplicate object ownership"):
        create_manifest(state)


@pytest.mark.parametrize(
    ("collection", "ip_field", "reason"),
    [
        ("clients", "last_ip", "invalid last_ip"),
        ("active_clients", "ip", "invalid current IP"),
    ],
)
def test_scoped_ip_validation_skips_only_unrelated_clients(collection, ip_field, reason):
    payloads = controller_payloads()
    rows = payloads["clients"]["data"] if collection == "clients" else payloads["active_clients"]
    other_mac = "02:00:00:00:00:02"
    rows.append(rows[0] | {"mac": other_mac, "_id": "client-2", ip_field: CANARY})

    with pytest.raises(migration.InventoryError, match=f"{other_mac}.*{reason}") as caught:
        migration.project_remote_inventory(ORIGIN, SITE, SITE_ID, **payloads)
    assert CANARY not in str(caught.value)

    observed = migration.project_remote_inventory(
        ORIGIN, SITE, SITE_ID, client_macs={"020000000001"}, **payloads
    )
    assert tuple(client.mac for client in observed.clients) == (MAC,)
    state = state_document()
    migration.verify_remote_identity(
        create_manifest(state),
        observed,
        ORIGIN,
        SITE,
        migration.inspect_state(state),
        expected_site_id=SITE_ID,
    )

    rows[0][ip_field] = CANARY
    with pytest.raises(migration.InventoryError, match=f"{MAC}.*{reason}") as caught:
        migration.project_remote_inventory(ORIGIN, SITE, SITE_ID, client_macs={MAC}, **payloads)
    assert CANARY not in str(caught.value)


@pytest.mark.parametrize("alteration", [{"site_id": "wrong-site"}, {"_id": "client-1"}])
def test_scoped_ip_validation_keeps_unrelated_identity_checks(alteration):
    payloads = controller_payloads()
    rows = payloads["clients"]["data"]
    rows.append(
        rows[0] | {"mac": "02:00:00:00:00:02", "_id": "client-2", "last_ip": CANARY} | alteration
    )
    with pytest.raises(migration.InventoryError, match="lacks a unique approved-site identity"):
        migration.project_remote_inventory(ORIGIN, SITE, SITE_ID, client_macs={MAC}, **payloads)


@pytest.fixture
def client_alias_fixture(monkeypatch):
    request = migration.ClientAliasRequest(MAC, "saved-client-id", "client-1")
    state = state_document()
    state["resources"][0]["instances"][0]["attributes"]["id"] = request.legacy_managed_id
    payloads = controller_payloads()
    base_path = f"/proxy/network/api/s/{SITE}/rest/user"
    old_path = f"{base_path}/{request.legacy_managed_id}"
    canonical_path = f"{base_path}/{request.canonical_id}"
    rows = {
        "/proxy/network/api/self/sites": payloads["sites"],
        base_path: payloads["clients"],
        f"/proxy/network/v2/api/site/{SITE}/static-dns": payloads["records"],
        f"/proxy/network/v2/api/site/{SITE}/clients/active?includeUnifiDevices=true": payloads[
            "active_clients"
        ],
        old_path: copy.deepcopy(payloads["clients"]),
        canonical_path: copy.deepcopy(payloads["clients"]),
    }
    requests = []

    class Response:
        status = 200
        headers = {}

        def __init__(self, row):
            self.row = row

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, limit):
            assert limit == migration.MAX_RESPONSE + 1
            return json.dumps(self.row).encode()

    class Connection:
        def __init__(self, host, port, *, context, timeout):
            assert (host, port, timeout) == ("controller.example", 443, 20)
            assert context.check_hostname

        def request(self, method, path, headers):
            assert method == "GET"
            assert headers["X-API-KEY"] == CANARY
            requests.append(path)
            self.path = path

        def getresponse(self):
            return Response(rows[self.path])

        def close(self):
            return None

    monkeypatch.setattr(migration.http.client, "HTTPSConnection", Connection)
    return request, state, rows, requests, old_path, canonical_path


def verify_alias_fixture(state, observed):
    return migration.verify_remote_identity(
        create_manifest(state),
        observed,
        ORIGIN,
        SITE,
        migration.inspect_state(state),
        expected_site_id=SITE_ID,
    )


def test_client_alias_requires_two_authenticated_reads_and_explicit_approval(client_alias_fixture):
    request, state, _, requests, old_path, canonical_path = client_alias_fixture
    observed = migration.read_remote_inventory(ORIGIN, SITE, SITE_ID, api_key=CANARY)
    assert old_path not in requests and canonical_path not in requests
    assert observed.verified_client_aliases == ()
    with pytest.raises(migration.InventoryError, match="no matching remembered identity"):
        verify_alias_fixture(state, observed)

    observed = migration.read_remote_inventory(
        ORIGIN, SITE, SITE_ID, api_key=CANARY, client_macs={MAC}, client_aliases=(request,)
    )
    assert requests[-2:] == [old_path, canonical_path]
    proof = migration.VerifiedClientAlias(
        f"{ORIGIN}:443", SITE, SITE_ID, MAC, request.legacy_managed_id, request.canonical_id
    )
    entry = create_manifest(state)[0]
    assert verify_alias_fixture(state, observed) == {entry.source_address: proof}
    captured = migration.inspect_state(state)
    assert (
        next(
            item for item in captured.unifi_objects if item.address == entry.source_address
        ).object_id
        == "saved-client-id"
    )


@pytest.mark.parametrize(
    ("lookup_index", "change", "expected"),
    [
        (
            -2,
            lambda row: legacy_envelope(row | {"site_id": "different-site"}),
            "legacy ID.*differs",
        ),
        (-2, lambda row: legacy_envelope(row | {"_id": "unreviewed-id"}), "legacy ID.*differs"),
        (-2, lambda row: legacy_envelope(row | {"mac": "02:00:00:00:00:02"}), "legacy ID.*differs"),
        (-2, lambda row: legacy_envelope(), "legacy ID.*empty"),
        (-2, lambda row: legacy_envelope(row, row), "legacy ID.*ambiguous"),
        (
            -2,
            lambda row: {"meta": {"rc": "error", "msg": CANARY}, "data": [row]},
            "legacy ID.*invalid.*envelope",
        ),
        (
            -1,
            lambda row: legacy_envelope(row | {"site_id": "different-site"}),
            "canonical ID.*differs",
        ),
        (
            -1,
            lambda row: legacy_envelope(row | {"siteId": "different-site"}),
            "canonical ID.*differs",
        ),
        (-1, lambda row: legacy_envelope(), "canonical ID.*empty"),
    ],
)
def test_client_alias_detail_must_match_exact_reviewed_identity(
    client_alias_fixture, lookup_index, change, expected
):
    request, _, rows, _, old_path, canonical_path = client_alias_fixture
    path = (old_path, canonical_path)[lookup_index]
    rows[path] = change(rows[path]["data"][0])
    with pytest.raises(migration.InventoryError, match=expected) as caught:
        migration.read_remote_inventory(
            ORIGIN, SITE, SITE_ID, api_key=CANARY, client_aliases=(request,)
        )
    assert CANARY not in str(caught.value)


def test_client_alias_proof_requires_unchanged_source_and_legacy_lookup(client_alias_fixture):
    request, state, _, _, _, _ = client_alias_fixture
    observed = migration.read_remote_inventory(
        ORIGIN, SITE, SITE_ID, api_key=CANARY, client_aliases=(request,)
    )
    lookup = state["resources"][1]["instances"][0]["attributes"]
    lookup["id"] = request.legacy_managed_id
    with pytest.raises(migration.InventoryError, match="unqualified legacy or last_ip"):
        verify_alias_fixture(state, observed)
    lookup["id"] = request.canonical_id

    state["resources"][0]["instances"][0]["attributes"]["id"] = "different-saved-id"
    with pytest.raises(migration.InventoryError, match="alias proof differs"):
        verify_alias_fixture(state, observed)


def test_client_alias_rejects_legacy_id_still_owned_by_another_client(client_alias_fixture):
    request, _, rows, requests, old_path, canonical_path = client_alias_fixture
    clients = rows[old_path.rsplit("/", 1)[0]]["data"]
    clients.append(clients[0] | {"_id": request.legacy_managed_id, "mac": "02:00:00:00:00:02"})
    with pytest.raises(migration.InventoryError, match="legacy ID still claims"):
        migration.read_remote_inventory(
            ORIGIN, SITE, SITE_ID, api_key=CANARY, client_macs={MAC}, client_aliases=(request,)
        )
    assert old_path not in requests and canonical_path not in requests
