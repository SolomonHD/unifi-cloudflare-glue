"""Fault injection for the state handoff and its recovery boundaries."""

import copy
import fcntl
import hashlib
import json
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "main"))

from unifi_migration_handoff import (
    AgeCheckpoint,
    DisposableLocalBackend,
    Generation,
    Handoff,
    HandoffError,
    Journal,
    Snapshot,
)
from unifi_migration_inventory import (
    CLOUDFLARE,
    COMMUNITY,
    LEGACY,
    ManifestEntry,
    VerifiedClientAlias,
    build_manifest,
)

CLIENT = 'unifi_user.device["dev-0"]'
TARGET_CLIENT = 'unifi_client.device["dev-0"]'
RECORD = 'unifi_dns_record.dns_record["dev"]'
LOOKUP = 'data.unifi_user.device["dev-0"]'
TARGETS = {CLIENT: TARGET_CLIENT, RECORD: RECORD}
SECRET = "checkpoint-only-fixture-value"
ALIAS = VerifiedClientAlias(
    controller="https://unifi.example.test",
    site="default",
    site_id="site-42",
    mac="aa:bb:cc:dd:ee:ff",
    legacy_managed_id="client-1",
    canonical_id="client-canonical",
)


def resource(kind, name, key, provider, attrs, *, mode="managed"):
    return {
        "mode": mode,
        "type": kind,
        "name": name,
        "provider": f'provider["{provider}"]',
        "instances": [{"index_key": key, "attributes": attrs}],
    }


def fixture_state():
    return {
        "version": 4,
        "lineage": "one-state",
        "serial": 7,
        "outputs": {"private": {"value": SECRET, "type": "string", "sensitive": True}},
        "resources": [
            resource(
                "unifi_user",
                "device",
                "dev-0",
                LEGACY,
                {"id": "client-1", "site": "default", "mac": "aa:bb:cc:dd:ee:ff"},
            ),
            resource(
                "unifi_user",
                "device",
                "dev-0",
                LEGACY,
                {
                    "id": "client-1",
                    "site": "default",
                    "mac": "aa:bb:cc:dd:ee:ff",
                    "ip": "192.0.2.4",
                },
                mode="data",
            ),
            resource(
                "unifi_dns_record",
                "dns_record",
                "dev",
                LEGACY,
                {
                    "id": "record-1",
                    "site": "default",
                    "type": "A",
                    "name": "dev.example.test",
                    "record": "192.0.2.4",
                    "enabled": True,
                    "ttl": 300,
                },
            ),
            resource(
                "cloudflare_dns_record",
                "tunnel",
                "dev",
                CLOUDFLARE,
                {
                    "id": "cf-1",
                    "zone_id": "zone-1",
                    "name": "dev.example.test",
                    "type": "CNAME",
                    "content": "zone.example.test",
                    "proxied": True,
                    "ttl": 1,
                },
            ),
        ],
    }


class MemoryCheckpoint:
    def save(self, content):
        self.content = content

    def load(self):
        return self.content


class FakeBackend:
    def __init__(self):
        self.document = fixture_state()
        self.source_resources = copy.deepcopy(self.document["resources"])
        self.commands = []
        self.exclusive = True
        self.fail = None
        self.cloudflare_change = False
        self.cloudflare_metadata_change = False
        self.client_import_id = None

    def assert_exclusive(self):
        if not self.exclusive:
            raise HandoffError("Lost maintenance ownership")

    def snapshot(self):
        content = json.dumps(self.document).encode()
        return Snapshot(
            Generation("one-state", self.document["serial"], hashlib.sha256(content).hexdigest()),
            content,
        )

    def execute(self, phase, entry, expected):
        assert self.snapshot().generation == expected
        self.assert_exclusive()
        self.commands.append((phase, entry))
        if self.fail == (phase, "before"):
            raise RuntimeError(SECRET)
        resources = self.document["resources"]
        client = entry.mac is not None
        kind = "unifi_user" if client else "unifi_dns_record"
        if phase != "import":
            mode = "data" if phase == "remove-lookup" else "managed"
            self.document["resources"] = [
                item for item in resources if item["type"] != kind or item["mode"] != mode
            ]
        else:
            assert not any(item["provider"] == f'provider["{LEGACY}"]' for item in resources)
            item = copy.deepcopy(next(r for r in self.source_resources if r["type"] == kind))
            item["provider"] = f'provider["{COMMUNITY}"]'
            attributes = item["instances"][0]["attributes"]
            if client:
                item["type"] = "unifi_client"
                attributes["last_ip"] = "192.0.2.4"
                if self.client_import_id is not None:
                    attributes["id"] = self.client_import_id
            else:
                attributes["record_type"] = attributes.pop("type")
                attributes["value"] = attributes.pop("record")
                attributes["ttl"] = "300s"
            resources.append(item)
        cf = next(r for r in self.document["resources"] if r["type"] == "cloudflare_dns_record")
        if self.cloudflare_change:
            cf["instances"][0]["attributes"]["content"] = "changed.example.test"
        if self.cloudflare_metadata_change:
            cf["instances"][0]["private"] = "changed-state-serialization"
        self.document["serial"] += 1
        if self.fail == (phase, "after"):
            raise RuntimeError(SECRET)
        return self.snapshot()

    def restore(self, checkpoint, expected):
        assert self.snapshot().generation == expected
        self.commands.append(("restore", None))
        self.document = checkpoint.state()
        return self.snapshot()


