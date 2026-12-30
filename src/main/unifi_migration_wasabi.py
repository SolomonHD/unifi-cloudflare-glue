"""Locked state-only migration on the qualified Wasabi S3 backend."""

from __future__ import annotations

import datetime
import fcntl
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import tempfile
import time
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

if __package__:
    from .unifi_migration_handoff import (
        Generation,
        HandoffError,
        Snapshot,
        StateCommand,
        _command_address,
        _private_directory,
        _private_file,
        _sync_directory,
    )
    from .unifi_migration_inventory import InventoryError, ManifestEntry, parse_manifest
else:
    from unifi_migration_handoff import (  # type: ignore[no-redef,import-not-found]
        Generation,
        HandoffError,
        Snapshot,
        StateCommand,
        _command_address,
        _private_directory,
        _private_file,
        _sync_directory,
    )
    from unifi_migration_inventory import (  # type: ignore[no-redef,import-not-found]
        InventoryError,
        ManifestEntry,
        parse_manifest,
    )

_ENDPOINT = "https://s3.wasabisys.com"
_BUCKET = "terraform-statefiles"
_REGION = "us-east-1"
_KEY = "portainer-docker-compose/terraform.tfstate"
_TEST_KEY = re.compile(r"unifi-migration-qual/[a-f0-9]{32}/terraform\.tfstate")
_ETAG = re.compile(r'"([0-9a-f]{32}(?:-[1-9][0-9]*)?)"')
_TERRAFORM = "1.13.5"
_AWS_VERSION = b"aws-cli/2.32.14 "
_MAX_STATE = 32 * 1024 * 1024
_ABSENT = {b"404", b"NoSuchKey", b"NotFound"}
_PRECONDITION = {b"412", b"PreconditionFailed"}
_CREDENTIALS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")


@dataclass(frozen=True)
class _Object:
    etag: str
    content: bytes = field(repr=False)
    metadata: dict[str, Any] = field(repr=False)


