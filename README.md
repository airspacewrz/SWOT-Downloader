# SWOT 控制台

NASA PO.DAAC 上 SWOT（地表水与海洋拓扑）卫星数据的检索与下载工具。

在早期单脚本基础上重构而来：补齐了数据版本、轨道几何与下载校验，并配有完整的图形界面与命令行入口。

---

## 核心特性

| 能力 | 说明 |
| --- | --- |
| **集合版本管理** | 目录收录全部 **117 个**在线集合（112 个 `SWOT_*` 卫星集合 + 5 个 `PRESWOT_HYDRO_*` 发射前水文基线，自动区分「现行 82 / 遗留 35」），检索时把旧短名自动升级到现行 `_D` 版本 |
| **凭据安全解析** | 依次尝试环境变量 → `netrc` → 界面/交互式输入；源码里不保存任何明文密码 |
| **完整轨道几何** | 从 CMR 的 `SpatialExtent.Track` 读取权威的 **21 天周期号 / 相对轨道 pass / 瓦片**，并绘制瓦片足迹与覆盖矩阵 |

---

## 快速开始

```bash
# 1. 安装依赖（需要 Python >= 3.12）
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt

# 2. 配置 Earthdata 凭据（二选一）
#    a) 环境变量
setx EARTHDATA_USERNAME  你的用户名
setx EARTHDATA_PASSWORD  你的密码
#    b) netrc（Windows 默认读 %USERPROFILE%\_netrc）
python -m swot_tool auth        # 交互录入并写入 netrc

# 3. 自检
python test_environment.py

# 4. 启动图形界面
python run.py
```

浏览器会打开 `http://127.0.0.1:8730/`。

### Earthdata 凭据与登录说明

**凭据缺失时**：顶栏凭据章变为琥珀色，点击它弹出登录浮层（用户名/密码直连 NASA URS 校验，凭据默认只在内存完成一次登录，**不写盘**）；已连接时点击也可弹出浮层查看状态或切换账号。

* **实时校验与回落**：每次界面登录都会另起新会话向 NASA URS 发起校验；若输入错误密码被 NASA 拒绝（401），会自动回落到本机 `netrc` 凭据并明确告知当前改用了哪一组。
* **同时更新本机凭据（netrc）**：浮层里的写盘选项**默认不勾**；仅在你确认密码无误且需要更新本机凭据时勾选，勾选后会同步写入 `~/_netrc` 与 `~/.netrc` 两份。
* **精确失败归因**：若 `netrc` 凭据已找到但未通过 NASA 校验（例如密码已更改），界面会明确提示更新本机凭据；不同环节故障也会区分文案：

| 实际原因 | 凭据章 | 提示要点 |
| --- | --- | --- |
| NASA 拒绝口令 | 凭据被拒绝 | 重新登录并勾选「同时更新本机凭据」 |
| 连不上 NASA 登录服务（超时/被阻断） | 连不上 NASA | 此次未能校验凭据，并非密码错误 |
| NASA 登录服务返回异常（5xx） | NASA 服务异常 | 同上，稍后重试 |
| 当前解释器未安装 earthaccess | 缺少 earthaccess | 使用已安装依赖的 Python 环境启动 |
| 未找到任何凭据 | 未配置凭据 | 设置环境变量或写入 netrc |

---

## 界面说明

检索视图分为四栏：**左侧参数栏 + 覆盖矩阵列 + 中列工作区 + 右侧仪表栏**。覆盖矩阵独占一列并放在左上第一视觉位置；「数据集目录」与「下载队列」视图自动隐藏参数栏，将整幅宽度留给内容。

* **左侧参数栏** — 数据集、空间范围（**区域文件下拉菜单** + 4 个经纬输入框）、时间范围、文件名过滤（预设通配 + 可折叠的 cycle/pass 精确匹配）、**单周期上限**（每个 21 天周期的取样上限，默认 200、最高 2000）。
  * **空间范围文件化**：内置区域位于 `regions/*.kml`，也可上传 `.kml` / `.geojson` / `.json`（自动保存到 `regions/uploads/`，仅用户上传的区域可删除）。
  * **距离换算与吸底操作条**：坐标框下方实时显示经纬跨度与地面距离（例：`91.00°–96.50°E · 27.50°–30.50°N` / `约 535 × 332 km`）；「执行检索」吸底常驻，在 1440×900 下整栏不滚动。
  * **等宽 ISO 日期显示**：两个日期框统一显示为 `YYYY-MM-DD` 等宽文本，点击输入框时露出原生分段选择器。

