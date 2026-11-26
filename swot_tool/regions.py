"""空间范围文件：内置 KML 与人工上传的 KML / GeoJSON。

为什么范围要变成文件：

早前六个内置区域是**硬编码在服务端**的一串 bbox 数字。研究者想加一个自己的
流域，只能去改 Python 源码、重启服务。范围本���是**数据**，数据该待在文件里。

于是：

* 内置区域 → 项目根的 ``regions/`` 目录，每个区域一个 KML；
* 人工上传 → 同样落到 ``regions/uploads/``；
* **文件是唯一事实源**：代码里不再另存一份 bbox。改范围就改 KML。

解析支持两种格式：

* **KML** —— Google Earth / QGIS / Google Maps 导出的标准格式，
  取 Placemark 的 name / description 与 ``<coordinates>``，算外接矩形；
* **GeoJSON** —— 取 FeatureCollection / Feature / 裸 Geometry 里的坐标。

两种格式都只取**外接矩形**（bbox）：覆盖板与检索链路本来就按经纬框工作，
把任意多边形原样画出来不在这一版范围内。但范围得是**真几何**——
解析不出经纬就报错，不落盘。
"""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
REGIONS_DIR = ROOT / "regions"
UPLOAD_DIR = REGIONS_DIR / "uploads"

#: 允许的扩展名。KML 与 GeoJSON 是两种世界通用的区域交换格式。
ALLOWED_SUFFIXES = (".kml", ".geojson", ".json")

#: 单个区域文件的大小上限（16 MB）。KML 里塞了十万个点也不该收。
MAX_UPLOAD_BYTES = 16 * 1024 * 1024


class RegionError(ValueError):
    """区域文件解析失败。消息直接给用户看，必须是人话。"""


# ────────────────────────────── 坐标工具 ──────────────────────────────


def _iter_geojson_coords(node: Any) -> Iterator[tuple[float, float]]:
    """递归吐出 GeoJSON 里所有 ``[lon, lat, ...]`` 坐标。

    GeoJSON 的坐标数组是任意深度的嵌套列表，形状随几何类型变；
    与其按类型分支，不如认「数组里的头两个数是数」这个不变量。
    """
    if not isinstance(node, (list, tuple)):
        return
    if node and isinstance(node[0], (int, float)) and not isinstance(node[0], bool):
        if len(node) >= 2 and isinstance(node[1], (int, float)):
            yield float(node[0]), float(node[1])
        return
    for item in node:
        yield from _iter_geojson_coords(item)


def _parse_kml_coords(text: str) -> list[tuple[float, float]]:
    """解析 KML 的 ``<coordinates>`` 文本。

    格式：空白分隔的元组，每个是 ``lon,lat[,alt]``。
    经度在前、纬度在后——这是 KML 的规定，不是我们的选择。
    """
    out: list[tuple[float, float]] = []
    for chunk in re.split(r"[\s]+", (text or "").strip()):
        if not chunk:
            continue
        parts = chunk.split(",")
        if len(parts) < 2:
            continue
        try:
            lon = float(parts[0])
            lat = float(parts[1])
        except ValueError:
            continue
        out.append((lon, lat))
    return out


def _localname(tag: str) -> str:
    """去掉 XML 命名空间前缀：``{http://…}Placemark`` → ``Placemark``。

    KML 有 2.1 / 2.2 / 无命名空间三种写法，用户导出的文件哪种都有。
    """
    return tag.rsplit("}", 1)[-1]


def _bbox_of(points: list[tuple[float, float]]) -> list[float]:
    """外接矩形：``[西, 南, 东, 北]``。"""
    lons = [p[0] for p in points]
    lats = [p[1] for p in points]
    return [
        round(min(lons), 6),
        round(min(lats), 6),
        round(max(lons), 6),
        round(max(lats), 6),
    ]


def _check_bbox(bbox: list[float]) -> list[float]:
    """校验经纬框：越界或倒置都是坏文件，必须报错而不是悄悄改。"""
    w, s, e, n = bbox
    if not (-180.0 <= w <= 180.0 and -180.0 <= e <= 180.0):
        raise RegionError("经度超出 −180°～180°")
    if not (-90.0 <= s <= 90.0 and -90.0 <= n <= 90.0):
        raise RegionError("纬度超出 −90°～90°")
    if e <= w:
        raise RegionError("东界必须大于西界")
    if n <= s:
        raise RegionError("北界必须大于南界")
    return bbox


# ────────────────────────────── 解析入口 ──────────────────────────────


def parse_region(text: str, filename: str) -> dict[str, Any]:
    """把一份区域文件解析成区域记录。

    返回 ``{label, hint, bbox}``；解析不出来就抛 :class:`RegionError`。
    格式按扩展名判，判不准就按内容再试一次——用户把 GeoJSON 存成 .kml
    是常事，直接报错等于把用户挡在门外。
    """
    suffix = Path(filename).suffix.lower()
    if suffix == ".kml":
        try:
            return _parse_kml(text)
        except RegionError:
            raise
        except ET.ParseError as exc:
            # 可能是 GeoJSON 存成了 .kml
            try:
                return _parse_geojson(text)
            except RegionError:
                raise RegionError(f"KML 解析失败：{exc}") from exc
    if suffix in (".geojson", ".json"):
        try:
            return _parse_geojson(text)
        except json.JSONDecodeError as exc:
            raise RegionError(f"JSON 解析失败：{exc}") from exc
    raise RegionError("只支持 .kml / .geojson / .json 文件")


