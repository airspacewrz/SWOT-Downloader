"""OTA 状态协调器：整合配置读写、静默检查、下载暂存、活跃队列保护与触发安装/回滚。"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import current_version, is_enabled
from .config import OtaConfig, load_config, ota_dir, parse_bool, save_config
from .downloader import download_and_verify
from .installer import (
    create_backup,
    list_backups,
    safe_extract_zip,
    spawn_apply_helper,
)
from .manifest import (
    GITHUB_API_BASE,
    HttpFetcher,
    OtaError,
    ReleaseInfo,
    check_min_python,
    fetch_latest_release,
    is_newer_version,
)


class OtaManager:
    """供 HTTP 服务与 CLI 共用的 OTA 升级编排管理器。"""

    def __init__(
        self,
        data_root: str | Path = "./SWOT_data",
        *,
        app_root: str | Path | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        fetcher: HttpFetcher | None = None,
        spawn_fn: Callable[[dict[str, Any], Path, Path], Any] | None = None,
    ) -> None:
        self.data_root = Path(data_root).resolve()
        self.app_root = Path(app_root).resolve() if app_root is not None else Path(__file__).resolve().parents[2]
        self._on_event = on_event
        self._fetcher = fetcher
        self._spawn_fn = spawn_fn

        self._lock = threading.RLock()
        self._downloads: Any = None
        self._host = "127.0.0.1"
        self._port = 8730
        self._shutdown_cb: Callable[[], None] | None = None
        self._github_api_base = GITHUB_API_BASE
        self._bg_started = False
        self._bg_stop = threading.Event()
        self._bg_wakeup = threading.Event()
        self._bg_thread: threading.Thread | None = None
        self._bg_interval_override: float | None = None
        self._bg_error_backoff_seconds: float = 900.0
        self._download_thread: threading.Thread | None = None
        self._downloading_in_progress = False

        self._phase = "idle"
        self._latest_release: ReleaseInfo | None = None
        self._staged_zip: Path | None = None
        self._staged_payload: Path | None = None
        self._staged_version = ""
        self._downloaded_bytes = 0
        self._total_bytes = 0
        self._last_error = ""
        self._last_result: dict[str, Any] | None = None
        self._compatible = True
        self._compat_error = ""
        self._state_mtime_ns = -1

        self._load_persisted_result()

    def _is_download_active_locked(self) -> bool:
        """判断当前是否存在正在执行或即将执行的更新包下载/解压任务（需持有 _lock）。"""
        return (
            self._downloading_in_progress
            or self._phase == "downloading"
            or (self._download_thread is not None and self._download_thread.is_alive())
        )

    def _interval_seconds(self, cfg: OtaConfig) -> float:
        """返回自动检查周期对应的秒数（支持测试注入短周期）。"""
        if self._bg_interval_override is not None:
            return max(0.01, float(self._bg_interval_override))
        return float(max(1, cfg.check_interval_hours) * 3600)

    @property
    def work_dir(self) -> Path:
        return ota_dir(self.data_root)

    @property
    def backups_root(self) -> Path:
        return self.work_dir / "backups"

    @property
    def downloads_root(self) -> Path:
        return self.work_dir / "downloads"

    @property
    def staging_root(self) -> Path:
        return self.work_dir / "staging"

    @property
    def state_file(self) -> Path:
        return self.work_dir / "state.json"

    @property
    def staged_payload(self) -> Path | None:
        with self._lock:
            return self._staged_payload

    def set_downloads(self, downloads: Any) -> None:
        self._downloads = downloads

    def set_runtime_context(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 8730,
        shutdown_cb: Callable[[], None] | None = None,
        github_api_base: str | None = None,
    ) -> None:
        with self._lock:
            self._host = host
            self._port = int(port)
            self._shutdown_cb = shutdown_cb
            if github_api_base:
                self._github_api_base = github_api_base

    def _load_persisted_result(self) -> None:
        if not self.state_file.is_file():
            return
        try:
            st = self.state_file.stat()
            if st.st_mtime_ns == self._state_mtime_ns:
                return
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            self._state_mtime_ns = st.st_mtime_ns
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(data, dict):
            return
        last_res = data.get("last_result")
        if isinstance(last_res, dict):
            self._last_result = last_res
            if (
                last_res.get("rolled_back")
                and not last_res.get("acknowledged")
                and self._phase in {"idle", "rolled_back"}
            ):
                self._phase = "rolled_back"
                self._last_error = str(last_res.get("error") or "新版本启动异常，已自动回滚")

    def _emit_status(self) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event({"type": "ota", "status": self.status()})
        except Exception:
            pass

    def _active_downloads_count(self) -> int:
        if self._downloads is None:
            return 0
        try:
            snap = self._downloads.snapshot()
            counts = snap.get("counts") or {}
            return int(counts.get("queued", 0)) + int(counts.get("running", 0))
        except Exception:
            return 0

    def status(self) -> dict[str, Any]:
        """返回供 /api/ota/status 使用的完整快照（绝不含有敏感凭据）。"""
        with self._lock:
            self._load_persisted_result()
            cfg = load_config(self.data_root)
            cur_ver = current_version()
            rel = self._latest_release
            update_available = False
            if rel is not None:
                try:
                    update_available = is_newer_version(rel.version, cur_ver)
                except OtaError:
                    update_available = False

            ready = bool(
                self._staged_payload is not None
                and self._staged_payload.is_dir()
                and self._staged_version
            )
            total = self._total_bytes
            dl = self._downloaded_bytes
            pct = round((dl / total) * 100.0, 1) if total > 0 else (100.0 if ready else 0.0)

            return {
                "enabled": is_enabled(),
                "version": cur_ver,
                "phase": self._phase,
                "config": cfg.to_dict(),
                "update_available": update_available,
                "compatible": self._compatible,
                "compat_error": self._compat_error,
                "latest_release": rel.to_dict() if rel is not None else None,
                "staged_version": self._staged_version if ready else "",
                "ready_to_install": ready,
                "active_downloads": self._active_downloads_count(),
                "progress": {
                    "downloaded": dl,
                    "total": total,
                    "percent": pct,
                },
                "last_error": self._last_error,
                "last_result": self._last_result,
                "backups": list_backups(self.backups_root),
            }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """更新 OTA 配置并持久化，明确忽略任何伪造凭据字段。"""
        if not isinstance(patch, dict):
            raise ValueError("配置参数必须是 JSON 对象")
        with self._lock:
            cur = load_config(self.data_root)
            auto_check = (
                parse_bool(patch["auto_check"], field_name="auto_check")
                if "auto_check" in patch
                else cur.auto_check
            )
            allow_prerelease = (
                parse_bool(patch["allow_prerelease"], field_name="allow_prerelease")
                if "allow_prerelease" in patch
                else cur.allow_prerelease
            )
            if "check_interval_hours" in patch:
                raw_interval = patch["check_interval_hours"]
                if isinstance(raw_interval, bool) or raw_interval is None:
                    raise ValueError("check_interval_hours 必须是整数")
                try:
                    interval = int(raw_interval)
                except (TypeError, ValueError) as exc:
                    raise ValueError("check_interval_hours 必须是整数") from exc
            else:
                interval = cur.check_interval_hours

            def _opt_str(key: str, default: str) -> str:
                if key not in patch:
                    return default
                val = patch[key]
                return "" if val is None else str(val)

            updated = OtaConfig(
                source_mode=_opt_str("source_mode", cur.source_mode),
                github_repo=_opt_str("github_repo", cur.github_repo),
                manifest_url=_opt_str("manifest_url", cur.manifest_url),
                auto_check=auto_check,
                allow_prerelease=allow_prerelease,
                check_interval_hours=interval,
                last_check_at=cur.last_check_at,
            )
            saved = save_config(self.data_root, updated)
            source_changed = (
                saved.source_mode != cur.source_mode
                or saved.github_repo != cur.github_repo
                or saved.manifest_url != cur.manifest_url
                or saved.allow_prerelease != cur.allow_prerelease
            )
            if source_changed:
                self._latest_release = None
                self._staged_zip = None
                self._staged_payload = None
                self._staged_version = ""
                self._phase = "idle"
                self._last_error = ""
                self._compatible = True
                self._compat_error = ""
        self._bg_wakeup.set()
        self._emit_status()
        return self.status()

    def _wait_bg(self, timeout: float) -> bool:
        """等待指定秒数，若收到唤醒或停止信号立即返回；返回 True 表示应退出后台循环。"""
        if self._bg_stop.is_set():
            return True
        self._bg_wakeup.wait(timeout=max(0.01, timeout))
        self._bg_wakeup.clear()
        return self._bg_stop.is_set()

    def start_background_check(self) -> None:
        """按 check_interval_hours 周期后台静默检查更新；未配置或禁用时不发起外联请求。"""
        if not is_enabled():
            return
        with self._lock:
            if self._bg_started:
                return
            self._bg_started = True
            self._bg_stop.clear()
            self._bg_wakeup.clear()

            def _loop() -> None:
                while not self._bg_stop.is_set():
                    if not is_enabled():
                        self._wait_bg(60.0)
                        continue
                    cfg = load_config(self.data_root)
                    interval_sec = self._interval_seconds(cfg)
                    if not cfg.auto_check or not cfg.is_configured():
                        self._wait_bg(min(3600.0, max(0.05, interval_sec)))
                        continue
                    now = time.time()
                    if cfg.last_check_at > 0 and (now - cfg.last_check_at) < interval_sec:
                        remaining = interval_sec - (now - cfg.last_check_at)
                        self._wait_bg(max(0.01, remaining))
                        continue
                    with self._lock:
                        busy = self._phase in {"checking", "downloading", "restarting"} or self._is_download_active_locked()
                    if busy:
                        self._wait_bg(min(60.0, max(0.02, interval_sec)))
                        continue
                    try:
                        self.check_for_updates(force=False)
                    except Exception:
                        # 后台周期检查失败（如离线无网）按退避间隔静默重试
                        backoff = min(interval_sec, max(0.01, float(self._bg_error_backoff_seconds)))
                        self._wait_bg(backoff)

            t = threading.Thread(target=_loop, name="ota-bg-check", daemon=True)
            self._bg_thread = t
            t.start()

    def stop_background_check(self, timeout: float = 2.0) -> None:
        """停止后台周期检查线程并等待其退出。"""
        with self._lock:
            thread = self._bg_thread
            self._bg_stop.set()
            self._bg_wakeup.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._lock:
            if self._bg_thread is thread and (thread is None or not thread.is_alive()):
                self._bg_thread = None
                self._bg_started = False

    def check_for_updates(self, *, force: bool = True, _allow_during_prepare: bool = False) -> dict[str, Any]:
        """检查远端最新版本元数据。"""
        if not is_enabled():
            raise OtaError("OTA 更新功能未启用", code="ota_disabled")
        cfg = load_config(self.data_root)
        if not cfg.is_configured():
            raise OtaError("尚未配置更新源（GitHub 仓库或自定义 Manifest 地址）", code="not_configured")

        if not force and cfg.last_check_at > 0:
            if (time.time() - cfg.last_check_at) < self._interval_seconds(cfg):
                return self.status()

        with self._lock:
            if not _allow_during_prepare and (
                self._phase in {"downloading", "restarting"} or self._is_download_active_locked()
            ):
                raise OtaError("更新正在下载或重启中，请稍后再检查更新", code="ota_busy")
            self._phase = "checking"
            self._last_error = ""
        self._emit_status()

        try:
            api_base = os.environ.get("SWOT_OTA_GITHUB_API_BASE", "").strip() or self._github_api_base
            rel = fetch_latest_release(cfg, fetcher=self._fetcher, github_api_base=api_base)
        except OtaError as exc:
            with self._lock:
                self._phase = "error"
                self._last_error = str(exc)
            self._emit_status()
            raise

        with self._lock:
            latest_cfg = load_config(self.data_root)
            same_source = (
                latest_cfg.source_mode == cfg.source_mode
                and latest_cfg.github_repo == cfg.github_repo
                and latest_cfg.manifest_url == cfg.manifest_url
                and latest_cfg.allow_prerelease == cfg.allow_prerelease
            )
            if not same_source:
                return self.status()
            latest_cfg.last_check_at = time.time()
            save_config(self.data_root, latest_cfg)

            cur_ver = current_version()
            newer = is_newer_version(rel.version, cur_ver)
            compat, compat_msg = check_min_python(rel.min_python)

            self._latest_release = rel
            self._compatible = compat
            self._compat_error = compat_msg
            if self._staged_version == rel.version and self._staged_payload and self._staged_payload.is_dir():
                self._phase = "ready_to_install"
            elif newer:
                self._phase = "update_available" if compat else "error"
                if not compat:
                    self._last_error = compat_msg
            else:
                self._phase = "up_to_date"
        self._emit_status()
        return self.status()

    def acknowledge_last_result(self) -> dict[str, Any]:
        """确认上次升级/回滚结果，清除横幅告警与 rolled_back 提示态。"""
        with self._lock:
            self._load_persisted_result()
            if isinstance(self._last_result, dict):
                updated = {**self._last_result, "acknowledged": True}
                self._last_result = updated
                self.work_dir.mkdir(parents=True, exist_ok=True)
                tmp = self.state_file.with_suffix(".json.tmp")
                tmp.write_text(
                    json.dumps({"last_result": updated}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                os.replace(tmp, self.state_file)
                try:
                    self._state_mtime_ns = self.state_file.stat().st_mtime_ns
                except OSError:
                    pass
            if self._phase == "rolled_back":
                self._phase = "idle"
                self._last_error = ""
        self._emit_status()
        return self.status()

    def download_and_prepare(
        self,
        *,
        force_check: bool = False,
        _from_async_worker: bool = False,
    ) -> dict[str, Any]:
        """下载最新更新包，校验 SHA-256 并安全解压到暂存目录。"""
        if not is_enabled():
            raise OtaError("OTA 更新功能未启用", code="ota_disabled")

        with self._lock:
            if self._phase == "restarting":
                raise OtaError("服务正在重启中，无法下载更新包", code="ota_busy")
            if (
                self._downloading_in_progress
                or self._phase == "downloading"
                or (
                    not _from_async_worker
                    and self._download_thread is not None
                    and self._download_thread.is_alive()
                )
            ):
                raise OtaError("更新包正在下载校验中，请勿重复发起", code="ota_busy")
            self._downloading_in_progress = True
            rel = self._latest_release

        try:
            if rel is None or force_check:
                self.check_for_updates(force=True, _allow_during_prepare=True)
                with self._lock:
                    rel = self._latest_release

            if rel is None:
                raise OtaError("未能获取发行版信息", code="not_found")
            if not is_newer_version(rel.version, current_version()):
                raise OtaError(f"当前版本 v{current_version()} 已是最新，无需下载", code="already_latest")

            compat, compat_msg = check_min_python(rel.min_python)
            if not compat:
                with self._lock:
                    self._phase = "error"
                    self._last_error = compat_msg
                    self._compatible = False
                    self._compat_error = compat_msg
                self._emit_status()
                raise OtaError(compat_msg, code="python_too_old")

            with self._lock:
                self._phase = "downloading"
                self._last_error = ""
                self._downloaded_bytes = 0
                self._total_bytes = int(rel.size_bytes or 0)
            self._emit_status()

            last_emit = [0.0]

            def _on_progress(dl: int, total: int) -> None:
                with self._lock:
                    self._downloaded_bytes = dl
                    self._total_bytes = total
                now = time.monotonic()
                if now - last_emit[0] >= 0.25 or (total > 0 and dl >= total):
                    last_emit[0] = now
                    self._emit_status()

            try:
                zip_path = download_and_verify(rel, self.downloads_root, on_progress=_on_progress)
                stage_dir = self.staging_root / rel.version
                payload_dir = safe_extract_zip(zip_path, stage_dir)
            except OtaError as exc:
                with self._lock:
                    self._phase = "error"
                    self._last_error = str(exc)
                    self._downloading_in_progress = False
                    if self._download_thread is threading.current_thread():
                        self._download_thread = None
                self._emit_status()
                raise

            with self._lock:
                self._staged_zip = zip_path
                self._staged_payload = payload_dir
                self._staged_version = rel.version
                self._downloaded_bytes = zip_path.stat().st_size
                self._total_bytes = self._downloaded_bytes
                self._phase = "ready_to_install"
                self._last_error = ""
                self._downloading_in_progress = False
                if self._download_thread is threading.current_thread():
                    self._download_thread = None
            self._emit_status()
            return self.status()
        finally:
            with self._lock:
                self._downloading_in_progress = False
                if self._download_thread is threading.current_thread():
                    self._download_thread = None

    def start_prepare_async(self) -> dict[str, Any]:
        """在后台线程启动下载与暂存验证，通过 SSE 推送进度。"""
        def _worker() -> None:
            try:
                self.download_and_prepare(force_check=False, _from_async_worker=True)
            except Exception:
                # 异常已在 download_and_prepare 中记录到 _last_error 并推送 SSE
                pass

        with self._lock:
            if self._phase == "restarting":
                raise OtaError("服务正在重启中，无法启动下载", code="ota_busy")
            if self._is_download_active_locked():
                return self.status()
            t = threading.Thread(target=_worker, name="ota-prepare", daemon=True)
            self._download_thread = t
            t.start()
        return self.status()

    def _guard_or_pause_downloads(self, pause_downloads: bool) -> int:
        active = self._active_downloads_count()
        if active <= 0:
            return 0
        if not pause_downloads:
            raise OtaError(
                f"当前有 {active} 个数据下载任务正在队列或执行中，请确认暂停后再安装重启",
                code="downloads_active",
            )
        if self._downloads is not None and hasattr(self._downloads, "pause_all"):
            return int(self._downloads.pause_all())
        return 0

    def _build_server_cmd(self) -> list[str]:
        return [
            sys.executable,
            "-m",
            "swot_tool",
            "serve",
            "--host",
            self._host,
            "--port",
            str(self._port),
            "--output",
            str(self.data_root),
            "--no-browser",
        ]

    def _launch_helper_and_stop(self, job: dict[str, Any], *, trigger_restart: bool) -> None:
        if not trigger_restart:
            return
        if self._spawn_fn is not None:
            self._spawn_fn(job, self.app_root, self.data_root)
        else:
            spawn_apply_helper(job, app_root=self.app_root, data_root=self.data_root)
        cb = self._shutdown_cb
        if cb is not None:
            threading.Timer(0.25, cb).start()

    def apply_staged_update(
        self,
        *,
        pause_downloads: bool = False,
        trigger_restart: bool = True,
    ) -> dict[str, Any]:
        """执行全量备份，并拉起独立辅助进程替换应用后重启与健康检查。"""
        if not is_enabled():
            raise OtaError("OTA 更新功能未启用", code="ota_disabled")

        with self._lock:
            if self._phase == "restarting":
                raise OtaError("更新正在安装重启中，请勿重复触发", code="ota_busy")
            if self._is_download_active_locked():
                raise OtaError("更新包正在下载或解压校验中，请等待完成后再安装", code="ota_busy")
            payload = self._staged_payload
            target_ver = self._staged_version
            if payload is None or not payload.is_dir() or not target_ver:
                raise OtaError("尚未就绪可安装的暂存更新包，请先执行下载与校验", code="not_staged")
            paused = self._guard_or_pause_downloads(pause_downloads)

            cur_ver = current_version()
            backup = create_backup(
                self.app_root,
                self.backups_root,
                current_version=cur_ver,
                target_version=target_ver,
                keep=3,
            )

            job = {
                "action": "apply",
                "old_pid": os.getpid(),
                "app_root": str(self.app_root),
                "data_root": str(self.data_root),
                "payload_dir": str(payload),
                "backup_dir": str(backup["path"]),
                "target_version": target_ver,
                "previous_version": cur_ver,
                "python_exe": sys.executable,
                "server_cmd": self._build_server_cmd(),
                "host": self._host,
                "port": self._port,
                "health_timeout_seconds": 15.0,
                "wait_exit_seconds": 20.0,
            }

            self._phase = "restarting"
            self._last_error = ""

        self._emit_status()
        self._launch_helper_and_stop(job, trigger_restart=trigger_restart)
        return {
            "status": "restarting",
            "action": "apply",
            "from_version": cur_ver,
            "target_version": target_ver,
            "backup_id": backup["id"],
            "paused_downloads": paused,
        }

    def rollback_to_backup(
        self,
        backup_id: str | None = None,
        *,
        pause_downloads: bool = False,
        trigger_restart: bool = True,
    ) -> dict[str, Any]:
        """从最近或指定备份触发回滚并重启服务。"""
        if not is_enabled():
            raise OtaError("OTA 更新功能未启用", code="ota_disabled")

        with self._lock:
            if self._phase == "restarting":
                raise OtaError("服务正在重启中，请勿重复触发回滚", code="ota_busy")
            if self._is_download_active_locked():
                raise OtaError("更新包正在下载或解压校验中，请等待完成后再执行回滚", code="ota_busy")
            backups = list_backups(self.backups_root)
            if not backups:
                raise OtaError("暂无可用的本地回滚备份", code="backup_not_found")
            chosen = backups[0]
            if backup_id:
                match = next((b for b in backups if b["id"] == backup_id), None)
                if match is None:
                    raise OtaError(f"未找到指定的备份版本: {backup_id}", code="backup_not_found")
                chosen = match

            paused = self._guard_or_pause_downloads(pause_downloads)
            b_path = Path(chosen["path"])
            cur_ver = current_version()
            target_ver = str(chosen["version"])

            job = {
                "action": "rollback",
                "old_pid": os.getpid(),
                "app_root": str(self.app_root),
                "data_root": str(self.data_root),
                "payload_dir": str(b_path / "payload"),
                "backup_dir": str(b_path),
                "target_version": target_ver,
                "previous_version": cur_ver,
                "python_exe": sys.executable,
                "server_cmd": self._build_server_cmd(),
                "host": self._host,
                "port": self._port,
                "health_timeout_seconds": 15.0,
                "wait_exit_seconds": 20.0,
            }

            self._phase = "restarting"
            self._last_error = ""

        self._emit_status()
        self._launch_helper_and_stop(job, trigger_restart=trigger_restart)
        return {
            "status": "restarting",
            "action": "rollback",
            "from_version": cur_ver,
            "target_version": target_ver,
            "backup_id": chosen["id"],
            "paused_downloads": paused,
        }


__all__ = ["OtaManager"]