class WasabiBackend:
    """Use the operator's time-bounded writer freeze plus the exact-key Terraform lock.

    The local flock covers cooperating invocations sharing the maintenance directory.
    It does not stop remote tools. The operator must exclude every other state writer
    for the entire declared window, including gaps between Terraform commands.
    """

    def __init__(
        self,
        *,
        workspace: Path,
        legacy_root: Path,
        community_root: Path,
        expires_at: float,
        aws: str,
        terraform: str,
        environment: Mapping[str, str],
        timeout: float = 90,
        bucket: str = _BUCKET,
        key: str = _KEY,
        endpoint: str = _ENDPOINT,
        region: str = _REGION,
        maintenance_directory: Path | None = None,
    ) -> None:
        if (bucket, endpoint, region) != (_BUCKET, _ENDPOINT, _REGION) or (
            key != _KEY and not _TEST_KEY.fullmatch(key)
        ):
            raise HandoffError("Wasabi state is outside the qualified key scope")
        remaining = expires_at - time.time()
        if not math.isfinite(remaining) or not 0 < remaining <= 7200:
            raise HandoffError("Expected an active operator writer freeze of at most two hours")
        if not math.isfinite(timeout) or not 0 < timeout <= 120:
            raise HandoffError("Invalid Wasabi command timeout")
        self.workspace = workspace.absolute()
        self.maintenance_directory = (
            self.workspace if maintenance_directory is None else maintenance_directory.absolute()
        )
        self.roots = {"legacy": legacy_root.absolute(), "community": community_root.absolute()}
        self.expires_at = expires_at
        self._monotonic_deadline = time.monotonic() + remaining
        self.timeout = timeout
        self.key = key
        self.bucket = bucket
        self.endpoint = endpoint
        self.region = region
        self.lock_key = key + ".tflock"
        self.terraform = terraform
        self.aws = aws
        self._flock: int | None = None
        self._poisoned = False
        self._maintenance_lock = self.maintenance_directory / (
            ".wasabi-maintenance-"
            + hashlib.sha256(f"{endpoint}/{bucket}/{key}".encode()).hexdigest()
        )
        _private_directory(self.workspace)
        _private_directory(self.maintenance_directory)
        if len(set(self.roots.values())) != 2 or any(
            path.resolve() != path or not path.is_relative_to(self.workspace)
            for path in self.roots.values()
        ):
            raise HandoffError("Expected distinct Terraform roots inside the private workspace")

        self.aws_environment = {
            **{
                name: environment[name]
                for name in ("PATH", "HOME", *_CREDENTIALS)
                if name in environment
            },
            "AWS_CONFIG_FILE": os.devnull,
            "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_PAGER": "",
            "AWS_CLI_AUTO_PROMPT": "off",
            "AWS_MAX_ATTEMPTS": "1",
            "AWS_RETRY_MODE": "standard",
            "AWS_REQUEST_CHECKSUM_CALCULATION": "when_required",
            "AWS_RESPONSE_CHECKSUM_VALIDATION": "when_required",
        }
        if any(not self.aws_environment.get(name) for name in _CREDENTIALS[:2]):
            raise HandoffError("Expected explicitly injected Wasabi credentials")
        self.terraform_environment = {
            name: value
            for name, value in environment.items()
            if not name.startswith(("AWS_", "TF_LOG", "TF_CLI_ARGS"))
            and name not in ("TF_DATA_DIR", "TF_WORKSPACE", "TF_REATTACH_PROVIDERS")
        }
        self.terraform_environment.update(self.aws_environment)
        self.terraform_environment.update(
            TF_WORKSPACE="default", TF_INPUT="0", TF_IN_AUTOMATION="1"
        )
        self._s3_command = [
            aws,
            "--no-cli-pager",
            "--output",
            "json",
            "--endpoint-url",
            endpoint,
            "--region",
            region,
            "s3api",
        ]

    def _remaining(self) -> float:
        remaining = min(self.expires_at - time.time(), self._monotonic_deadline - time.monotonic())
        if remaining <= 0:
            raise HandoffError("The operator writer-freeze window expired")
        return remaining

    def __enter__(self) -> "WasabiBackend":
        if self._flock is not None:
            raise HandoffError("Wasabi maintenance ownership was already entered")
        fd = os.open(self._maintenance_lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._flock = fd
            self.assert_exclusive()
            versions = self._run([self.terraform, "version", "-json"], self.terraform_environment)
            if self._json_output(versions).get("terraform_version") != _TERRAFORM:
                raise HandoffError("Wasabi handoff requires the qualified Terraform 1.13.5")
            aws_version = self._run([self.aws, "--version"], self.aws_environment)
            if aws_version.returncode or not aws_version.stdout.startswith(_AWS_VERSION):
                raise HandoffError("Wasabi handoff requires the qualified AWS CLI 2.32.14")
            if self._json_output(self._s3("get-bucket-versioning")).get("Status") is not None:
                raise HandoffError("Wasabi bucket versioning differs from the qualified contract")
            if self._head(self.lock_key) is not None:
                raise HandoffError("An existing Terraform state lock must be reconciled")
            return self
        except BaseException:
            self._flock = None
            os.close(fd)
            raise

    def __exit__(self, *_: object) -> None:
        if self._flock is not None:
            os.close(self._flock)
            self._flock = None

    def assert_exclusive(self) -> None:
        self._remaining()
        if self._flock is None or self._poisoned:
            raise HandoffError("Wasabi maintenance ownership requires reconciliation")
        try:
            _private_directory(self.workspace)
            _private_directory(self.maintenance_directory)
            _private_file(self._maintenance_lock)
            if not os.path.samestat(os.fstat(self._flock), self._maintenance_lock.stat()):
                raise HandoffError("Wasabi maintenance lock identity changed")
            for root in self.roots.values():
                self._verify_root(root)
        except OSError:
            raise HandoffError("Wasabi maintenance paths could not be verified") from None

    def _verify_root(self, root: Path) -> None:
        try:
            metadata = root / ".terraform" / "terraform.tfstate"
            if root.resolve() != root or metadata.resolve() != metadata:
                raise ValueError
            backend = json.loads(metadata.read_bytes())["backend"]
            config = backend["config"]
            endpoints = config.get("endpoints") or {}
            endpoint = endpoints.get("s3") or config.get("endpoint")
            if (
                backend["type"] != "s3"
                or config.get("bucket") != self.bucket
                or config.get("key") != self.key
                or config.get("region") != self.region
                or endpoint != self.endpoint
                or config.get("endpoint") not in (None, "", self.endpoint)
                or config.get("use_lockfile") is not True
                or config.get("dynamodb_table")
                or config.get("assume_role")
                or config.get("assume_role_with_web_identity")
                or config.get("profile")
                or config.get("insecure") is True
                or config.get("custom_ca_bundle")
                or config.get("kms_key_id")
                or config.get("sse_customer_key")
            ):
                raise ValueError
            for field_name, variable in zip(
                ("access_key", "secret_key", "token"), _CREDENTIALS, strict=True
            ):
                if config.get(field_name) and config[field_name] != self.aws_environment.get(
                    variable
                ):
                    raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError, OSError):
            raise HandoffError(
                "Terraform root differs from the approved locked Wasabi backend"
            ) from None

    def _run(
        self,
        argv: list[str],
        env: dict[str, str],
        *,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        try:
            return subprocess.run(
                argv,
                env=env,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                umask=0o077,
                timeout=min(self._remaining(), self.timeout),
            )
        except (OSError, subprocess.SubprocessError):
            raise HandoffError("Wasabi operation outcome requires reconciliation") from None

    def _s3(self, operation: str, *args: str) -> subprocess.CompletedProcess[bytes]:
        return self._run(
            [*self._s3_command, operation, "--bucket", self.bucket, *args],
            self.aws_environment,
        )

    @staticmethod
    def _error(result: subprocess.CompletedProcess[bytes]) -> bytes:
        match = re.search(rb"An error occurred \(([A-Za-z0-9]+)\) when calling", result.stderr)
        return match[1] if match else b""

    @staticmethod
    def _json_output(result: subprocess.CompletedProcess[bytes]) -> dict[str, Any]:
        try:
            if result.returncode:
                raise ValueError
            value: Any = json.loads(result.stdout or b"{}")
            if not isinstance(value, dict):
                raise ValueError
            return value
        except ValueError:
            raise HandoffError("Wasabi response did not verify the requested operation") from None

    @staticmethod
    def _etag(metadata: dict[str, Any]) -> str:
        tag = metadata.get("ETag")
        if (
            metadata.get("VersionId") not in (None, "null")
            or not isinstance(tag, str)
            or not _ETAG.fullmatch(tag)
        ):
            raise HandoffError("Wasabi object does not have a qualified unversioned ETag")
        return tag

    def _head(self, key: str) -> str | None:
        result = self._s3("head-object", "--key", key)
        if result.returncode and self._error(result) in _ABSENT:
            return None
        return self._etag(self._json_output(result))

    def _get(self, key: str) -> _Object:
        # State is at most a few MiB. Use a private tmpfs file because the pinned
        # AWS CLI expects a seekable output file and also returns GET metadata.
        with tempfile.TemporaryDirectory(prefix="unifi-wasabi-", dir="/dev/shm") as directory:
            path = Path(directory) / "object"
            metadata = self._json_output(self._s3("get-object", "--key", key, str(path)))
            _private_file(path)
            length = path.stat().st_size
            if length < 1 or length > _MAX_STATE or length != metadata.get("ContentLength"):
                raise HandoffError("Wasabi object length did not match its GET response")
            content = path.read_bytes()
        etag = self._etag(metadata)
        if self._head(key) != etag:
            raise HandoffError("Wasabi object changed during its generation read")
        return _Object(etag, content, metadata)

    @staticmethod
    def _snapshot(remote: _Object) -> Snapshot:
        try:
            state = json.loads(remote.content)
            if state["version"] != 4:
                raise ValueError
            digest = hashlib.sha256(remote.content).hexdigest()
            generation = Generation(
                state["lineage"], state["serial"], f"{remote.etag[1:-1]}_{digest}"
            )
        except (KeyError, TypeError, ValueError):
            raise HandoffError("Wasabi state generation has an unexpected format") from None
        return Snapshot(generation, remote.content)

    def snapshot(self) -> Snapshot:
        self.assert_exclusive()
        result = self._snapshot(self._get(self.key))
        self.assert_exclusive()
        return result

    def execute(self, phase: StateCommand, entry: ManifestEntry, expected: Generation) -> Snapshot:
        if phase not in ("remove", "remove-lookup", "import"):
            raise HandoffError("Unsupported Wasabi handoff command")
        try:
            if parse_manifest([asdict(entry)]) != (entry,) or not entry.source_address.startswith(
                "module.unifi_dns[0]."
            ):
                raise ValueError
        except (TypeError, InventoryError, ValueError):
            raise HandoffError(
                "State command is outside the reviewed UniFi manifest scope"
            ) from None
        if self.snapshot().generation != expected or self._head(self.lock_key) is not None:
            raise HandoffError("Wasabi generation or native state lock changed before the command")
        address = _command_address(phase, entry)
        lock = ["-lock=true", "-lock-timeout=0s"]
        if phase == "import":
            args = ["import", *lock, "-input=false", "-no-color", address, entry.import_id]
            root = self.roots["community"]
        else:
            args = ["state", "rm", *lock, "-backup=/dev/null", address]
            root = self.roots["legacy"]
        self.assert_exclusive()
        result = self._run([self.terraform, *args], self.terraform_environment, cwd=root)
        if result.returncode or self._head(self.lock_key) is not None:
            raise HandoffError(
                "Native Terraform state change or lock release requires reconciliation"
            )
        return self.snapshot()

    def _put(
        self,
        key: str,
        body: bytes,
        *conditions: str,
    ) -> subprocess.CompletedProcess[bytes]:
        with tempfile.TemporaryDirectory(prefix="unifi-wasabi-", dir="/dev/shm") as directory:
            path = Path(directory) / "object"
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(body)
            return self._s3("put-object", "--key", key, "--body", str(path), *conditions)

    def _record_lock(self, phase: str, lock_id: str) -> None:
        path = self.workspace / "wasabi-native-locks.jsonl"
        if path.exists():
            _private_file(path)
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as stream:
            stream.write(
                json.dumps({"phase": phase, "lock_id": lock_id, "time_ns": time.time_ns()}) + "\n"
            )
            stream.flush()
            os.fsync(stream.fileno())
        _sync_directory(self.workspace)

    def _write_locked(self, content: bytes, expected: Generation, *, operation: str) -> Snapshot:
        if self.snapshot().generation != expected:
            raise HandoffError("Wasabi generation changed before the conditional operation")
        lock_id = str(uuid.uuid4())
        lock_body = json.dumps(
            {
                "ID": lock_id,
                "Operation": operation,
                "Info": "UniFi state-only migration",
                "Who": "unifi-wasabi-handoff",
                "Version": _TERRAFORM,
                "Created": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "Path": f"{self.bucket}/{self.key}",
            },
            separators=(",", ":"),
        ).encode()
        self._record_lock("acquire-intent", lock_id)
        self._poisoned = True
        acquired = self._put(self.lock_key, lock_body, "--if-none-match", "*")
        if acquired.returncode and self._error(acquired) in _PRECONDITION:
            self._record_lock("contended", lock_id)
            raise HandoffError("Another writer holds the native Wasabi state lock")
        lock_etag = self._etag(self._json_output(acquired))
        current_lock = self._get(self.lock_key)
        if current_lock.content != lock_body or current_lock.etag != lock_etag:
            raise HandoffError("Native Wasabi lock ownership requires reconciliation")
        self._record_lock("acquired", lock_id)
        current = self._get(self.key)
        if self._snapshot(current).generation != expected:
            raise HandoffError("Wasabi generation changed under the owned native lock")

        content_type = current.metadata.get("ContentType") or "application/json"
        options = ["--content-type", content_type]
        if current.metadata.get("ServerSideEncryption") == "AES256":
            options += ["--server-side-encryption", "AES256"]
        if (
            current.metadata.get("Metadata")
            or current.metadata.get("ServerSideEncryption") not in (None, "AES256")
            or content_type not in ("application/json", "application/octet-stream")
            or any(
                current.metadata.get(name)
                for name in (
                    "ContentEncoding",
                    "SSECustomerAlgorithm",
                    "ObjectLockMode",
                    "ObjectLockLegalHoldStatus",
                )
            )
        ):
            raise HandoffError("Wasabi state storage metadata requires reconciliation")
        if self._get(self.lock_key) != current_lock:
            raise HandoffError("Wasabi lock changed before the conditional state write")
        self._record_lock("write-intent", lock_id)
        written = self._put(self.key, content, "--if-match", current.etag, *options)
        new_etag = self._etag(self._json_output(written))
        latest = self._get(self.key)
        if latest.etag != new_etag or latest.content != content:
            raise HandoffError("Conditional Wasabi state readback did not match exact bytes")
        snapshot = self._snapshot(latest)
        if self._get(self.lock_key) != current_lock:
            raise HandoffError("Wasabi native lock changed before release")
        self._record_lock("release-intent", lock_id)
        removed = self._s3("delete-object", "--key", self.lock_key, "--if-match", lock_etag)
        if removed.returncode or self._head(self.lock_key) is not None:
            raise HandoffError("Native Wasabi state lock release requires reconciliation")
        self._record_lock("released", lock_id)
        self._poisoned = False
        if self.snapshot().generation != snapshot.generation:
            self._poisoned = True
            raise HandoffError("Wasabi generation changed after native lock release")
        return snapshot

    def normalize(self, *, content: bytes, expected: Generation) -> Snapshot:
        """Publish an already reviewed, checkpointed single-successor legacy state."""
        digest = hashlib.sha256(content).hexdigest()
        proposed = Snapshot(
            Generation(expected.lineage, expected.serial + 1, digest), content
        ).state()
        current = self.snapshot()
        if current.generation != expected:
            raise HandoffError("Wasabi generation changed before legacy normalization")
        self._verify_normalization(current.state(), proposed)
        return self._write_locked(content, expected, operation="UniFiLegacyNormalization")

    @staticmethod
    def _verify_normalization(original: dict, proposed: dict) -> None:
        # original is a fresh parse. Modify it in memory to express only the
        # permitted delta, then compare the entire state, including private fields.
        try:
            by_mode: dict[str, dict[str, dict[str, Any]]] = {"managed": {}, "data": {}}
            for resource in original["resources"]:
                if (
                    resource.get("module") != "module.unifi_dns[0]"
                    or resource["type"] != "unifi_user"
                    or resource["name"] != "device"
                ):
                    continue
                if resource["provider"] != 'provider["registry.terraform.io/filipowm/unifi"]':
                    raise ValueError
                bindings = by_mode[resource["mode"]]
                for instance in resource["instances"]:
                    key = instance["index_key"]
                    if not isinstance(key, str) or key in bindings:
                        raise ValueError
                    bindings[key] = instance["attributes"]
            managed, cached = by_mode["managed"], by_mode["data"]
            if not managed or managed.keys() != cached.keys():
                raise ValueError
            changed = False
            for key, old in managed.items():
                lookup = cached[key]
                if (old["mac"], old["site"]) != (lookup["mac"], lookup["site"]):
                    raise ValueError
                canonical = lookup["id"]
                if not isinstance(canonical, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", canonical):
                    raise ValueError
                changed |= (
                    old["id"] != canonical
                    or old.get("dns_registration_only") is not True
                    or lookup.get("dns_registration_only") is not True
                )
                old["id"] = canonical
                old["dns_registration_only"] = True
                lookup["dns_registration_only"] = True
            original["serial"] += 1
            if not changed or json.dumps(original, sort_keys=True) != json.dumps(
                proposed, sort_keys=True
            ):
                raise ValueError
        except (KeyError, AttributeError, TypeError, ValueError):
            raise HandoffError(
                "Proposed legacy normalization changes unapproved state fields"
            ) from None

    def restore(self, checkpoint: Snapshot, expected: Generation) -> Snapshot:
        checkpoint.state()
        if checkpoint.generation.lineage != expected.lineage or (
            checkpoint.generation.token.rsplit("_", 1)[-1] != checkpoint.checksum
        ):
            raise HandoffError("Wasabi restore checkpoint identity is invalid")
        return self._write_locked(checkpoint.content, expected, operation="UniFiStateRestore")