* **覆盖矩阵（左上第一眼）** — 行是**相对轨道 pass**，列是**21 天周期**。格子深浅代表该格文件数，空格代表无覆盖。
  * 卡头以大数字展示「N 格有覆盖 · N 轨 × M 周期」；卡底写明统计口径与时间窗覆盖情况。
  * 检索前即根据时间窗生成**周期轴骨架**；尚未发布的当前周期也会占一列并标注「尚无数据」，保证检索前后列轴一致。

* **点格子 / pass / 周期 = 三处联动** — 点击覆盖矩阵中的**单个数值格**、**左侧 pass 行号**或**顶部周期列号**：
  1. **结果表**按所选格、`pass`（全周期）或周期（全轨道）筛选对应文件，表头上方显示筛选条（如 `已筛选：pass 366 · 第 52 周期 · 2 条 / 共 15 条` 或 `已筛选：第 52 周期 · 全部 pass`），矩阵卡头与筛选条均提供**「显示全部」**按钮一键还原；
  2. **轨道覆盖板**高亮对应瓦片足迹；当格内有文件被勾选时，矩阵格内圈也会亮起琥珀色边框提示已选；
  3. 当目标瓦片完全不在当前视野内时，覆盖板自动平移视野对准该簇瓦片（只移动相机，不改动空间范围）。

* **命中文件（中列主体）** — 展示 pass、区域/瓦片、起始时间（日期与时刻分两行）、周期、体积（起始时间 / 周期 / 体积三列可排序）。
  * 完整文件名挂载在整行悬浮提示上，加入队列后在队列表显示全名。
  * **整行可点勾选**：卡头「全选 / 取消全选」与表头全选复选框（含半选态）双向同步；单批默认展示前 600 条，超过时表底提供「再显示 N 条」分批展开。
  * **双通道高亮**：已勾选文件在覆盖板上以**琥珀实底**强高亮；矩阵悬停或矩阵格筛选聚焦的簇以**主题强调色淡底边框**区分显示，两者互不遮挡。

* **轨道覆盖板（中列底部）** — 基于 **Web 墨卡托（EPSG:3857）** 投影的交互式地图板：
  * **默认离线矢量底图**：内嵌 Natural Earth 陆地 / 湖泊 / 河道 / 国界四层矢量数据与中文河名注记、比例尺、视口中心经纬度；空间选框为中性白虚线，瓦片足迹为主题色。
  * **交互操作**：支持滚轮以光标为中心缩放、空白处拖拽平移、框选工具拖出新范围、直接拖拽白色虚线空间框调界，以及「回到范围 / 显示全球」快捷按钮；点击地图上的瓦片足迹可直接勾选对应命中文件。
  * **可选开源底图与卫星影像图层**：右上角「底图」下拉提供 **OpenStreetMap 标准图 / 国际清晰图 / 人道主义地图**、**CyclOSM 地形等高线**、**NASA GIBS Blue Marble / VIIRS 真彩色影像**、**Esri 卫星影像 / 世界地形 / 地形晕渲 / 自然地理 / 海洋 / National Geographic / 深浅灰底图**，以及支持 `{z} {x} {y} {-y} {s}` 占位的**自定义 XYZ 模板**（模板仅保存在内存，刷新后需重填）。瓦片直连服务并发预载并做内存缓存，取不到时自动回落至离线矢量底图并提示。
  * **固定地图高度与响应式布局**：地图绘制区保持稳定高度（宽屏 242px / 单栏窄屏 152px），署名与工具条换行不挤压地图视野；窄屏自动收起河名注记避免重叠。

* **右栏仪表** — 包含**本次查询**、**21 天相位环**（锚点始终为今天，琥珀段标出当前相位，检索后附加「最新数据所在周期」）、**周期轴**（与矩阵列轴逐格同源、三列一屏看全）及**在线集合**；检索完成后左下角显示命中统计（命中文件 / 命中体量 / 覆盖周期）。

* **外观模式与主题颜色** — 顶栏右侧提供**外观模式（跟随系统默认 / 浅色 / 深色）**与 **6 套主题配色（青 / 紫罗兰 / 翠绿 / 琥珀金 / 玫瑰红 / 天蓝）**切换，自动响应系统 `prefers-color-scheme` 变化并持久化至 `localStorage`，首帧无闪烁，完整支持键盘导航。