def prepare(tmp_path, *, preflight=lambda entry: None):
    backend = FakeBackend()
    manifest = build_manifest(backend.document, TARGETS, controller_site="default")
    journal = Journal(tmp_path / "receipts")
    checkpoint = MemoryCheckpoint()
    runner = Handoff(backend, journal, checkpoint, preflight=preflight)
    return runner, backend, manifest


def run(runner, manifest, aliases=()):
    return runner.run(
        manifest,
        expected_targets=TARGETS,
        controller_site="default",
        verified_client_aliases=aliases,
    )


def prepare_alias(tmp_path, preflight):
    runner, backend, manifest = prepare(tmp_path, preflight=preflight)
    lookup = next(item for item in backend.document["resources"] if item["mode"] == "data")
    lookup["instances"][0]["attributes"]["id"] = ALIAS.canonical_id
    backend.client_import_id = ALIAS.canonical_id
    return runner, backend, manifest


def test_handoff_preserves_functional_cloudflare_state_across_serialization_changes(tmp_path):
    runner, backend, manifest = prepare(tmp_path)
    backend.cloudflare_metadata_change = True
    original = backend.snapshot()
    result = run(runner, manifest)
    assert result.serial == original.generation.serial + 5
    assert [phase for phase, _ in backend.commands] == [
        "remove",
        "remove",
        "remove-lookup",
        "import",
        "import",
    ]
    assert [entry.import_id for _, entry in backend.commands[-2:]] == [
        "dns-registration:aa:bb:cc:dd:ee:ff",
        "default:record-1",
    ]
    receipts = runner.journal.read()
    assert len(receipts) == 12
    assert receipts[1].checksum == original.checksum
    assert [(r.phase, r.status, r.address) for r in receipts[6:8]] == [
        ("remove-lookup", "intent", LOOKUP),
        ("remove-lookup", "complete", LOOKUP),
    ]
    assert SECRET not in repr(receipts)
    assert SECRET not in repr(original)
    assert SECRET not in (runner.journal.directory / "receipts.jsonl").read_text()


@pytest.mark.parametrize("change", ["partial", "duplicate", "bad-id", "extra"])
def test_rejects_manifest_mismatch_before_checkpoint_or_mutation(tmp_path, change):
    runner, backend, manifest = prepare(tmp_path)
    attempts = {
        "partial": manifest[:1],
        "duplicate": (manifest[0], manifest[0]),
        "bad-id": (replace(manifest[0], import_id="other:unexpected"), manifest[1]),
        "extra": (*manifest, replace(manifest[0], source_address="cloudflare_dns_record.tunnel")),
    }
    with pytest.raises(HandoffError, match="Manifest"):
        run(runner, attempts[change])
    assert not backend.commands
    assert not runner.journal.read()


def test_wrong_site_preflight_fails_before_command(tmp_path):
    def wrong_site(_):
        raise RuntimeError(SECRET)

    runner, backend, manifest = prepare(tmp_path, preflight=wrong_site)
    with pytest.raises(HandoffError, match="preflight") as failure:
        run(runner, manifest)
    assert SECRET not in str(failure.value)
    assert not backend.commands
    assert not runner.journal.read()


def test_reviewed_alias_is_proved_for_each_client_command_and_imports_canonical_id(tmp_path):
    client_checks = []

    def preflight(entry):
        if entry.source_address == CLIENT:
            client_checks.append(len(backend.commands))
            return ALIAS
        return None

    runner, backend, manifest = prepare_alias(tmp_path, preflight)
    original = backend.snapshot()
    assert run(runner, manifest, (ALIAS,)).serial == original.generation.serial + 5
    assert client_checks == [0, 0, 2, 3]
    imported = next(
        item for item in backend.document["resources"] if item["type"] == "unifi_client"
    )
    assert imported["instances"][0]["attributes"]["id"] == ALIAS.canonical_id
    assert runner.checkpoint.load() == original.content


