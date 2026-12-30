"""Verify the production Wasabi adapter without any remote requests."""

import copy
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "main"))

from unifi_migration_handoff import HandoffError
from unifi_migration_inventory import ManifestEntry
from unifi_migration_wasabi import WasabiBackend

KEY = "portainer-docker-compose/terraform.tfstate"
ENDPOINT = "https://s3.wasabisys.com"
MAC = "aa:bb:cc:dd:ee:ff"
SOURCE = 'module.unifi_dns[0].unifi_user.device["dev-0"]'
CLIENT = ManifestEntry(
    SOURCE, SOURCE.replace("unifi_user", "unifi_client"), f"dns-registration:{MAC}", "default", MAC
)


def encode(value):
    return json.dumps(value).encode()


def state():
    return {
        "version": 4,
        "serial": 88,
        "lineage": "state-lineage",
        "outputs": {"secret": "fixture-only"},
        "resources": [
            {
                "module": "module.unifi_dns[0]",
                "mode": mode,
                "type": "unifi_user",
                "name": "device",
                "provider": 'provider["registry.terraform.io/filipowm/unifi"]',
                "instances": [
                    {
                        "index_key": "dev-0",
                        "attributes": {"mac": MAC, "site": "default", "id": binding_id},
                    }
                ],
            }
            for mode, binding_id in (("managed", "old-id"), ("data", "canonical-id"))
        ],
    }


def normalized():
    proposed = state()
    proposed["serial"] += 1
    for resource in proposed["resources"]:
        attributes = resource["instances"][0]["attributes"]
        attributes.update(id="canonical-id", dns_registration_only=True)
    return proposed


class SimulatedWasabi:
    def __init__(self):
        self.objects = {KEY: encode(state())}
        self.calls = []
        self.native_serial_delta = 1
        self.refuse_state_put = False

    @staticmethod
    def etag(content):
        return '"' + hashlib.md5(content, usedforsecurity=False).hexdigest() + '"'

    def run(self, argv, env, *, cwd=None):
        self.calls.append(argv[:])
        if argv == ["aws", "--version"]:
            return subprocess.CompletedProcess(argv, 0, b"aws-cli/2.32.14 fixture", b"")
        if argv == ["terraform", "version", "-json"]:
            return subprocess.CompletedProcess(
                argv, 0, encode({"terraform_version": "1.13.5"}), b""
            )
        if argv[0] == "terraform":
            obj = json.loads(self.objects[KEY])
            obj["serial"] += self.native_serial_delta
            self.objects[KEY] = encode(obj)
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        assert argv[0] == "aws"
        operation = argv[argv.index("s3api") + 1]
        if operation == "get-bucket-versioning":
            return subprocess.CompletedProcess(argv, 0, b"{}", b"")
        key = argv[argv.index("--key") + 1]
        value = self.objects.get(key)
        if operation == "put-object":
            body = Path(argv[argv.index("--body") + 1]).read_bytes()
            if "--if-none-match" in argv:
                assert argv[argv.index("--if-none-match") + 1] == "*"
                refused = value is not None
            else:
                assert operation == "put-object"
                refused = (
                    value is None
                    or argv[argv.index("--if-match") + 1] != self.etag(value)
                    or self.refuse_state_put
                )
            if refused:
                stderr = (
                    b"An error occurred (PreconditionFailed) when calling the PutObject operation"
                )
                return subprocess.CompletedProcess(argv, 255, b"", stderr)
            self.objects[key] = body
            return subprocess.CompletedProcess(argv, 0, encode({"ETag": self.etag(body)}), b"")
        if value is None:
            return subprocess.CompletedProcess(
                argv, 255, b"", b"An error occurred (404) when calling the HeadObject operation"
            )
        if operation == "get-object":
            path = Path(argv[-1])
            path.touch(mode=0o600)
            path.write_bytes(value)
        if operation == "delete-object":
            assert argv[argv.index("--if-match") + 1] == self.etag(value)
            del self.objects[key]
        return subprocess.CompletedProcess(
            argv,
            0,
            encode({"ETag": self.etag(value), "ContentLength": len(value), "Metadata": {}}),
            b"",
        )