* **数据集目录视图** — 列出全部 **117 个** PO.DAAC SWOT 相关在线集合（含 112 个 `SWOT_*` 与 5 个 `PRESWOT_HYDRO_*` 发射前水文序列；`RiverAvg` / `LakeAvg` 归入 `L2 陆地水文`），包含中文名、格式、统一口径的「N × N km · 描述」覆盖范围、中文说明、官方 DOI 及直达 PO.DAAC 官网外链，顶部提供格式分布与可检索数量摘要。

* **下载队列视图** — 右侧显示「下载环境」卡（凭据来源、下载目录、磁盘剩余、可用后端）；任务空态按内容收高并给出操作指引。
  * **行级与批量控制**：支持行内「暂停 / 继续 / 重试 / 查看文件 / 删除」，支持实时下载速度显示；表头复选框与行复选框联动，勾选部分任务时表头按钮自动切换为**「暂停所选 (N) / 继续所选 (N) / 删除所选 (N)」**（所选无已暂停任务时保持「全部继续」），未勾选时提供**「全部暂停 / 全部继续 / 清空队列」**。
  * **断点续传与防重**：未完成任务保留 `.part` 临时文件，继续下载通过 HTTP Range 续传（服务端不支持时自动退回重下）；同一 url / granule 在队列或已完成记录中已存在时自动跳过不重复排队；未完成条目删除时清理 `.part`，已完成文件不动。
  * **重启恢复**：队列状态持久化至 `SWOT_data/queue-state.json`（最近 200 条），服务重启后未完成任务自动续跑，已暂停任务保持暂停等待人工继续。

### 启动自检与端口独占

* **端口独占**：启动前主动探测端口（默认 `8730`）；端口已被占用时直接拒绝启动并提示更换端口（`--port`），避免多实例抢占下载目录与状态文件。
* **虚拟环境自动切换**：直接用系统或其它环境的 `python run.py` 启动时，若当前解释器缺少 `earthaccess` 且项目根目录存在 `.venv`，会自动切换到 `.venv` 的解释器重新拉起服务并透传参数（设置 `SWOT_NO_REEXEC=1` 可禁用此行为）。

---

## 覆盖矩阵的统计口径

CMR 的 `page_size` 作用于单次整窗查询，直接按整年范围查询容易使样本集中在前几个周期，造成后续周期“看似无数据”的错觉。

本工具采用**按 21 天周期切窗、每窗独立并行查询**（周期起点对齐 2023-07-12）：

| 维度 | 说明 |
| --- | --- |
| **周期轴** | 按时间窗覆盖的全部 21 天周期生成（例如默认一年窗覆盖 19 个周期） |
| **格内计数** | 该周期的真实命中分布（受「单周期上限」约束时会在矩阵卡底明确标为样本值） |
| **跨窗去重** | 跨越周期边界的同一条 granule 按 id 去重，不重复计数 |
| **单窗隔离** | 单个周期请求失败会单独重试并标注，不拖垮其余周期结果返回 |

矩阵、右栏周期轴与命中统计三处共用同一条周期轴，右栏周期轴的每个数值与矩阵对应列计数之和完全相等。

---

## 命令行

```bash
# 列出全部数据集目录
python -m swot_tool catalog
python -m swot_tool catalog --refresh        # 从 CMR 实时刷新
python -m swot_tool catalog --json

# 检索
python -m swot_tool search -c SWOT_L2_HR_PIXC_D \
    --bbox 91 27.5 96.5 30.5 \
    --start 2023-07-12 --end 2025-12-31 \
    --pattern "*Reach*" --csv hits.csv

# 下载（earthaccess 并发）
python -m swot_tool download -c SWOT_L2_HR_PIXC_D \
    --bbox 91 27.5 96.5 30.5 --start 2023-07-12 --end 2024-12-31 \
    --limit 50 -o ./SWOT_data
```

---

## 版本、依赖与目录结构

| 组件 | 版本要求 | 说明 |
| --- | --- | --- |
| Python | >= 3.12 | `earthaccess` 0.18+ 的最低要求（3.14 实测通过） |
| earthaccess | 0.19.0 | 主检索与下载后端 |

目录结构：