@pytest.mark.parametrize(
    "aliases",
    [
        (),
        (replace(ALIAS, canonical_id="unexpected"),),
        (replace(ALIAS, legacy_managed_id="unexpected"),),
        (replace(ALIAS, site="unapproved"),),
        (replace(ALIAS, mac="aa:bb:cc:dd:ee:00"),),
        (ALIAS, ALIAS),
    ],
)
def test_alias_must_exactly_cover_the_split_legacy_binding(tmp_path, aliases):
    runner, backend, manifest = prepare_alias(
        tmp_path, preflight=lambda _: pytest.fail("unreviewed")
    )
    with pytest.raises(HandoffError, match="alias"):
        run(runner, manifest, aliases)
    assert not backend.commands
    assert not runner.journal.read()


def test_matching_legacy_bindings_do_not_accept_an_alias(tmp_path):
    runner, backend, manifest = prepare(tmp_path)
    with pytest.raises(HandoffError, match="unneeded or unrelated"):
        run(runner, manifest, (ALIAS,))
    assert not backend.commands
    assert not runner.journal.read()


@pytest.mark.parametrize("proof", [None, replace(ALIAS, site_id="other-site-id")])
def test_alias_preflight_requires_the_reviewed_direct_proof(tmp_path, proof):
    runner, backend, manifest = prepare_alias(tmp_path, preflight=lambda _: proof)
    with pytest.raises(HandoffError, match="alias preflight changed"):
        run(runner, manifest, (ALIAS,))
    assert not backend.commands
    assert not runner.journal.read()


def test_changed_alias_preflight_leaves_the_exact_checkpoint_recoverable(tmp_path):
    def preflight(entry):
        if entry.source_address == CLIENT:
            if len(backend.commands) == 2:
                return replace(ALIAS, canonical_id="client-third")
            return ALIAS
        return None

    runner, backend, manifest = prepare_alias(tmp_path, preflight)
    original = backend.snapshot()
    with pytest.raises(HandoffError, match="alias preflight changed"):
        run(runner, manifest, (ALIAS,))
    assert [phase for phase, _ in backend.commands] == ["remove", "remove"]
    assert runner.journal.read()[-1].status == "complete"
    assert runner.restore(lambda *_: None) == original.generation
    assert backend.snapshot().content == original.content


@pytest.mark.parametrize("imported_id", [ALIAS.legacy_managed_id, "client-third"])
def test_aliased_import_rejects_a_noncanonical_id_and_requires_reconciliation(
    tmp_path, imported_id
):
    def preflight(entry):
        return ALIAS if entry.source_address == CLIENT else None

    runner, backend, manifest = prepare_alias(tmp_path, preflight)
    backend.client_import_id = imported_id
    with pytest.raises(HandoffError, match="Imported state does not match"):
        run(runner, manifest, (ALIAS,))
    receipt = runner.journal.read()[-1]
    assert (receipt.phase, receipt.status, receipt.address) == ("import", "intent", TARGET_CLIENT)
    with pytest.raises(HandoffError, match="generation"):
        runner.restore(lambda *_: pytest.fail("Cannot overwrite a newer generation"))


@pytest.mark.parametrize("fault", ["extra", "unpaired"])
def test_lookup_inventory_must_exactly_match_managed_clients(tmp_path, fault):
    runner, backend, manifest = prepare(tmp_path)
    original = next(r for r in backend.document["resources"] if r["mode"] == "data")
    if fault == "extra":
        extra = copy.deepcopy(original)
        extra["instances"][0]["index_key"] = "unrelated-0"
        backend.document["resources"].append(extra)
    else:
        original["instances"][0]["attributes"]["id"] = "different-client"
    with pytest.raises(HandoffError, match="(inventory|lookup)"):
        run(runner, manifest)
    assert not backend.commands
    assert not runner.journal.read()


def test_unexpected_lookup_disappearance_stops_before_import(tmp_path, monkeypatch):
    runner, backend, manifest = prepare(tmp_path)
    execute = backend.execute

    def unexpected_drop(phase, entry, expected):
        execute(phase, entry, expected)
        backend.document["resources"] = [
            item for item in backend.document["resources"] if item["mode"] != "data"
        ]
        return backend.snapshot()

    monkeypatch.setattr(backend, "execute", unexpected_drop)
    with pytest.raises(HandoffError, match="unexpected UniFi bindings"):
        run(runner, manifest)
    assert [phase for phase, _ in backend.commands] == ["remove"]


