from dataclasses import replace
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from ClipAI.core.managed_update_commands import InstallManagedCommand
from ClipAI.core.managed_update import FailureCode, ManagedUpdateFailure, launch_attempt_id, transaction_id
from ClipAI.core.update_ports import CandidateEnvironment
from ClipAI.platform.managed_installer import FilesystemManagedInstaller
from ClipAI.platform.managed_release_builder import ManagedReleaseBuilder, OpenSshManifestSigner
from ClipAI.platform.update_signature import Ed25519ManifestVerifier, canonical_json_bytes
from ClipAI.platform.managed_install import ManagedInstallLayout
from ClipAI.services.managed_current_launch import ManagedCurrentLaunchCoordinator
from ClipAI.platform.managed_update_fs import read_json
from ClipAI.platform.managed_update_mutex import ManagedInstallationAdmission, admit_installation


class _Signer:
    def sign(self, manifest: bytes) -> bytes:
        return b"synthetic:" + manifest[:16]


class _Verifier:
    def verify(self, manifest_path, signature_path, *, key_id):
        return None


class _Builder:
    def __init__(self, install_root: Path) -> None:
        self.install_root = install_root
        self.requests = []

    def build(self, request):
        self.requests.append(request)
        assert not (self.install_root / "install-state.json").exists()
        assert not (self.install_root / "managed-install.json").exists()
        python = request.candidate_root / ".venv" / "Scripts" / "python.exe"
        python.parent.mkdir(parents=True)
        python.write_bytes(b"")
        return CandidateEnvironment(
            request.candidate_root,
            python,
            request.candidate_root / request.entrypoint,
            request.expected_version,
        )


class _FailingBuilder:
    def build(self, request):
        raise RuntimeError("candidate build failed")


class _FailingLauncherBuilder(_Builder):
    def build(self, request):
        if self.requests:
            request.candidate_root.mkdir(parents=True, exist_ok=True)
            raise RuntimeError("launcher build failed")
        return super().build(request)


class _BusyGate:
    def acquire(self):
        return None


class _Lease:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FreeGate:
    def __init__(self, lease: _Lease) -> None:
        self.lease = lease

    def acquire(self):
        return self.lease


def _command(tmp_path: Path, signer=None) -> InstallManagedCommand:
    install_root = (tmp_path / "install").resolve()
    shared_root = (tmp_path / "shared").resolve()
    payload = tmp_path / "payload"
    wheelhouse = tmp_path / "wheelhouse"
    payload.mkdir()
    wheelhouse.mkdir()
    (payload / "main.py").write_text("print('installed')\n", encoding="utf-8")
    (wheelhouse / "clipai.whl").write_bytes(b"wheel")
    lock = tmp_path / "requirements.lock"
    lock.write_text("clipai==2.0\n", encoding="utf-8")
    built = ManagedReleaseBuilder(signer or _Signer()).build(
        payload_root=payload,
        wheelhouse_root=wheelhouse,
        requirements_lock=lock,
        output_path=tmp_path / "external-release.zip",
        app_version="2.0",
        entrypoint="payload/main.py",
        python_requires=">=3.11",
        key_id="release-key",
    )
    base_python = (tmp_path / "base-python.exe").resolve()
    base_python.write_bytes(b"")
    return InstallManagedCommand(
        shared_root=shared_root,
        install_root=install_root,
        transaction_id=transaction_id("tx-install"),
        expected_version="2.0",
        bundle_path=built.bundle_path,
        bundle_size=built.bundle_size,
        bundle_sha256=built.bundle_sha256,
        manifest_sha256=built.manifest_sha256,
        key_id="release-key",
        managed_install_id="managed-1",
        launcher_version="1.0",
        base_python=base_python,
    )


def _keyring(tmp_path: Path) -> Path:
    path = (tmp_path / "bootstrap" / "managed-update-trusted-keys.json").resolve()
    path.parent.mkdir()
    path.write_text('{"trusted":"bootstrap"}\n', encoding="utf-8")
    return path