```
swot_tool/            核心后端包
  catalog.py          PO.DAAC 集合目录（CMR 实时发现 + 离线快照）
  granule.py          文件名解析、21 天周期计算、包围盒解析
  auth.py             凭据解析（环境变量 / netrc / 交互与界面校验）
  regions.py          空间范围文件：解析 KML / GeoJSON，列出 / 保存 / 删除
  search.py           检索引擎（双通道：CMR 快通道 / earthaccess UMM 全通道）
  download.py         下载队列（earthaccess 并发、HTTP Range 断点续传与状态持久化）
  server.py           本地 HTTP API + SSE 事件流 + 静态资源
  cli.py              命令行入口
  data/               CMR 集合离线快照
regions/              空间范围文件（内置 KML 与用户上传目录）
  *.kml               内置示例区域文件
  uploads/            人工上传的 KML / GeoJSON（上传时自动创建，支持删除）
web/                  前端（原生 HTML / CSS / JS，无构建步骤）
  index.html          视图结构（检索 / 数据集目录 / 下载队列）
  styles.css          深色 / 浅色与六套主题样式系统
  app.js              覆盖矩阵、轨道覆盖板渲染、队列表与 SSE 同步
  geo/basemap.json    内嵌离线矢量底图（陆地 / 湖泊 / 河道 / 国界）
requirements.txt      Python 依赖清单
test_environment.py   运行环境与凭据自检脚本
run.py                Web 控制台启动入口
```

---

## 已知限制

* **CMR 空间检索耗时波动**：PO.DAAC 的 PIXC 等高分辨率集合包含数百万个 granule，服务端空间排序耗时随 NASA 负载在数秒至一两分钟之间波动；界面会显示实时计时与窗口进度，缩小经纬范围或指定 pass / cycle 可显著提速。
* **离线底图定位精度**：内置 Natural Earth 10m/50m 简化矢量底图（约 2.96 MB）用于空间定位与覆盖参考，不适合高精度岸线量测；内置底图仅包含部分主流河流的中文译名。
* **在线底图图层需联网**：OpenStreetMap / CyclOSM / NASA GIBS / Esri / 自定义 XYZ 瓦片由浏览器直连第三方服务，并发限为 12 路，断网或被拦截时自动回落到离线矢量底图。
* **自定义分辨率产品**：Raster 产品的自定义重采样需要 Earthdata Search 的 on-demand 功能，本工具暂未接入。
* **MD5 校验开关**：CMR 快速通道不返回 granule 的 MD5，需要文件哈希校验时请勾选「完整元数据」（走 earthaccess UMM 通道，耗时更长）。
* **CMR 通配符限制**：CMR 的 `granule_name` 参数不接受单独的 `*`（会返回 HTTP 400），本工具在 `SearchQuery.effective_pattern()` 中统一将纯 `*` 或空白模式归一化为不筛选。
* **PO.DAAC 托管边界**：NASA PO.DAAC 托管全部 L1B / L2 / L4 及定轨辅助 SWOT 数据；CNES/AVISO+ 发布的海洋 **L3 海面高度产品（`SWOT_L3_LR_SSH`）** 现已作为并列数据源接入本工具（见下节）。

---

## AVISO+ 海洋 L3 产品

本工具现已并列集成法国 **CNES AVISO+** 的 `SWOT_L3_LR_SSH`（v3.0 / v2.0.1）四个子产品，检索与下载路径均与现有 NASA PO.DAAC 隔离，设置环境变量 `SWOT_ENABLE_AVISO=0` 即可即时回滚到纯 PO.DAAC 模式。

| 子产品 | 网格 | 说明 | DOI |
| --- | --- | --- | --- |
| `SWOT_L3_LR_SSH_Basic` | 2 km | 仅 SSHA + MDT（轻量，< 4 MB） | `10.24400/527896/A01-2023.017` |
| `SWOT_L3_LR_SSH_Expert` | 2 km | 含 sigma0、MSS、地转流与质量标志（< 12 MB） | `10.24400/527896/A01-2023.018` |
| `SWOT_L3_LR_SSH_Technical` | 2 km | 附加定标参数与替代改正解（仅 v3.0 起，< 12 MB） | `10.24400/527896/A01-2025.009` |
| `SWOT_L3_LR_SSH_Unsmoothed` | 250 m | 250 m 原生分辨率（< 120 MB） | `10.24400/527896/A01-2024.003` |

### 凭据、限流与校验说明