def test_lookup_removal_repeats_owner_preflight(tmp_path):
    def stop_before_lookup(entry):
        if len(backend.commands) == 2:
            assert entry.source_address == CLIENT
            raise RuntimeError("site changed")

    runner, backend, manifest = prepare(tmp_path, preflight=stop_before_lookup)
    with pytest.raises(HandoffError, match="preflight"):
        run(runner, manifest)
    assert [phase for phase, _ in backend.commands] == ["remove", "remove"]
    assert all(receipt.phase != "remove-lookup" for receipt in runner.journal.read())


@pytest.mark.parametrize("change", ["generation", "maintenance"])
def test_fence_checks_repeat_between_commands(tmp_path, change):
    def external_event(_):
        if len(backend.commands) == 1:
            if change == "generation":
                backend.document["serial"] += 1
            else:
                backend.exclusive = False

    runner, backend, manifest = prepare(tmp_path, preflight=external_event)
    with pytest.raises(HandoffError, match="(generation|maintenance ownership)"):
        run(runner, manifest)
    assert len(backend.commands) == 1


def test_real_cloudflare_functional_change_stops_handoff(tmp_path):
    runner, backend, manifest = prepare(tmp_path)
    backend.cloudflare_change = True
    with pytest.raises(HandoffError, match="Cloudflare identity or functional state changed"):
        run(runner, manifest)
    assert len(backend.commands) == 1
    assert runner.journal.read()[-1].status == "intent"


@pytest.mark.parametrize("phase", ["remove", "remove-lookup", "import"])
def test_unknown_effect_with_new_generation_blocks_retry_and_restore(tmp_path, phase):
    runner, backend, manifest = prepare(tmp_path)
    backend.fail = (phase, "after")
    with pytest.raises(HandoffError, match="reconciliation") as failure:
        run(runner, manifest)
    assert SECRET not in str(failure.value)
    assert runner.journal.read()[-1].status == "intent"
    with pytest.raises(HandoffError, match="Existing handoff"):
        run(runner, manifest)
    with pytest.raises(HandoffError, match="generation"):
        runner.restore(lambda *_: pytest.fail("Cannot reconcile by overwriting a newer version"))


@pytest.mark.parametrize("phase", ["remove", "remove-lookup", "import"])
def test_reconciled_pre_effect_failure_can_restore_exact_checkpoint(tmp_path, phase):
    runner, backend, manifest = prepare(tmp_path)
    original = backend.snapshot()
    backend.fail = (phase, "before")
    with pytest.raises(HandoffError, match="reconciliation"):
        run(runner, manifest)

    def unknown(*_):
        raise RuntimeError(SECRET)

    with pytest.raises(HandoffError, match="remote effects"):
        runner.restore(unknown)
    receipt_boundary = backend.snapshot().generation

    def verified(receipts, expected):
        assert receipts[-1].phase == phase
        assert receipts[-1].status == "intent"
        assert expected == receipt_boundary

    assert runner.restore(verified) == original.generation
    assert backend.snapshot().content == original.content
    with pytest.raises(HandoffError, match="unused checkpoint"):
        runner.restore(verified)


def test_tampered_checkpoint_blocks_restore(tmp_path):
    runner, backend, manifest = prepare(tmp_path)
    run(runner, manifest)
    runner.checkpoint.content += b" "
    with pytest.raises(HandoffError, match="checksum"):
        runner.restore(lambda *_: None)
    assert all(phase != "restore" for phase, _ in backend.commands)


def test_checkpoint_verification_failure_preserves_original_ownership(tmp_path, monkeypatch):
    runner, backend, manifest = prepare(tmp_path)
    original = backend.snapshot()
    monkeypatch.setattr(runner.checkpoint, "load", lambda: b"incomplete checkpoint")

    with pytest.raises(HandoffError, match="checkpoint verification"):
        run(runner, manifest)

    assert backend.snapshot() == original
    assert not backend.commands
    assert [(r.phase, r.status) for r in runner.journal.read()] == [("checkpoint", "intent")]
    with pytest.raises(HandoffError, match="unused checkpoint"):
        runner.restore(lambda *_: pytest.fail("Cannot reconcile an unverified checkpoint"))