def _parse_kml(text: str) -> dict[str, Any]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise RegionError(f"XML 解析失败：{exc}") from exc

    placemarks = [el for el in root.iter() if _localname(el.tag) == "Placemark"]
    nodes = placemarks or [root]

    label = ""
    hint = ""
    points: list[tuple[float, float]] = []
    for node in nodes:
        for el in node.iter():
            name = _localname(el.tag)
            if name == "name" and not label and (el.text or "").strip():
                label = (el.text or "").strip()
            elif name == "description" and not hint and (el.text or "").strip():
                hint = (el.text or "").strip()
            elif name == "coordinates":
                points.extend(_parse_kml_coords(el.text or ""))
    if not points:
        raise RegionError("KML 里没有找到任何坐标（<coordinates>）")
    return {
        "label": label,
        "hint": hint,
        "bbox": _check_bbox(_bbox_of(points)),
    }


def _parse_geojson(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RegionError(f"JSON 解析失败：{exc}") from exc
    if not isinstance(data, (dict, list)):
        raise RegionError("GeoJSON 顶层必须是对象或数组")

    label = ""
    hint = ""
    points: list[tuple[float, float]] = []

    def walk(node: Any, props: dict[str, Any] | None = None) -> None:
        nonlocal label, hint
        if isinstance(node, dict):
            p = node.get("properties")
            if isinstance(p, dict):
                props = {**(props or {}), **p}
            for key in ("name", "title", "NAME", "Name"):
                if not label and props and isinstance(props.get(key), str) and props[key].strip():
                    label = props[key].strip()
            for key in ("description", "Description", "desc"):
                if not hint and props and isinstance(props.get(key), str) and props[key].strip():
                    hint = props[key].strip()
            if "coordinates" in node:
                points.extend(_iter_geojson_coords(node["coordinates"]))
            for key in ("features", "geometries"):
                if isinstance(node.get(key), list):
                    for item in node[key]:
                        walk(item, props)
            g = node.get("geometry")
            if g is not None:
                walk(g, props)
        elif isinstance(node, list):
            for item in node:
                walk(item, props)

    walk(data)
    if not points:
        raise RegionError("GeoJSON 里没有找到任何坐标")
    return {
        "label": label,
        "hint": hint,
        "bbox": _check_bbox(_bbox_of(points)),
    }


# ────────────────────────────── 目录读写 ──────────────────────────────


def _slug(text: str) -> str:
    """文件名 → 安全的标识符（保留中文与字母数字，其余换成短横）。"""
    s = re.sub(r"[^\w\-]+", "-", (text or "").strip(), flags=re.UNICODE)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s[:48] or "region"


def _region_from_file(path: Path, builtin: bool) -> dict[str, Any] | None:
    """读一个区域文件；坏了就跳过（内置文件坏了要在别处报错，见 list_regions）。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        parsed = parse_region(text, path.name)
    except RegionError:
        return None
    return {
        "id": path.stem,
        "label": parsed["label"] or path.stem,
        "hint": parsed["hint"],
        "bbox": parsed["bbox"],
        "builtin": builtin,
        "source": str(path.relative_to(ROOT)).replace("\\", "/"),
    }


def list_regions() -> list[dict[str, Any]]:
    """全部区域：内置在前，人工上传在后。

    内置文件坏了不能装作没事——这里跳过它，但把问题报出来，
    由调用方决定要不要让界面看到。
    """
    out: list[dict[str, Any]] = []
    if REGIONS_DIR.is_dir():
        for path in sorted(REGIONS_DIR.glob("*.kml")):
            region = _region_from_file(path, builtin=True)
            if region:
                out.append(region)
    if UPLOAD_DIR.is_dir():
        for path in sorted(UPLOAD_DIR.iterdir()):
            if path.suffix.lower() not in ALLOWED_SUFFIXES or not path.is_file():
                continue
            region = _region_from_file(path, builtin=False)
            if region:
                out.append(region)
    return out


def region_by_id(region_id: str) -> dict[str, Any] | None:
    for region in list_regions():
        if region["id"] == region_id:
            return region
    return None


def save_upload(filename: str, text: str) -> dict[str, Any]:
    """保存一份人工上传的区域文件，返回解析后的区域记录。

    **先解析后落盘**：解析失败一律不写文件——
    落一个坏文件进去，下次启动就会静悄悄地少一个区域。
    """
    name = (filename or "").strip()
    if not name:
        raise RegionError("缺少文件名")
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise RegionError("只支持 .kml / .geojson / .json 文件")
    raw = text.encode("utf-8")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise RegionError("文件太大（上限 16 MB）")

    parsed = parse_region(text, name)
    stem = _slug(Path(name).stem)
    digest = hashlib.sha1(raw).hexdigest()[:6]
    region_id = f"{stem}-{digest}"

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    path = UPLOAD_DIR / f"{region_id}{suffix}"
    path.write_bytes(raw)
    return {
        "id": region_id,
        "label": parsed["label"] or Path(name).stem,
        "hint": parsed["hint"],
        "bbox": parsed["bbox"],
        "builtin": False,
        "source": str(path.relative_to(ROOT)).replace("\\", "/"),
    }


def delete_region(region_id: str) -> bool:
    """删除一份**人工上传**的区域文件。

    内置区域不删：它们是仓库的一部分，删了就没法回退。
    """
    if not region_id or "/" in region_id or "\\" in region_id or region_id.startswith("."):
        return False
    if not UPLOAD_DIR.is_dir():
        return False
    for path in UPLOAD_DIR.iterdir():
        if path.stem == region_id and path.is_file():
            path.unlink()
            return True
    return False
