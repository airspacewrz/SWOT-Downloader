"""OTA 安全解压（防 Zip-Slip）、全量备份、载荷覆盖与独立进程替换启动器。"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from .manifest import OtaError

# 受保护路径：升级备份、新包覆盖与回滚过程绝对不允许修改或删除的用户数据/运行环境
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

_MAX_ZIP_FILES = 5000
_MAX_ZIP_UNCOMPRESSED_BYTES = 250 * 1024 * 1024  # 250 MiB


def retry_fs(fn: Callable[[], Any], *, attempts: int = 6, delay: float = 0.25) -> Any:
    """在 Windows 下遇到瞬时文件占用（PermissionError）时短暂重试。"""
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


def _is_protected_root_entry(name: str) -> bool:
    if name in PROTECTED_ROOT_NAMES:
        return True
    return any(name.startswith(prefix) for prefix in PROTECTED_PREFIXES)


def _is_symlink_zipinfo(info: zipfile.ZipInfo) -> bool:
    unix_mode = (info.external_attr >> 16) & 0o170000
    return unix_mode == stat.S_IFLNK


def _validate_zip_member(name: str) -> PurePosixPath:
    normalized = name.replace("\\", "/")
    if not normalized or normalized.startswith("/"):
        raise OtaError(f"检测到非法绝对路径条目: {name!r}", code="unsafe_zip")
    if len(normalized) >= 2 and normalized[1] == ":":
        raise OtaError(f"检测到含盘符的路径条目: {name!r}", code="unsafe_zip")
    pure = PurePosixPath(normalized)
    for part in pure.parts:
        if part in {"", ".", ".."} or ":" in part:
            raise OtaError(f"检测到路径穿越条目（Zip-Slip）: {name!r}", code="unsafe_zip")
    return pure


def find_payload_root(stage_dir: Path) -> Path:
    """定位解压目录中的有效应用根目录（支持平铺或单层顶层目录包裹）。"""
    if (stage_dir / "swot_tool" / "__init__.py").is_file() and (
        stage_dir / "web" / "index.html"
    ).is_file():
        return stage_dir

    children = [p for p in stage_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]
    if len(children) == 1:
        nested = children[0]
        if (nested / "swot_tool" / "__init__.py").is_file() and (
            nested / "web" / "index.html"
        ).is_file():
            return nested

    raise OtaError(
        "更新包结构无效：未找到 swot_tool/__init__.py 与 web/index.html",
        code="invalid_package",
    )


def safe_extract_zip(zip_path: str | Path, stage_dir: str | Path) -> Path:
    """安全解压 ZIP 到清空后的 stage_dir，严格防御 Zip-Slip、符号链接与解压炸弹。"""
    src = Path(zip_path)
    dest = Path(stage_dir)
    if dest.exists():
        retry_fs(lambda: shutil.rmtree(dest))
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()

    total_uncompressed = 0
    file_count = 0

    with zipfile.ZipFile(src, "r") as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ZIP_FILES:
            raise OtaError("更新包内文件数量超出安全上限", code="unsafe_zip")

        for info in infos:
            if _is_symlink_zipinfo(info):
                raise OtaError(f"拒绝包含符号链接的压缩包条目: {info.filename}", code="unsafe_zip")

            pure = _validate_zip_member(info.filename)
            if info.is_dir():
                target_dir = (dest / Path(*pure.parts)).resolve()
                if not target_dir.is_relative_to(dest_resolved):
                    raise OtaError(f"检测到目录路径逃逸: {info.filename}", code="unsafe_zip")
                target_dir.mkdir(parents=True, exist_ok=True)
                continue

            file_count += 1
            total_uncompressed += max(0, info.file_size)
            if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
                raise OtaError("更新包解压体积超过安全上限（250 MiB）", code="unsafe_zip")

            target_file = (dest / Path(*pure.parts)).resolve()
            if not target_file.is_relative_to(dest_resolved):
                raise OtaError(f"检测到文件路径逃逸: {info.filename}", code="unsafe_zip")

            target_file.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_fh, target_file.open("wb") as dst_fh:
                shutil.copyfileobj(src_fh, dst_fh, length=65536)

    return find_payload_root(dest)


def _ignore_pycache_and_uploads(_dir: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        if name == "__pycache__" or name.endswith((".pyc", ".pyo")):
            ignored.add(name)
    return ignored


def _copy_managed_regions(src_regions: Path, dst_regions: Path) -> None:
    """同步 regions/ 下的内置静态文件，绝对不触碰 regions/uploads/。"""
    if not src_regions.is_dir():
        return
    dst_regions.mkdir(parents=True, exist_ok=True)
    for item in src_regions.iterdir():
        if item.name == "uploads":
            continue
        target = dst_regions / item.name
        if item.is_dir():
            if target.exists():
                retry_fs(lambda t=target: shutil.rmtree(t))
            shutil.copytree(item, target, ignore=_ignore_pycache_and_uploads)
        elif item.is_file():
            retry_fs(lambda s=item, t=target: shutil.copy2(s, t))


def apply_payload_dir(payload_dir: str | Path, app_root: str | Path) -> None:
    """将已验证的载荷目录安全覆盖到 app_root，绝不修改受保护的用户数据与虚拟环境。"""
    src_root = Path(payload_dir)
    dst_root = Path(app_root)

    if not (src_root / "swot_tool" / "__init__.py").is_file():
        raise OtaError("待安装载荷缺少 swot_tool/__init__.py", code="invalid_package")
    if not (src_root / "web" / "index.html").is_file():
        raise OtaError("待安装载荷缺少 web/index.html", code="invalid_package")

    staged: list[tuple[Path, Path, Path]] = []
    try:
        for dir_name in MANAGED_DIRS:
            src_dir = src_root / dir_name
            dst_dir = dst_root / dir_name
            if not src_dir.is_dir():
                continue
            stage_new = dst_root / f".{dir_name}.ota_new"
            stage_old = dst_root / f".{dir_name}.ota_old"
            if stage_new.exists():
                retry_fs(lambda p=stage_new: shutil.rmtree(p))
            if stage_old.exists():
                retry_fs(lambda p=stage_old: shutil.rmtree(p))
            shutil.copytree(src_dir, stage_new, ignore=_ignore_pycache_and_uploads)
            staged.append((dst_dir, stage_new, stage_old))
    except Exception:
        for _, stage_new, _ in staged:
            if stage_new.exists():
                shutil.rmtree(stage_new, ignore_errors=True)
        raise

    swapped: list[tuple[Path, Path, bool]] = []
    try:
        for dst_dir, stage_new, stage_old in staged:
            had_old = dst_dir.exists()
            if had_old:
                retry_fs(lambda p=dst_dir, o=stage_old: os.replace(p, o))
            retry_fs(lambda n=stage_new, p=dst_dir: os.replace(n, p))
            swapped.append((dst_dir, stage_old, had_old))

        _copy_managed_regions(src_root / "regions", dst_root / "regions")

        for file_name in MANAGED_ROOT_FILES:
            src_file = src_root / file_name
            dst_file = dst_root / file_name
            if src_file.is_file() and not _is_protected_root_entry(file_name):
                tmp_file = dst_root / f".{file_name}.ota_tmp"
                retry_fs(lambda s=src_file, t=tmp_file: shutil.copy2(s, t))
                retry_fs(lambda t=tmp_file, d=dst_file: os.replace(t, d))
    except Exception:
        for dst_dir, stage_old, had_old in reversed(swapped):
            if dst_dir.exists():
                try:
                    retry_fs(lambda p=dst_dir: shutil.rmtree(p))
                except OSError:
                    pass
            if had_old and stage_old.exists():
                try:
                    retry_fs(lambda o=stage_old, p=dst_dir: os.replace(o, p))
                except OSError:
                    pass
        for _, stage_new, _ in staged:
            if stage_new.exists():
                shutil.rmtree(stage_new, ignore_errors=True)
        raise

    for _, stage_old, _ in staged:
        if stage_old.exists():
            shutil.rmtree(stage_old, ignore_errors=True)


def create_backup(
    app_root: str | Path,
    backups_root: str | Path,
    *,
    current_version: str,
    target_version: str = "",
    keep: int = 3,
) -> dict[str, Any]:
    """备份当前受管应用文件并清理过期备份（默认保留最近 3 个）。"""
    src_root = Path(app_root)
    root = Path(backups_root)
    root.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    safe_ver = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in current_version)
    backup_id = f"{ts}_v{safe_ver}"
    suffix = 1
    while (root / backup_id).exists() or (root / f".{backup_id}.tmp").exists():
        suffix += 1
        backup_id = f"{ts}_v{safe_ver}_{suffix}"

    tmp_dir = root / f".{backup_id}.tmp"
    final_dir = root / backup_id
    payload_dir = tmp_dir / "payload"
    payload_dir.mkdir(parents=True, exist_ok=True)

    try:
        for dir_name in MANAGED_DIRS:
            src_dir = src_root / dir_name
            if src_dir.is_dir():
                shutil.copytree(src_dir, payload_dir / dir_name, ignore=_ignore_pycache_and_uploads)

        _copy_managed_regions(src_root / "regions", payload_dir / "regions")

        for file_name in MANAGED_ROOT_FILES:
            src_file = src_root / file_name
            if src_file.is_file() and not _is_protected_root_entry(file_name):
                shutil.copy2(src_file, payload_dir / file_name)

        meta = {
            "id": backup_id,
            "version": current_version,
            "target_version": target_version,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "app_root": str(src_root),
        }
        (tmp_dir / "manifest.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_dir, final_dir)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    prune_backups(root, keep=keep)
    return {**meta, "path": str(final_dir)}


def list_backups(backups_root: str | Path) -> list[dict[str, Any]]:
    """按创建时间倒序列出所有完整可用的本地备份。"""
    root = Path(backups_root)
    if not root.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for entry in root.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        manifest_path = entry / "manifest.json"
        payload_init = entry / "payload" / "swot_tool" / "__init__.py"
        if not manifest_path.is_file() or not payload_init.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        items.append({
            "id": str(data.get("id") or entry.name),
            "version": str(data.get("version") or "unknown"),
            "target_version": str(data.get("target_version") or ""),
            "created_at": str(data.get("created_at") or ""),
            "path": str(entry),
        })
    items.sort(key=lambda x: (x["created_at"], x["id"]), reverse=True)
    return items


def prune_backups(backups_root: str | Path, *, keep: int = 3) -> None:
    """只保留最近 keep 个有效备份，删除更早的历史备份。"""
    if keep < 1:
        return
    items = list_backups(backups_root)
    for stale in items[keep:]:
        stale_path = Path(stale["path"])
        if stale_path.is_dir():
            retry_fs(lambda p=stale_path: shutil.rmtree(p))


def restore_backup(backup_dir: str | Path, app_root: str | Path) -> str:
    """手动或自动回滚时将指定备份恢复至 app_root，并返回恢复后的版本号。"""
    b_dir = Path(backup_dir)
    manifest_path = b_dir / "manifest.json"
    payload_dir = b_dir / "payload"
    if not manifest_path.is_file() or not payload_dir.is_dir():
        raise OtaError(f"备份目录无效或已损坏: {b_dir}", code="backup_not_found")
    meta = json.loads(manifest_path.read_text(encoding="utf-8"))
    apply_payload_dir(payload_dir, app_root)
    return str(meta.get("version") or "unknown")


def spawn_apply_helper(job: dict[str, Any], *, app_root: Path, data_root: Path) -> subprocess.Popen[bytes]:
    """将独立升级辅助脚本拷贝到 <data_root>/.ota/runtime_helper.py 并以分离进程方式拉起。"""
    src_helper = app_root / "scripts" / "ota_apply_helper.py"
    if not src_helper.is_file():
        raise OtaError(f"缺少升级辅助脚本: {src_helper}", code="helper_missing")

    ota_work = data_root / ".ota"
    ota_work.mkdir(parents=True, exist_ok=True)
    runtime_helper = ota_work / "runtime_helper.py"
    shutil.copy2(src_helper, runtime_helper)

    job_path = ota_work / "apply_job.json"
    job_tmp = ota_work / "apply_job.json.tmp"
    job_tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(job_tmp, job_path)

    log_path = ota_work / "helper_launch.log"
    python_exe = str(job.get("python_exe") or sys.executable)
    cmd = [python_exe, str(runtime_helper), "--job", str(job_path)]

    popen_kwargs: dict[str, Any] = {
        "cwd": str(ota_work),
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        popen_kwargs["creationflags"] = detached | new_group
    else:
        popen_kwargs["start_new_session"] = True

    with log_path.open("ab") as log_fh:
        popen_kwargs["stdout"] = log_fh
        popen_kwargs["stderr"] = subprocess.STDOUT
        return subprocess.Popen(cmd, **popen_kwargs)


__all__ = [
    "MANAGED_DIRS",
    "MANAGED_ROOT_FILES",
    "PROTECTED_PREFIXES",
    "PROTECTED_ROOT_NAMES",
    "apply_payload_dir",
    "create_backup",
    "find_payload_root",
    "list_backups",
    "prune_backups",
    "restore_backup",
    "retry_fs",
    "safe_extract_zip",
    "spawn_apply_helper",
]
