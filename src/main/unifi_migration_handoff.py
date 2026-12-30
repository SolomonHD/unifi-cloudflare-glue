"""State-only ownership transfer for guarded UniFi imports."""

import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, Protocol

if __package__:
    from .unifi_migration_inventory import (
        ManifestEntry,
        StateInventory,
        UniFiBinding,
        VerifiedClientAlias,
        build_manifest,
        inspect_state,
    )
else:
    from unifi_migration_inventory import (  # type: ignore[no-redef,import-not-found]
        ManifestEntry,
        StateInventory,
        UniFiBinding,
        VerifiedClientAlias,
        build_manifest,
        inspect_state,
    )


class HandoffError(RuntimeError):
    """A bounded diagnostic safe to report without state or provider output."""


@dataclass(frozen=True)
class Generation:
    lineage: str
    serial: int
    token: str

    def __post_init__(self) -> None:
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self.lineage)
            or type(self.serial) is not int
            or self.serial < 0
            or not re.fullmatch(r"[A-Za-z0-9_+=-]{1,256}", self.token)
        ):
            raise HandoffError("Invalid state generation metadata")


@dataclass(frozen=True)
class Snapshot:
    generation: Generation
    content: bytes = field(repr=False)

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.content).hexdigest()

    def state(self) -> dict:
        try:
            state = json.loads(self.content)
            if not isinstance(state, dict):
                raise ValueError
            if (state["lineage"], state["serial"]) != (
                self.generation.lineage,
                self.generation.serial,
            ):
                raise ValueError
            return state
        except (KeyError, TypeError, ValueError):
            raise HandoffError("State does not match its recorded generation") from None


StateCommand = Literal["remove", "remove-lookup", "import"]
Phase = Literal["checkpoint", "remove", "remove-lookup", "import", "restore"]

_LOOKUP_ADDRESS = re.compile(
    r'(?:module\.unifi_dns\[0\]\.)?data\.unifi_user\.device\["[a-zA-Z0-9_.:-]{1,512}"\]'
)
_MANAGED_ADDRESS = re.compile(
    r'(?:module\.unifi_dns\[0\]\.)?unifi_[a-z_.]+\["[a-zA-Z0-9_.:-]{1,512}"\]'
)


def _command_address(phase: StateCommand, entry: ManifestEntry) -> str:
    if phase == "import":
        return entry.target_address
    if phase == "remove":
        return entry.source_address
    address = entry.source_address.replace("unifi_user.device", "data.unifi_user.device", 1)
    if entry.mac is None or not _LOOKUP_ADDRESS.fullmatch(address):
        raise HandoffError("Legacy lookup removal requires a paired managed client")
    return address


@dataclass(frozen=True)
class Receipt:
    phase: Phase
    status: Literal["intent", "complete"]
    generation: Generation
    time_ns: int
    address: str | None = None
    checksum: str | None = None

    def __post_init__(self) -> None:
        address_pattern = _LOOKUP_ADDRESS if self.phase == "remove-lookup" else _MANAGED_ADDRESS
        if (
            self.phase not in ("checkpoint", "remove", "remove-lookup", "import", "restore")
            or self.status not in ("intent", "complete")
            or type(self.time_ns) is not int
            or self.time_ns < 1
            or (self.address is None) != (self.phase in ("checkpoint", "restore"))
            or (self.address is not None and address_pattern.fullmatch(self.address) is None)
            or (self.checksum is not None)
            != (self.phase in ("checkpoint", "restore") and self.status == "complete")
            or (self.checksum is not None and not re.fullmatch(r"[0-9a-f]{64}", self.checksum))
        ):
            raise HandoffError("Handoff receipt metadata requires reconciliation")