@pytest.fixture
def signed_install(tmp_path):
    key = tmp_path / "fixture"
    ssh = shutil.which("ssh-keygen")
    subprocess.run([ssh, "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    signer = OpenSshManifestSigner(
        ssh_keygen=ssh, private_key=key, work_root=tmp_path, environment=os.environ,
    )
    command = _command(tmp_path, signer)
    verifier = Ed25519ManifestVerifier(
        trusted_keys={"release-key": key.with_suffix(".pub").read_text(encoding="ascii")},
    )
    candidate = FilesystemManagedInstaller(
        manifest_verifier=verifier, candidate_builder=_Builder(command.install_root),
        trusted_keyring_path=_keyring(tmp_path),
        update_gate_factory=lambda _: _FreeGate(_Lease()),
    ).install(command)
    metadata = candidate.root / ".venv/Lib/site-packages/clipai-2.0.dist-info/METADATA"
    metadata.parent.mkdir(parents=True)
    metadata.write_bytes(b"Name: ClipAI\nVersion: 2.0\n")
    layout = ManagedInstallLayout(
        install_root=command.install_root, shared_root=command.shared_root,
        manifest_verifier=verifier,
    )
    assert layout.prove_current_install() == candidate
    lifecycle = Mock()
    coordinator = ManagedCurrentLaunchCoordinator(
        install=layout, lifecycle=lifecycle,
        transaction_id_factory=lambda: transaction_id("startup-1"),
        launch_attempt_factory=lambda: launch_attempt_id("attempt-1"),
    )
    return candidate.root, layout, lifecycle, coordinator


@pytest.mark.parametrize("source", ["local", "launcher"])
def test_launch_repairs_missing_signed_manifest(signed_install, source):
    root, layout, lifecycle, coordinator = signed_install
    if source == "launcher":
        (root / ".venv/clipai-recovery/install-manifest.json").unlink()
    else:
        (layout.install_root / "launcher/install-manifest.json").unlink()
    before = layout.read_state()
    manifest = root / "install-manifest.json"
    original = manifest.read_bytes()
    manifest.unlink()
    with pytest.raises(ManagedUpdateFailure):
        layout.prove_current_install()
    assert not manifest.exists()
    coordinator.execute()
    assert manifest.read_bytes() == original
    assert layout.read_state() == before
    lifecycle.launch.assert_called_once()
    lifecycle.await_health.assert_called_once()


def test_launch_repairs_damaged_signature_and_json(signed_install):
    root, layout, lifecycle, coordinator = signed_install
    (root / "install-manifest.json.sig").write_bytes(b"invalid")
    coordinator.execute()
    (root / "install-manifest.json").write_bytes(b"{")
    coordinator.execute()
    assert layout.prove_current_install().root == root
    assert lifecycle.launch.call_count == 2


def test_valid_signature_for_other_version_cannot_repair_current(signed_install, tmp_path):
    root, layout, lifecycle, coordinator = signed_install
    manifest = root / "install-manifest.json"
    payload = read_json(manifest)
    payload["app_version"] = "1.0"
    document = canonical_json_bytes(payload)
    signer = OpenSshManifestSigner(
        ssh_keygen=shutil.which("ssh-keygen"), private_key=tmp_path / "fixture",
        work_root=tmp_path, environment=os.environ,
    )
    signature = signer.sign(document)
    for source in (root / ".venv/clipai-recovery", layout.install_root / "launcher"):
        (source / manifest.name).write_bytes(document)
        (source / "install-manifest.json.sig").write_bytes(signature)
    manifest.unlink()
    with pytest.raises(ManagedUpdateFailure):
        coordinator.execute()
    assert not manifest.exists()
    lifecycle.launch.assert_not_called()


def test_interrupted_pair_replacement_is_retried_on_next_launch(signed_install, monkeypatch):
    from ClipAI.platform import managed_install

    root, layout, lifecycle, coordinator = signed_install
    manifest = root / "install-manifest.json"
    manifest.write_bytes(b"broken")
    (root / "install-manifest.json.sig").write_bytes(b"broken")
    write = managed_install.atomic_write_bytes

    def fail_second_write(path, content):
        if path == manifest:
            raise OSError("interrupted")
        write(path, content)

    with monkeypatch.context() as patch:
        patch.setattr(managed_install, "atomic_write_bytes", fail_second_write)
        with pytest.raises(ManagedUpdateFailure):
            coordinator.execute()
    lifecycle.launch.assert_not_called()
    assert manifest.read_bytes() == b"broken"
    coordinator.execute()
    assert layout.prove_current_install().root == root
    lifecycle.launch.assert_called_once()


@pytest.mark.parametrize("fault", ["signatures", "payload", "extra", "metadata", "busy", "interrupted", "stale"])
def test_manifest_repair_refuses_unproven_or_busy_install(signed_install, fault):
    root, layout, lifecycle, coordinator = signed_install
    manifest = root / "install-manifest.json"
    manifest.write_bytes(b"broken")
    before = layout.read_state()
    admission = None
    if fault == "signatures":
        for source in (root / ".venv/clipai-recovery", layout.install_root / "launcher"):
            (source / "install-manifest.json.sig").write_bytes(b"invalid")
    elif fault == "payload":
        (root / "payload/main.py").write_bytes(b"x" * (root / "payload/main.py").stat().st_size)
    elif fault == "extra":
        (root / "payload/unknown.py").write_bytes(b"extra")
    elif fault == "metadata":
        (root / ".venv/Lib/site-packages/clipai-2.0.dist-info/METADATA").unlink()
    elif fault == "busy":
        admission = admit_installation(layout.install_root)
    elif fault == "interrupted":
        pending = layout.shared_root / "managed-update/transactions/tx-pending"
        pending.mkdir()
        (pending / "request.json").touch()
        (pending / "journal.json").touch()
    try:
        with pytest.raises(ManagedUpdateFailure) as error:
            if fault == "stale":
                layout.repair_current_manifest(replace(before, revision=before.revision + 1))
            else:
                coordinator.execute()
        if fault == "busy":
            assert error.value.code == FailureCode.UPDATE_BUSY
    finally:
        if admission:
            admission.close()
    assert manifest.read_bytes() == b"broken"
    assert layout.read_state() == before
    lifecycle.launch.assert_not_called()


def test_initial_installer_publishes_identity_only_after_verified_candidate(tmp_path: Path):
    command = _command(tmp_path)
    builder = _Builder(command.install_root)
    lease = _Lease()
    installer = FilesystemManagedInstaller(
        manifest_verifier=_Verifier(),
        candidate_builder=builder,
        trusted_keyring_path=_keyring(tmp_path),
        update_gate_factory=lambda _install_root: _FreeGate(lease),
    )

    candidate = installer.install(command)

    assert candidate.root == command.install_root / "versions" / "2.0"
    assert candidate.entrypoint.read_text(encoding="utf-8") == "print('installed')\n"
    assert (command.install_root / "launcher" / "payload" / "main.py").is_file()
    assert (command.install_root / "launcher" / "managed-update-trusted-keys.json").read_text(encoding="utf-8") == '{"trusted":"bootstrap"}\n'
    state = read_json(command.install_root / "install-state.json")
    marker = read_json(command.install_root / "managed-install.json")
    assert (state["revision"], state["current_version"], state["previous_version"]) == (0, "2.0", None)
    assert marker["managed_install_id"] == "managed-1"
    assert marker["key_id"] == "release-key"
    admitted = command.shared_root / "managed-update" / "transactions" / "tx-install" / "install-bundle.zip"
    assert admitted.is_file()
    assert command.bundle_path.is_file()
    assert lease.closed is True


def test_initial_installer_removes_partial_version_without_publishing_eligibility(tmp_path: Path):
    command = _command(tmp_path)
    installer = FilesystemManagedInstaller(
        manifest_verifier=_Verifier(),
        candidate_builder=_FailingBuilder(),
        trusted_keyring_path=_keyring(tmp_path),
    )

    with pytest.raises(ManagedUpdateFailure) as failure:
        installer.install(command)

    assert failure.value.code is FailureCode.PREPARE_FAILED
    assert not (command.install_root / "versions" / "2.0").exists()
    assert not (command.install_root / "install-state.json").exists()
    assert not (command.install_root / "managed-install.json").exists()
    assert not (command.install_root / "launcher").exists()


def test_initial_installer_removes_candidate_and_launcher_when_stable_build_fails(tmp_path: Path):
    command = _command(tmp_path)
    installer = FilesystemManagedInstaller(
        manifest_verifier=_Verifier(),
        candidate_builder=_FailingLauncherBuilder(command.install_root),
        trusted_keyring_path=_keyring(tmp_path),
    )

    with pytest.raises(ManagedUpdateFailure) as failure:
        installer.install(command)

    assert failure.value.code is FailureCode.PREPARE_FAILED
    assert not (command.install_root / "versions" / "2.0").exists()
    assert not (command.install_root / "launcher").exists()
    assert not (command.install_root / "install-state.json").exists()
    assert not (command.install_root / "managed-install.json").exists()


def test_initial_installer_fails_busy_before_admitting_the_bundle(tmp_path: Path):
    command = _command(tmp_path)
    installer = FilesystemManagedInstaller(
        manifest_verifier=_Verifier(),
        candidate_builder=_Builder(command.install_root),
        trusted_keyring_path=_keyring(tmp_path),
        update_gate_factory=lambda _install_root: _BusyGate(),
    )

    with pytest.raises(ManagedUpdateFailure) as failure:
        installer.install(command)

    assert failure.value.code is FailureCode.UPDATE_BUSY
    assert not (
        command.shared_root
        / "managed-update"
        / "transactions"
        / "tx-install"
        / "install-bundle.zip"
    ).exists()
    assert not command.install_root.exists()


def test_existing_target_is_rechecked_after_admission_and_preserved(tmp_path: Path):
    command = _command(tmp_path)
    lease = _Lease()
    builder = _Builder(command.install_root)
    class RacingGate:
        def acquire(self):
            command.install_root.mkdir()
            (command.install_root / "managed-install.json").write_text("other operation", encoding="utf-8")
            return lease
    installer = FilesystemManagedInstaller(manifest_verifier=_Verifier(), candidate_builder=builder,
        trusted_keyring_path=_keyring(tmp_path), update_gate_factory=lambda _root: RacingGate())
    with pytest.raises(ManagedUpdateFailure):
        installer.install(command)
    assert builder.requests == []
    assert (command.install_root / "managed-install.json").read_text() == "other operation"
    assert lease.closed


def test_closed_admission_cannot_start_writes(tmp_path: Path):
    command = _command(tmp_path)
    admission = ManagedInstallationAdmission(command.install_root, _Lease())
    installer = FilesystemManagedInstaller(manifest_verifier=_Verifier(), candidate_builder=_Builder(command.install_root),
                                          trusted_keyring_path=_keyring(tmp_path))
    work = installer.open_install(command, admission)
    admission.close()
    with pytest.raises(ManagedUpdateFailure):
        work.prepare()
    assert not command.install_root.exists()
    assert not command.shared_root.exists()


def test_failed_launcher_preparation_cannot_be_committed(tmp_path: Path):
    command = _command(tmp_path)
    admission = ManagedInstallationAdmission(command.install_root, _Lease())
    installer = FilesystemManagedInstaller(manifest_verifier=_Verifier(),
        candidate_builder=_FailingLauncherBuilder(command.install_root), trusted_keyring_path=_keyring(tmp_path))
    work = installer.open_install(command, admission)
    try:
        with pytest.raises(RuntimeError, match="launcher"):
            work.prepare()
        with pytest.raises(RuntimeError, match="not prepared"):
            work.commit()
        assert not (command.install_root / "managed-install.json").exists()
        work.cleanup()
    finally:
        admission.close()
