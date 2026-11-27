"""SWOT 控制台独立 OTA 替换与健康检查辅助进程（仅使用 Python 标准库，零项目代码导入）。

由主进程复制至 <data_root>/.ota/runtime_helper.py 后以分离进程启动，
从而在替换 app_root/swot_tool 与 app_root/scripts 时完全不受进程文件锁定影响。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROTECTED_ROOT_NAMES = frozenset({
    "SWOT_data",
    ".git",
    ".venv",
    ".pytest_cache",
    "__pycache__",
    "dist",
})
PROTECTED_PREFIXES = (".venv",)
MANAGED_DIRS = ("swot_tool", "web", "scripts")
MANAGED_ROOT_FILES = ("run.py", "requirements.txt", "README.md", "LICENSE", "test_environment.py")


def _log(log_path: Path, message: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"[{ts}] {message}\n"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line)


def _retry_fs(fn: Any, *, attempts: int = 8, delay: float = 0.3) -> Any:
    last_exc: PermissionError | None = None
    for idx in range(attempts):
        try:
            return fn()
        except PermissionError as exc:
            last_exc = exc
            if idx + 1 < attempts:
                time.sleep(delay)
    assert last_exc is not None
    raise last_exc


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        SYNCHRONIZE = 0x00100000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            if not ok:
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _connect_host(host: str) -> str:
    h = (host or "").strip()
    if h in {"", "0.0.0.0", "::", "[::]"}:
        return "127.0.0.1"
    return h


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((_connect_host(host), int(port)), timeout=0.35):
            return True
    except OSError:
        return False


def _terminate_pid(pid: int) -> None:
    if pid <= 0:
        return
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        PROCESS_TERMINATE = 0x0001
        SYNCHRONIZE = 0x00100000
        handle = kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, int(pid))
        if handle:
            try:
                kernel32.TerminateProcess(handle, 1)
            finally:
                kernel32.CloseHandle(handle)
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


def _wait_old_server_down(
    pid: int, host: str, port: int, timeout: float, log_path: Path
) -> tuple[bool, bool]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        alive = _is_pid_alive(pid)
        listening = _port_open(host, port)
        if not alive and not listening:
            _log(log_path, f"old process pid={pid} exited and port {port} released")
            return False, False
        time.sleep(0.2)
    alive = _is_pid_alive(pid)
    listening = _port_open(host, port)
    _log(
        log_path,
        f"timeout waiting old pid={pid} or port {port} (alive={alive}, port_open={listening})",
    )
    return alive, listening


def _ignore_pycache(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo"))}


def _apply_payload(payload_dir: Path, app_root: Path) -> None:
    if not (payload_dir / "swot_tool" / "__init__.py").is_file():
        raise RuntimeError(f"invalid payload missing swot_tool/__init__.py: {payload_dir}")
    if not (payload_dir / "web" / "index.html").is_file():
        raise RuntimeError(f"invalid payload missing web/index.html: {payload_dir}")

    staged: list[tuple[Path, Path, Path]] = []
    try:
        for dir_name in MANAGED_DIRS:
            src = payload_dir / dir_name
            dst = app_root / dir_name
            if not src.is_dir():
                continue
            stage_new = app_root / f".{dir_name}.ota_new"
            stage_old = app_root / f".{dir_name}.ota_old"
            if stage_new.exists():
                _retry_fs(lambda p=stage_new: shutil.rmtree(p))
            if stage_old.exists():
                _retry_fs(lambda p=stage_old: shutil.rmtree(p))
            shutil.copytree(src, stage_new, ignore=_ignore_pycache)
            staged.append((dst, stage_new, stage_old))
    except Exception:
        for _, stage_new, _ in staged:
            if stage_new.exists():
                shutil.rmtree(stage_new, ignore_errors=True)
        raise

    swapped: list[tuple[Path, Path, bool]] = []
    try:
        for dst, stage_new, stage_old in staged:
            had_old = dst.exists()
            if had_old:
                _retry_fs(lambda p=dst, o=stage_old: os.replace(p, o))
            _retry_fs(lambda n=stage_new, p=dst: os.replace(n, p))
            swapped.append((dst, stage_old, had_old))

        src_regions = payload_dir / "regions"
        dst_regions = app_root / "regions"
        if src_regions.is_dir():
            dst_regions.mkdir(parents=True, exist_ok=True)
            for item in src_regions.iterdir():
                if item.name == "uploads":
                    continue
                target = dst_regions / item.name
                if item.is_dir():
                    if target.exists():
                        _retry_fs(lambda t=target: shutil.rmtree(t))
                    shutil.copytree(item, target, ignore=_ignore_pycache)
                elif item.is_file():
                    _retry_fs(lambda s=item, t=target: shutil.copy2(s, t))

        for file_name in MANAGED_ROOT_FILES:
            if file_name in PROTECTED_ROOT_NAMES or any(file_name.startswith(p) for p in PROTECTED_PREFIXES):
                continue
            src_file = payload_dir / file_name
            dst_file = app_root / file_name
            if src_file.is_file():
                tmp_file = app_root / f".{file_name}.ota_tmp"
                _retry_fs(lambda s=src_file, t=tmp_file: shutil.copy2(s, t))
                _retry_fs(lambda t=tmp_file, d=dst_file: os.replace(t, d))
    except Exception:
        for dst, stage_old, had_old in reversed(swapped):
            if dst.exists():
                try:
                    _retry_fs(lambda p=dst: shutil.rmtree(p))
                except OSError:
                    pass
            if had_old and stage_old.exists():
                try:
                    _retry_fs(lambda o=stage_old, p=dst: os.replace(o, p))
                except OSError:
                    pass
        for _, stage_new, _ in staged:
            if stage_new.exists():
                shutil.rmtree(stage_new, ignore_errors=True)
        raise

    for _, stage_old, _ in staged:
        if stage_old.exists():
            shutil.rmtree(stage_old, ignore_errors=True)


def _write_state(data_root: Path, state_obj: dict[str, Any]) -> None:
    ota_dir = data_root / ".ota"
    ota_dir.mkdir(parents=True, exist_ok=True)
    state_path = ota_dir / "state.json"
    tmp_path = ota_dir / "state.json.tmp"
    tmp_path.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, state_path)


def _spawn_server(server_cmd: list[str], app_root: Path, log_path: Path) -> subprocess.Popen[bytes]:
    kwargs: dict[str, Any] = {
        "cwd": str(app_root),
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        kwargs["creationflags"] = detached | new_group
    else:
        kwargs["start_new_session"] = True

    server_log = log_path.parent / "server.log"
    fh = server_log.open("ab")
    try:
        kwargs["stdout"] = fh
        kwargs["stderr"] = subprocess.STDOUT
        proc = subprocess.Popen(server_cmd, **kwargs)
    finally:
        fh.close()
    return proc


def _probe_health(
    proc: subprocess.Popen[bytes],
    host: str,
    port: int,
    expected_version: str,
    timeout: float,
) -> tuple[bool, str]:
    url = f"http://{_connect_host(host)}:{int(port)}/api/ota/status"
    deadline = time.monotonic() + timeout
    last_reason = "健康检查超时"
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            return False, f"新版本服务进程提前退出（exit code={rc}）"
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    actual = str(payload.get("version") or "").strip()
                    if actual == expected_version:
                        return True, "ok"
                    last_reason = f"健康检查版本号不匹配: 期望 {expected_version}，实际 {actual}"
        except urllib.error.HTTPError as exc:
            last_reason = f"健康检查接口返回 HTTP {exc.code}"
            exc.close()
        except Exception as exc:
            last_reason = str(exc)
        time.sleep(0.3)
    return False, last_reason


def _terminate_proc(proc: subprocess.Popen[bytes], host: str, port: int) -> None:
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=4.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=3.0)
            except Exception:
                pass
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and _port_open(host, port):
        time.sleep(0.2)


def run_job(job: dict[str, Any]) -> int:
    app_root = Path(job["app_root"])
    data_root = Path(job["data_root"])
    payload_dir = Path(job["payload_dir"])
    backup_dir = Path(job["backup_dir"])
    log_path = data_root / ".ota" / "helper.log"

    action = str(job.get("action") or "apply")
    old_pid = int(job.get("old_pid") or 0)
    host = str(job.get("host") or "127.0.0.1")
    port = int(job.get("port") or 8730)
    target_version = str(job.get("target_version") or "")
    previous_version = str(job.get("previous_version") or "")
    server_cmd = list(job["server_cmd"])
    health_timeout = float(job.get("health_timeout_seconds") or 15.0)
    wait_exit = float(job.get("wait_exit_seconds") or 20.0)

    _log(log_path, f"start job action={action} target={target_version} prev={previous_version} old_pid={old_pid}")
    alive, listening = _wait_old_server_down(old_pid, host, port, wait_exit, log_path)
    if alive:
        _log(log_path, f"old process pid={old_pid} still alive after wait; terminating")
        _terminate_pid(old_pid)
        alive, listening = _wait_old_server_down(old_pid, host, port, 3.0, log_path)
    if listening:
        msg = f"端口 {port} 仍被旧进程占用，已中止覆盖以避免文件损坏"
        _log(log_path, msg)
        _write_state(
            data_root,
            {
                "last_result": {
                    "ok": False,
                    "action": action,
                    "version": previous_version,
                    "failed_version": target_version,
                    "rolled_back": False,
                    "acknowledged": False,
                    "error": msg,
                    "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            },
        )
        return 3

    try:
        _apply_payload(payload_dir, app_root)
        _log(log_path, f"applied payload from {payload_dir} to {app_root}")
    except Exception as exc:
        reason = f"覆盖程序文件失败: {exc}"
        _log(log_path, reason)
        if action == "apply" and (backup_dir / "payload").is_dir():
            _log(log_path, f"initiating automatic rollback after apply error from {backup_dir}")
            try:
                _apply_payload(backup_dir / "payload", app_root)
                rb_proc = _spawn_server(server_cmd, app_root, log_path)
                rb_ok, rb_reason = _probe_health(rb_proc, host, port, previous_version, health_timeout)
                _log(log_path, f"rollback health check ok={rb_ok} reason={rb_reason}")
            except Exception as rb_exc:
                rb_ok = False
                _log(log_path, f"rollback after apply error also failed: {rb_exc}")
            _write_state(
                data_root,
                {
                    "last_result": {
                        "ok": False,
                        "action": "apply",
                        "version": previous_version,
                        "failed_version": target_version,
                        "rolled_back": True,
                        "rollback_ok": rb_ok,
                        "acknowledged": False,
                        "error": f"安装新版本 v{target_version} 失败（{reason}），已自动回滚至 v{previous_version}",
                        "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                },
            )
            return 1
        _write_state(
            data_root,
            {
                "last_result": {
                    "ok": False,
                    "action": action,
                    "version": target_version,
                    "rolled_back": False,
                    "acknowledged": False,
                    "error": reason,
                    "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            },
        )
        return 2

    proc = _spawn_server(server_cmd, app_root, log_path)
    _log(log_path, f"spawned server pid={proc.pid}, probing health on {host}:{port}")

    ok, reason = _probe_health(proc, host, port, target_version, health_timeout)
    if ok:
        _log(log_path, f"health check passed for v{target_version}")
        _write_state(
            data_root,
            {
                "last_result": {
                    "ok": True,
                    "action": action,
                    "version": target_version,
                    "from_version": previous_version,
                    "rolled_back": False,
                    "acknowledged": False,
                    "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            },
        )
        return 0

    _log(log_path, f"health check failed: {reason}")
    _terminate_proc(proc, host, port)

    if action == "apply" and (backup_dir / "payload").is_dir():
        _log(log_path, f"initiating automatic rollback from {backup_dir}")
        _apply_payload(backup_dir / "payload", app_root)
        rb_proc = _spawn_server(server_cmd, app_root, log_path)
        rb_ok, rb_reason = _probe_health(rb_proc, host, port, previous_version, health_timeout)
        _log(log_path, f"rollback health check ok={rb_ok} reason={rb_reason}")
        _write_state(
            data_root,
            {
                "last_result": {
                    "ok": False,
                    "action": "apply",
                    "version": previous_version,
                    "failed_version": target_version,
                    "rolled_back": True,
                    "rollback_ok": rb_ok,
                    "acknowledged": False,
                    "error": f"新版本 v{target_version} 启动健康检查失败（{reason}），已自动回滚至 v{previous_version}",
                    "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            },
        )
        return 1

    _write_state(
        data_root,
        {
            "last_result": {
                "ok": False,
                "action": action,
                "version": target_version,
                "rolled_back": False,
                "acknowledged": False,
                "error": f"启动健康检查失败: {reason}",
                "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        },
    )
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SWOT 控制台 OTA 独立替换与健康检查辅助进程")
    parser.add_argument("--job", required=True, help="apply_job.json 路径")
    args = parser.parse_args(argv)
    job = json.loads(Path(args.job).read_text(encoding="utf-8"))
    return run_job(job)


if __name__ == "__main__":
    raise SystemExit(main())