class Backend(Protocol):
    """A qualified backend owns writer exclusion and each command's actual lock."""

    def assert_exclusive(self) -> None:
        """Verify continuous maintenance ownership and single state ownership."""

    def snapshot(self) -> Snapshot:
        """Read exact bytes paired with an authoritative version token."""

    def execute(self, phase: StateCommand, entry: ManifestEntry, expected: Generation) -> Snapshot:
        """Recheck generation, run a locked state command, and read the result."""

    def restore(self, checkpoint: Snapshot, expected: Generation) -> Snapshot:
        """Restore exact bytes using a qualified lock and generation precondition."""


class Checkpoint(Protocol):
    def save(self, content: bytes) -> None: ...
    def load(self) -> bytes: ...


def _private_directory(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or path.absolute() != path.resolve()
    ):
        raise HandoffError("Expected a private workspace owned by the maintenance operator")


def _private_file(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or info.st_nlink != 1
        or path.absolute() != path.resolve()
    ):
        raise HandoffError("Expected a private regular file owned by the maintenance operator")


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Journal:
    """A durable record of command boundaries and incomplete effects."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory.absolute()
        self.directory.mkdir(mode=0o700, exist_ok=True)
        _private_directory(self.directory)
        self._path = self.directory / "receipts.jsonl"

    def read(self) -> tuple[Receipt, ...]:
        try:
            _private_file(self._path)
        except FileNotFoundError:
            return ()
        try:
            content = self._path.read_text(encoding="utf-8")
            if not content.endswith("\n"):
                raise ValueError
            receipts = []
            for line in content.splitlines():
                record = json.loads(line)
                record["generation"] = Generation(**record["generation"])
                receipts.append(Receipt(**record))
            return tuple(receipts)
        except (KeyError, OSError, TypeError, ValueError):
            raise HandoffError("Handoff receipts require reconciliation") from None

    def append(self, receipt: Receipt) -> None:
        if self._path.exists():
            _private_file(self._path)
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW
        try:
            with os.fdopen(os.open(self._path, flags, 0o600), "a", encoding="utf-8") as stream:
                stream.write(json.dumps(asdict(receipt), sort_keys=True) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            _sync_directory(self.directory)
        except OSError:
            raise HandoffError("Unable to persist a handoff receipt") from None


class AgeCheckpoint:
    """An exact encrypted checkpoint. Plaintext only passes through age pipes."""

    def __init__(
        self, directory: Path, recipient: str, identity: Path, *, age: str = "age"
    ) -> None:
        if not re.fullmatch(r"age1[0-9a-z]{58}", recipient):
            raise HandoffError("Expected an age X25519 recipient")
        self._directory = directory.absolute()
        self._path = self._directory / "checkpoint.age"
        self._recipient = recipient
        self._identity = identity.absolute()
        self._age = age
        _private_directory(self._directory)
        _private_file(self._identity)
        if self._identity == self._path:
            raise HandoffError("Checkpoint identity and artifact must use different files")

    def _run(self, args: tuple[str, ...], content: bytes) -> bytes:
        try:
            result = subprocess.run(
                [self._age, *args],
                input=content,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=30,
            )
            return result.stdout
        except (OSError, subprocess.SubprocessError):
            raise HandoffError("Checkpoint encryption or verification failed") from None

    def save(self, content: bytes) -> None:
        ciphertext = self._run(("--encrypt", "--recipient", self._recipient), content)
        if not ciphertext.startswith(b"age-encryption.org/v1\n"):
            raise HandoffError("Checkpoint has an unexpected encryption format")
        try:
            with os.fdopen(
                os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600),
                "wb",
            ) as stream:
                stream.write(ciphertext)
                stream.flush()
                os.fsync(stream.fileno())
            _sync_directory(self._directory)
        except OSError:
            raise HandoffError("Unable to retain an encrypted checkpoint") from None

    def load(self) -> bytes:
        try:
            _private_file(self._path)
            _private_file(self._identity)
            return self._run(
                ("--decrypt", "--identity", str(self._identity)), self._path.read_bytes()
            )
        except OSError:
            raise HandoffError("Checkpoint is unavailable") from None


def _inventory(snapshot: Snapshot) -> StateInventory:
    try:
        return inspect_state(snapshot.state())
    except Exception:
        raise HandoffError("Unable to validate reviewed state inventory") from None


class Handoff:
    def __init__(
        self,
        backend: Backend,
        journal: Journal,
        checkpoint: Checkpoint,
        *,
        preflight: Callable[[ManifestEntry], VerifiedClientAlias | None],
    ) -> None:
        self.backend = backend
        self.journal = journal
        self.checkpoint = checkpoint
        self.preflight = preflight

    def _receipt(
        self,
        phase: Phase,
        status: Literal["intent", "complete"],
        generation: Generation,
        *,
        address: str | None = None,
        checksum: str | None = None,
    ) -> None:
        self.journal.append(Receipt(phase, status, generation, time.time_ns(), address, checksum))

    def _verify_generation(self, expected: Generation) -> None:
        self.backend.assert_exclusive()
        if self.backend.snapshot().generation != expected:
            raise HandoffError("State generation changed outside the recorded handoff")

    def _check_target(self, entry: ManifestEntry, alias: VerifiedClientAlias | None) -> None:
        try:
            proof = self.preflight(entry)
        except Exception:
            raise HandoffError(
                f"Controller, site, or existing-object preflight failed for {entry.target_address}"
            ) from None
        if proof != alias:
            raise HandoffError(
                f"Reviewed client alias preflight changed for {entry.target_address}"
            )

    def _execute(
        self,
        phase: StateCommand,
        entry: ManifestEntry,
        expected: Generation,
        alias: VerifiedClientAlias | None,
    ) -> Snapshot:
        self._check_target(entry, alias)
        self._verify_generation(expected)
        address = _command_address(phase, entry)
        self._receipt(phase, "intent", expected, address=address)
        try:
            snapshot = self.backend.execute(phase, entry, expected)
        except Exception:
            raise HandoffError("State command requires reconciliation before any retry") from None
        if (
            snapshot.generation.lineage != expected.lineage
            or snapshot.generation.serial != expected.serial + 1
            or snapshot.generation.token == expected.token
        ):
            raise HandoffError("State command produced an unexpected successor generation")
        self._verify_generation(snapshot.generation)
        return snapshot

    @staticmethod
    def _check_transition(
        before: StateInventory,
        after: StateInventory,
        phase: StateCommand,
        entry: ManifestEntry,
        source: StateInventory,
        alias: VerifiedClientAlias | None,
    ) -> None:
        if before.cloudflare != after.cloudflare:
            raise HandoffError("Cloudflare identity or functional state changed during handoff")
        if before.auxiliary_addresses != after.auxiliary_addresses:
            raise HandoffError("An unrelated state address changed during handoff")
        expected_objects = {obj.address: obj for obj in before.unifi_objects}
        actual_objects = {obj.address: obj for obj in after.unifi_objects}
        if phase != "import":
            if expected_objects.pop(_command_address(phase, entry), None) is None:
                raise HandoffError("Authorized UniFi state address is missing before removal")
        else:
            imported = actual_objects.pop(entry.target_address, None)
            original = next(
                obj for obj in source.unifi_objects if obj.address == entry.source_address
            )
            expected_id = alias.canonical_id if alias is not None else original.object_id
            if (
                imported is None
                or imported.provider.removeprefix("registry.terraform.io/")
                != "ubiquiti-community/unifi"
                or (imported.object_id, imported.site, imported.mac)
                != (expected_id, original.site, original.mac)
                or imported.dns != original.dns
            ):
                raise HandoffError("Imported state does not match the authorized object")
        if expected_objects.keys() != actual_objects.keys():
            raise HandoffError("State command changed unexpected UniFi bindings")
        for address, original in expected_objects.items():
            current = actual_objects[address]
            if (current.provider, current.object_id, current.site, current.mac, current.dns) != (
                original.provider,
                original.object_id,
                original.site,
                original.mac,
                original.dns,
            ):
                raise HandoffError("An unrelated UniFi object changed identity during handoff")
            if _LOOKUP_ADDRESS.fullmatch(address) and current.ip != original.ip:
                raise HandoffError("A legacy lookup changed outside its retirement phase")

    @staticmethod
    def _review_aliases(
        entries: tuple[ManifestEntry, ...],
        bindings: Mapping[str, UniFiBinding],
        reviewed: tuple[VerifiedClientAlias, ...],
    ) -> dict[str, VerifiedClientAlias]:
        pending: dict[str, VerifiedClientAlias] = {}
        origins = set()
        for alias in reviewed:
            if not isinstance(alias, VerifiedClientAlias) or alias.mac in pending:
                raise HandoffError("Reviewed client aliases are invalid or duplicate")
            pending[alias.mac] = alias
            origins.add((alias.controller, alias.site, alias.site_id))
        if len(origins) > 1:
            raise HandoffError("Reviewed client aliases span different controller sites")

        legacy_ids = {
            bindings[entry.source_address].object_id: entry.mac
            for entry in entries
            if entry.mac is not None
        }
        lookup_ids = set()
        accepted = {}
        for entry in entries:
            if entry.mac is None:
                continue
            client = bindings[entry.source_address]
            lookup = bindings[_command_address("remove-lookup", entry)]
            if (lookup.provider, lookup.site, lookup.mac) != (
                client.provider,
                client.site,
                client.mac,
            ):
                raise HandoffError("Legacy client lookup does not match its managed client")
            if (
                lookup.object_id in lookup_ids
                or legacy_ids.get(lookup.object_id, entry.mac) != entry.mac
            ):
                raise HandoffError("Legacy client lookup identity is shared across clients")
            lookup_ids.add(lookup.object_id)

            if lookup.object_id != client.object_id:
                matched_alias = pending.pop(entry.mac, None)
                if matched_alias is None or (
                    matched_alias.site,
                    matched_alias.legacy_managed_id,
                    matched_alias.canonical_id,
                ) != (
                    client.site,
                    client.object_id,
                    lookup.object_id,
                ):
                    raise HandoffError(
                        "Legacy client lookup differs without its exact reviewed alias"
                    )
                accepted[entry.source_address] = matched_alias

        if pending:
            raise HandoffError("Reviewed aliases contain an unneeded or unrelated client")
        return accepted

    def run(
        self,
        entries: tuple[ManifestEntry, ...],
        *,
        expected_targets: Mapping[str, str],
        controller_site: str,
        verified_client_aliases: tuple[VerifiedClientAlias, ...] = (),
    ) -> Generation:
        self.backend.assert_exclusive()
        if self.journal.read():
            raise HandoffError("Existing handoff receipts require reconciliation")
        original = self.backend.snapshot()
        source = _inventory(original)
        try:
            expected = build_manifest(
                original.state(), expected_targets, controller_site=controller_site
            )
        except Exception:
            raise HandoffError("State inventory does not match the approved deployment") from None
        if not entries or entries != expected:
            raise HandoffError("Manifest does not exactly match the reviewed source snapshot")
        bindings = {binding.address: binding for binding in source.unifi_objects}
        aliases = self._review_aliases(entries, bindings, verified_client_aliases)
        for entry in entries:
            self._check_target(entry, aliases.get(entry.source_address))
        self._verify_generation(original.generation)
        self._receipt("checkpoint", "intent", original.generation)
        self.checkpoint.save(original.content)
        if hashlib.sha256(self.checkpoint.load()).hexdigest() != original.checksum:
            raise HandoffError("Encrypted checkpoint verification failed")
        self._verify_generation(original.generation)
        self._receipt("checkpoint", "complete", original.generation, checksum=original.checksum)
        generation = original.generation
        inventory = source
        phases: tuple[StateCommand, ...] = ("remove", "remove-lookup", "import")
        for phase in phases:
            for entry in entries:
                if phase == "remove-lookup" and entry.mac is None:
                    continue
                alias = aliases.get(entry.source_address)
                snapshot = self._execute(phase, entry, generation, alias)
                current = _inventory(snapshot)
                self._check_transition(inventory, current, phase, entry, source, alias)
                generation = snapshot.generation
                inventory = current
                self._receipt(phase, "complete", generation, address=_command_address(phase, entry))
        return generation

    def restore(self, reconcile: Callable[[tuple[Receipt, ...], Generation], None]) -> Generation:
        """Restore only the last verified generation after external reconciliation."""
        self.backend.assert_exclusive()
        receipts = self.journal.read()
        recorded, expected = self._recovery_boundary(receipts)
        self._verify_generation(expected)
        try:
            reconcile(receipts, expected)
        except Exception:
            raise HandoffError("Prior process or remote effects require reconciliation") from None
        checkpoint = Snapshot(recorded.generation, self.checkpoint.load())
        if recorded.checksum != checkpoint.checksum:
            raise HandoffError("Checkpoint checksum does not match the receipt")
        checkpoint.state()
        self._verify_generation(expected)
        self._receipt("restore", "intent", expected)
        try:
            restored = self.backend.restore(checkpoint, expected)
        except Exception:
            raise HandoffError("State restoration requires reconciliation") from None
        if restored.checksum != checkpoint.checksum:
            raise HandoffError("Restored state does not match the checkpoint")
        self._verify_generation(restored.generation)
        self._receipt("restore", "complete", restored.generation, checksum=restored.checksum)
        return restored.generation

    @staticmethod
    def _recovery_boundary(receipts: tuple[Receipt, ...]) -> tuple[Receipt, Generation]:
        if len(receipts) < 2 or any(r.phase == "restore" for r in receipts):
            raise HandoffError("No verified and unused checkpoint is available")
        initial, recorded, *later = receipts
        if (
            (initial.phase, initial.status) != ("checkpoint", "intent")
            or (recorded.phase, recorded.status) != ("checkpoint", "complete")
            or initial.generation != recorded.generation
        ):
            raise HandoffError("Checkpoint receipt sequence requires reconciliation")
        boundary = recorded.generation
        for index in range(0, len(later), 2):
            intent = later[index]
            if (
                intent.phase == "checkpoint"
                or intent.status != "intent"
                or intent.generation != boundary
            ):
                raise HandoffError("Handoff receipt sequence requires reconciliation")
            if index + 1 < len(later):
                complete = later[index + 1]
                if (
                    complete.status != "complete"
                    or (complete.phase, complete.address) != (intent.phase, intent.address)
                    or complete.generation.lineage != boundary.lineage
                    or complete.generation.serial != boundary.serial + 1
                    or complete.generation.token == boundary.token
                ):
                    raise HandoffError("Handoff result sequence requires reconciliation")
                boundary = complete.generation
        return recorded, boundary


class DisposableLocalBackend:
    """Two initialized Terraform roots sharing one private disposable state."""

    def __init__(
        self,
        *,
        workspace: Path,
        state_path: Path,
        legacy_root: Path,
        community_root: Path,
        terraform: str = "terraform",
        environment: Mapping[str, str] | None = None,
        timeout: float = 120,
    ) -> None:
        self.workspace = workspace.absolute()
        self.state_path = state_path.absolute()
        self.roots = {"remove": legacy_root.absolute(), "import": community_root.absolute()}
        self.terraform = terraform
        self.timeout = timeout
        env = os.environ if environment is None else environment
        self.environment = {
            key: value
            for key, value in env.items()
            if not key.startswith(("TF_LOG", "TF_CLI_ARGS"))
            and key not in ("TF_DATA_DIR", "TF_WORKSPACE", "TF_REATTACH_PROVIDERS")
        }
        self.environment.update(TF_IN_AUTOMATION="1", TF_INPUT="0", TF_WORKSPACE="default")
        self._lock: int | None = None
        _private_directory(self.workspace)
        if (
            any(
                path.absolute() != path.resolve() or not path.is_relative_to(self.workspace)
                for path in (self.state_path, *self.roots.values())
            )
            or len(set(self.roots.values())) != 2
        ):
            raise HandoffError(
                "Expected distinct Terraform roots and one state inside the workspace"
            )

    def __enter__(self) -> "DisposableLocalBackend":
        fd = os.open(
            self.workspace / ".handoff-maintenance",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._lock = fd
            self.assert_exclusive()
            return self
        except Exception:
            self._lock = None
            os.close(fd)
            raise HandoffError(
                "Disposable workspace lacks verified maintenance ownership"
            ) from None

    def __exit__(self, *_: object) -> None:
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None

    def assert_exclusive(self) -> None:
        if self._lock is None:
            raise HandoffError("Maintenance ownership is required")
        _private_directory(self.workspace)
        _private_file(self.state_path)
        lock_path = self.workspace / ".handoff-maintenance"
        _private_file(lock_path)
        if not os.path.samestat(os.fstat(self._lock), lock_path.stat()):
            raise HandoffError("Maintenance lock identity changed")
        for root in self.roots.values():
            try:
                if root.resolve() != root:
                    raise ValueError
                metadata = root / ".terraform" / "terraform.tfstate"
                if metadata.resolve() != metadata:
                    raise ValueError
                backend = json.loads(metadata.read_bytes())["backend"]
                config = backend["config"]
                if (
                    backend["type"] != "local"
                    or config["path"] != str(self.state_path)
                    or config.get("workspace_dir")
                ):
                    raise ValueError
            except (KeyError, OSError, TypeError, ValueError):
                raise HandoffError(
                    "Terraform roots do not share the qualified local state"
                ) from None

    def snapshot(self) -> Snapshot:
        self.assert_exclusive()
        try:
            content = self.state_path.read_bytes()
            state = json.loads(content)
            return Snapshot(
                Generation(state["lineage"], state["serial"], hashlib.sha256(content).hexdigest()),
                content,
            )
        except (KeyError, OSError, TypeError, ValueError):
            raise HandoffError("Unable to read an authoritative local generation") from None

    def execute(self, phase: StateCommand, entry: ManifestEntry, expected: Generation) -> Snapshot:
        if self.snapshot().generation != expected:
            raise HandoffError("Local generation changed before the state command")
        lock_options = ["-lock=true", "-lock-timeout=0s", "-backup=/dev/null"]
        address = _command_address(phase, entry)
        if phase != "import":
            args = ["state", "rm", *lock_options, address]
            root = self.roots["remove"]
        else:
            args = [
                "import",
                *lock_options,
                "-input=false",
                "-no-color",
                address,
                entry.import_id,
            ]
            root = self.roots["import"]
        try:
            subprocess.run(
                [self.terraform, *args],
                cwd=root,
                env=self.environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=self.timeout,
                check=True,
                umask=0o077,
            )
        except (OSError, subprocess.SubprocessError):
            raise HandoffError(
                "Locked Terraform state command did not produce a verified result"
            ) from None
        return self.snapshot()

    def restore(self, checkpoint: Snapshot, expected: Generation) -> Snapshot:
        self.assert_exclusive()
        try:
            with self.state_path.open("r+b") as state:
                fcntl.lockf(state, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # Reading through another descriptor could release this process's POSIX lock.
                current_checksum = hashlib.sha256(state.read()).hexdigest()
                if current_checksum != expected.token or not os.path.samestat(
                    os.fstat(state.fileno()), self.state_path.stat()
                ):
                    raise HandoffError("Local generation changed before restoration")
                fd, temporary = tempfile.mkstemp(dir=self.state_path.parent)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(checkpoint.content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, self.state_path)
                    _sync_directory(self.state_path.parent)
                finally:
                    Path(temporary).unlink(missing_ok=True)
        except OSError:
            raise HandoffError("Unable to restore under the native local-state lock") from None
        return self.snapshot()