@pytest.mark.parametrize("committed", [False, True])
def test_interrupted_restore_requires_reconciliation(tmp_path, monkeypatch, committed):
    runner, backend, manifest = prepare(tmp_path)
    original = backend.snapshot()
    run(runner, manifest)
    imported = backend.snapshot()
    restore = backend.restore

    def interrupt(checkpoint, expected):
        if committed:
            restore(checkpoint, expected)
        raise RuntimeError(SECRET)

    monkeypatch.setattr(backend, "restore", interrupt)
    with pytest.raises(HandoffError, match="restoration requires reconciliation"):
        runner.restore(lambda *_: None)

    assert backend.snapshot() == (original if committed else imported)
    assert (runner.journal.read()[-1].phase, runner.journal.read()[-1].status) == (
        "restore",
        "intent",
    )
    with pytest.raises(HandoffError, match="unused checkpoint"):
        runner.restore(lambda *_: pytest.fail("Cannot retry an interrupted restoration"))


@pytest.mark.skipif(
    not shutil.which("age") or not shutil.which("age-keygen"), reason="requires age"
)
def test_real_age_checkpoint_is_private_and_round_trips(tmp_path):
    identity = tmp_path / "identity"
    subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
    recipient = subprocess.check_output(["age-keygen", "-y", str(identity)], text=True).strip()
    journal = Journal(tmp_path / "receipts")
    checkpoint = AgeCheckpoint(journal.directory, recipient, identity)
    original = json.dumps(fixture_state()).encode()
    checkpoint.save(original)
    path = journal.directory / "checkpoint.age"
    assert path.stat().st_mode & 0o777 == 0o600
    assert SECRET.encode() not in path.read_bytes()
    assert checkpoint.load() == original
    with pytest.raises(HandoffError, match="retain"):
        checkpoint.save(original)


@pytest.mark.skipif(not shutil.which("terraform"), reason="requires Terraform CLI")
def test_disposable_backend_requests_actual_terraform_lock_and_checks_generation(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    state_path = workspace / "shared.tfstate"
    legacy = workspace / "legacy"
    community = workspace / "community"
    for root in (legacy, community):
        root.mkdir()
        (root / "main.tf").write_text(
            f'terraform {{\n backend "local" {{ path = "{state_path}" }}\n}}\n'
            'resource "terraform_data" "fixture" { input = "test" }\n'
        )
        subprocess.run(
            ["terraform", "init", "-input=false"], cwd=root, check=True, capture_output=True
        )
    subprocess.run(
        ["terraform", "apply", "-input=false", "-auto-approve"],
        cwd=legacy,
        check=True,
        capture_output=True,
        umask=0o077,
    )
    entry = ManifestEntry("terraform_data.fixture", "terraform_data.fixture", "unused", "fixture")
    with DisposableLocalBackend(
        workspace=workspace, state_path=state_path, legacy_root=legacy, community_root=community
    ) as backend:
        original = backend.snapshot()
        with subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import fcntl, sys; f=open(sys.argv[1],'r+b');"
                "fcntl.lockf(f,fcntl.LOCK_EX); print('locked',flush=True); sys.stdin.read()",
                str(state_path),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as holder:
            try:
                assert holder.stdout.readline() == b"locked\n"
                with pytest.raises(HandoffError, match="Locked Terraform"):
                    backend.execute("remove", entry, original.generation)
                assert backend.snapshot().generation == original.generation
            finally:
                holder.stdin.close()
        removed = backend.execute("remove", entry, original.generation)
        assert removed.generation.serial == original.generation.serial + 1
        assert not list(workspace.rglob("*.backup"))
        assert backend.restore(original, removed.generation).content == original.content

        # A state-only test adds a cached legacy data binding. Removing it
        # must require neither the old provider binary nor a controller read.
        source = original.state()
        lookup = next(r for r in fixture_state()["resources"] if r["mode"] == "data")
        sibling = copy.deepcopy(lookup["instances"][0])
        sibling["index_key"] = "other-0"
        lookup["instances"].append(sibling)
        source["resources"].append(lookup)
        state_path.write_text(json.dumps(source))
        lookup_generation = backend.snapshot().generation
        client = ManifestEntry(
            CLIENT,
            TARGET_CLIENT,
            "dns-registration:aa:bb:cc:dd:ee:ff",
            "default",
            "aa:bb:cc:dd:ee:ff",
        )
        retired = backend.execute("remove-lookup", client, lookup_generation)
        assert retired.generation.serial == lookup_generation.serial + 1
        remaining = retired.state()["resources"]
        assert any(item["type"] == "terraform_data" for item in remaining)
        remaining_lookup = next(item for item in remaining if item["mode"] == "data")
        assert [item["index_key"] for item in remaining_lookup["instances"]] == ["other-0"]
