<p align="center">
  <img src="./assets/readme/hero.svg" width="100%" alt="SWOT Downloader：NASA PO.DAAC 与 CNES AVISO+ SWOT 卫星数据检索、覆盖预览与批量下载工具">
</p>

**SWOT Downloader** 是一款面向水文与海洋科研人员的 SWOT（地表水与海洋拓扑）卫星数据本地控制台与命令行工具，一站式整合 **NASA PO.DAAC**（全系列 L1B / L2 / L4 数据）与 **CNES AVISO+**（`SWOT_L3_LR_SSH` 海洋 L3 产品）的检索、时空覆盖预览与断点续传下载。

<p align="center">
  <img src="./assets/readme/workflow.svg" width="100%" alt="三步使用流程：选区与检索、覆盖矩阵预览、批量断点下载">
</p>

---

## 快速开始

> 需要 **Python >= 3.12**。

```bash
# 1. 克隆仓库并安装依赖
git clone https://github.com/airspacewrz/SWOT-Downloader.git
cd SWOT-Downloader
python -m venv .venv
.venv\Scripts\activate          # Windows (macOS / Linux 使用 source .venv/bin/activate)
pip install -r requirements.txt

# 2. 环境与凭据自检（可选）
python test_environment.py

# 3. 启动本地网页控制台
python run.py
```

启动后浏览器会自动打开 `http://127.0.0.1:8730/`，下载文件默认保存在当前目录下的 `SWOT_data` 文件夹。

---

## 账号配置

数据检索通常可直接进行；下载受保护卫星产品时，请按所需数据源配置对应账号：

* **NASA PO.DAAC（Earthdata）**：需在 [NASA Earthdata](https://urs.earthdata.nasa.gov/) 注册账号。
  * **网页登录（推荐）**：点击界面右上角**「凭据」**输入账号密码直接校验（仅本次会话生效，可选同时保存至本机 `netrc`）。
  * **命令行 / 环境变量**：运行 `python -m swot_tool auth` 交互保存，或设置环境变量 `EARTHDATA_USERNAME` 与 `EARTHDATA_PASSWORD`。
* **CNES AVISO+**：仅检索目录无需登录；下载前需在 [AVISO+ 官网](https://www.aviso.altimetry.fr/) 注册并订阅 `SWOT L3_LR_SSH` 产品。
  * 在网页顶栏**「凭据 → AVISO+」**登录，或运行 `python -m swot_tool auth --provider aviso`，也可设置环境变量 `AVISO_USERNAME` / `AVISO_PASSWORD`。

---

## 支持的数据

* **NASA PO.DAAC**：内置全部 **117 个**官方集合目录（覆盖 `PIXC`、`RiverSP`、`LakeSP`、`Raster` 等 L1B/L2/L4 陆地水文与海洋产品），自动区分现行与遗留版本并在检索时优先推荐最新版。
* **CNES AVISO+ L3 海面高度产品（`SWOT_L3_LR_SSH`，支持 v3.0 / v2.0.1）**：

| 产品名称 | 分辨率 | 适用说明 | DOI |
| --- | --- | --- | --- |
| `SWOT_L3_LR_SSH_Basic` | 2 km | 轻量精简版，包含 SSHA 与 MDT | `10.24400/527896/A01-2023.017` |
| `SWOT_L3_LR_SSH_Expert` | 2 km | 完整科研版，含波形、风速、地转流与质量标志 | `10.24400/527896/A01-2023.018` |
| `SWOT_L3_LR_SSH_Technical` | 2 km | 附加定标参数与替代改正项（v3.0+） | `10.24400/527896/A01-2025.009` |
| `SWOT_L3_LR_SSH_Unsmoothed` | 250 m | 原生高分辨率版本，适合近岸与中尺度精细分析 | `10.24400/527896/A01-2024.003` |

---

## 主要功能

* **灵活选区与底图切换**：内置多个典型流域边界（位于 `regions/`），支持上传自己的 `.kml` / `.geojson` 区域或在地图上直接框选；底图可在离线矢量图、OpenStreetMap、NASA GIBS、Esri 卫星影像及自定义 XYZ 图层间切换。
* **矩阵与地图联动筛选**：按「相对轨道（Pass）× 21 天重复周期」生成覆盖矩阵，点击矩阵任意格、轨道或周期即可过滤文件列表并在地图上高亮对应轨道足迹。
* **断点续传下载队列**：支持并发下载、实时速度显示、行内或批量暂停/继续、重复文件自动跳过，以及程序重启后未完成任务的自动恢复。
* **个性化外观与在线更新**：支持深色/浅色模式与 6 套主题配色；点击顶栏版本号可随时检查新版本、在线更新或回退至最近保留的本地备份。

---

## 命令行用法

适合批处理脚本或服务器无界面环境使用：

```bash
# 查看可用数据集（可选 --provider podaac | aviso | all）
python -m swot_tool catalog

# 检索指定时间与经纬范围，并导出命中列表到 CSV
python -m swot_tool search -c SWOT_L2_HR_PIXC_D \
    --bbox 91 27.5 96.5 30.5 \
    --start 2024-01-01 --end 2024-06-30 \
    --pattern "*Reach*" --csv hits.csv

# 批量下载至指定目录（AVISO+ 产品自动识别并限速并发）
python -m swot_tool download -c SWOT_L3_LR_SSH_Expert \
    --bbox 105 5 122 24 --start 2024-01-01 --end 2024-01-31 \
    -o ./SWOT_data

# 检查或应用软件更新
python -m swot_tool update --check
python -m swot_tool update --apply
```

---

## 数据引用

发表成果时请按各数据中心要求规范致谢与引用：

* **NASA PO.DAAC**：`10.5067/SWOT-<产品>-<版本>`（参考 [PO.DAAC SWOT 主页](https://podaac.jpl.nasa.gov/SWOT)）
* **CNES AVISO+ `L3_LR_SSH`**：

> The SWOT L3_LR_SSH product, derived from the L2 SWOT KaRIn low rate ocean data products (NASA/JPL and CNES), is produced and made freely available by AVISO and DUACS teams as part of the DESMOS Science Team project.
