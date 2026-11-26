"""SWOT 数据集目录。

PO.DAAC 目前在线的 SWOT 相关集合共 117 个（112 个 ``SWOT_*`` 卫星任务集合 +
5 个 ``PRESWOT_HYDRO_*`` 发射前水文参考序列），其中 ``SWOT_*`` 主体分成两代版本：

* ``_D``     —— Version D，现行版本（2023 年后重制）
* ``_2.0``   —— Version C 的旧版本号，仍在线但已被取代

旧脚本里写死的 ``SWOT_L2_HR_PIXC_2.0`` 属于后者。这里把两代都保留，
但默认只推荐 ``_D``，并在界面上标出「现行 / 遗留」。

本模块只依赖标准库，可以脱离 earthaccess 单独使用。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Iterable

DATA_DIR = Path(__file__).parent / "data"
SNAPSHOT_PATH = DATA_DIR / "cmr_collections.json"

CMR_COLLECTIONS_URL = (
    "https://cmr.earthdata.nasa.gov/search/collections.umm_json"
    "?provider=POCLOUD&short_name=SWOT*&short_name=PRESWOT_HYDRO*"
    "&options[short_name][pattern]=true&page_size=500"
)

EARTHDATA_SEARCH_URL = "https://search.earthdata.nasa.gov/search?q=SWOT"


# --------------------------------------------------------------------------
# 中文元数据：只覆盖常用集合，未收录的集合仍会从 CMR 自动发现
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class CollectionMeta:
    """人工维护的集合说明。"""

    short_name: str
    name_cn: str
    level: str  # L1 / L2 / L3 / L4 / AUX
    group: str  # 界面分组键
    fmt: str
    coverage: str
    summary: str
    note: str = ""
    pdd: str = ""
    best_for: str = ""


_PDD_BASE = "https://archive.podaac.earthdata.nasa.gov/podaac-ops-cumulus-docs/web-misc/swot_mission_docs/pdd"

CURATED: tuple[CollectionMeta, ...] = (
    # ---------------- L1 基础数据 ----------------
    CollectionMeta(
        "SWOT_L1B_HR_SLC_D", "KaRIn 单视复数 (SLC)", "L1", "L1 基础数据",
        "netCDF", "64 × 64 km · 半幅条带",
        "高分辨率单视复数雷达影像，每根天线各一组，是做干涉处理和相位解缠的起点。",
        "体量大；一般只在需要自建干涉产品时才下载。",
        f"{_PDD_BASE}/D-56410_SWOT_Product_Description_L1B_HR_SLC_20250224a_RevC_clean_sig_final.pdf",
        "自建干涉像、自定义反演",
    ),
    CollectionMeta(
        "SWOT_L1B_LR_INTF_D", "低速率干涉图 (INTF)", "L1", "L1 基础数据",
        "netCDF", "全幅条带 · 9 个多普勒波束",
        "星上生成的干涉图，已做相位偏差改正，用于快速查看干涉质量。",
        pdd=f"{_PDD_BASE}/D-56405_SWOT_Product_Description_L1B_LR_INTF_20250224a_RevC_clean_sig.pdf",
        best_for="快速评估干涉质量、区域筛选",
    ),
    CollectionMeta(
        "SWOT_L1_DORIS_RINEX_1.0", "DORIS 导航数据", "L1", "辅助数据",
        "RINEX", "沿轨离散点",
        "星载 DORIS 接收机记录的定位观测，用于轨道解算。", best_for="精密轨道解算",
    ),
    CollectionMeta(
        "SWOT_L1_GPSP_RINEX_1.0", "星载 GPS 原始观测 (GPSP)", "L1", "辅助数据",
        "RINEX", "沿轨离散点",
        "星载 GPS 载荷（GPSP）记录的伪距与载波相位原始观测（RINEX），与 DORIS 配合用于精密定轨。",
        best_for="精密轨道解算",
    ),
    CollectionMeta(
        "SWOT_MOE_1.0", "中精度轨道 (MOE)", "AUX", "辅助数据",
        "netCDF", "全球",
        "中等精度轨道星历（每日 26 小时位置与速度矢量文件），延迟约 1.5 天，用于前向快速处理。",
        best_for="快速定轨",
    ),
    CollectionMeta(
        "SWOT_POE_2.0", "精密轨道 (POE)", "AUX", "辅助数据",
        "netCDF", "全球",
        "精密轨道星历（每日 26 小时质心位置与速度矢量文件），延迟小于 35 天（通常约 21–30 天）。",
        best_for="最终成果定轨",
    ),
    CollectionMeta(
        "SWOT_ATTD_RECONST_2.0", "卫星重构姿态数据 (ATTD)", "AUX", "辅助数据",
        "netCDF", "全球",
        "由星载陀螺仪与星敏感器联合重构的卫星姿态四元数（每日 26 小时文件），表征 KaRIn 基准系与地心惯性系的旋转关系。",
        "该集合数据停更于 2025-05-06（CMR 标记 SUPERSEDED）。",
    ),
    # ---------------- L2 陆地水文 ----------------
    CollectionMeta(
        "SWOT_L2_HR_PIXC_D", "像素云 (PIXC)", "L2", "L2 陆地水文",
        "netCDF", "64 × 64 km · 半幅条带",
        "水掩膜像元点云，含地理化水位、后向散射、几何/水文改正字段与质量标志。",
        "陆水研究的主力产品，单个瓦片约 100–800 MB。",
        f"{_PDD_BASE}/D-56411_SWOT_Product_Description_L2_HR_PIXC_20250224a_RevC_clean_sig_final.pdf",
        "洪水淹没范围、水深反演、水体提取",
    ),
    CollectionMeta(
        "SWOT_L2_HR_PIXCVec_D", "像素云矢量属性 (PIXCVec)", "L2", "L2 陆地水文",
        "netCDF", "64 × 64 km · 半幅条带",
        "像素云的辅助矢量属性：像元归属到哪条河/哪个湖，以及河湖尺度平均后的高程约束定位。",
        "做河/湖尺度分析时与 PIXC 配套使用。",
        best_for="像元与河段/湖泊的关联",
    ),
    CollectionMeta(
        "SWOT_L2_HR_RiverSP_D", "河流单次过境矢量", "L2", "L2 陆地水文",
        "Shapefile", "全幅条带 · 约 10 km 河段",
        "河段（Reach）与节点（Node）矢量，含水面高程、水面坡度、河宽以及反演流量。",
        "同一集合里 Reach 与 Node 两种文件，用 granule 名过滤区分。",
        f"{_PDD_BASE}/D-56413_SWOT_Product_Description_L2_HR_RiverSP_20250224a_RevC_clean_sig_final.pdf",
        "河流流量、水面坡度、河宽变化",
    ),
    CollectionMeta(
        "SWOT_L2_HR_LakeSP_D", "湖泊单次过境矢量", "L2", "L2 陆地水文",
        "Shapefile", "全幅条带",
        "湖泊矢量，含水面高程、面积与蓄量变化；数据库外新发现的湖泊也在其中。",
        f"{_PDD_BASE}/SWOT-TN-CDM-0673-CNES_Product_Description_L2_HR_LakeSP_20250307_RevC_signed.pdf",
        "湖泊水位、蓄量、面积变化",
    ),
    CollectionMeta(
        "SWOT_L2_HR_Raster_D", "栅格水位与淹没 (Raster)", "L2", "L2 陆地水文",
        "netCDF", "约 128 × 128 km 场景",
        "UTM 投影下的栅格化水面高程与淹没范围，含水域面积、水体比例、后向散射等。",
        "可直接进 GIS；分辨率 100 m 与 250 m 分成两个集合。",
        f"{_PDD_BASE}/D-56416_SWOT_Product_Description_L2_HR_Raster_20250224a_RevC_clean_sig_final.pdf",
        "直接制图、水体掩膜、面积统计",
    ),
    CollectionMeta(
        "SWOT_L2_HR_Raster_100m_D", "栅格产品 100 m", "L2", "L2 陆地水文",
        "netCDF", "约 128 × 128 km 场景", "100 m 分辨率的栅格水位与淹没范围。",
        best_for="小水体、小支流",
    ),
    CollectionMeta(
        "SWOT_L2_HR_Raster_250m_D", "栅格产品 250 m", "L2", "L2 陆地水文",
        "netCDF", "约 128 × 128 km 场景", "250 m 分辨率的栅格水位与淹没范围。",
        best_for="大范围流域概览",
    ),
    CollectionMeta(
        "SWOT_L2_HR_RiverAvg_D", "河流周期平均聚合", "L2", "L2 陆地水文",
        "Shapefile", "按水文分区", "把一个 21 天周期内同一分区的多轨过境聚合成一张河网。",
        best_for="流域尺度汇总、水文分区统计",
    ),
    CollectionMeta(
        "SWOT_L2_HR_LakeAvg_D", "湖泊周期平均聚合", "L2", "L2 陆地水文",
        "Shapefile", "按水文分区", "把一个 21 天周期内同一分区的湖泊过境聚合成一张湖网。",
        best_for="流域尺度湖泊汇总",
    ),
    # ---------------- L2 海洋 ----------------
    CollectionMeta(
        "SWOT_L2_LR_SSH_D", "海面高度 (SSH)", "L2", "L2 海洋",
        "netCDF", "2 × 2 km 网格 · 250 m 原生",
        "海面高度、海面高度距平、风速、有效波高。", best_for="海洋环流、潮汐、风暴潮",
    ),
    CollectionMeta(
        "SWOT_L2_LR_SSH_BASIC_D", "SSH 基础算法", "L2", "L2 海洋",
        "netCDF", "条带网格", "SSH 的基础算法分支，修正更保守。", best_for="基础对比检验",
    ),
    CollectionMeta(
        "SWOT_L2_LR_SSH_EXPERT_D", "SSH 专家算法", "L2", "L2 海洋",
        "netCDF", "条带网格", "SSH 的专家算法分支，水动力改正更充分。", best_for="精细海洋应用",
    ),
    CollectionMeta(
        "SWOT_L2_LR_SSH_WINDWAVE_D", "SSH 风浪分支", "L2", "L2 海洋",
        "netCDF", "条带网格", "针对风浪环境专门调参的 SSH 分支。", best_for="高风速海况",
    ),
    CollectionMeta(
        "SWOT_L2_LR_SSH_UNSMOOTHED_D", "SSH 未平滑分支", "L2", "L2 海洋",
        "netCDF", "条带网格", "保留原始分辨率、未做额外平滑的 SSH 分支。", best_for="小尺度信号",
    ),
    CollectionMeta(
        "SWOT_L2_LR_PreCalSSH_D", "预校准 SSH", "L2", "L2 海洋",
        "netCDF", "条带网格", "交叉点精化校准前（Pre-Crossover）的快速海面高度产品，用于近实时海面监测。", best_for="近实时海况分析",
    ),
    CollectionMeta(
        "SWOT_L2_LR_PreCalSSH_BASIC_D", "预校准 SSH 基础", "L2", "L2 海洋",
        "netCDF", "条带网格", "交叉点精化校准前（Pre-Crossover）的基础算法分支。",
    ),
    CollectionMeta(
        "SWOT_L2_LR_PreCalSSH_EXPERT_D", "预校准 SSH 专家", "L2", "L2 海洋",
        "netCDF", "条带网格", "交叉点精化校准前（Pre-Crossover）的专家算法分支。",
    ),
    CollectionMeta(
        "SWOT_L2_LR_PreCalSSH_WINDWAVE_D", "预校准 SSH 风浪", "L2", "L2 海洋",
        "netCDF", "条带网格", "交叉点精化校准前（Pre-Crossover）的风浪分支。",
    ),
    CollectionMeta(
        "SWOT_L2_LR_PreCalSSH_UNSMOOTHED_D", "预校准 SSH 未平滑", "L2", "L2 海洋",
        "netCDF", "条带网格", "交叉点精化校准前（Pre-Crossover）的未平滑分支。",
    ),
    # ---------------- L2 辅助/星载 ----------------
    CollectionMeta(
        "SWOT_L2_NALT_GDR_D", "星载测高计 GDR", "L2", "L2 海洋",
        "netCDF", "沿轨离散点", "类似 Jason 系列的星载测高计数据，精密轨道定轨。",
    ),
    CollectionMeta(
        "SWOT_L2_NALT_IGDR_D", "星载测高计 IGDR", "L2", "L2 海洋",
        "netCDF", "沿轨离散点", "GDR 的初步轨道版本，延迟约 1.5 天。",
    ),
    CollectionMeta(
        "SWOT_L2_NALT_OGDR_D", "星载测高计 OGDR", "L2", "L2 海洋",
        "netCDF", "沿轨离散点", "GDR 的星上预测轨道版本，延迟约 7 小时。",
    ),
    CollectionMeta(
        "SWOT_L2_RAD_GDR_D", "辐射计 GDR", "L2", "L2 海洋",
        "netCDF", "距星底点 ±30 km", "湿对流层含量、大气衰减、云液水、水汽、风速。",
    ),
    CollectionMeta(
        "SWOT_L2_RAD_IGDR_D", "辐射计 IGDR", "L2", "L2 海洋",
        "netCDF", "距星底点 ±30 km", "辐射计初步轨道版本。",
    ),
    CollectionMeta(
        "SWOT_L2_RAD_OGDR_D", "辐射计 OGDR", "L2", "L2 海洋",
        "netCDF", "距星底点 ±30 km", "辐射计星上预测轨道版本。",
    ),
    # ---------------- L4 河流流量 ----------------
    CollectionMeta(
        "SWOT_L4_HR_DAWG_SOS_DISCHARGE_V3", "Sword of Science 河流流量 V3", "L4", "L4 综合产品",
        "netCDF", "SWORD 河网结构",
        "DAWG 工作组基于 L2 河流矢量反演的流量，含无约束与有测站约束两种分支，"
        "含先验信息与流量时间序列。",
        "目前唯一在线的 L4 集合；直接给流量，不必自己反演。",
        best_for="直接获取河流流量序列",
    ),
)

CURATED_BY_NAME: dict[str, CollectionMeta] = {m.short_name: m for m in CURATED}

# 遗留版本（Version C，short_name 以 _2.0 结尾）到现行版本的映射（共 35 项，全量对齐 CMR）
LEGACY_TO_CURRENT: dict[str, str] = {
    "SWOT_L1B_HR_SLC_2.0": "SWOT_L1B_HR_SLC_D",
    "SWOT_L1B_LR_INTF_2.0": "SWOT_L1B_LR_INTF_D",
    "SWOT_L2_HR_PIXC_2.0": "SWOT_L2_HR_PIXC_D",
    "SWOT_L2_HR_PIXCVec_2.0": "SWOT_L2_HR_PIXCVec_D",
    "SWOT_L2_HR_Raster_2.0": "SWOT_L2_HR_Raster_D",
    "SWOT_L2_HR_Raster_100m_2.0": "SWOT_L2_HR_Raster_100m_D",
    "SWOT_L2_HR_Raster_250m_2.0": "SWOT_L2_HR_Raster_250m_D",
    "SWOT_L2_HR_RiverSP_2.0": "SWOT_L2_HR_RiverSP_D",
    "SWOT_L2_HR_RiverSP_node_2.0": "SWOT_L2_HR_RiverSP_node_D",
    "SWOT_L2_HR_RiverSP_reach_2.0": "SWOT_L2_HR_RiverSP_reach_D",
    "SWOT_L2_HR_LakeSP_2.0": "SWOT_L2_HR_LakeSP_D",
    "SWOT_L2_HR_LakeSP_obs_2.0": "SWOT_L2_HR_LakeSP_obs_D",
    "SWOT_L2_HR_LakeSP_prior_2.0": "SWOT_L2_HR_LakeSP_prior_D",
    "SWOT_L2_HR_LakeSP_unassigned_2.0": "SWOT_L2_HR_LakeSP_unassigned_D",
    "SWOT_L2_HR_LakeAvg_2.0": "SWOT_L2_HR_LakeAvg_D",
    "SWOT_L2_HR_RiverAvg_2.0": "SWOT_L2_HR_RiverAvg_D",
    "SWOT_L2_LR_SSH_2.0": "SWOT_L2_LR_SSH_D",
    "SWOT_L2_LR_SSH_BASIC_2.0": "SWOT_L2_LR_SSH_BASIC_D",
    "SWOT_L2_LR_SSH_EXPERT_2.0": "SWOT_L2_LR_SSH_EXPERT_D",
    "SWOT_L2_LR_SSH_WINDWAVE_2.0": "SWOT_L2_LR_SSH_WINDWAVE_D",
    "SWOT_L2_LR_SSH_UNSMOOTHED_2.0": "SWOT_L2_LR_SSH_UNSMOOTHED_D",
    "SWOT_L2_NALT_GDR_2.0": "SWOT_L2_NALT_GDR_D",
    "SWOT_L2_NALT_GDR_GDR_2.0": "SWOT_L2_NALT_GDR_GDR_D",
    "SWOT_L2_NALT_GDR_SGDR_2.0": "SWOT_L2_NALT_GDR_SGDR_D",
    "SWOT_L2_NALT_GDR_SSHA_2.0": "SWOT_L2_NALT_GDR_SSHA_D",
    "SWOT_L2_NALT_IGDR_2.0": "SWOT_L2_NALT_IGDR_D",
    "SWOT_L2_NALT_IGDR_GDR_2.0": "SWOT_L2_NALT_IGDR_GDR_D",
    "SWOT_L2_NALT_IGDR_SGDR_2.0": "SWOT_L2_NALT_IGDR_SGDR_D",
    "SWOT_L2_NALT_IGDR_SSHA_2.0": "SWOT_L2_NALT_IGDR_SSHA_D",
    "SWOT_L2_NALT_OGDR_2.0": "SWOT_L2_NALT_OGDR_D",
    "SWOT_L2_NALT_OGDR_GDR_2.0": "SWOT_L2_NALT_OGDR_GDR_D",
    "SWOT_L2_NALT_OGDR_SSHA_2.0": "SWOT_L2_NALT_OGDR_SSHA_D",
    "SWOT_L2_RAD_GDR_2.0": "SWOT_L2_RAD_GDR_D",
    "SWOT_L2_RAD_IGDR_2.0": "SWOT_L2_RAD_IGDR_D",
    "SWOT_L2_RAD_OGDR_2.0": "SWOT_L2_RAD_OGDR_D",
}

# Version C（`_2.0` 短名）最后一次观测数据停在 2025-05-03；
# Version D 自 2025-05-05 开始接续并持续至今。
LEGACY_FROZEN_AT = "2025-05-03"
CURRENT_SINCE = "2025-05-05"

# 没有人工元数据的集合（多为遗留版本与变体分支），从短名推导中文标签。
# 规则按「长串优先」匹配，避免 PIXC 抢走 PIXCVec、SHA 抢走 SSHA。
_CN_RULES: tuple[tuple[str, str], ...] = tuple(sorted(
    (
        # ── 模拟数据（北美大陆 / 海面高度）──
        ("SIMULATED_L2_KARIN_SSH_ECCO_LLC4320_CALVAL", "模拟 KaRIn 海面高度 · ECCO 标定"),
        ("SIMULATED_L2_KARIN_SSH_ECCO_LLC4320_SCIENCE", "模拟 KaRIn 海面高度 · ECCO 科研"),
        ("SIMULATED_L2_KARIN_SSH_GLORYS_CALVAL", "模拟 KaRIn 海面高度 · GLORYS 标定"),
        ("SIMULATED_L2_KARIN_SSH_GLORYS_SCIENCE", "模拟 KaRIn 海面高度 · GLORYS 科研"),
        ("SIMULATED_L2_NADIR_SSH_ECCO_LLC4320_CALVAL", "模拟星载测高海面高度 · ECCO 标定"),
        ("SIMULATED_L2_NADIR_SSH_ECCO_LLC4320_SCIENCE", "模拟星载测高海面高度 · ECCO 科研"),
        ("SIMULATED_L2_NADIR_SSH_GLORYS_CALVAL", "模拟星载测高海面高度 · GLORYS 标定"),
        ("SIMULATED_L2_NADIR_SSH_GLORYS_SCIENCE", "模拟星载测高海面高度 · GLORYS 科研"),
        ("SIMULATED_NA_CONTINENT_L2_HR_PIXCVEC", "模拟 · 北美大陆 像素云矢量属性"),
        ("SIMULATED_NA_CONTINENT_L2_HR_LAKESP", "模拟 · 北美大陆 湖泊单次过境"),
        ("SIMULATED_NA_CONTINENT_L2_HR_RIVERSP", "模拟 · 北美大陆 河流单次过境"),
        ("SIMULATED_NA_CONTINENT_L2_HR_RASTER", "模拟 · 北美大陆 栅格水位"),
        ("SIMULATED_NA_CONTINENT_L2_HR_PIXC", "模拟 · 北美大陆 像素云"),
        # ── 发射前水文基线（Pre-SWOT Hydrology）──
        ("PRESWOT_HYDRO_GRRATS_L2_DAILY_VIRTUAL_STATION_HEIGHTS", "发射前水文 · GRRATS 逐日河流水位与蓄量"),
        ("PRESWOT_HYDRO_GRRATS_L2_VIRTUAL_STATION_HEIGHTS", "发射前水文 · GRRATS 虚拟站河流水位"),
        ("PRESWOT_HYDRO_L2_GREALM_LAKE_HEIGHT", "发射前水文 · GREALM 全球湖库水位"),
        ("PRESWOT_HYDRO_L3_LAKE_RESEVOIR_AREA", "发射前水文 · 全球湖库水域面积"),
        ("PRESWOT_HYDRO_L4_LAKE_STORAGE_TIME_SERIES", "发射前水文 · 全球湖库蓄水量序列"),
        # ── 发射前 / 发射后试验 ──
        ("PRELAUNCH_L2_BPR", "发射前试验 · 海底压力计"),
        ("PRELAUNCH_L2_GLIDER", "发射前试验 · 滑翔机"),
        ("PRELAUNCH_L2_GPS", "发射前试验 · GPS 接收机"),
        ("PRELAUNCH_L2_PIES", "发射前试验 · PIES 回声测深仪"),
        ("PRELAUNCH_L2_PRAWLER", "发射前试验 · 水下爬行器"),
        ("PRELAUNCH_L2_SIOCTD", "发射前试验 · SIO 锚系 CTD"),
        ("PRELAUNCH_L2_WHOICTD", "发射前试验 · 温盐深剖面"),
        ("PRELAUNCH_L2_WW", "发射前试验 · 波浪剖面仪"),
        ("POSTLAUNCH_L1_MOORING", "发射后试验 · L1 号锚系站"),
        ("POSTLAUNCH_L2_MOORING", "发射后试验 · L2 号锚系站"),
        ("POSTLAUNCH_L3_MOORING", "发射后试验 · L3 号锚系站"),
        ("POSTLAUNCH_GLIDER", "发射后试验 · 滑翔机"),
        ("POSTLAUNCH_SHIPBOARD", "发射后试验 · 船载"),
        # ── 湖泊数据库 ──
        ("LAKEDATABASE_BASIN", "湖泊数据库 · 分区"),
        ("LAKEDATABASE_CAL", "湖泊数据库 · 定标"),
        ("LAKEDATABASE_NOM", "湖泊数据库 · 标称轨道"),
        # ── 陆地水文变体 ──
        ("LakeSP_obs", "湖泊单次过境矢量 · 仅观测"),
        ("LakeSP_prior", "湖泊单次过境矢量 · 先验"),
        ("LakeSP_unassigned", "湖泊单次过境矢量 · 未分配"),
        ("LakeSP", "湖泊单次过境矢量"),
        ("LakeAvg", "湖泊周期平均聚合"),
        ("RiverSP_reach", "河流单次过境矢量 · 河段"),
        ("RiverSP_node", "河流单次过境矢量 · 节点"),
        ("RiverSP", "河流单次过境矢量"),
        ("RiverAvg", "河流周期平均聚合"),
        ("PIXCVec", "像素云矢量属性"),
        ("Raster_100m", "栅格水位与淹没 · 100 m"),
        ("Raster_250m", "栅格水位与淹没 · 250 m"),
        ("Raster", "栅格水位与淹没"),
        ("PIXC", "像素云"),
        # ── 海面高度分支 ──
        ("PreCalSSH_BASIC", "预校准海面高度 · 基础算法"),
        ("PreCalSSH_EXPERT", "预校准海面高度 · 专家算法"),
        ("PreCalSSH_WINDWAVE", "预校准海面高度 · 风浪分支"),
        ("PreCalSSH_UNSMOOTHED", "预校准海面高度 · 未平滑"),
        ("PreCalSSH", "预校准海面高度"),
        ("LR_SSH_BASIC", "海面高度 · 基础算法"),
        ("LR_SSH_EXPERT", "海面高度 · 专家算法"),
        ("LR_SSH_WINDWAVE", "海面高度 · 风浪分支"),
        ("LR_SSH_UNSMOOTHED", "海面高度 · 未平滑"),
        ("LR_SSH", "海面高度"),
        # ── 星载测高计 / 辐射计 ──
        ("NALT_GDR_SSHA", "星载测高计 GDR · 海面高度"),
        ("NALT_GDR_SGDR", "星载测高计 GDR · 精化地球物理"),
        ("NALT_GDR_GDR", "星载测高计 GDR · 地球物理"),
        ("NALT_IGDR_SSHA", "星载测高计 IGDR · 海面高度"),
        ("NALT_IGDR_SGDR", "星载测高计 IGDR · 精化地球物理"),
        ("NALT_IGDR_GDR", "星载测高计 IGDR · 地球物理"),
        ("NALT_OGDR_SSHA", "星载测高计 OGDR · 海面高度"),
        ("NALT_OGDR_NRTGPS", "星载测高计 OGDR · 近实时 GPS 定位"),
        ("NALT_OGDR_SGDR", "星载测高计 OGDR · 精化地球物理"),
        ("NALT_OGDR_GDR", "星载测高计 OGDR · 地球物理"),
        ("NALT_GDR", "星载测高计 GDR"),
        ("NALT_IGDR", "星载测高计 IGDR"),
        ("NALT_OGDR", "星载测高计 OGDR"),
        ("RAD_GDR", "辐射计 GDR"),
        ("RAD_IGDR", "辐射计 IGDR"),
        ("RAD_OGDR", "辐射计 OGDR"),
        # ── L1 基础数据 ──
        ("L1B_HR_SLC", "KaRIn 单视复数 (SLC)"),
        ("L1B_LR_INTF", "低速率干涉图 (INTF)"),
        # ── 其它 ──
        ("SAT_COM", "卫星质心位置"),
    ),
    key=lambda kv: len(kv[0]),
    reverse=True,
))

# 版本号尾巴：_D / _2.0 / _2.02 / _1.0 / _V1 …
_VERSION_TAIL = re.compile(r"_(?:2\.02|2\.0|1\.0|3\.0|D|V\d+)$")


def _derive_name_cn(short_name: str) -> str:
    """没有人工元数据时，从短名推导一个中文标签。

    遗留版本直接沿用现行版本的中文名——两代是同一个产品，
    不应该在目录里读作两个不同的东西。
    """
    current = LEGACY_TO_CURRENT.get(short_name)
    if current:
        meta = CURATED_BY_NAME.get(current)
        if meta:
            return meta.name_cn
    base = _VERSION_TAIL.sub("", short_name)
    for needle, cn in _CN_RULES:
        if needle in base:
            return cn
    return ""


# 遗留与子分支 / 辅助 / 试验 / 模拟集合的补充元数据：(格式, 覆盖范围, 中文说明)
EXTRA_META: dict[str, tuple[str, str, str]] = {
    # ── L2 陆地水文子分支 ──
    "SWOT_L2_HR_LakeSP_obs_D": (
        "Shapefile", "全幅条带",
        "只含本次过境实际观测到的湖泊矢量，含水位高程、面积与蓄量变化。",
    ),
    "SWOT_L2_HR_LakeSP_prior_D": (
        "Shapefile", "全幅条带",
        "只含先验湖泊数据库（PLD）收录的湖泊矢量，便于按固定湖泊编号做序列对比。",
    ),
    "SWOT_L2_HR_LakeSP_unassigned_D": (
        "Shapefile", "全幅条带",
        "未归入先验湖泊数据库也未独立成湖的边缘水体矢量，含临时蓄水区与洪泛水体。",
    ),
    "SWOT_L2_HR_RiverSP_reach_D": (
        "Shapefile", "全幅条带 · 约 10 km 河段",
        "约 10 km 河段（Reach）汇总矢量，含河段水面高程、水面坡度、河宽与反演流量。",
    ),
    "SWOT_L2_HR_RiverSP_node_D": (
        "Shapefile", "全幅条带 · 约 200 m 节点",
        "约 200 m 间距河道节点（Node）精细矢量，含沿程水位、河宽与质量标志。",
    ),
    # ── L2 星载测高计子分支 ──
    "SWOT_L2_NALT_GDR_GDR_D": (
        "netCDF", "沿轨离散点",
        "精密轨道（延迟约 60 天）星载测高计完整地球物理数据记录，含 20 Hz 波形与全部改正项。",
    ),
    "SWOT_L2_NALT_GDR_SGDR_D": (
        "netCDF", "沿轨离散点",
        "精密轨道星载测高计精化地球物理记录，含高频雷达回波波形用于自定义重跟踪。",
    ),
    "SWOT_L2_NALT_GDR_SSHA_D": (
        "netCDF", "沿轨离散点",
        "精密轨道星载测高计轻量海面高度异常（SSHA）精简记录，体积小、便于快速读取。",
    ),
    "SWOT_L2_NALT_IGDR_GDR_D": (
        "netCDF", "沿轨离散点",
        "初步轨道（延迟约 1.5 天）星载测高计完整地球物理数据记录，含 20 Hz 波形与改正项。",
    ),
    "SWOT_L2_NALT_IGDR_SGDR_D": (
        "netCDF", "沿轨离散点",
        "初步轨道星载测高计精化地球物理记录，含高频波形回波与主要地球物理改正。",
    ),
    "SWOT_L2_NALT_IGDR_SSHA_D": (
        "netCDF", "沿轨离散点",
        "初步轨道星载测高计轻量海面高度异常（SSHA）精简记录，用于近实时海面监测。",
    ),
    "SWOT_L2_NALT_OGDR_GDR_D": (
        "netCDF", "沿轨离散点",
        "星上预报轨道（延迟约 7 小时）星载测高计操作级地球物理数据记录，服务气象与海洋预报。",
    ),
    "SWOT_L2_NALT_OGDR_NRTGPS_D": (
        "netCDF", "沿轨离散点",
        "附带近实时 GPS 精密定轨数据的操作级星载测高记录，提高快速轨道产品高程精度。",
    ),
    "SWOT_L2_NALT_OGDR_SSHA_D": (
        "netCDF", "沿轨离散点",
        "星上预报轨道轻量海面高度异常（SSHA）操作级记录，延迟最短、体积精简。",
    ),
    # ── 先验湖泊数据库与卫星辅助 ──
    "SWOT_LAKEDATABASE_BASIN_2.02": (
        "SQLite", "按水文流域分区",
        "SWOT 先验湖泊数据库（PLD）按水文流域分区的静态参考空间数据库（SQLite）与全球湖泊编码体系。",
    ),
    "SWOT_LAKEDATABASE_CAL_2.02": (
        "SQLite", "1 天标定轨道",
        "1 天重访快速标定/验证轨道期间使用的先验湖泊参考数据库（SQLite）。",
    ),
    "SWOT_LAKEDATABASE_NOM_2.02": (
        "SQLite", "21 天标称轨道",
        "21 天标称科学轨道期间使用的先验湖泊参考数据库（SQLite）。",
    ),
    "SWOT_SAT_COM_1.0": (
        "netCDF", "全球",
        "SWOT 卫星质心位置在 KaRIn 基准系中的坐标变化历史数据（netCDF-4），用于精密轨道与干涉几何解算。",
    ),
    # ── 发射前水文基线（Pre-SWOT Hydrology）──
    "PRESWOT_HYDRO_GRRATS_L2_DAILY_VIRTUAL_STATION_HEIGHTS_V2": (
        "netCDF", "全球大河 · 1 km 逐日插值",
        "基于 ERS/TOPEX/Jason/Envisat 多源雷达测高插值生成的全球大河 1 km 逐日河流水位与蓄量时间序列（V2）。",
    ),
    "PRESWOT_HYDRO_GRRATS_L2_VIRTUAL_STATION_HEIGHTS_V2": (
        "netCDF", "全球大河 · 虚拟水文站",
        "基于多代卫星雷达测高提取的全球大河虚拟水文站（GRRATS）水位时间序列（V2），作为 SWOT 河流观测的历史基线。",
    ),
    "PRESWOT_HYDRO_L2_GREALM_LAKE_HEIGHT_V2": (
        "netCDF", "全球重点湖库 · 站点序列",
        "源自 G-REALM 测高产品的全球数百座大型湖泊与水库水面高程时间序列（V2）。",
    ),
    "PRESWOT_HYDRO_L3_LAKE_RESEVOIR_AREA_V2": (
        "netCDF", "全球重点湖库 · 8 天序列",
        "基于 MODIS 影像提取的全球数百座湖泊与水库 8 天时间分辨率水域面积范围序列（V2）。",
    ),
    "PRESWOT_HYDRO_L4_LAKE_STORAGE_TIME_SERIES_V2": (
        "netCDF", "全球重点湖库 · 蓄量序列",
        "融合测高水位与光学水域面积推算的全球数百座湖泊与水库蓄水量变化时间序列（V2）。",
    ),
    # ── 发射后定标验证现场试验 ──
    "SWOT_POSTLAUNCH_GLIDER": (
        "netCDF", "现场滑翔机断面",
        "SWOT 发射后海洋定标验证现场试验的水下滑翔机温盐深剖面观测数据。",
    ),
    "SWOT_POSTLAUNCH_L1_MOORING": (
        "netCDF", "定点锚系站位",
        "SWOT 发射后定标验证现场试验 L1 号锚系站位的温度、盐度与海流观测（L1 级）。",
    ),
    "SWOT_POSTLAUNCH_L2_MOORING": (
        "netCDF", "定点锚系站位",
        "SWOT 发射后定标验证现场试验 L2 号锚系站位的温盐深与海流定标验证观测（官方 L1 级）。",
    ),
    "SWOT_POSTLAUNCH_L3_MOORING": (
        "netCDF", "定点锚系站位",
        "SWOT 发射后定标验证现场试验 L3 号锚系站位的长期连续海洋剖面观测（官方 L1 级）。",
    ),
    "SWOT_POSTLAUNCH_SHIPBOARD": (
        "netCDF", "现场船载断面",
        "SWOT 发射后定标验证现场试验船载 CTD 与走航水体理化剖面观测数据。",
    ),
    # ── 发射前海上现场试验 ──
    "SWOT_PRELAUNCH_L2_BPR_V1": (
        "netCDF", "定点海底站位",
        "2019–2020 发射前试验 NOAA 海底压力计（BPR）海面高度与底压基准观测。",
    ),
    "SWOT_PRELAUNCH_L2_GLIDER_V1": (
        "netCDF", "现场滑翔机断面",
        "2019–2020 发射前试验 Slocum 水下滑翔机高分辨率海洋温盐深断面观测。",
    ),
    "SWOT_PRELAUNCH_L2_GPS_V1": (
        "netCDF", "定点/走航站位",
        "2019–2020 发射前试验 JPL 精密 GPS 接收机海面高度参考测量数据。",
    ),
    "SWOT_PRELAUNCH_L2_PIES_V1": (
        "netCDF", "定点海底站位",
        "2019–2020 发射前试验压力倒置回声测深仪（PIES）海面动力高度观测数据。",
    ),
    "SWOT_PRELAUNCH_L2_PRAWLER_V1": (
        "netCDF", "定点剖面浮标",
        "2019–2020 发射前试验 NOAA Prawler 剖面爬行器温盐深连续观测数据。",
    ),
    "SWOT_PRELAUNCH_L2_SIOCTD_V1": (
        "netCDF", "定点锚系站位",
        "2019–2020 发射前试验 SIO 锚系 CTD 温盐深时间序列观测数据。",
    ),
    "SWOT_PRELAUNCH_L2_WHOICTD_V1": (
        "netCDF", "定点锚系站位",
        "2019–2020 发射前试验 WHOI/NOAA 锚系温盐深与流速剖面观测数据。",
    ),
    "SWOT_PRELAUNCH_L2_WW_V1": (
        "netCDF", "定点剖面浮标",
        "2019–2020 发射前试验 SIO 波浪驱动剖面仪（Wirewalker）垂向海洋观测。",
    ),
    # ── 模拟数据（海洋与北美大陆陆地水文）──
    "SWOT_SIMULATED_L2_KARIN_SSH_ECCO_LLC4320_CALVAL_V1": (
        "netCDF", "1 天标定轨道 · 全幅条带",
        "基于 MITgcm ECCO LLC4320 海洋环流模型生成的模拟 KaRIn 宽刈幅海面高度（1 天标定轨道）。",
    ),
    "SWOT_SIMULATED_L2_KARIN_SSH_ECCO_LLC4320_SCIENCE_V1": (
        "netCDF", "21 天科学轨道 · 全幅条带",
        "基于 MITgcm ECCO LLC4320 海洋环流模型生成的模拟 KaRIn 宽刈幅海面高度（21 天科研轨道）。",
    ),
    "SWOT_SIMULATED_L2_KARIN_SSH_GLORYS_CALVAL_V1": (
        "netCDF", "1 天标定轨道 · 全幅条带",
        "基于 GLORYS 全球海洋再分析场生成的模拟 KaRIn 宽刈幅海面高度（1 天标定轨道）。",
    ),
    "SWOT_SIMULATED_L2_KARIN_SSH_GLORYS_SCIENCE_V1": (
        "netCDF", "21 天科学轨道 · 全幅条带",
        "基于 GLORYS 全球海洋再分析场生成的模拟 KaRIn 宽刈幅海面高度（21 天科研轨道）。",
    ),
    "SWOT_SIMULATED_L2_NADIR_SSH_ECCO_LLC4320_CALVAL_V1": (
        "netCDF", "1 天标定轨道 · 沿轨离散点",
        "基于 MITgcm ECCO LLC4320 模型生成的模拟星载测高计海面高度（1 天标定轨道）。",
    ),
    "SWOT_SIMULATED_L2_NADIR_SSH_ECCO_LLC4320_SCIENCE_V1": (
        "netCDF", "21 天科学轨道 · 沿轨离散点",
        "基于 MITgcm ECCO LLC4320 模型生成的模拟星载测高计海面高度（21 天科研轨道）。",
    ),
    "SWOT_SIMULATED_L2_NADIR_SSH_GLORYS_CALVAL_V1": (
        "netCDF", "1 天标定轨道 · 沿轨离散点",
        "基于 GLORYS 再分析场生成的模拟星载测高计海面高度（1 天标定轨道）。",
    ),
    "SWOT_SIMULATED_L2_NADIR_SSH_GLORYS_SCIENCE_V1": (
        "netCDF", "21 天科学轨道 · 沿轨离散点",
        "基于 GLORYS 再分析场生成的模拟星载测高计海面高度（21 天科研轨道）。",
    ),
    "SWOT_SIMULATED_NA_CONTINENT_L2_HR_LAKESP_V1": (
        "Shapefile", "北美大陆 · 模拟条带",
        "模拟生成的北美大陆 L2 高分辨率湖泊单次过境矢量产品，用于发射前算法与流程验证。",
    ),
    "SWOT_SIMULATED_NA_CONTINENT_L2_HR_PIXCVEC_V1": (
        "netCDF", "北美大陆 · 模拟条带",
        "模拟生成的北美大陆 L2 高分辨率像素云矢量属性（PIXCVec），含河湖归属关联字段。",
    ),
    "SWOT_SIMULATED_NA_CONTINENT_L2_HR_PIXC_V1": (
        "netCDF", "北美大陆 · 模拟条带",
        "模拟生成的北美大陆 L2 高分辨率像素云（PIXC），含模拟水体掩膜、高程与后向散射。",
    ),
    "SWOT_SIMULATED_NA_CONTINENT_L2_HR_RASTER_V1": (
        "netCDF", "北美大陆 · 模拟条带",
        "模拟生成的北美大陆 L2 高分辨率栅格水位产品，用于格网化水文产品开发测试。",
    ),
    "SWOT_SIMULATED_NA_CONTINENT_L2_HR_RIVERSP_V1": (
        "Shapefile", "北美大陆 · 模拟条带",
        "模拟生成的北美大陆 L2 高分辨率河流单次过境矢量产品，含河段与节点模拟水文参数。",
    ),
}


def _inherit_meta(c: Collection, source_name: str) -> bool:
    """从 CURATED_BY_NAME 或 EXTRA_META 为集合补全格式、覆盖范围与中文说明。"""
    meta = CURATED_BY_NAME.get(source_name)
    if meta:
        c.fmt = c.fmt or meta.fmt
        c.coverage = c.coverage or meta.coverage
        if not c.summary or c.summary == c.title:
            c.summary = meta.summary
        c.best_for = c.best_for or meta.best_for
        c.pdd = c.pdd or meta.pdd
        return True
    extra = EXTRA_META.get(source_name)
    if extra:
        fmt, cov, summary = extra
        c.fmt = c.fmt or fmt
        c.coverage = c.coverage or cov
        c.summary = summary
        return True
    return False


# 一些集合带后缀变体（观测/先验/未分配），单独标注用途
SUBFAMILY_NOTES = {
    k: v[2] for k, v in EXTRA_META.items()
    if k in (
        "SWOT_L2_HR_LakeSP_obs_D",
        "SWOT_L2_HR_LakeSP_prior_D",
        "SWOT_L2_HR_LakeSP_unassigned_D",
        "SWOT_L2_HR_RiverSP_node_D",
        "SWOT_L2_HR_RiverSP_reach_D",
    )
}

GROUP_ORDER = [
    "L2 陆地水文", "L2 海洋", "L1 基础数据", "L4 综合产品",
    "辅助数据", "任务前后数据", "其他",
]


@dataclass
class Collection:
    """一个可直接检索的 SWOT 集合。"""

    short_name: str
    version: str = ""
    concept_id: str = ""
    title: str = ""
    time_start: str = ""
    time_end: str = ""
    ongoing: bool = False
    doi: str = ""
    landing_page: str = ""
    collection_progress: str = ""
    name_cn: str = ""
    level: str = "L2"
    group: str = "其他"
    fmt: str = ""
    coverage: str = ""
    summary: str = ""
    note: str = ""
    pdd: str = ""
    best_for: str = ""
    legacy: bool = False
    current_of: str = ""
    has_curated: bool = False

    @property
    def status(self) -> str:
        """版本状态：现行 / 遗留。

        这里只回答「这个集合是不是已被取代的 Version C」。
        「有没有人工中文元数据」是另一回事，由 ``has_curated`` 单独承担——
        早先把两者混成一个字段，命令行里会把现行的 Version D 打印成「未收录」，
        看着像没收录，其实是在线的现行产品。
        """
        return "遗留" if self.legacy else "现行"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status
        d["search_url"] = (
            f"https://search.earthdata.nasa.gov/search?dataset_concept_id={self.concept_id}"
            if self.concept_id else EARTHDATA_SEARCH_URL
        )
        return d


# --------------------------------------------------------------------------
# 载入 / 发现
# --------------------------------------------------------------------------

def _read_snapshot() -> list[dict[str, Any]]:
    if not SNAPSHOT_PATH.exists():
        return []
    try:
        payload = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return payload.get("collections", [])


def _write_snapshot(collections: list[dict[str, Any]]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(
        json.dumps(
            {"fetched_from": CMR_COLLECTIONS_URL, "count": len(collections), "collections": collections},
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )


def _extract_umm_dates(extents: Any) -> tuple[str, str, bool]:
    """从 UMM TemporalExtents 提取最早起始日期、最晚结束日期与持续更新标志。"""
    starts: list[str] = []
    ends: list[str] = []
    ongoing = False
    for ext in extents or []:
        if ext.get("EndsAtPresentFlag"):
            ongoing = True
        for rng in ext.get("RangeDateTimes") or []:
            if rng.get("BeginningDateTime"):
                starts.append(str(rng["BeginningDateTime"])[:10])
            if rng.get("EndingDateTime"):
                ends.append(str(rng["EndingDateTime"])[:10])
        for dt in ext.get("SingleDateTimes") or []:
            if dt:
                s = str(dt)[:10]
                starts.append(s)
                ends.append(s)
    return (min(starts) if starts else "", max(ends) if ends else "", ongoing)


def _extract_podaac_landing(umm: dict[str, Any], short_name: str) -> str:
    """提取或构造 PO.DAAC 官方数据集主页 URL。"""
    for rel in umm.get("RelatedUrls") or []:
        url = (rel.get("URL") or "").strip()
        if "podaac.jpl.nasa.gov/dataset/" in url:
            return url
    return f"https://podaac.jpl.nasa.gov/dataset/{urllib.parse.quote(short_name)}"


def fetch_live_collections(timeout: float = 45.0) -> list[dict[str, Any]]:
    """从 NASA CMR UMM-C 实时拉取当前所有 PO.DAAC SWOT 及其发射前水文基线集合。"""
    items: list[dict[str, Any]] = []
    page_num = 1
    while True:
        sep = "&" if "?" in CMR_COLLECTIONS_URL else "?"
        url = f"{CMR_COLLECTIONS_URL}{sep}page_num={page_num}"
        req = urllib.request.Request(url, headers={"User-Agent": "swot-console/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.load(resp)
        batch = payload.get("items") or []
        items.extend(batch)
        if len(batch) < 500:
            break
        page_num += 1

    out: list[dict[str, Any]] = []
    for item in items:
        umm = item.get("umm") or {}
        meta = item.get("meta") or {}
        short_name = umm.get("ShortName") or ""
        if not short_name.upper().startswith(("SWOT", "PRESWOT_HYDRO")):
            continue
        t_start, t_end, ongoing = _extract_umm_dates(umm.get("TemporalExtents"))
        out.append(
            {
                "short_name": short_name,
                "version": umm.get("Version") or "",
                "concept_id": meta.get("concept-id") or "",
                "title": umm.get("EntryTitle") or "",
                "umm_level": (umm.get("ProcessingLevel") or {}).get("Id") or "",
                "collection_progress": umm.get("CollectionProgress") or "",
                "time_start": t_start,
                "time_end": t_end,
                "ongoing": ongoing,
                "doi": (umm.get("DOI") or {}).get("DOI") or "",
                "landing_page": _extract_podaac_landing(umm, short_name),
            }
        )
    out.sort(key=lambda c: c["short_name"])
    return out


_UMM_LEVEL_MAP = {
    "1": "L1",
    "1A": "L1",
    "1B": "L1",
    "2": "L2",
    "3": "L3",
    "4": "L4",
    "NA": "AUX",
    "NOT PROVIDED": "AUX",
}


def _infer_group(short_name: str, umm_level: str = "") -> tuple[str, str]:
    """没有人工元数据时，结合官方 UMM ProcessingLevel 与短名推断分组与级别。"""
    up = short_name.upper()
    norm_lvl = _UMM_LEVEL_MAP.get((umm_level or "").strip().upper(), "")
    if norm_lvl:
        level = norm_lvl
    elif "_L4_" in up:
        level = "L4"
    elif "_L3_" in up:
        level = "L3"
    elif "_L1_" in up or "_L1B_" in up or "POSTLAUNCH_L" in up:
        level = "L1"
    elif any(k in up for k in ("RINEX", "MOE", "POE", "ATTD", "SAT_COM", "LAKEDATABASE")):
        level = "AUX"
    else:
        level = "L2"

    # 任务前后/模拟/发射前水文基线先判定，它们的名字里也带产品家族关键字
    if up.startswith(("SWOT_SIMULATED", "SWOT_PRELAUNCH", "SWOT_POSTLAUNCH", "PRESWOT_HYDRO")):
        group = "任务前后数据"
    elif "_HR_PIXC" in up or "_HR_RASTER" in up or "_HR_RIVER" in up or "_HR_LAKE" in up:
        group = "L2 陆地水文"
    elif "_LR_SSH" in up or "_PRECALSSH" in up or "_NALT_" in up or "_RAD_" in up:
        group = "L2 海洋"
    elif "_L1B_" in up:
        group = "L1 基础数据"
    elif "_L4_" in up:
        group = "L4 综合产品"
    elif any(k in up for k in ("RINEX", "MOE", "POE", "ATTD", "SAT_COM", "LAKEDATABASE")):
        group = "辅助数据"
    else:
        group = "其他"
    return group, level


def _build(raw: dict[str, Any]) -> Collection:
    short_name = raw["short_name"]
    meta = CURATED_BY_NAME.get(short_name)
    legacy = short_name.endswith("_2.0") and short_name in LEGACY_TO_CURRENT

    group, level = (meta.group, meta.level) if meta else _infer_group(short_name, raw.get("umm_level", ""))

    c = Collection(
        short_name=short_name,
        version=raw.get("version", ""),
        concept_id=raw.get("concept_id", ""),
        title=raw.get("title", ""),
        time_start=raw.get("time_start", ""),
        time_end=raw.get("time_end", ""),
        ongoing=raw.get("ongoing", False),
        doi=raw.get("doi", ""),
        landing_page=raw.get("landing_page", ""),
        collection_progress=raw.get("collection_progress", ""),
        level=level,
        group=group,
        legacy=legacy,
        current_of=LEGACY_TO_CURRENT.get(short_name, ""),
        has_curated=meta is not None,
    )
    if meta:
        c.name_cn = meta.name_cn
        c.level = meta.level
        c.group = meta.group
        c.fmt = meta.fmt
        c.coverage = meta.coverage
        c.summary = meta.summary
        c.note = meta.note
        c.pdd = meta.pdd
        c.best_for = meta.best_for
    else:
        c.name_cn = _derive_name_cn(short_name)
        if not _inherit_meta(c, short_name):
            if c.current_of:
                _inherit_meta(c, c.current_of)
        if not c.summary:
            c.summary = SUBFAMILY_NOTES.get(short_name, raw.get("title") or "PO.DAAC 在线集合，尚未补充人工说明。")
        if not c.coverage:
            c.coverage = "全球" if c.level in ("L3", "L4", "AUX") else "全幅条带"
        c.note = SUBFAMILY_NOTES.get(short_name, "")
    if c.legacy:
        freeze = f"Version C 数据已于 {LEGACY_FROZEN_AT} 停止更新，现行版本为 {c.current_of}。"
        c.note = f"{c.note} {freeze}".strip()
    return c


def _resolve_legacy(collections: list[Collection]) -> None:
    """把「变体分支」的遗留版本也认出来并继承对应的中文元数据，最后再兜底默认格式。"""
    names = {c.short_name for c in collections}
    for c in collections:
        if not c.legacy and c.short_name.endswith("_2.0"):
            guess = c.short_name[: -len("_2.0")] + "_D"
            if guess in names:
                c.legacy = True
                c.current_of = guess
                LEGACY_TO_CURRENT.setdefault(c.short_name, guess)
                _inherit_meta(c, guess)
                freeze = f"Version C 数据已于 {LEGACY_FROZEN_AT} 停止更新，现行版本为 {guess}。"
                c.note = f"{c.note} {freeze}".strip()
        if not c.fmt:
            c.fmt = "netCDF"


def load_catalog(refresh: bool = False, timeout: float = 45.0) -> list[Collection]:
    """载入集合目录。

    ``refresh=True`` 时向 CMR 实时查询并更新本地快照；查询失败则回落到快照，
    保证离线也能用。
    """
    raw: list[dict[str, Any]] = []
    source = "snapshot"

    if refresh:
        try:
            raw = fetch_live_collections(timeout=timeout)
            if raw:
                _write_snapshot(raw)
                source = "cmr-live"
        except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError):
            raw = []

    if not raw:
        raw = _read_snapshot()

    collections = [_build(r) for r in raw]
    _resolve_legacy(collections)
    collections.sort(key=lambda c: (GROUP_ORDER.index(c.group) if c.group in GROUP_ORDER else 99, c.short_name))
    for c in collections:
        c.title = c.title or c.short_name
    return collections


def group_collections(collections: Iterable[Collection]) -> dict[str, list[Collection]]:
    """按界面分组整理。"""
    out: dict[str, list[Collection]] = {g: [] for g in GROUP_ORDER}
    for c in collections:
        out.setdefault(c.group, []).append(c)
    return {k: v for k, v in out.items() if v}


def summarize(collections: list[Collection]) -> dict[str, Any]:
    by_level: dict[str, int] = {}
    for c in collections:
        by_level[c.level] = by_level.get(c.level, 0) + 1
    return {
        "total": len(collections),
        "current": sum(1 for c in collections if not c.legacy),
        "legacy": sum(1 for c in collections if c.legacy),
        "by_level": by_level,
        "groups": {g: len(v) for g, v in group_collections(collections).items()},
    }


def find(collections: list[Collection], short_name: str) -> Collection | None:
    for c in collections:
        if c.short_name.lower() == short_name.lower():
            return c
    return None


def resolve_alias(collections: list[Collection], name: str) -> Collection | None:
    """把用户输入的集合名解析成实际集合。

    支持：
    * 精确短名（大小写不敏感）
    * 遗留短名 → 自动升级到现行 Version D
    * 短名里写 ``D`` 版本号但少了子类型（如 ``SWOT_L2_HR_RiverSP`` → ``_reach_D``）
    """
    if not name:
        return None
    direct = find(collections, name)
    if direct:
        return direct

    if name in LEGACY_TO_CURRENT:
        return find(collections, LEGACY_TO_CURRENT[name])

    # 裸产品名：补上现行版本
    if not name.endswith("_D"):
        for suffix in ("_D", "_V3", "_V2", "_V1", "_2.02", "_1.0"):
            hit = find(collections, name + suffix)
            if hit:
                return hit

    # RiverSP / LakeSP 裸名优先 reach 分支
    for prefix, branch in (("SWOT_L2_HR_RiverSP", "reach"), ("SWOT_L2_HR_LakeSP", "obs")):
        if name.startswith(prefix):
            hit = find(collections, f"{prefix}_{branch}_D")
            if hit:
                return hit
    return None