@pytest.fixture
def backend_and_service(tmp_path, monkeypatch):
    workspace = tmp_path / "private"
    workspace.mkdir(mode=0o700)
    roots = (workspace / "legacy", workspace / "community")
    for root in roots:
        metadata = root / ".terraform"
        metadata.mkdir(parents=True)
        (metadata / "terraform.tfstate").write_bytes(
            encode(
                {
                    "backend": {
                        "type": "s3",
                        "config": {
                            "bucket": "terraform-statefiles",
                            "key": KEY,
                            "region": "us-east-1",
                            "endpoints": {"s3": ENDPOINT},
                            "use_lockfile": True,
                        },
                    }
                }
            )
        )
    backend = WasabiBackend(
        workspace=workspace,
        legacy_root=roots[0],
        community_root=roots[1],
        expires_at=time.time() + 600,
        aws="aws",
        terraform="terraform",
        environment={"AWS_ACCESS_KEY_ID": "fixture", "AWS_SECRET_ACCESS_KEY": "fixture"},
    )
    service = SimulatedWasabi()
    monkeypatch.setattr(backend, "_run", service.run)
    return backend, service


def test_exact_normalized_payload_and_restore_use_conditional_locks(backend_and_service):
    backend, service = backend_and_service
    with backend:
        original = backend.snapshot()
        assert original.generation.serial == 88
        assert original.generation.token.endswith(original.checksum)
        new = backend.normalize(content=encode(normalized()), expected=original.generation)
        assert new.generation.serial == 89
        assert new.content == service.objects[KEY]
        restored = backend.restore(original, new.generation)
        assert restored == original
        assert service.objects == {KEY: original.content}
    mutations = [call for call in service.calls if "put-object" in call or "delete-object" in call]
    assert len(mutations) == 6
    for acquire, write, release in (mutations[:3], mutations[3:]):
        assert "--if-none-match" in acquire and KEY + ".tflock" in acquire
        assert "--if-match" in write and KEY in write
        assert "--if-match" in release and KEY + ".tflock" in release


def test_normalization_refuses_unrelated_state_change_before_lock(backend_and_service):
    backend, service = backend_and_service
    with backend:
        original = backend.snapshot()
        proposed = normalized()
        proposed["outputs"]["secret"] = "outside the normalization"
        with pytest.raises(HandoffError, match="unapproved state fields"):
            backend.normalize(content=encode(proposed), expected=original.generation)
        assert not any("put-object" in call for call in service.calls)


def test_stale_state_write_leaves_owned_lock_and_original_state(backend_and_service):
    backend, service = backend_and_service
    with backend:
        original = backend.snapshot()
        service.refuse_state_put = True
        with pytest.raises(HandoffError, match="response did not verify"):
            backend.normalize(content=encode(normalized()), expected=original.generation)
        assert service.objects[KEY] == original.content
        assert KEY + ".tflock" in service.objects
        assert not any("delete-object" in call for call in service.calls)
        with pytest.raises(HandoffError, match="requires reconciliation"):
            backend.snapshot()


@pytest.mark.parametrize("phase", ["remove", "remove-lookup", "import"])
def test_every_native_command_locks_and_observes_actual_serial(backend_and_service, phase):
    backend, service = backend_and_service
    with backend:
        previous = backend.snapshot()
        service.native_serial_delta = 2  # Adapter reports the backend's actual generation.
        result = backend.execute(phase, CLIENT, previous.generation)
        assert result.generation.serial == 90
    command = [call for call in service.calls if call[0] == "terraform"][-1]
    assert "-lock=true" in command and "-lock-timeout=0s" in command
    assert not any(arg.startswith("-state") for arg in command)
    if phase == "import":
        assert command[1] == "import" and "-backup=/dev/null" not in command
        assert command[-2:] == [CLIENT.target_address, CLIENT.import_id]
    else:
        assert command[1:3] == ["state", "rm"]
        assert command[-1] == (
            CLIENT.source_address.replace("unifi_user.device", "data.unifi_user.device")
            if phase == "remove-lookup"
            else CLIENT.source_address
        )


def test_observed_successor_conflict_is_not_retried(backend_and_service):
    backend, service = backend_and_service
    with backend:
        previous = backend.snapshot()
        changed = copy.deepcopy(previous.state())
        changed["serial"] += 1
        service.objects[KEY] = encode(changed)
        with pytest.raises(HandoffError, match="changed before the command"):
            backend.execute("remove", CLIENT, previous.generation)
        assert [call for call in service.calls if call[0] == "terraform"] == [
            ["terraform", "version", "-json"]
        ]


def test_expired_writer_freeze_stops_state_mutation(backend_and_service):
    backend, service = backend_and_service
    with backend:
        previous = backend.snapshot()
        backend.expires_at = time.time() - 1
        with pytest.raises(HandoffError, match="freeze window expired"):
            backend.normalize(content=encode(normalized()), expected=previous.generation)
        assert not any("put-object" in call for call in service.calls)
