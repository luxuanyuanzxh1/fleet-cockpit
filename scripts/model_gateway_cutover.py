"""Transfer the existing loopback gateway without duplicating its private state."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
PORT = 3425
COCKPIT = "local.dual-mac-fleet-cockpit"
LABEL = "local.dual-mac-fleet-gateway-3425"
LEGACY_LABEL = "com.yetone.magpie"
APP = Path("/Applications/Magpie.app")
CLIENTS = ("codex", "claude", "hermes", "workbuddy", "gemini")
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class CutoverError(RuntimeError):
    pass


def command(args, *, check=True, timeout=15):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CutoverError(f"{Path(args[0]).name} 无法执行或超时") from exc
    if check and result.returncode:
        raise CutoverError(f"{Path(args[0]).name} 返回 {result.returncode}")
    return result


def get_json(port, path, timeout=5):
    with HTTP.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
        data = json.load(response)
    if not isinstance(data, dict):
        raise CutoverError(f"{path} 的回执格式无效")
    return data


def snapshot():
    routes = {}
    for client, path in [("all", "/v1/models"), *((x, f"/agent/{x}/v1/models") for x in CLIENTS)]:
        data = get_json(PORT, path).get("data")
        if not isinstance(data, list) or any(not isinstance(r, dict) or not isinstance(r.get("id"), str) for r in data):
            raise CutoverError(f"{client} 模型目录无法核对")
        routes[client] = frozenset(r["id"] for r in data)
    quota = get_json(PORT, "/v1/magpie/quotas?kept=1").get("data")
    trace = get_json(PORT, "/v1/magpie/trace").get("routes")
    if not routes["all"] or not isinstance(quota, list) or not all(isinstance(r, dict) for r in quota) or not isinstance(trace, list):
        raise CutoverError("模型目录、配额或请求追踪无法核对")
    return routes, frozenset(str(row.get("provider") or "") for row in quota)


def busy():
    data = get_json(PORT, "/v1/magpie/concurrency")
    active, waiting = data.get("active"), data.get("waiting")
    if not isinstance(active, list) or type(waiting) is not int or waiting < 0:
        raise CutoverError("无法核实在途与排队请求")
    return len(active), waiting


def socket_pids(port, state):
    result = command(["/usr/sbin/lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:" + state], check=False)
    if result.returncode not in (0, 1) or result.stderr:
        raise CutoverError(f"无法核实 {port} 端口的进程")
    return set(result.stdout.split())


def wait_for(predicate, message, timeout=30):
    deadline = time.monotonic() + timeout
    while True:
        try:
            if predicate():
                return
        except (OSError, ValueError):
            pass
        if time.monotonic() >= deadline:
            raise CutoverError(message)
        time.sleep(0.25)


class Cutover:
    def __init__(self, home, binary, app=APP):
        self.binary = binary.resolve()
        self.app = app
        self.old_executable = (app / "Contents/MacOS/magpie").resolve()
        self.legacy = home / ".config/magpie"
        self.config_home = home / ".config/fleet-cockpit"
        self.managed = self.config_home / "magpie"
        self.marker = self.config_home / "model-gateway.active"
        self.plist = home / "Library/LaunchAgents" / (LABEL + ".plist")
        self.legacy_plist = self.plist.with_name(LEGACY_LABEL + ".plist")
        self.saved_legacy_plist = self.config_home / self.legacy_plist.name
        self.legacy_job_loaded = self.config_home / "legacy-launch-item-was-loaded"
        self.gui = f"gui/{os.getuid()}"

    def owner(self):
        pids = socket_pids(PORT, "LISTEN")
        if not pids:
            return None
        if len(pids) != 1:
            raise CutoverError("3425 由多个进程监听")
        process = command(["/bin/ps", "-p", pids.pop(), "-o", "comm="], check=False)
        if process.returncode:
            raise CutoverError("3425 的监听进程正在变化")
        path = Path(process.stdout.strip()).resolve()
        for known in (self.binary, self.old_executable):
            try:
                if path.samefile(known):
                    return known
            except OSError:
                continue
        return path

    def ready(self):
        for executable in (self.binary, self.app):
            command(["/usr/bin/codesign", "--verify", "--strict", str(executable)])
        with (self.app / "Contents/Info.plist").open("rb") as handle:
            version = plistlib.load(handle).get("CFBundleShortVersionString")
        if version != self.binary.with_name("VERSION").read_text().strip():
            raise CutoverError("原 App 版本与已验收的候选版本不同")
        if self.owner() != self.old_executable:
            raise CutoverError("3425 当前由另一进程监听")
        if not self.legacy.is_dir() or self.legacy.is_symlink():
            raise CutoverError("原配置目录缺失或是链接，无法原子迁移")
        if any(p.exists() or p.is_symlink() for p in (
            self.managed, self.marker, self.plist, self.saved_legacy_plist, self.legacy_job_loaded,
        )):
            raise CutoverError("发现已有独立配置或启动项，需要核对当前接管状态")
        if self.config_home.is_symlink() or self.legacy.stat().st_dev != self.config_home.parent.stat().st_dev:
            raise CutoverError("配置不在同一磁盘，无法在原地迁移")
        if self.legacy_plist.exists():
            with self.legacy_plist.open("rb") as handle:
                if self.legacy_plist.is_symlink() or plistlib.load(handle).get("Label") != LEGACY_LABEL:
                    raise CutoverError("无法核实原网关的开机启动项")

    def wait_idle(self, seconds):
        deadline = time.monotonic() + seconds
        consecutive = 0
        while True:
            active, waiting = busy()
            auxiliary = len(socket_pids(21003, "ESTABLISHED"))
            if active == waiting == auxiliary == 0:
                consecutive += 1
                if consecutive == 3:
                    return
            else:
                consecutive = 0
            if time.monotonic() >= deadline:
                raise CutoverError(f"仍有 {active} 路在途、{waiting} 路排队、{auxiliary} 个备用端口连接，或尚未观测到稳定空闲")
            time.sleep(1)

    def launch_definition(self):
        return {
            "Label": LABEL,
            "ProgramArguments": [str(self.binary), "serve"],
            "EnvironmentVariables": {
                "MAGPIE_ADDR": f"127.0.0.1:{PORT}",
                "XDG_CONFIG_HOME": str(self.config_home),
                "MAGPIE_NO_INSTALL": "1",
                "MAGPIE_NO_STATS": "1",
            },
            "RunAtLoad": True, "KeepAlive": True, "ExitTimeOut": 60,
            "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null",
        }

    def restart_cockpit(self, directory):
        target = f"{self.gui}/{COCKPIT}"
        if command(["/bin/launchctl", "print", target], check=False).returncode != 0:
            if socket_pids(20002, "LISTEN"):
                raise CutoverError("20002 由其他程序监听，无法确认中控台重载")
            return
        if socket_pids(21003, "ESTABLISHED"):
            raise CutoverError("备用端口仍在使用，无法重载中控台")
        command(["/bin/launchctl", "kickstart", "-k", target])
        wait_for(lambda: get_json(20002, "/api/magpie", timeout=20).get("db_path") == str(directory),
                 "中控台没有确认新配置目录", 45)

    def write_launch_definition(self):
        with tempfile.NamedTemporaryFile(mode="wb", dir=self.plist.parent) as stage:
            plistlib.dump(self.launch_definition(), stage)
            stage.flush()
            os.link(stage.name, self.plist)

    def detach_legacy_job(self):
        if not self.legacy_plist.is_file():
            return
        target = f"{self.gui}/{LEGACY_LABEL}"
        if command(["/bin/launchctl", "print", target], check=False).returncode == 0:
            self.legacy_job_loaded.touch(exist_ok=False)
        self.legacy_plist.rename(self.saved_legacy_plist)
        if self.legacy_job_loaded.is_file():
            command(["/bin/launchctl", "bootout", target])

    def restore_legacy_job(self):
        if self.saved_legacy_plist.is_file():
            if self.legacy_plist.exists():
                raise CutoverError("原启动项已被其他程序重新创建，保留两份文件")
            self.saved_legacy_plist.rename(self.legacy_plist)
        if self.legacy_job_loaded.is_file():
            target = f"{self.gui}/{LEGACY_LABEL}"
            if command(["/bin/launchctl", "print", target], check=False).returncode != 0:
                command(["/bin/launchctl", "bootstrap", self.gui, str(self.legacy_plist)])
            self.legacy_job_loaded.unlink()

    def compare(self, before):
        actual, quota = snapshot()
        wanted, known_quota = before
        return actual == wanted and known_quota <= quota

    def install(self, seconds):
        self.ready()
        before = snapshot()
        self.wait_idle(seconds)
        if self.owner() != self.old_executable or busy() != (0, 0):
            raise CutoverError("监听者或请求状态刚刚发生变化")
        cockpit_changed = False
        try:
            command(["/usr/bin/osascript", "-e", 'tell application id "com.yetone.magpie" to quit'])
            wait_for(lambda: self.owner() is None, "原网关未释放端口", 15)
            self.detach_legacy_job()
            self.legacy.rename(self.managed)
            self.write_launch_definition()
            command(["/bin/launchctl", "bootstrap", self.gui, str(self.plist)])
            wait_for(lambda: self.owner() == self.binary and self.compare(before),
                     "新网关未通过模型目录和配额对照", 35)
            self.marker.touch(exist_ok=False)
            cockpit_changed = True
            self.restart_cockpit(self.managed)
        except (OSError, ValueError, CutoverError, KeyboardInterrupt) as exc:
            detail = str(exc) if isinstance(exc, CutoverError) else type(exc).__name__
            try:
                self.restore(cockpit_changed=cockpit_changed)
            except (OSError, ValueError, CutoverError) as recovery:
                reason = str(recovery) if isinstance(recovery, CutoverError) else type(recovery).__name__
                raise CutoverError(f"接管失败且回退未确认。{detail}。{reason}") from recovery
            raise CutoverError(f"接管未通过，已恢复原网关。{detail}") from exc
        return {name: len(rows) for name, rows in before[0].items()}

    def restore(self, *, cockpit_changed):
        owner = self.owner()
        if owner not in (None, self.binary, self.old_executable):
            raise CutoverError("3425 被另一程序占用，配置已保留")
        if self.plist.is_file():
            with self.plist.open("rb") as handle:
                if plistlib.load(handle) != self.launch_definition():
                    raise CutoverError("启动项与本次生成的配置不同，拒绝覆盖")
            target = f"{self.gui}/{LABEL}"
            if command(["/bin/launchctl", "print", target], check=False).returncode == 0:
                command(["/bin/launchctl", "bootout", target], timeout=70)
            wait_for(lambda: self.owner() in (None, self.old_executable), "新网关仍在排空，配置已保留", 65)
            self.plist.unlink()
        elif owner == self.binary:
            raise CutoverError("新进程的启动项无法核实，配置已保留")
        if self.managed.is_dir():
            if self.legacy.exists() or self.legacy.is_symlink() or self.owner() is not None:
                raise CutoverError("原目录或原进程已出现，两份状态均已保留")
            self.managed.rename(self.legacy)
        self.marker.unlink(missing_ok=True)
        self.restore_legacy_job()
        if self.owner() is None:
            command(["/usr/bin/open", "-g", str(self.app)])
        wait_for(lambda: self.owner() == self.old_executable and bool(snapshot()[0]["all"]),
                 "原网关未返回有效模型目录", 35)
        if cockpit_changed:
            self.restart_cockpit(self.legacy)

    def status(self):
        owner = self.owner()
        active, waiting = busy() if owner in (self.binary, self.old_executable) else (None, None)
        mode = "中控台" if owner == self.binary else "Magpie" if owner == self.old_executable else "待核验"
        return {"网关": mode, "在途": active, "排队": waiting, "独立数据目录": self.managed.is_dir()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("status", "preflight", "cutover", "rollback"), nargs="?", default="status")
    parser.add_argument("--wait", type=int, default=10)
    args = parser.parse_args()
    if args.wait < 0:
        parser.error("--wait must be non-negative")
    home = Path.home()
    transfer = Cutover(home, ROOT / "integrations/model-gateway/fleet-model-gateway")
    try:
        if args.action == "status":
            summary = transfer.status()
        elif args.action == "preflight":
            transfer.ready()
            models, quota = snapshot()
            summary = {**transfer.status(), "目录数量": {k: len(v) for k, v in models.items()}, "配额来源": len(quota)}
        else:
            transfer.config_home.mkdir(mode=0o700, exist_ok=True)
            with (transfer.config_home / "gateway-cutover.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if args.action == "cutover":
                    models = transfer.install(args.wait)
                    summary = {**transfer.status(), "已核对目录": models}
                else:
                    if transfer.owner() == transfer.binary:
                        transfer.wait_idle(args.wait)
                    transfer.restore(cockpit_changed=transfer.marker.is_file())
                    summary = transfer.status()
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except (OSError, ValueError, CutoverError) as exc:
        print(str(exc) if isinstance(exc, CutoverError) else type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
