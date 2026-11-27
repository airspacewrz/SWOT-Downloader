"""一键打包生成 SWOT 控制台 OTA 发行物（ZIP + .sha256 + ota-manifest.json）。

仅收集受管程序文件（swot_tool/、web/、scripts/、regions/*.kml、run.py、requirements.txt、README.md），
自动排除 SWOT_data/、.git/、.venv*/、__pycache__/、.pytest_cache/、dist/ 与 regions/uploads/。
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from swot_tool.ota.config import DEFAULT_GITHUB_REPO, validate_github_repo, validate_url
from swot_tool.ota.manifest import parse_semver

MANAGED_DIRS = ("swot_tool", "web", "scripts")
MANAGED_ROOT_FILES = ("run.py", "requirements.txt", "README.md", "LICENSE", "test_environment.py")
EXCLUDED_DIR_NAMES = frozenset({"__pycache__", ".git", ".pytest_cache", "dist", "SWOT_data", "uploads"})
EXCLUDED_SUFFIXES = (".pyc", ".pyo")


def read_project_version(project_root: Path) -> str:
    """无副作用解析 swot_tool/__init__.py 中的 __version__ 常量。"""
    init_path = project_root / "swot_tool" / "__init__.py"
    tree = ast.parse(init_path.read_text(encoding="utf-8"), filename=str(init_path))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__version__":
                    val = ast.literal_eval(node.value)
                    if isinstance(val, str):
                        return parse_semver(val).normalized
    raise RuntimeError(f"无法从 {init_path} 解析 __version__")


def _iter_managed_files(project_root: Path) -> Iterable[tuple[Path, str]]:
    """枚举待打包的文件列表（绝对路径, ZIP 内 POSIX 相对路径）。"""
    for dir_name in MANAGED_DIRS:
        base = project_root / dir_name
        if not base.is_dir():
            continue
        for file_path in sorted(base.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(project_root)
            if any(part in EXCLUDED_DIR_NAMES or part.startswith(".venv") for part in rel.parts):
                continue
            if file_path.suffix.lower() in EXCLUDED_SUFFIXES or file_path.name == ".DS_Store":
                continue
            yield file_path, rel.as_posix()

    regions_dir = project_root / "regions"
    if regions_dir.is_dir():
        for file_path in sorted(regions_dir.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(project_root)
            if "uploads" in rel.parts or any(part in EXCLUDED_DIR_NAMES for part in rel.parts):
                continue
            if file_path.name == ".DS_Store":
                continue
            yield file_path, rel.as_posix()

    for file_name in MANAGED_ROOT_FILES:
        file_path = project_root / file_name
        if file_path.is_file():
            yield file_path, file_name


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def build_release(
    *,
    project_root: Path = ROOT,
    output_dir: Path,
    version: str | None = None,
    repo: str = "",
    base_url: str = "",
    min_python: str = "3.12",
    notes: str = "",
    prerelease: bool = False,
) -> dict[str, object]:
    """生成 ZIP、.sha256 与 ota-manifest.json 并返回产物摘要。"""
    sv = parse_semver(version or read_project_version(project_root))
    ver = sv.normalized
    tag_name = f"v{ver}"
    is_pre = bool(prerelease or sv.prerelease)

    out_dir = output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"swot-console-{ver}.zip"
    zip_path = out_dir / zip_name
    sha_path = out_dir / f"{zip_name}.sha256"
    manifest_path = out_dir / "ota-manifest.json"

    if base_url.strip():
        asset_url = validate_url(base_url.strip()).rstrip("/") + f"/{zip_name}"
    else:
        effective_repo = repo.strip() or DEFAULT_GITHUB_REPO.strip()
        if not effective_repo:
            raise ValueError("必须指定 --repo 或 --base-url")
        clean_repo = validate_github_repo(effective_repo)
        asset_url = f"https://github.com/{clean_repo}/releases/download/{tag_name}/{zip_name}"

    files = list(_iter_managed_files(project_root))
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for abs_path, arcname in files:
            zf.write(abs_path, arcname=arcname)

    digest = _sha256_file(zip_path)
    size_bytes = zip_path.stat().st_size
    sha_path.write_text(f"{digest}  {zip_name}\n", encoding="utf-8")

    manifest = {
        "version": ver,
        "tag_name": tag_name,
        "asset_url": asset_url,
        "sha256": digest,
        "size_bytes": size_bytes,
        "min_python": min_python.strip(),
        "notes": notes.strip(),
        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "prerelease": is_pre,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "version": ver,
        "zip_path": str(zip_path),
        "sha256_path": str(sha_path),
        "manifest_path": str(manifest_path),
        "sha256": digest,
        "size_bytes": size_bytes,
        "file_count": len(files),
        "asset_url": asset_url,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 SWOT 控制台 OTA 发行包（ZIP + SHA256 + Manifest）")
    parser.add_argument("--project-root", default=str(ROOT), help="项目根目录")
    parser.add_argument("--output-dir", default=str(ROOT / "dist"), help="输出目录（默认 dist/）")
    parser.add_argument("--version", default="", help="覆盖版本号（默认读取 swot_tool/__init__.py）")
    parser.add_argument("--repo", default="", help="GitHub 仓库（owner/repo），用于生成 Release 下载 URL")
    parser.add_argument("--base-url", default="", help="自定义静态文件托管 HTTPS 基础 URL")
    parser.add_argument("--min-python", default="3.12", help="最低 Python 版本要求")
    parser.add_argument("--notes", default="", help="更新说明正文")
    parser.add_argument("--notes-file", default="", help="从文件读取更新说明")
    parser.add_argument("--prerelease", action="store_true", help="标记为预发布版本")
    args = parser.parse_args(argv)

    notes = args.notes
    if args.notes_file:
        notes = Path(args.notes_file).read_text(encoding="utf-8")

    summary = build_release(
        project_root=Path(args.project_root),
        output_dir=Path(args.output_dir),
        version=args.version or None,
        repo=args.repo,
        base_url=args.base_url,
        min_python=args.min_python,
        notes=notes,
        prerelease=bool(args.prerelease),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