* **检索匿名、下载鉴权**：AVISO+ TDS 的目录 XML 可匿名读取（无需账号即可浏览版本与覆盖矩阵）；文件下载走 HTTP Basic 认证，请在顶栏「凭据 → AVISO+」登录，或设置 `AVISO_USERNAME` / `AVISO_PASSWORD` 环境变量，或在 netrc 中写入 `machine tds-odatis.aviso.altimetry.fr`。使用前需先在 [AVISO+ 官网](https://www.aviso.altimetry.fr/) 注册账号并勾选订阅 `SWOT L3_LR_SSH`。
* **空间过滤口径**：AVISO+ TDS 目录本身不附带逐文件包围盒，默认基于内置 SWOT 轨道几何足迹表（Science 584 轨 / CalVal 28 轨）按多边形相交过滤，界面提供一键开关。
* **并发与校验**：遵循 AVISO+ 带宽公约，AVISO+ 下载队列采用独立线程池，并发上限强制 ≤ 2（可通过 `AVISO_MAX_WORKERS=1` 或 `2` 调整）；AVISO+ 不提供官方 MD5 校验和，下载完成按 `Content-Length` 校验，并自动将本地 SHA-256 记录至 `SWOT_data/aviso_manifest.json`。

### AVISO+ 命令行用法

```bash
# 查看 AVISO+ L3 产品目录
python -m swot_tool catalog --provider aviso

# 检索（SWOT_L3_LR_SSH* 自动识别为 AVISO+，也可显式 --provider aviso）
python -m swot_tool search -c SWOT_L3_LR_SSH_Basic \
    --bbox 105 5 122 24 --start 2024-01-01 --end 2024-01-31

# 下载（独立 <=2 并发，支持断点续传）
python -m swot_tool download -c SWOT_L3_LR_SSH_Expert \
    --bbox 105 5 122 24 --start 2024-01-01 --end 2024-01-31 -o ./SWOT_data

# 配置或验证 AVISO+ 凭据
python -m swot_tool auth --provider aviso
```

### 引用与许可

> The SWOT L3_LR_SSH product, derived from the L2 SWOT KaRIn low rate ocean data products (NASA/JPL and CNES), is produced and made freely available by AVISO and DUACS teams as part of the DESMOS Science Team project.

许可协议：AVISO+ standard license agreement（注册后免费用于科研）。

---

## 数据引用

* PO.DAAC 数据引用格式：`10.5067/SWOT-<产品>-<版本>`
* 任务主页：https://swot.jpl.nasa.gov/
* PO.DAAC：https://podaac.jpl.nasa.gov/SWOT
* 21 天重复周期说明：https://swot.jpl.nasa.gov/mission/swath-coverage/

---

## OTA 远程升级与发版指南

控制台内置纯标准库 OTA（Over-The-Air）安全自升级机制，同时支持 **GitHub Releases**（`owner/repo`）与 **自定义静态 HTTPS `ota-manifest.json`** 双更新源。

### 安全与自愈机制

* **传输与包完整性校验**：生产环境强制 HTTPS 更新源，下载过程中流式计算 **SHA-256** 校验和并防御 ZIP 路径穿越（Zip-Slip）与符号链接攻击。
* **用户数据零污染隔离**：升级替换、全量备份与回滚过程严格绕开 `SWOT_data/`、`regions/uploads/`、`.venv*/` 与 `.git/`，绝不覆盖历史下载清单、登录凭据或上传研究区。
* **活跃下载保护**：存在队列中或执行中的下载任务时，触发安装重启会拦截提示并先安全暂停全部下载。
* **独立辅助进程与失败自动回滚**：安装阶段默认保留最近 **3 份**完整版本备份，由独立脱离进程 `scripts/ota_apply_helper.py` 等待旧进程与端口释放后完成覆盖并重启服务；若新版本健康检查失败，将自动还原备份并恢复旧版本服务，亦可在网页顶栏或命令行手动选择任意保留备份回滚。

### Web 界面与命令行用法

* **Web 控制台**：点击顶栏右侧版本号芯片即可配置更新源、手动检查更新、下载暂存包、确认重启安装或选择本地备份回滚。若通过 `SWOT_ENABLE_OTA=0` 启动，所有 `/api/ota/*` 接口返回 404 且自动隐藏该入口。
* **私有仓库鉴权**：只从环境变量 `SWOT_OTA_TOKEN`（或 `GITHUB_TOKEN`）读取令牌，绝不写入配置文件或下发前端。

```bash
# 检查指定 GitHub 仓库或自定义 Manifest 是否有新版本
python -m swot_tool update --check --repo <owner>/<repo>
python -m swot_tool update --check --url https://example.com/ota-manifest.json

# 下载校验并应用更新（或加 --yes 跳过确认）
python -m swot_tool update --apply

# 查看保留的本地备份并回滚
python -m swot_tool update --list-backups
python -m swot_tool update --rollback
```

### 一键制作 OTA 发行包

发版前只需运行打包脚本，即可在 `dist/` 生成 `swot-console-<ver>.zip`、`.sha256` 与 `ota-manifest.json`，上传至 GitHub Release 或静态 HTTPS 目录即可：

```bash
python scripts/build_ota_release.py --repo <owner>/<repo> --notes "本次更新说明"
```
