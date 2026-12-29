"""Test the data-directory ownership and recovery of a model gateway cutover."""
import importlib.util
from pathlib import Path
import plistlib
from types import SimpleNamespace

import pytest


spec = importlib.util.spec_from_file_location(
    "model_gateway_cutover", Path(__file__).resolve().parents[1] / "scripts/model_gateway_cutover.py",
)
assert spec and spec.loader
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


@pytest.fixture
def system(tmp_path, monkeypatch):
    app = tmp_path / "Magpie.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "fixture-version"}))
    job = deploy.Cutover(tmp_path, tmp_path / "fleet-model-gateway", app)
    job.binary.with_name("VERSION").write_text("fixture-version\n")
    job.legacy.mkdir(parents=True)
    job.config_home.mkdir()
    job.plist.parent.mkdir(parents=True)
    receipt = job.legacy / "usage.jsonl"
    receipt.write_text("synthetic receipt\n")
    env = SimpleNamespace(owner=job.old_executable, active=(0, 0), boot_error=False, mismatch=False,
                          legacy_loaded=False,
                          console_restarts=[], operations=[], inode=receipt.stat().st_ino)

    def command(args, **_kwargs):
        name = Path(args[0]).name
        env.operations.append(name if len(args) == 1 else name + " " + args[1])
        if name == "osascript":
            env.owner = None
        elif name == "launchctl" and args[1] == "bootstrap":
            if args[-1] == str(job.legacy_plist):
                env.legacy_loaded = True
                return SimpleNamespace(returncode=0)
            assert job.managed.is_dir() and not job.legacy.exists()
            if env.boot_error:
                raise deploy.CutoverError("fixture bootstrap error")
            env.owner = job.binary
        elif name == "launchctl" and args[1] == "print":
            loaded = env.legacy_loaded if args[-1].endswith(deploy.LEGACY_LABEL) else env.owner == job.binary
            return SimpleNamespace(returncode=0 if loaded else 1)
        elif name == "launchctl" and args[1] == "bootout":
            if args[-1].endswith(deploy.LEGACY_LABEL):
                env.legacy_loaded = False
            else:
                env.owner = None
        elif name == "open":
            assert job.legacy.is_dir() and not job.managed.exists()
            env.owner = job.old_executable
        return SimpleNamespace(returncode=0)

    def wait_for(predicate, message, _timeout=None):
        if not predicate():
            raise deploy.CutoverError(message)

    def snapshot():
        models = [] if env.mismatch and env.owner == job.binary else ["sample/model"]
        return {"all": frozenset(models)}, frozenset({"sample"})

    monkeypatch.setattr(deploy, "command", command)
    monkeypatch.setattr(deploy, "busy", lambda: env.active)
    monkeypatch.setattr(deploy, "socket_pids", lambda *_: set())
    monkeypatch.setattr(deploy, "snapshot", snapshot)
    monkeypatch.setattr(deploy, "wait_for", wait_for)
    monkeypatch.setattr(deploy.time, "sleep", lambda _: None)
    monkeypatch.setattr(job, "owner", lambda: env.owner)
    monkeypatch.setattr(job, "restart_cockpit", env.console_restarts.append)
    return job, env


def test_active_requests_prevent_production_mutation(system):
    job, env = system
    env.active = (2, 1)
    with pytest.raises(deploy.CutoverError, match="2 路在途"):
        job.install(0)
    assert env.owner == job.old_executable
    assert job.legacy.is_dir() and not job.managed.exists() and not job.plist.exists()
    assert all(not op.startswith(("osascript", "launchctl")) for op in env.operations)


def test_verified_cutover_and_rollback_move_the_same_private_state_once(system):
    job, env = system
    assert job.install(2) == {"all": 1}
    assert env.owner == job.binary and job.marker.is_file()
    assert not job.legacy.exists()
    assert (job.managed / "usage.jsonl").stat().st_ino == env.inode
    assert env.console_restarts == [job.managed]
    job.restore(cockpit_changed=True)
    assert env.owner == job.old_executable
    assert (job.legacy / "usage.jsonl").stat().st_ino == env.inode
    assert not job.managed.exists() and not job.plist.exists() and not job.marker.exists()
    assert env.console_restarts == [job.managed, job.legacy]


@pytest.mark.parametrize("fault", ["boot_error", "mismatch"])
def test_failed_candidate_restores_old_listener_and_data(system, fault):
    job, env = system
    setattr(env, fault, True)
    with pytest.raises(deploy.CutoverError, match="已恢复原网关"):
        job.install(2)
    assert env.owner == job.old_executable
    assert (job.legacy / "usage.jsonl").stat().st_ino == env.inode
    assert not job.managed.exists() and not job.plist.exists() and not job.marker.exists()
    assert env.console_restarts == []


def test_externally_changed_launch_item_is_preserved(system):
    job, env = system
    job.plist.write_bytes(plistlib.dumps({"Label": "unrelated"}))
    env.owner = None
    with pytest.raises(deploy.CutoverError, match="启动项"):
        job.restore(cockpit_changed=False)
    assert job.plist.is_file()
    assert (job.legacy / "usage.jsonl").stat().st_ino == env.inode
    assert not env.operations


def test_old_login_item_stays_detached_until_rollback(system):
    job, env = system
    original = plistlib.dumps({"Label": deploy.LEGACY_LABEL, "RunAtLoad": True})
    job.legacy_plist.write_bytes(original)
    inode = job.legacy_plist.stat().st_ino
    env.legacy_loaded = True
    job.install(2)
    assert not job.legacy_plist.exists() and not env.legacy_loaded
    assert job.saved_legacy_plist.stat().st_ino == inode
    job.restore(cockpit_changed=True)
    assert job.legacy_plist.read_bytes() == original and env.legacy_loaded
    assert job.legacy_plist.stat().st_ino == inode
    assert not job.legacy_job_loaded.exists()
