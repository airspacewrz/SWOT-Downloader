"""下载管理（earthaccess 并发下载与 HTTP Range 断点续传，已存在文件自动跳过）。"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable

from . import auth as auth_mod
from .search import Granule

EventHook = Callable[[dict[str, Any]], None]

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_PAUSED = "paused"
STATUS_DONE = "done"
STATUS_ERROR = "error"
STATUS_CANCELLED = "cancelled"


def sanitize_collection_name(collection: str) -> str:
    """校验集合目录名，禁止路径穿越或非法分隔符。"""
    cleaned = (collection or "").strip()
    if not cleaned or cleaned in {".", ".."} or ".." in cleaned:
        raise ValueError(f"非法的集合名称: {collection!r}")
    if "/" in cleaned or "\\" in cleaned or ":" in cleaned or "\x00" in cleaned:
        raise ValueError(f"非法的集合名称: {collection!r}")
    return cleaned


def _safe_collection_dir(root: Path, collection: str) -> Path:
    name = sanitize_collection_name(collection)
    base = root.resolve()
    target = (base / name).resolve()
    if not target.is_relative_to(base) or target == base:
        raise ValueError(f"集合目录越界: {collection!r}")
    return target


def _safe_extract_zip(zip_path: Path, target_dir: Path) -> list[Path]:
    """安全解压数据 ZIP，防御 Zip-Slip 与符号链接，并返回本次写出的文件列表。"""
    dest = target_dir.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    extracted_files: list[Path] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        for info in infos:
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == stat.S_IFLNK:
                raise ValueError(f"拒绝包含符号链接的条目: {info.filename}")
            norm = info.filename.replace("\\", "/")
            if not norm or norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
                raise ValueError(f"检测到非法绝对路径: {info.filename}")
            pure = PurePosixPath(norm)
            for part in pure.parts:
                if part in {"", ".", ".."} or ":" in part:
                    raise ValueError(f"检测到路径穿越条目: {info.filename}")
            out_path = (dest / Path(*pure.parts)).resolve()
            if not out_path.is_relative_to(dest):
                raise ValueError(f"检测到目录逃逸条目: {info.filename}")
        for info in infos:
            pure = PurePosixPath(info.filename.replace("\\", "/"))
            out_path = (dest / Path(*pure.parts)).resolve()
            if info.is_dir():
                out_path.mkdir(parents=True, exist_ok=True)
                continue
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_fh, out_path.open("wb") as dst_fh:
                shutil.copyfileobj(src_fh, dst_fh, length=65536)
            extracted_files.append(out_path)
    return extracted_files


class DownloadCancelled(Exception):
    """任务在下载途中被取消（调用方负责删掉半截文件）。"""


class HttpStatusError(RuntimeError):
    """HTTP 状态码异常：4xx 不重试（URL/凭据问题），5xx/429 值得重试。"""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status


@dataclass
class DownloadTask:
    """队列里的一个文件。"""

    id: str
    granule_ur: str
    title: str
    collection: str
    size_mb: float = 0.0
    status: str = STATUS_QUEUED
    received_mb: float = 0.0
    speed_mbps: float = 0.0
    # 「暂停请求已发出、worker 还没停下」的中间态（M30）。
    # 不能一按暂停就置 paused：worker 仍握着 .part 写文件，此时点「继续」
    # 会起第二个 worker 抢同一个文件。等 worker 在检查点确认后才落 paused。
    pause_requested: bool = False
    message: str = ""
    path: str = ""
    backend: str = "earthaccess"
    checksum: str = ""
    checksum_algo: str = ""
    verified: bool = False
    url: str = ""
    queued_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    # 入队时的取消代际：cancel_all() 只递增代际号，代际不同的任务照常下载。
    # 旧实现用共享 Event 置位后永不复位，取消过一次队列就整体失效（M3/D1）。
    cancel_gen: int = 0

    @property
    def progress(self) -> float:
        if self.status == STATUS_DONE:
            return 1.0
        if self.size_mb > 0:
            return max(0.0, min(1.0, self.received_mb / self.size_mb))
        return 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "granule_ur": self.granule_ur,
            "title": self.title,
            "collection": self.collection,
            "size_mb": round(self.size_mb, 2),
            "status": self.status,
            "received_mb": round(self.received_mb, 2),
            "speed_mbps": round(self.speed_mbps, 2),
            "pause_requested": self.pause_requested,
            "progress": round(self.progress, 4),
            "message": self.message,
            "path": self.path,
            "backend": self.backend,
            "checksum": self.checksum,
            "checksum_algo": self.checksum_algo,
            "verified": self.verified,
            "url": self.url,
            "queued_at": self.queued_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class DownloadManager:
    """线程安全的下载队列。"""

    def __init__(
        self,
        root: str | Path = "./SWOT_data",
        workers: int = 6,
        on_event: EventHook | None = None,
        *,
        restore_state: bool = True,
        persist_state: bool = True,
    ) -> None:
        self.root = Path(root).expanduser()
        self.workers = max(1, min(workers, 12))
        self.on_event = on_event
        self._persist_state = bool(persist_state)
        self._tasks: dict[str, DownloadTask] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="swot-dl")
        # AVISO+ 官方要求同时连接控制在 1–2 个：使用独立线程池与信号量硬隔离
        try:
            raw_aviso_workers = int(os.environ.get("AVISO_MAX_WORKERS") or 2)
        except (TypeError, ValueError):
            raw_aviso_workers = 2
        self._aviso_workers = max(1, min(raw_aviso_workers, 2))
        self._aviso_pool = ThreadPoolExecutor(
            max_workers=self._aviso_workers,
            thread_name_prefix="aviso-dl",
        )
        self._aviso_sem = threading.Semaphore(self._aviso_workers)
        self._manifest_lock = threading.Lock()
        self._counter = 0
        # 取消代际号：cancel_all() 递增；任务只在「自身代际 == 当前代际」时继续。
        # 新入队任务天然携带最新代际，不受历史取消影响（M3/D1 修复）。
        self._cancel_gen = 0
        # 运行令牌（M30）：每次提交 worker 领一个号，任务上只认最新一号。
        # 排队中被暂停的任务，它的 future 仍留在池子里；点「继续」会再提交一个——
        # 没有令牌的话两个 worker 会同时写同一个 .part。
        self._run_seq = 0
        self._run_token: dict[str, int] = {}
        self._cancel = threading.Event()  # 仅 shutdown 兜底信号
        self._auth_obj = None  # earthaccess.Auth 实例（登录成功后存，公共 get_session()）
        self._auth_ok = False
        self._auth_msg = ""
        self._auth_lock = threading.Lock()
        # M9：队列持久化——重启后恢复任务（未完成的自动续跑）
        if restore_state:
            self._restore_state()

    # ---------------------------------------------------------------- 队列

    def enqueue(
        self,
        granules: Iterable[Granule] | Iterable[dict[str, Any]],
        collection: str,
        backend: str = "earthaccess",
        force: bool = False,
    ) -> list[str]:
        """把 granule 放进队列，返回任务 id 列表。

        **同一份数据只排一次（M29）**：url 或 granule_ur 与「排队中/下载中/
        已暂停/已完成」的现有条目相同就跳过。旧实现不看已有任务，同一
        granule 加两次会起两个 worker 抢写同一个目标文件——慢、浪费流量，
        还容易把半截文件写坏。失败/已取消的条目不拦（重新加入是正常操作，
        行内「重试」也走同一条路）。显式 ``force=True`` 时不拦。
        """
        collection = sanitize_collection_name(collection)
        ids: list[str] = []
        with self._lock:
            # 现有任务的身份表：完成过的也算（文件已在盘上，没必要再排一遍）
            known: list[tuple[str, str]] = [
                (t.url, t.granule_ur) for t in self._tasks.values()
                if t.status in (STATUS_QUEUED, STATUS_RUNNING, STATUS_PAUSED, STATUS_DONE)
            ]
            for g in granules:
                data = g.to_dict() if isinstance(g, Granule) else dict(g)
                url = str(data.get("url") or "")
                gur = str(data.get("granule_ur") or "")
                if not force and any(
                    (url and url == u) or (gur and gur == g_) for u, g_ in known
                ):
                    continue
                known.append((url, gur))
                self._counter += 1
                task_id = f"t{self._counter:04d}"
                task = DownloadTask(
                    id=task_id,
                    granule_ur=gur,
                    title=data.get("title") or gur.rsplit("/", 1)[-1],
                    collection=collection,
                    size_mb=float(data.get("size_mb") or 0.0),
                    backend=backend,
                    checksum=str(data.get("checksum") or ""),
                    checksum_algo=str(data.get("checksum_algo") or ""),
                    url=url,
                )
                task.cancel_gen = self._cancel_gen
                task.message = "等待下载"
                if force:
                    task.message = "等待下载（强制覆盖）"
                self._tasks[task_id] = task
                self._order.append(task_id)
                ids.append(task_id)

        if ids:
            self._emit({"type": "enqueued", "ids": ids, "count": len(ids)})
            for task_id in ids:
                self._spawn(task_id, force)
            self.save_state()
        return ids

    def invalidate_auth(self) -> None:
        """清掉缓存的 Earthdata 登录会话（切换账号或 token 过期后强制重新认证）。"""
        with self._auth_lock:
            self._auth_ok = False
            self._auth_obj = None
            self._auth_msg = ""

    def _ensure_login(self) -> tuple[bool, str]:
        """确保 earthaccess 已登录。earthaccess 未登录时 download() 会静默返回空列表。"""
        with self._auth_lock:
            if self._auth_ok and auth_mod.is_auth_valid(self._auth_obj):
                return True, ""
            self._auth_ok = False
            self._auth_obj = None
            result = auth_mod.login()
            if result.ok:
                self._auth_ok = True
                self._auth_msg = result.message
                self._auth_obj = result.auth  # Auth 实例：公共 get_session()（M7）
                return True, result.message
            self._auth_ok = False
            self._auth_msg = result.message
            return False, result.message

    @staticmethod
    def _remote_size(session: Any, source: str, timeout: int = 30) -> int:
        """问服务端要文件的真实字节数（HEAD）。

        拿 CMR 报的大小当「下完没有」的判据不可靠——实测同一个 granule，
        元数据 210.14 MiB、服务端实际 209.75 MiB。
        """
        try:
            resp = session.head(source, timeout=timeout, allow_redirects=True)
            try:
                return int(resp.headers.get("content-length") or 0)
            finally:
                resp.close()
        except Exception:  # noqa: BLE001 - HEAD 不支持就退回体积判据
            return 0

    def _is_complete(self, task: DownloadTask, path: Path, session: Any, source: str) -> str:
        """本地文件是不是已经下完。返回判据说明；空串 = 没下完，要重下。

        优先级：校验和 → 服务端长度 → 体积容差。
        """
        size = path.stat().st_size
        if task.checksum:
            algo = (task.checksum_algo or "MD5").lower()
            digest = _checksum_file(path, algo)
            if digest:
                return "校验通过" if digest.lower() == task.checksum.lower() else ""
        remote = self._remote_size(session, source)
        if remote:
            return "与服务端长度一致" if abs(size - remote) <= 1 else ""
        expected = int(task.size_mb * 1024 * 1024)
        if expected and abs(size - expected) <= max(1, int(expected * 0.01)):
            return "体积相符"
        return ""

    def _spawn(self, task_id: str, force: bool) -> None:
        """提交一个 worker，并给它领一个运行令牌（M30）。

        任务上只认最新令牌：因暂停/继续而重复提交时，旧 future 在入口自查
        令牌不符后直接退出，不会与新的 worker 抢写同一个 ``.part``。
        """
        with self._lock:
            self._run_seq += 1
            token = self._run_seq
            self._run_token[task_id] = token
            task = self._tasks.get(task_id)
            backend = task.backend if task is not None else "earthaccess"
        if backend == "aviso":
            self._aviso_pool.submit(self._run_aviso, task_id, force, token)
        else:
            self._pool.submit(self._run_earthaccess, task_id, force, token)

    def _run_earthaccess(self, task_id: str, force: bool, token: int | None = None) -> None:
        if token is not None and self._run_token.get(task_id) != token:
            return  # 已被更新的 worker 取代
        task = self._tasks.get(task_id)
        if task is None:
            return
        # 入口检查：代际不匹配（cancel_all 批量取消）或已被行级取消（M6 cancel_task）
        if task.cancel_gen != self._cancel_gen or task.status == STATUS_CANCELLED:
            self._finish(task_id, STATUS_CANCELLED, "已取消")
            return
        # 排队期间已经被暂停：worker 不必启动（M30）
        if task.status == STATUS_PAUSED and not task.pause_requested:
            return
        try:
            import earthaccess  # noqa: PLC0415
        except ImportError as exc:
            self._finish(task_id, STATUS_ERROR, f"earthaccess 未安装：{exc}")
            return

        ok, message = self._ensure_login()
        if not ok:
            self._finish(task_id, STATUS_ERROR, f"Earthdata 未登录：{message}")
            return

        try:
            target_dir = _safe_collection_dir(self.root, task.collection)
            target_dir.mkdir(parents=True, exist_ok=True)
        except ValueError as exc:
            self._finish(task_id, STATUS_ERROR, str(exc))
            return

        self._start(task_id, "连接 Earthdata…")

        # 快通道给的是 CMR 的完整下载链接；UMM 通道给的是 GranuleUR。
        source: str = task.url or task.granule_ur
        if not source.startswith("http"):
            self._finish(task_id, STATUS_ERROR, "缺少下载地址，请用「完整元数据」重新检索")
            return

        filename = source.rsplit("/", 1)[-1].split("?")[0]
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]  # 防路径段
        if not filename or filename in (".", "..") or ".." in filename:
            filename = f"download_{task_id}.nc"
        target_path = target_dir / filename

        try:
            # M7：Auth 实例的公共 get_session()；不再摸 earthaccess.__auth__ 私有属性
            session = self._auth_obj.get_session()
        except Exception as exc:  # noqa: BLE001
            self._finish(task_id, STATUS_ERROR, f"取会话失败：{exc}")
            return

        # 已存在且确实是完整的就跳过。判据不能只看体积：
        # 任务里的 size_mb 来自 CMR 元数据，和服务端真实字节数常对不齐
        # （实测 210.14 MiB vs 实际 209.75 MiB），照它判会把下好的文件
        # 判成没下完，白白重下一遍（M24）。
        if target_path.exists() and not force:
            existing_mb = target_path.stat().st_size / (1024 * 1024)
            verdict = self._is_complete(task, target_path, session, source)
            if verdict:
                self._finish(
                    task_id, STATUS_DONE, f"已存在，跳过 · {existing_mb:.1f} MB（{verdict}）",
                    path=str(target_path), received_mb=existing_mb, verified=True,
                )
                return

        self._update(task_id, status=STATUS_RUNNING, message="下载中")

        tmp_path = target_path.with_suffix(target_path.suffix + ".part")
        # M7：网络重试（3 次尝试，退避 2s/5s）——连接级错误与 5xx/429 重试，
        # 4xx 不重试（URL/凭据问题，重试无意义；401 失效重登一次）。对标官方下载器的健壮性。
        # M24：改成 HTTP Range 断点续传——失败保留半截文件，下次接着下。
        downloaded_ok = False
        reauthed = False
        last_err = ""
        retry_note = ""
        resume_note = ""
        for attempt in range(3):
            if task.status == STATUS_PAUSED:
                return
            if task.pause_requested:
                # 暂停请求在重试退避期间到达：直接落暂停，不再发新请求
                self._update(task_id, status=STATUS_PAUSED, pause_requested=False, speed_mbps=0.0,
                             message=f"已暂停 · 已下载 {task.received_mb:.1f} MB，可继续")
                self.save_state()
                return
            if attempt:
                wait = (2, 5)[min(attempt - 1, 1)]
                self._update(task_id, message=f"下载失败，{wait}s 后重试（第 {attempt + 1}/3 次）")
                time.sleep(wait)
                retry_note = f" · 重试 {attempt} 次后成功"

            def _cancelled() -> bool:
                # 取消检查点（流式循环）：批量代际取消、行级取消（M6）、
                # 暂停请求（M30）、运行令牌被取代与 shutdown（M7）都让本任务
                # 在下一个分块停下
                return (task.cancel_gen != self._cancel_gen
                        or task.status in (STATUS_CANCELLED, STATUS_PAUSED)
                        or task.pause_requested
                        or (token is not None and self._run_token.get(task_id) != token))

            # 实时网速（M29）：按 ~0.5s 窗口算瞬时速度，再做指数平滑——
            # 逐块相减得到的是噪声，直接显示会跳成乱码一样的数字。
            speed_win = {"t": 0.0, "bytes": 0, "ema": 0.0}
            # 进度事件节流（M33）：按 256KB 分块逐块推送会让 6 路并发每秒灌出
            # 数百条 SSE，前端每次都要整表重拉重绘。这里每个任务最多 4 次/秒，
            # 结束时 _finish 会带上最终字节数，不会停在半路。
            emit_win = {"t": 0.0}

            def _progress(received: int) -> None:
                now = time.time()
                if not speed_win["t"]:
                    speed_win["t"], speed_win["bytes"] = now, received
                dt = now - speed_win["t"]
                if dt >= 0.5:
                    inst = (received - speed_win["bytes"]) / dt / (1024 * 1024)
                    prev = speed_win["ema"]
                    speed_win["ema"] = inst if prev <= 0 else prev * 0.65 + inst * 0.35
                    speed_win["t"], speed_win["bytes"] = now, received
                    emit_win["t"] = now
                    self._update(task_id, received_mb=received / (1024 * 1024),
                                 speed_mbps=max(0.0, speed_win["ema"]))
                elif now - emit_win["t"] >= 0.25:
                    emit_win["t"] = now
                    self._update(task_id, received_mb=received / (1024 * 1024))

            try:
                received, total, resumed_from = _download_to_file(
                    session, source, tmp_path, cancel_check=_cancelled, on_progress=_progress
                )
                if total and received != total:
                    raise RuntimeError(f"下载不完整：{received}/{total} 字节")
                if resumed_from:
                    resume_note = f" · 断点续传（从 {resumed_from / (1024 * 1024):.1f} MB 继续）"
                tmp_path.replace(target_path)
                downloaded_ok = True
                break
            except DownloadCancelled:
                if token is not None and self._run_token.get(task_id) != token:
                    # 已被新的 worker 接管：半截文件留给它，状态也别动
                    return
                if task.pause_requested or task.status == STATUS_PAUSED:
                    # 暂停不是取消：半截文件**保留**，继续时走 Range 接着下（M30）。
                    # 这里才是暂停真正落地的地方——worker 停下后才把状态交出去，
                    # 在那之前界面显示「正在暂停…」，不允许「继续」（防双 worker）。
                    self._update(task_id, status=STATUS_PAUSED, pause_requested=False, speed_mbps=0.0,
                                 message=f"已暂停 · 已下载 {task.received_mb:.1f} MB，可继续")
                    self.save_state()
                    return
                tmp_path.unlink(missing_ok=True)
                self._finish(task_id, STATUS_CANCELLED, "已取消")
                return
            except HttpStatusError as exc:
                if exc.status == 401 and not reauthed:
                    reauthed = True
                    self.invalidate_auth()
                    ok2, _ = self._ensure_login()
                    if ok2:
                        try:
                            session = self._auth_obj.get_session()
                            continue
                        except Exception:  # noqa: BLE001
                            pass
                last_err = str(exc)
                if exc.status < 500 and exc.status != 429:
                    self._finish(task_id, STATUS_ERROR, last_err)
                    return
                continue
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                # 半截文件保留：下次重试/重启能接着下（M24）
                continue
        if not downloaded_ok:
            self._finish(task_id, STATUS_ERROR, f"下载失败：{last_err}")
            return

        path = target_path
        downloaded_mb = 0.0
        try:
            downloaded_mb = path.stat().st_size / (1024 * 1024)
        except OSError:
            pass

        # 先对原始包做校验（官方下载器也是按校验和判定续传，比只看大小可靠）。
        # 必须在解压之前算——解压后就没有原始包可校验了。
        verified = False
        check_note = ""
        if task.checksum and path.is_file():
            algo = (task.checksum_algo or "MD5").lower()
            digest = _checksum_file(path, algo)
            if digest and digest.lower() == task.checksum.lower():
                verified = True
                check_note = " · 校验通过"
            else:
                path.unlink(missing_ok=True)
                got_txt = (digest or "unknown")[:12]
                self._finish(
                    task_id,
                    STATUS_ERROR,
                    f"文件校验失败（期望 {algo.upper()} {task.checksum[:12]}…，实际 {got_txt}…），请重试下载",
                )
                return

        note = f"{check_note}{resume_note}{retry_note}"

        # 河/湖矢量产品是 zip，解开后用户直接就能用（仅计本次解压出的文件体积）
        extracted = False
        extracted_files: list[Path] = []
        if path.suffix.lower() == ".zip":
            try:
                extracted_files = _safe_extract_zip(path, target_dir)
                path.unlink(missing_ok=True)
                path = target_dir
                extracted = True
            except zipfile.BadZipFile:
                extracted_files = []
            except ValueError as exc:
                path.unlink(missing_ok=True)
                self._finish(task_id, STATUS_ERROR, f"压缩包存在安全风险：{exc}")
                return

        actual_mb = downloaded_mb
        if extracted:
            try:
                actual_mb = sum(f.stat().st_size for f in extracted_files if f.is_file()) / (1024 * 1024)
            except OSError:
                actual_mb = downloaded_mb

        if extracted:
            size_text = f"下载 {downloaded_mb:.1f} MB，解压后 {actual_mb:.1f} MB"
        else:
            size_text = f"{actual_mb:.1f} MB"

        self._finish(
            task_id,
            STATUS_DONE,
            f"完成 · {size_text}{note}",
            path=str(path),
            received_mb=downloaded_mb or actual_mb,
            verified=verified,
        )

    def _record_aviso_manifest(self, path: Path, sha256: str, size_bytes: int, url: str) -> None:
        """把已完成 AVISO 文件的本地 SHA-256 写入 ``aviso_manifest.json``，供事后完整性巡检。"""
        manifest_path = self.root / "aviso_manifest.json"
        with self._manifest_lock:
            try:
                data: dict[str, Any] = {"files": {}}
                if manifest_path.exists():
                    loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and isinstance(loaded.get("files"), dict):
                        data = loaded
                data["files"][path.name] = {
                    "path": str(path),
                    "sha256": sha256,
                    "size_bytes": size_bytes,
                    "url": url,
                    "updated_at": time.time(),
                }
                self.root.mkdir(parents=True, exist_ok=True)
                tmp = manifest_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(manifest_path)
            except (OSError, TypeError, ValueError, json.JSONDecodeError):
                pass

    def _run_aviso(self, task_id: str, force: bool, token: int | None = None) -> None:
        """AVISO+ TDS 下载 worker（HTTP Basic Auth + <=2 并发 + Range 续传 + 长度校验）。"""
        if token is not None and self._run_token.get(task_id) != token:
            return
        task = self._tasks.get(task_id)
        if task is None:
            return
        if task.cancel_gen != self._cancel_gen or task.status == STATUS_CANCELLED:
            self._finish(task_id, STATUS_CANCELLED, "已取消")
            return
        if task.status == STATUS_PAUSED and not task.pause_requested:
            return

        from .aviso import auth as aviso_auth  # noqa: PLC0415
        from .aviso import http as aviso_http  # noqa: PLC0415

        creds = aviso_auth.get_credentials()
        if creds is None:
            self._finish(task_id, STATUS_ERROR, "AVISO+ 未登录：请先点击顶栏凭据配置 AVISO+ 账号")
            return
        username, password, _ = creds

        source: str = task.url or task.granule_ur
        if not source.startswith("http"):
            self._finish(task_id, STATUS_ERROR, "缺少 AVISO+ 下载地址")
            return

        try:
            target_dir = _safe_collection_dir(self.root, task.collection)
            target_dir.mkdir(parents=True, exist_ok=True)
        except ValueError as exc:
            self._finish(task_id, STATUS_ERROR, str(exc))
            return

        filename = source.rsplit("/", 1)[-1].split("?")[0]
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
        if not filename or filename in (".", "..") or ".." in filename:
            filename = f"download_{task_id}.nc"
        target_path = target_dir / filename

        self._start(task_id, "连接 AVISO+ TDS…")
        session = aviso_http.AvisoSession(username, password)
        tmp_path = target_path.with_suffix(target_path.suffix + ".part")

        with self._aviso_sem:
            if token is not None and self._run_token.get(task_id) != token:
                return
            if task.cancel_gen != self._cancel_gen or task.status == STATUS_CANCELLED:
                self._finish(task_id, STATUS_CANCELLED, "已取消")
                return
            if task.status == STATUS_PAUSED:
                return

            if target_path.exists() and not force:
                existing_mb = target_path.stat().st_size / (1024 * 1024)
                verdict = self._is_complete(task, target_path, session, source)
                if verdict:
                    self._finish(
                        task_id, STATUS_DONE, f"已存在，跳过 · {existing_mb:.1f} MB（{verdict}）",
                        path=str(target_path), received_mb=existing_mb, verified=True,
                    )
                    return

            self._update(task_id, status=STATUS_RUNNING, message="下载中")

            downloaded_ok = False
            last_err = ""
            retry_note = ""
            resume_note = ""
            expected_total = 0

            for attempt in range(3):
                if task.status == STATUS_PAUSED:
                    return
                if task.pause_requested:
                    self._update(task_id, status=STATUS_PAUSED, pause_requested=False, speed_mbps=0.0,
                                 message=f"已暂停 · 已下载 {task.received_mb:.1f} MB，可继续")
                    self.save_state()
                    return
                if attempt:
                    wait = (2, 5)[min(attempt - 1, 1)]
                    self._update(task_id, message=f"下载失败，{wait}s 后重试（第 {attempt + 1}/3 次）")
                    time.sleep(wait)
                    retry_note = f" · 重试 {attempt} 次后成功"

                def _cancelled() -> bool:
                    return (task.cancel_gen != self._cancel_gen
                            or task.status in (STATUS_CANCELLED, STATUS_PAUSED)
                            or task.pause_requested
                            or (token is not None and self._run_token.get(task_id) != token))

                speed_win = {"t": 0.0, "bytes": 0, "ema": 0.0}
                emit_win = {"t": 0.0}

                def _progress(received: int) -> None:
                    now = time.time()
                    if not speed_win["t"]:
                        speed_win["t"], speed_win["bytes"] = now, received
                    dt = now - speed_win["t"]
                    if dt >= 0.5:
                        inst = (received - speed_win["bytes"]) / dt / (1024 * 1024)
                        prev = speed_win["ema"]
                        speed_win["ema"] = inst if prev <= 0 else prev * 0.65 + inst * 0.35
                        speed_win["t"], speed_win["bytes"] = now, received
                        emit_win["t"] = now
                        self._update(task_id, received_mb=received / (1024 * 1024),
                                     speed_mbps=max(0.0, speed_win["ema"]))
                    elif now - emit_win["t"] >= 0.25:
                        emit_win["t"] = now
                        self._update(task_id, received_mb=received / (1024 * 1024))

                try:
                    received, total, resumed_from = _download_to_file(
                        session, source, tmp_path, cancel_check=_cancelled, on_progress=_progress
                    )
                    if total and received != total:
                        raise RuntimeError(f"下载不完整：{received}/{total} 字节")
                    expected_total = total
                    if resumed_from:
                        resume_note = f" · 断点续传（从 {resumed_from / (1024 * 1024):.1f} MB 继续）"
                    tmp_path.replace(target_path)
                    downloaded_ok = True
                    break
                except DownloadCancelled:
                    if token is not None and self._run_token.get(task_id) != token:
                        return
                    if task.pause_requested or task.status == STATUS_PAUSED:
                        self._update(task_id, status=STATUS_PAUSED, pause_requested=False, speed_mbps=0.0,
                                     message=f"已暂停 · 已下载 {task.received_mb:.1f} MB，可继续")
                        self.save_state()
                        return
                    tmp_path.unlink(missing_ok=True)
                    self._finish(task_id, STATUS_CANCELLED, "已取消")
                    return
                except HttpStatusError as exc:
                    if exc.status == 401:
                        last_err = "AVISO+ 凭据无效，请重新登录"
                    elif exc.status == 403:
                        last_err = "当前 AVISO+ 账号未订阅 L3_LR_SSH，请到 AVISO+ 注册页勾选产品"
                    elif exc.status == 404:
                        last_err = "AVISO+ 文件不存在或当前账号未订阅（HTTP 404）"
                    else:
                        last_err = str(exc)
                    if exc.status < 500 and exc.status != 429:
                        self._finish(task_id, STATUS_ERROR, last_err)
                        return
                    continue
                except Exception as exc:  # noqa: BLE001
                    last_err = str(exc)
                    continue

        if not downloaded_ok:
            self._finish(task_id, STATUS_ERROR, f"下载失败：{last_err}")
            return

        size_bytes = 0
        downloaded_mb = 0.0
        try:
            size_bytes = target_path.stat().st_size
            downloaded_mb = size_bytes / (1024 * 1024)
        except OSError:
            pass

        # AVISO 不提供官方 MD5：以 Content-Length 校验为准，同时计算本地 SHA-256 写入清单
        verified = bool(expected_total and size_bytes == expected_total)
        sha256 = _checksum_file(target_path, "sha256")
        if sha256:
            self._record_aviso_manifest(target_path, sha256, size_bytes, source)
        len_note = " · 长度校验" if verified else ""

        self._finish(
            task_id,
            STATUS_DONE,
            f"完成 · {downloaded_mb:.1f} MB{len_note}{resume_note}{retry_note}",
            path=str(target_path),
            received_mb=downloaded_mb,
            checksum=sha256,
            checksum_algo="SHA256" if sha256 else "",
            verified=verified,
        )

    # -------------------------------------------------------------- 持久化（M9）

    STATE_LIMIT = 200  # 状态文件保留的最近任务数

    def _state_path(self) -> Path:
        return self.root / "queue-state.json"

    def save_state(self) -> None:
        """任务快照落盘（M9）：最近 N 条含 terminal 历史。

        只在任务状态切换点调用（enqueue/取消/完成/清理），进度更新不落盘。
        写盘失败静默——持久化不能反过来影响下载本身。
        """
        if not self._persist_state:
            return
        try:
            with self._lock:
                tasks = [self._tasks[i].to_dict() for i in self._order if i in self._tasks]
            tasks = tasks[-self.STATE_LIMIT:]
            self.root.mkdir(parents=True, exist_ok=True)
            path = self._state_path()
            tmp = path.with_suffix(f".tmp.{threading.get_ident()}")
            tmp.write_text(
                json.dumps({"saved_at": time.time(), "tasks": tasks}, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except (OSError, TypeError):
            pass

    def _restore_state(self) -> None:
        """从状态文件恢复队列（M9）：历史可见；queued/running 自动续跑。"""
        path = self._state_path()
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        raw = data.get("tasks") or []
        max_id = 0
        for item in raw[-self.STATE_LIMIT:]:
            try:
                old_id = str(item.get("id") or "")
                num = int(old_id.lstrip("t") or 0)
                max_id = max(max_id, num)
                task = DownloadTask(
                    id=old_id,
                    granule_ur=str(item.get("granule_ur") or ""),
                    title=str(item.get("title") or ""),
                    collection=str(item.get("collection") or ""),
                    size_mb=float(item.get("size_mb") or 0.0),
                    backend=str(item.get("backend") or "earthaccess"),
                    checksum=str(item.get("checksum") or ""),
                    checksum_algo=str(item.get("checksum_algo") or ""),
                    url=str(item.get("url") or ""),
                )
                task.cancel_gen = self._cancel_gen
                # 恢复判据必须看**存盘时的状态**：DownloadTask 的默认 status 是 queued，
                # 不显式还原就会把「已取消/已完成/失败」的历史任务全部当成待办复活，
                # 服务一重启就重下一遍用户明确不要的文件（M24）。
                restored_status = str(item.get("status") or STATUS_QUEUED)
                if restored_status in (STATUS_QUEUED, STATUS_RUNNING):
                    if bool(item.get("pause_requested")):
                        # 服务在「正在暂停」的瞬间退出：视为暂停已生效，别自动续跑
                        task.status = STATUS_PAUSED
                        task.received_mb = float(item.get("received_mb") or 0.0)
                        task.message = "已暂停（服务重启前请求的暂停）"
                        resume = False
                    else:
                        task.status = STATUS_QUEUED
                        task.message = "服务重启，恢复下载"
                        resume = True
                else:
                    task.status = restored_status
                    task.message = str(item.get("message") or "")
                    task.received_mb = float(item.get("received_mb") or 0.0)
                    task.path = str(item.get("path") or "")
                    task.finished_at = float(item.get("finished_at") or 0.0)
                    resume = False
            except (ValueError, TypeError):
                continue
            with self._lock:
                if task.id in self._tasks:
                    continue
                self._tasks[task.id] = task
                self._order.append(task.id)
            if resume and task.url:
                self._spawn(task.id, False)
        self._counter = max(self._counter, max_id)

    # -------------------------------------------------------------- 状态

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            tasks = [self._tasks[i].to_dict() for i in self._order if i in self._tasks]
        counts: dict[str, int] = {}
        total_mb = 0.0
        done_mb = 0.0
        for t in tasks:
            counts[t["status"]] = counts.get(t["status"], 0) + 1
            total_mb += t["size_mb"]
            if t["status"] == STATUS_DONE:
                done_mb += t["received_mb"] or t["size_mb"]
        return {
            "tasks": tasks,
            "counts": counts,
            "total": len(tasks),
            "total_mb": round(total_mb, 1),
            "done_mb": round(done_mb, 1),
            "root": str(self.root),
        }

    def _remove_tasks_locked(self, task_ids: list[str]) -> tuple[int, list[Path], list[str]]:
        """在锁内安全摘除指定任务，返回 (实际移除数, 待删 .part 列表, 实际移除 id 列表)。"""
        parts: list[Path] = []
        removed: list[str] = []
        for task_id in task_ids:
            task = self._tasks.get(task_id)
            if task is None:
                continue
            running = False
            if task.status == STATUS_RUNNING:
                # 令牌**留着**：worker 要靠它在检查点认出自己并负责清掉 .part；
                # 这里抢先 pop 会让它误以为已被接管，把半截文件留在盘上。
                running = True
                task.status = STATUS_CANCELLED
                task.message = "已取消"
                task.pause_requested = False
            elif task.status != STATUS_DONE:
                part = self._part_path(task)
                if part is not None:
                    parts.append(part)
            if not running:
                self._run_token.pop(task_id, None)
            self._tasks.pop(task_id, None)
            if task_id in self._order:
                self._order.remove(task_id)
            removed.append(task_id)
        return len(removed), parts, removed

    def clear_finished(self) -> int:
        """清除**已完成**的条目（M25）。"""
        with self._lock:
            victims = [i for i in self._order
                       if i in self._tasks and self._tasks[i].status == STATUS_DONE]
            count, parts, _ = self._remove_tasks_locked(victims)
        for part in parts:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
        self._emit({"type": "cleared", "removed": count})
        self.save_state()
        return count

    def clear_all(self) -> int:
        """清空整个队列（M37）：运行中任务置取消由 worker 清 .part，已完成不动最终文件。"""
        with self._lock:
            victims = [i for i in self._order if i in self._tasks]
            count, parts, _ = self._remove_tasks_locked(victims)
        for part in parts:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
        self._emit({"type": "cleared", "removed": count})
        self.save_state()
        return count

    def delete_tasks(self, task_ids: list[str]) -> int:
        """批量删除指定条目（M37）：复用单条删除的安全与 .part 清理规则。"""
        if not task_ids:
            return 0
        with self._lock:
            count, parts, removed = self._remove_tasks_locked(task_ids)
        for part in parts:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
        if count:
            ev: dict[str, Any] = {"type": "deleted", "ids": removed}
            if len(removed) == 1:
                ev["id"] = removed[0]
            self._emit(ev)
            self.save_state()
        return count

    def delete_task(self, task_id: str) -> bool:
        """删除单个条目（M30）。"""
        return self.delete_tasks([task_id]) > 0

    def _part_path(self, task: DownloadTask) -> Path | None:
        """任务对应的 ``.part`` 路径（与 worker 的命名规则一致，仅用于清理）。"""
        source = task.url or task.granule_ur
        if not source.startswith("http"):
            return None
        filename = source.rsplit("/", 1)[-1].split("?")[0].replace("\\", "/").rsplit("/", 1)[-1]
        if not filename or filename in (".", "..") or ".." in filename or not task.collection:
            return None
        try:
            cdir = _safe_collection_dir(self.root, task.collection)
        except ValueError:
            return None
        return cdir / (filename + ".part")

    def get_task(self, task_id: str) -> DownloadTask | None:
        """按 id 取任务（只读）。"""
        with self._lock:
            return self._tasks.get(task_id)

    def cancel_task(self, task_id: str) -> bool:
        """行级取消（M6）：queued 立即标记；running 在下一个分块检查点停下。"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.status not in (STATUS_QUEUED, STATUS_RUNNING):
                return False
            task.status = STATUS_CANCELLED
            task.message = "已取消"
            task.speed_mbps = 0.0  # 取消后不该还挂着上一秒的网速
        self._emit({"type": "task", "task": task.to_dict()})
        self.save_state()
        return True

    def pause_task(self, task_id: str) -> dict[str, Any]:
        """暂停一个任务（M30）：**保留**已下部分，随时可以继续。

        排队中的直接落 paused（worker 没启动）；下载中的只**发出暂停请求**，
        等 worker 在分块检查点停下并写回最终字节数后才落 paused——
        这期间的「继续」会被告知稍候，避免两个 worker 同时写同一个 .part。
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return {"ok": False, "id": task_id, "message": "任务不存在",
                        "code": "not_found"}
            if task.status == STATUS_RUNNING:
                if task.pause_requested:
                    return {"ok": True, "id": task_id, "message": "正在暂停"}
                task.pause_requested = True
                task.speed_mbps = 0.0
                task.message = "正在暂停…（已下载部分会保留）"
                requested = True
            elif task.status == STATUS_QUEUED:
                task.status = STATUS_PAUSED
                task.speed_mbps = 0.0
                task.message = "已暂停"
                requested = False
            else:
                return {"ok": False, "id": task_id, "message": "当前状态不可暂停",
                        "code": "bad_state"}
        self._emit({"type": "task", "task": task.to_dict()})
        self.save_state()
        return {"ok": True, "id": task_id,
                "message": "正在暂停" if requested else "已暂停"}

    def pause_all(self, task_ids: list[str] | None = None) -> int:
        """「全部暂停 / 暂停所选」（M30/M38）：把指定（或全部）排队中/下载中的任务停住。

        ``task_ids`` 为 ``None`` 时作用于全部任务；传入列表时仅作用于所选任务。
        返回本次停下的任务数。
        """
        scope = set(task_ids) if task_ids is not None else None
        changed = 0
        with self._lock:
            for task in self._tasks.values():
                if scope is not None and task.id not in scope:
                    continue
                if task.status == STATUS_RUNNING:
                    task.pause_requested = True
                    task.speed_mbps = 0.0
                    task.message = "正在暂停…（已下载部分会保留）"
                    changed += 1
                elif task.status == STATUS_QUEUED:
                    task.status = STATUS_PAUSED
                    task.speed_mbps = 0.0
                    task.message = "已暂停"
                    changed += 1
        if changed:
            self._emit({"type": "paused_all", "count": changed})
            self.save_state()
        return changed

    def resume_task(self, task_id: str) -> dict[str, Any]:
        """继续一个已暂停的任务（M30）：从 ``.part`` 的现有字节数走 Range 续传。"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return {"ok": False, "id": task_id, "message": "任务不存在",
                        "code": "not_found"}
            if task.status != STATUS_PAUSED or task.pause_requested:
                message = "任务正在停下，稍候再继续" if task.pause_requested \
                    else "只有已暂停的任务可以继续"
                return {"ok": False, "id": task_id, "message": message,
                        "code": "bad_state"}
            task.status = STATUS_QUEUED
            task.speed_mbps = 0.0
            task.cancel_gen = self._cancel_gen
            task.message = "继续下载（断点续传）"
        self._emit({"type": "task", "task": task.to_dict()})
        self.save_state()
        # force=False：已存在且确实完整就跳过，否则从 .part 接着下
        self._spawn(task.id, False)
        return {"ok": True, "id": task_id, "message": "已继续下载"}

    def resume_all(self, task_ids: list[str] | None = None) -> dict[str, int]:
        """「全部继续 / 继续所选」（M31/M38）：把指定（或全部）已暂停任务恢复为排队并续传。

        ``task_ids`` 为 ``None`` 时作用于全部任务；传入列表时仅作用于所选任务。
        返回 ``{"count": 已恢复, "pending": 仍在停下的}``。
        """
        scope = set(task_ids) if task_ids is not None else None
        ids: list[str] = []
        pending = 0
        with self._lock:
            for task in self._tasks.values():
                if scope is not None and task.id not in scope:
                    continue
                if task.status == STATUS_RUNNING and task.pause_requested:
                    pending += 1
                elif task.status == STATUS_PAUSED and not task.pause_requested:
                    task.status = STATUS_QUEUED
                    task.speed_mbps = 0.0
                    task.cancel_gen = self._cancel_gen
                    task.message = "继续下载（断点续传）"
                    ids.append(task.id)
        if ids:
            self._emit({"type": "resumed_all", "count": len(ids)})
            self.save_state()
            for task_id in ids:
                # force=False：已存在且确实完整就跳过，否则从 .part 接着下
                self._spawn(task_id, False)
        return {"count": len(ids), "pending": pending}

    def retry_task(self, task_id: str) -> dict[str, Any]:
        """重试：**原地复位**同一个条目（M25），不新建。

        早前是「新建一条 + 旧的留着」：同一个文件在队列里出现两行，
        点几次重试就多几行。现在：

        * 复用同一个 id —— 行数不变；
        * 已经在跑/排队的 → **直接忽略**（重复点击只算一次）；
        * done → 强制重下（force=True）；error/cancelled → 已存在且完整则跳过（force=False）。

        返回 ``{"ok": bool, "id": str, "message": str}``。
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return {"ok": False, "id": task_id, "message": "任务不存在",
                        "code": "not_found"}
            if task.status in (STATUS_QUEUED, STATUS_RUNNING):
                # 已经排上了：重复点击不再排第二遍。
                # noop=1 表示「这是幂等命中，不是错误」——服务端据此回 200，
                # 前端弹一句中性提示，而不是红色报错。
                return {"ok": False, "id": task_id, "noop": True,
                        "message": "该任务已在队列中，无需重复重试"}
            if task.status not in (STATUS_ERROR, STATUS_CANCELLED, STATUS_DONE):
                return {"ok": False, "id": task_id, "message": "当前状态不可重试",
                        "code": "bad_state"}
            force = task.status == STATUS_DONE
            task.status = STATUS_QUEUED
            task.received_mb = 0.0
            task.speed_mbps = 0.0
            task.message = "等待重新下载" if force else "等待重试"
            task.path = ""
            task.started_at = 0.0
            task.finished_at = 0.0
            task.verified = False
            task.cancel_gen = self._cancel_gen
        self._emit({"type": "task", "task": task.to_dict()})
        self.save_state()
        self._spawn(task.id, force)
        return {"ok": True, "id": task.id, "message": "已重新入队"}

    def cancel_all(self) -> None:
        # 只递增代际号：在跑/在排的任务由 worker 在入口或下一个分块自查代际后取消，
        # 新入队任务携带最新代际不受影响（共享 Event 的旧实现取消过一次就失效）
        self._cancel_gen += 1
        with self._lock:
            for task_id, task in self._tasks.items():
                if task.status in (STATUS_QUEUED, STATUS_RUNNING):
                    task.status = STATUS_CANCELLED
                    task.message = "已取消"
                    task.pause_requested = False
        self._emit({"type": "cancelled"})
        self.save_state()

    def shutdown(self) -> None:
        # M7：递增代际号让运行中任务在下一个分块检查点停下——旧 Event 已无人读
        # （D1 改代际号时留下的回归：Ctrl+C 时 GB 级下载会把进程退出挂住）
        self._cancel_gen += 1
        self._cancel.set()  # 兜底信号，语义已由代际号接管
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._aviso_pool.shutdown(wait=False, cancel_futures=True)

    # -------------------------------------------------------------- 内部

    def _start(self, task_id: str, message: str) -> None:
        self._update(task_id, status=STATUS_RUNNING, message=message,
                     started_at=time.time(), speed_mbps=0.0, pause_requested=False)

    def _update(self, task_id: str, **kwargs: Any) -> None:
        snap: dict[str, Any] | None = None
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            for key, value in kwargs.items():
                if hasattr(task, key):
                    setattr(task, key, value)
            snap = task.to_dict()
        self._emit({"type": "task", "task": snap})

    def _finish(self, task_id: str, status: str, message: str, **kwargs: Any) -> None:
        kwargs.setdefault("speed_mbps", 0.0)  # 结束的任务不该挂着上一秒的网速
        kwargs.setdefault("pause_requested", False)
        self._update(task_id, status=status, message=message, finished_at=time.time(), **kwargs)
        with self._lock:
            self._run_token.pop(task_id, None)  # 收尾后不再需要令牌
        self.save_state()

    def _emit(self, event: dict[str, Any]) -> None:
        if not self.on_event:
            return
        try:
            self.on_event(event)
        except Exception:  # noqa: BLE001 - 事件钩子不应影响下载
            pass


def earthaccess_available() -> bool:
    """当前解释器能不能用 earthaccess（下载后端）。

    换个环境启动界面（常见于用 conda/系统 python 而不是项目 .venv）时，
    earthaccess 往往没装——界面照常能开，但一点下载就报
    ``ModuleNotFoundError: earthaccess``。启动时先问一句，别等用户踩。
    """
    try:
        import earthaccess  # noqa: PLC0415, F401
    except ImportError:
        return False
    return True


def runtime_warnings() -> list[str]:
    """启动自检：把「点下载才会炸」的问题提前到启动时说清楚。"""
    warns: list[str] = []
    if not earthaccess_available():
        warns.append(
            "当前解释器没有安装 earthaccess，下载会失败（ModuleNotFoundError: earthaccess）。"
            "请改用项目自带的 .venv\\Scripts\\python.exe run.py 启动。"
        )
    return warns


def _download_to_file(
    session: Any,
    url: str,
    tmp_path: Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
    on_progress: Callable[[int], None] | None = None,
    timeout: int = 300,
) -> tuple[int, int, int]:
    """把 url 流式落到 tmp_path，支持 HTTP Range 断点续传。

    返回 ``(已落盘字节, 目标总字节, 本次续传的起始偏移)``。

    * ``.part`` 已有字节 → 发 ``Range: bytes=<n>-``：
      服务端回 **206** 就追加接着下；回 **200**（不支持续传）→ 从头重下；
      回 **416** → 看服务端给的真实总长：一样长就是已下完；
      本地比服务端还长 → 半截文件不可信 → 丢掉 Range 从头来。
    * 取消 → 抛 :class:`DownloadCancelled`（调用方删半截文件）。
    * 网络异常 → 直接抛出，**半截文件保留**，下次接着下（M24）。
    """
    have = tmp_path.stat().st_size if tmp_path.exists() else 0
    return _stream_fetch(session, url, tmp_path, have, cancel_check, on_progress, timeout)


def _stream_fetch(
    session: Any,
    url: str,
    tmp_path: Path,
    have: int,
    cancel_check: Callable[[], bool] | None,
    on_progress: Callable[[int], None] | None,
    timeout: int,
    allow_retry: bool = True,
) -> tuple[int, int, int]:
    """带 Range 的那一次请求；416 且本地不可信时，不带 Range 重来一次。"""
    headers = {"Range": f"bytes={have}-"} if have else {}
    with session.get(url, stream=True, timeout=timeout, headers=headers) as resp:
        status = getattr(resp, "status_code", 200)
        if status == 416:
            # 请求的范围越界：本地已经不比服务端短。
            # 服务端会在 Content-Range 里给出真实总长；本地比它还大 = 半截文件不可信
            # （比如被两个进程同时写过），不能当成「已下完」，要从头来。
            remote_total = 0
            cr = str(resp.headers.get("content-range") or "")
            if "/" in cr:
                try:
                    remote_total = int(cr.rsplit("/", 1)[-1].strip())
                except ValueError:
                    remote_total = 0
            if remote_total and have != remote_total:
                if allow_retry:
                    return _stream_fetch(session, url, tmp_path, 0, cancel_check,
                                         on_progress, timeout, allow_retry=False)
                return 0, remote_total, 0
            return have, remote_total or have, have
        if status not in (200, 206):
            raise HttpStatusError(status)
        resumed = have > 0 and status == 206
        if have and not resumed:
            have = 0  # 服务端不认 Range → 只能从头下
        elif resumed:
            cr = str(resp.headers.get("content-range") or "").strip()
            if cr.lower().startswith("bytes "):
                span_part = cr[6:].split("/", 1)[0].strip()
                if "-" in span_part:
                    try:
                        range_start = int(span_part.split("-", 1)[0].strip())
                        if range_start != have:
                            have = 0
                            resumed = False
                    except ValueError:
                        pass
        try:
            cl = int(resp.headers.get("content-length") or 0)
        except (TypeError, ValueError):
            cl = 0
        total = (cl + have) if cl > 0 else 0
        received = have
        tmp_path.parent.mkdir(parents=True, exist_ok=True)
        with tmp_path.open("ab" if resumed else "wb") as f:
            for chunk in resp.iter_content(chunk_size=256 * 1024):
                if cancel_check is not None and cancel_check():
                    raise DownloadCancelled()
                if not chunk:
                    continue
                f.write(chunk)
                received += len(chunk)
                if on_progress is not None:
                    on_progress(received)
    return received, total, have


def disk_free(path: str | Path) -> float:
    """返回指定目录所在磁盘的剩余空间（GB）。"""
    try:
        usage = shutil.disk_usage(str(path))
        return usage.free / (1024**3)
    except OSError:
        return 0.0


def reveal_in_file_manager(path: str | Path) -> tuple[bool, str]:
    """在系统文件管理器里定位到该文件（M25）。

    浏览器打不开本地目录，所以这一步由服务端做：Windows 用
    ``explorer /select,"路径"``（选中该文件），其它平台退回打开所在目录。
    返回 ``(是否成功, 说明)``。
    """
    target = Path(path)
    if not target.exists():
        return False, "文件已不在磁盘上（可能被移动或删除）"
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(target)])  # noqa: S603
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target)])  # noqa: S603
        else:
            subprocess.Popen(["xdg-open", str(target.parent)])  # noqa: S603
    except OSError as exc:
        return False, f"打开目录失败：{exc}"
    return True, str(target)


def _checksum_file(path: Path, algo: str = "md5") -> str:
    """计算文件校验和（分块读，避免大文件占内存）。"""
    import hashlib  # noqa: PLC0415

    digests = {
        "md5": hashlib.md5,
        "sha256": hashlib.sha256,
        "sha1": hashlib.sha1,
    }
    factory = digests.get(algo.lower())
    if factory is None:
        return ""
    digest = factory()
    try:
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()
