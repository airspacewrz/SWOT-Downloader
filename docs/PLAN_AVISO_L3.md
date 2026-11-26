# AVISO+ 海洋 L3 产品集成计划

> 目标：把 CNES AVISO+ 发布的 SWOT **L3_LR_SSH** 系列海洋产品接入现有控制台，
> 与 NASA PO.DAAC 数据源并存，**不改变现有软件的任何行为**。
>
> 编写日期：2026-11-26 · 状态：待评审 · 预计工作量：6.5 人日

---

## 0. 一句话结论

用「新增一个数据源（Provider）」的方式并行接入：AVISO 相关代码全部放进新包
`swot_tool/aviso/`，现有 CMR / earthaccess 路径只加**三个分流点**（检索入口、
下载入口、HTTP 路由），并且所有改动都带默认值——不选 AVISO 时，行为与今天逐字节一致。

---

## 1. 目标与非目标

### 1.1 本期要做

| # | 能力 | 说明 |
| --- | --- | --- |
| 1 | AVISO+ 产品目录 | 4 个 L3_LR_SSH 子产品（Basic / Expert / Technical / Unsmoothed），版本动态发现，默认最新 |
| 2 | 检索 | 时间 + bbox + pass + cycle；覆盖矩阵按「pass × cycle」呈现（与现有 UI 天然同构） |
| 3 | 下载 | Basic Auth、HTTP Range 断点续传、限流（≤2 并发）、按长度校验 |
| 4 | 凭据 | AVISO+ 账号与 Earthdata 完全分离；env / netrc / 界面登录三通道 |
| 5 | 界面 | 数据源开关、版本选择、AVISO 徽标、独立登录入口、目录页数据源筛选 |
| 6 | 命令行 | `--provider aviso`，并支持按产品名自动识别 |
| 7 | 文档 | README 增补 AVISO 段落、引用格式、许可说明 |

### 1.2 本期不做（明确排除）

* **AVISO L4 网格产品**（DUACS + SWOT 的网格化 SLA/ADT）——另一套目录结构，另立计划。
* **OPeNDAP 服务端子集下载**（只取变量/空间范围）——价值高但需额外验证，列为后续可选。
* **FTP / SFTP 后端**——TDS 的 HTTPS 已覆盖全部需求；FTP 需要额外依赖且不利于断点续传。
* **重构现有 Provider 抽象**——本期不做统一接口改造，避免把 PO.DAAC 路径卷进重构。
* **AVISO L3 Wind Wave**——机制与 SSH 完全相同，但产品语义不同，放在第二阶段顺带完成。

---

## 2. 现状盘点（改造前的事实）

| 模块 | 文件 | 关键事实 |
| --- | --- | --- |
| 集合目录 | `swot_tool/catalog.py` | 117 个集合（现行 82 / 遗留 35）；快照 `data/cmr_collections.json`；`Collection` 无 provider 概念 |
| 检索 | `swot_tool/search.py` | 双通道（CMR 快通道 / earthaccess UMM）；按 21 天周期分窗；返回 `SearchResult` |
| 周期几何 | `swot_tool/granule.py` | `CYCLE_EPOCH = 2023-07-12`，`CYCLE_DAYS = 21`；文件名解析已支持 `SWOT_L3_LR_SSH_...` 形态 |
| 下载 | `swot_tool/download.py` | `DownloadManager` 6 worker；earthaccess 会话；Range 续传；MD5 校验；队列状态落盘 |
| 服务 | `swot_tool/server.py` | 标准库 `http.server` + SSE；路由集中在 `do_GET` / `do_POST` |
| 认证 | `swot_tool/auth.py` | 只认 `urs.earthdata.nasa.gov`；netrc / env / 界面三通道 |
| 前端 | `web/index.html` + `app.js` | 原生三件套；`renderCollectionSelect()` 直接消费 `state.groups` |
| 版本控制 | — | **当前目录不是 git 仓库**（这是「不破坏」的最大风险点） |
| 文档 | `README.md` | 明确写着「AVISO+ 的 `SWOT_L3_LR_SSH` 不在本工具目录中」 |

---

## 3. 外部事实核验（2026-11-26 实测）

> 以下均为对 `tds-odatis.aviso.altimetry.fr` 的真实请求结果，不是文档推测。

### 3.1 产品与版本

| 子产品 | 说明 | 网格 | 单文件大小 | DOI |
| --- | --- | --- | --- | --- |
| `SWOT_L3_LR_SSH_Basic` | 仅 SSHA + MDT（轻量） | 2 km | < 4 MB | 10.24400/527896/A01-2023.017 |
| `SWOT_L3_LR_SSH_Expert` | 加 sigma0、MSS、地转流、质量标志 | 2 km | < 12 MB | 10.24400/527896/A01-2023.018 |
| `SWOT_L3_LR_SSH_Technical` | 附加参数与替代解 | 2 km | < 12 MB | 10.24400/527896/A01-2025.009 |
| `SWOT_L3_LR_SSH_Unsmoothed` | 250 m 原生网格 | 250 m | < 120 MB | 10.24400/527896/A01-2024.003 |

版本目录（实测存在）：`v1_0`、`v1_0_1`、`v1_0_2`、`v2_0`、`v2_0_1`、`v3_0`。
**当前最新为 `v3_0`，四个子产品齐全。**

### 3.2 目录结构

```
https://tds-odatis.aviso.altimetry.fr/thredds/catalog/
  dataset-l3-swot-karin-nadir-validated/l3_lr_ssh/
    catalog.xml                       ← 版本列表
    v3_0/
      Basic|Expert|Technical|Unsmoothed/
        reproc/cycle_NNN/catalog.xml  ← 再处理（科学 1–32 + CalVal 474–578）
        forward/cycle_NNN/catalog.xml ← 前向（科学 32–59，持续增长）
          SWOT_L3_LR_SSH_Basic_001_149_20230726T122756_20230726T131923_v3.0.nc
          SWOT_L3_LR_SSH_Expert_001_149_20230726T122756_20230726T131923_v3.0.nc
          SWOT_L3_LR_WIND_WAVE_001_149_20230726T122756_20230726T131923_v3.0.nc
```

* 文件名规则：`SWOT_L3_LR_SSH_<子产品>_<周期3位>_<pass3位>_<起始UTC>_<结束UTC>_v<版本>.nc`
* Wind Wave 文件名**不含**子产品名，子产品只体现在目录（`Light` / `Extended`）。
* 单周期文件数：科学轨约 **565–582** 个（一个 21 天周期 ≈ 584 个 pass，早期有缺失，
  如 cycle_001 仅 409 个）；CalVal 1 天重复轨约 **25** 个。
* 目录 XML 大小：单周期约 **200–250 KB**；版本根目录约 **34 KB**。

### 3.3 认证与限流

* 文件下载返回 `401` + `WWW-Authenticate: Basic realm="Ldap Authentification"` → **HTTP Basic**。
* **目录 XML 可匿名读取**（只有取文件需要凭据）→ 检索不需要账号，下载才需要。
  → **没有 AVISO+ 账号也能完成检索与覆盖矩阵**，只在点「下载」时才要求登录。
* AVISO+ 官方要求：**同时连接数控制在 1–2 个**，把带宽留给其他用户。
  → 现有 6 worker 的下载池**不能**直接复用。
* 账号体系独立于 Earthdata：在 AVISO+ 网站注册，且需订阅对应产品；
  未订阅时对应目录为空或返回 403/404。

### 3.4 校验和

AVISO+ 的 TDS **不发布** MD5/SHA 校验和（已实测 `.md5` / `.checksum` 后缀均不存在）。
→ 完整性只能按 `Content-Length` 判定，并可选生成本地 SHA-256 清单。

### 3.5 周期与任务阶段

| 阶段 | 周期号 | 重复周期 | 起始 |
| --- | --- | --- | --- |
| CalVal（fast-sampling） | 474 – 578 | 1 天 | 2023-03-29 |
| Science（现行） | 1 – 至今 | 21 天 | 2023-07-12 |

> 现有 `granule._cycle_windows()` 只按 21 天科学轨推算，**对 CalVal 会算错**（返回负数周期）。
> AVISO 检索必须自带两段式周期映射，不能复用它。

---

## 4. 总体设计

### 4.1 三个分流点（对现有代码的全部侵入）

```python
# ① swot_tool/search.py —— SearchQuery 末尾加一个带默认值的字段
@dataclass
class SearchQuery:
    ...
    provider: str = "podaac"          # 新增，默认值保证旧调用不变

# ② swot_tool/search.py —— search() 顶部加 3 行分流（在 resolve_collection 之前）
def search(query, collections=None):
    if (query.provider or "podaac").lower() == "aviso":
        from .aviso.search import search as aviso_search
        return aviso_search(query, collections)
    ...  # 以下原样不动

# ③ swot_tool/download.py —— 复用现有 DownloadTask.backend 字段 + _spawn 分流
@dataclass
class DownloadTask:
    ...
    backend: str = "earthaccess"      # 已存在；新增取值 "aviso"
```

`server.py` / `cli.py` 只做「把 provider 传下去」和「新增几条路由」，不改旧分支。

> 注意：现有 `_restore_state()` **没有还原 `backend`**（旧代码默认 earthaccess）。
> 接入 AVISO 后必须补上 `backend=str(item.get("backend") or "earthaccess")`，
> 否则重启后 AVISO 任务会被当成 earthaccess 任务恢复。这是本计划里唯一一处
> 「必须顺手修」的既有缺陷，且对旧行为无影响（旧状态文件里本就没有该键）。

**总开关**：所有 AVISO 入口（UI 开关、API 分流、CLI 识别）都受 `SWOT_ENABLE_AVISO`
控制，**默认 `0`（关闭）**，M5 验收通过后再改为默认开启。关闭时：
`/api/catalog` 不返回 AVISO 产品、`provider=aviso` 被拒绝、UI 不显示数据源开关——
与今天完全一致。

### 4.2 数据流

```text
Web UI（provider=aviso + 版本）
   │
   ├─ POST /api/search
   │    └─ aviso.search.search()
   │         ├─ 周期裁剪（science 21d / calval 1d）
   │         ├─ TDS catalog XML（磁盘缓存）
   │         ├─ 文件名 → Granule
   │         ├─ pass 足迹 bbox 相交（可选）
   │         └─ 去重（reproc 优先）
   │
   └─ POST /api/download {backend:"aviso"}
        └─ DownloadManager
             ├─ earthaccess 池（6 worker，原样不动）
             └─ aviso 池（2 worker，新增）
                  └─ Basic Auth → HTTP Range → .part → 长度校验
```

### 4.3 新增目录结构

```
swot_tool/aviso/
  __init__.py
  registry.py     # 产品/版本/子产品注册表：静态元数据 + 动态版本发现
  tds.py          # TDS catalog XML 抓取、解析、磁盘缓存
  search.py       # AVISO 检索 → SearchResult（与 CMR 同构）
  auth.py         # AVISO+ 凭据：env / netrc / 界面；校验
  http.py         # Basic Auth 会话适配器（兼容 requests 风格）
  geometry.py     # pass 足迹表加载与 bbox 相交
swot_tool/data/aviso/
  products.json       # 产品注册表快照（可离线）
  passes_science.json # pass → bbox（生成物，见 §7.5）
  passes_calval.json
tests/
  fixtures/aviso/*.xml
  test_aviso_registry.py
  test_aviso_tds.py
  test_aviso_search.py
  test_aviso_download.py
scripts/build_aviso_passes.py   # 一次性生成 pass 足迹表
```

---

## 5. 数据契约（只增不改）

### 5.1 `Collection` 新增字段

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `provider` | str | `"podaac"` | `podaac` / `aviso` |
| `subproduct` | str | `""` | Basic / Expert / Technical / Unsmoothed |
| `grid` | str | `""` | 2 km / 250 m |
| `citation` | str | `""` | 引用字符串 |
| `license` | str | `""` | AVISO+ license |
| `available_versions` | list[str] | `[]` | 动态发现 |
| `branches` | list[str] | `[]` | `["reproc","forward"]` |

`to_dict()` 用 `asdict`，新字段自动进 JSON，**旧字段一个不动**。

### 5.2 `Granule` 新增字段

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `provider` | str | `"podaac"` | 同上 |
| `mission_phase` | str | `""` | `science` / `calval`（**不能**复用现有 `phase:int`，那是周期内 0–20 相位） |

AVISO granule 的填充约定：

| 现有字段 | AVISO 取值 |
| --- | --- |
| `granule_ur` | TDS `urlPath`（不含域名） |
| `title` | 文件名 |
| `collection` | `SWOT_L3_LR_SSH_Basic` 等 |
| `size_mb` | `<dataSize units="Mbytes">` |
| `start` / `end` | 文件名时间戳 → ISO8601 UTC |
| `pass_` | 文件名第 2 个三位数 |
| `cycle` | 文件名第 1 个三位数 |
| `phase` | `(start - cycle_start).days`（science 用 21 天模，calval 恒 0） |
| `bbox` | 有足迹表时填充，否则 `[]` |
| `url` | `https://tds-odatis.aviso.altimetry.fr/thredds/fileServer/<urlPath>` |
| `checksum` | `""`（AVISO 不发布） |
| `tile` / `region` / `subtype` | `""`（L3 无此概念） |

### 5.3 `SearchResult` 新增字段

```python
provider: str = "podaac"
mission_phases: list[str] = field(default_factory=list)  # 结果里出现的任务阶段
matrix_capped: bool = False                              # 周期列超过上限被裁剪
```

`to_dict()` 追加三个键，其余键与顺序不变。

---

## 6. 文件级改动清单

| 文件 | 动作 | 具体改动 | 风险 | 守护手段 |
| --- | --- | --- | --- | --- |
| `swot_tool/aviso/*` | **新增** | 7 个模块，约 900 行 | 低（纯新增） | 单测 + 实网冒烟 |
| `swot_tool/search.py` | 微改 | `SearchQuery.provider` 字段；`search()` 顶部 3 行分流。**矩阵构建代码不动**（AVISO 在自己的模块里构建同构矩阵） | 低 | 录制改前 API 响应做 A/B |
| `swot_tool/download.py` | 微改 | `_restore_state` 补还原 `backend`；`_spawn` 按 backend 分流；新增 `_run_aviso` 与独立线程池；抽 `_stream_download()` | 中 | 旧队列状态文件回放测试 |
| `swot_tool/server.py` | 微改 | `_build_state` 加 `providers`/`aviso_auth` 两个键；新增 4 条路由；`_handle_download` 放行 `backend=aviso` | 低 | 路由回归 |
| `swot_tool/cli.py` | 微改 | `--provider`；`catalog/search/download/auth` 透传 | 低 | CLI 冒烟 |
| `web/index.html` | 微改 | 数据源开关、版本下拉、AVISO 说明块、登录对话框 | 低 | 浏览器冒烟 |
| `web/app.js` | 微改 | provider 状态与渲染分支、版本切换、AVISO 登录、目录页筛选 | 中 | 手工清单 |
| `web/styles.css` | 微改 | provider 分段控件、AVISO 徽标样式 | 低 | 视觉走查 |
| `README.md` | 修改 | 把「AVISO 不在目录中」改为「已集成」，补凭据/引用/限制 | 无 | — |
| `test_environment.py` | 微改 | 增加 AVISO 连通性与凭据检查（可跳过） | 低 | 本地运行 |
| `requirements.txt` | **不动** | 全部用标准库实现，不新增依赖 | 无 | — |

> **关键原则**：`catalog.py`、`auth.py`、`regions.py`、`granule.py` **一行不改**
> （`granule.py` 仅在需要时新增一个解析函数，不改旧函数）。

---

## 7. 检索设计

### 7.1 周期裁剪（两段式）

```python
def cycles_for_window(start: date, end: date) -> list[tuple[int, str]]:
    out = []
    # CalVal：1 天重复，474 起
    d = max(start, CALVAL_EPOCH)                     # 2023-03-29
    while d <= min(end, CALVAL_END):                 # 2023-07-11
        out.append((474 + (d - CALVAL_EPOCH).days, "calval"))
        d += timedelta(days=1)
    # Science：21 天重复，1 起
    if end >= CYCLE_EPOCH:
        n0 = (max(start, CYCLE_EPOCH) - CYCLE_EPOCH).days // 21 + 1
        n1 = (end - CYCLE_EPOCH).days // 21 + 1
        out += [(n, "science") for n in range(n0, n1 + 1)]
    return out
```

* 一年科学轨窗口 ≈ 18 个周期请求；CalVal 窗口最多 105 个（1 天 1 个）。
* CalVal 请求量大 → 结果里 `mission_phases` 标注，UI 提示「该时段为 1 天重复校准轨」。

### 7.2 TDS 抓取与缓存

| 层级 | URL | TTL | 说明 |
| --- | --- | --- | --- |
| 版本列表 | `.../l3_lr_ssh/catalog.xml` | 24 h | 判断可用版本 |
| 分支周期列表 | `.../{v}/{sub}/{reproc\|forward}/catalog.xml` | 12 h / 30 min | 判断哪些周期存在 |
| 单周期文件列表 | `.../cycle_NNN/catalog.xml` | 12 h / 30 min | 主载荷，200–250 KB |

* 缓存目录：`<data_root>/.cache/aviso/<sha1(url)>.xml`，带 `{"fetched_at": ..., "body": ...}` 头。
* 并发抓取 **3** 线程（目录是小文件，不触发限流）。
* 解析用 `xml.etree.ElementTree`，**忽略命名空间**（`{http://...}dataset`），
  缺字段一律降级为 `None`，不抛异常。
* 「刷新目录」按钮同时清空 AVISO 缓存。

### 7.3 文件名解析

```regex
^SWOT_L3_LR_SSH_(?P<sub>Basic|Expert|Technical|Unsmoothed)_      # 子产品
 (?P<cycle>\d{3})_(?P<pass>\d{3})_                                # 周期 / pass
 (?P<start>\d{8}T\d{6})_(?P<end>\d{8}T\d{6})_                     # 起止 UTC
 v(?P<ver>[\d.]+)\.nc$                                             # 版本
```

* 目录里的 `cycle_NNN` 与文件名周期号**交叉校验**；不一致时以文件名为准并记 warning。
* Wind Wave 用另一条规则（无子产品字段）。

### 7.4 去重规则

`reproc` 与 `forward` 在周期 32 附近重叠（实测两边都有 cycle_032）：

1. 键 = `(cycle, pass)`；
2. 同键优先 **reproc**（再处理、已验证）；
3. 同键同分支出现两条（极少）→ 保留时间戳较新者，`SearchResult.message` 披露；
4. `truncated` / `truncated_cycles` 语义与 CMR 通道保持一致。

### 7.5 空间过滤（关键取舍）

**问题**：TDS 目录**不提供** granule 包围盒，无法像 CMR 那样精确按 bbox 过滤。

**方案（推荐）**：内置「pass 足迹表」

* 每个 pass 在科学轨 / CalVal 轨上各有一条固定地面轨迹 → 离线算成 bbox（或凸包），
  存 `data/aviso/passes_science.json`、`passes_calval.json`。
* 生成脚本 `scripts/build_aviso_passes.py`：用 CMR 的 `SWOT_L2_LR_SSH` 各周期 granule
  包围盒按 pass 聚合（公开数据，无需 AVISO 账号），或用 CNES `altimetry-search`
  生成（BSD-3，可引用）。
* 检索时：`bbox` 与 pass bbox 相交 → 保留该 pass 的所有文件。
* UI 明确标注「空间过滤基于轨道几何近似，非逐文件包围盒」，并提供开关（默认开）。

**备选（不推荐）**：对每个候选文件走 OPeNDAP 读 `latitude`/`longitude` 求极值。
精确但每个文件一次网络往返，500+ 文件/周期 → 不可接受。

### 7.6 矩阵与上限

* 矩阵 = pass 行 × cycle 列，复用现有 `renderMatrix()`，**前端零改动**即可工作。
* 矩阵构建在 `aviso/search.py` 内实现（约 15 行，与 CMR 分支同构），
  **不去改 `search.py` 里现有的矩阵代码**；待 AVISO 稳定一轮后再考虑抽成公共函数。
* 周期列超过 **60** 时裁剪为最近 60 个，`matrix_capped=True`，并在卡底说明。
* 单周期取样上限复用 `SearchQuery.limit`（默认 200），超出走 `_stratified_cap()` 同款逻辑。

### 7.7 错误分类（必须可行动）

| 现象 | 判定 | 文案 |
| --- | --- | --- |
| 401 + `Basic realm` | 凭据错误/未登录 | 「AVISO+ 凭据无效，请重新登录」 |
| 403 / 目录为空 | 未订阅该产品 | 「当前 AVISO+ 账号未订阅 L3_LR_SSH，请到 AVISO+ 注册页勾选产品」 |
| 404 | 版本/子产品不存在 | 「该版本尚未发布 {子产品}，试试 3.0」 |
| 超时 | 网络 | 「连不上 AVISO+ TDS，请稍后重试」 |
| XML 结构变化 | 解析失败 | 「AVISO+ 目录结构发生变化，请刷新目录或上报」 |

---

## 8. 下载设计

### 8.1 会话

`aviso/http.py` 提供 `AvisoSession`，实现 `requests` 风格的最小接口：
`get(url, stream=True, timeout=, headers=)`、`head(url, timeout=, allow_redirects=)`、
`close()`，返回对象带 `status_code` / `headers` / `iter_content()` / 上下文管理器。

→ **现有的 `_stream_fetch()` 与 `_remote_size()` 一行不用改**即可复用。

### 8.2 并发

* 新建独立线程池 `ThreadPoolExecutor(max_workers=2, thread_name_prefix="aviso-dl")`。
* 环境变量 `AVISO_MAX_WORKERS` 可调（1–2），**默认 2**，遵守 AVISO+ 带宽公约。
* AVISO 侧再加一个 `threading.Semaphore(2)` 兜底，确保无论队列怎么排，
  AVISO 的并发都不超过 2。

### 8.3 续传

* Phase 1 实测 `Range: bytes=N-` 是否返回 `206`。
* 支持 → 复用现有 `.part` + `_stream_fetch()` 逻辑；
* 不支持 → `_stream_fetch` 已有「服务端不认 Range 就从头下」的降级分支，无需改码，
  仅在文案里说明「AVISO 不支持断点续传」。

### 8.4 完整性

| 判据 | 来源 | 说明 |
| --- | --- | --- |
| `Content-Length` | HEAD / 响应头 | 主判据（`_is_complete()` 已实现） |
| 本地 SHA-256 清单 | 下载完成时计算 | 写 `SWOT_data/aviso_manifest.json`，用于事后完整性巡检（可选，默认开） |
| 官方 MD5 | — | **不存在**，UI 必须说明，不能假装有 |

### 8.5 状态持久化兼容

`queue-state.json` 里旧任务没有 `backend` 键：

```python
backend=str(item.get("backend") or "earthaccess"),
```

→ 旧队列恢复后全部按 earthaccess 处理，行为不变；新写入的 AVISO 任务能正确还原。

---

## 9. 界面设计

### 9.1 数据源开关（左栏最上方）

```text
数据源   [ NASA PO.DAAC ] [ AVISO+ · CNES ]
```

* 切到 AVISO 时：
  * `#collectionSelect` 换成 AVISO 4 个子产品；
  * 出现「版本」下拉（3.0 / 2.0.1 / …，默认最新）；
  * 「文件名过滤」区替换为「pass 范围」提示 + 「按轨道几何过滤空间范围」开关；
  * 「完整元数据（含 MD5）」复选框置灰并提示 AVISO 不提供校验和；
  * 集合徽标加 `AVISO+`。
* 切回 PO.DAAC 时，所有控件恢复原状（值保留在 `state.podaacQuery`）。

### 9.2 目录页

* 顶部加数据源筛选（全部 / PO.DAAC / AVISO+），默认「全部」。
* AVISO 行增加「子产品」「网格」「DOI」三列；DOI 可点击。
* 摘要条分数据源统计，PO.DAAC 仍显示 117。

### 9.3 登录

* 凭据章点开的面板增加第二个页签「AVISO+」，与 Earthdata 并列。
* AVISO 登录表单：用户名（邮箱）/ 密码 / 「同时写入 netrc」（默认不勾）。
* 校验方式：带凭据 HEAD 一个已知文件 → 200 成功；401 凭据错；403/404 未订阅。
* 状态区显示「AVISO+：已连接 / 未配置 / 凭据无效 / 未订阅」。

### 9.4 下载环境卡

新增一行：`AVISO+ 凭据 · 已连接（user@example.com）`，与 Earthdata 行并列。

### 9.5 结果表适配

| 现有列/控件 | AVISO 下的处理 |
| --- | --- |
| 瓦片列 | 显示 `—` |
| 周期 / pass | 正常显示 |
| 相位环（21 天） | science 正常；calval 隐藏并提示「校准轨无 21 天相位」 |
| MD5 校验标记 | 显示「长度校验」而非「MD5」 |
| 下载后端标签 | `AVISO` |

---

## 10. 命令行

```bash
# 目录
python -m swot_tool catalog                        # PO.DAAC，输出不变
python -m swot_tool catalog --provider aviso       # AVISO+ 4 个子产品
python -m swot_tool catalog --provider aviso --refresh

# 检索（产品名自动识别，也可显式 --provider）
python -m swot_tool search -c SWOT_L3_LR_SSH_Basic \
    --bbox 91 27.5 96.5 30.5 --start 2024-01-01 --end 2024-06-30

# 下载
python -m swot_tool download -c SWOT_L3_LR_SSH_Expert \
    --bbox ... --start ... --end ... -o ./SWOT_data

# 凭据
python -m swot_tool auth --provider aviso
```

兼容规则：`-c` 以 `SWOT_L3_LR_` 开头时自动切到 AVISO，旧命令行为不变。

---

## 11. 测试与验收

### 11.1 回归基线（改造前先录制）

```text
# 启动一个临时实例，录制 6 个端点的响应
GET  /api/state
GET  /api/catalog
POST /api/search  {"collection":"SWOT_L2_HR_PIXC_D", ...}
GET  /api/queue
POST /api/download {"backend":"earthaccess", ...}
GET  /api/regions
```

改造后用同一请求重放，**逐字节比对**（时间戳/磁盘空间等易变字段做归一化）。

### 11.2 单元测试（离线，CI 可跑）

| 文件 | 用例 |
| --- | --- |
| `test_aviso_registry.py` | 4 子产品 × 版本发现；默认最新；未知子产品报错 |
| `test_aviso_tds.py` | XML 解析（含命名空间、缺字段、超大文件）；缓存命中/过期；损坏缓存自愈 |
| `test_aviso_search.py` | 周期裁剪（science/calval/跨界）；文件名解析；reproc 优先去重；bbox 相交；列裁剪 |
| `test_aviso_download.py` | Basic Auth 头；401/403/404 分类；Range 206/200/416；并发上限；旧状态文件恢复 |
| `test_aviso_geometry.py` | pass bbox 相交；无表时降级 |

目标覆盖率：新增模块 ≥ 85%。

### 11.3 实网冒烟（需 AVISO+ 账号，手动触发）

| # | 步骤 | 通过标准 |
| --- | --- | --- |
| S1 | 抓 1 个周期的目录 XML | 约 570 条，解析耗时 < 1 s |
| S2 | 检索 2024-01-01..2024-01-31（Basic） | 命中约 1,150 条（2 周期 × ~575 pass） |
| S3 | 检索 2023-04-01..2023-04-05（CalVal） | 命中约 100 条，阶段标注 calval |
| S4 | 下载 1 个 Basic 文件（约 4 MB） | 完成、长度一致、`.part` 清理 |
| S5 | 中途杀进程后重启 | 从断点续传，最终长度一致 |
| S6 | 故意输错密码 | 401 文案正确，不写 netrc |
| S7 | 未订阅账号访问 Expert | 403/404 文案正确 |
| S8 | 连续检索 10 次 | 第 2 次起走缓存，< 200 ms |

### 11.4 回归清单（人工）

* [ ] `python test_environment.py` 输出与改造前一致
* [ ] `python -m swot_tool catalog` 仍是 117 个集合
* [ ] PO.DAAC 检索 3 组（PIXC / LakeSP / NALT）结果与基线一致
* [ ] PO.DAAC 下载 1 个文件成功，MD5 校验逻辑未变
* [ ] 旧 `queue-state.json` 能正常恢复并继续下载
* [ ] 切换数据源 20 次无状态串扰
* [ ] 1440×900 与 1280×800 下左栏不滚动

---

## 12. 里程碑与工作量

| 阶段 | 内容 | 产出 | 人日 |
| --- | --- | --- | --- |
| **M0 安全网** | 建立可回滚基线（`git init` + 首个提交；若不想引入 git，则整目录 zip 备份）；录制 API 基线；建 `tests/` 骨架；加特性开关 `SWOT_ENABLE_AVISO` | 可回滚的基线 | 0.5 |
| **M1 注册表与目录** | `aviso/registry.py`、`tds.py`、`geometry.py`；版本发现；XML 解析与缓存 | 可列出产品/版本/周期 | 1.0 |
| **M2 检索** | `aviso/search.py`；周期裁剪；去重；矩阵；错误分类 | `/api/search` 可用 | 1.5 |
| **M3 下载** | `aviso/auth.py`、`http.py`；`DownloadManager` 分流；独立线程池；续传 | `/api/download` 可用 | 1.0 |
| **M4 界面** | 数据源开关、版本、徽标、目录筛选、登录对话框、环境卡 | 完整可操作 | 1.5 |
| **M5 CLI + 文档 + QA** | CLI 参数；README；引用；回归与冒烟 | 可交付 | 1.0 |
| **合计** | | | **6.5** |

依赖关系：M1 → M2 → M3；M4 依赖 M2/M3 的字段定稿；M5 收尾。

---

## 13. 回滚方案

| 层级 | 手段 | 耗时 |
| --- | --- | --- |
| 功能级 | `SWOT_ENABLE_AVISO=0`（默认关闭直到 M5 验收） | 即时 |
| 代码级 | `git revert <merge-commit>`（M0 已建基线） | 1 分钟 |
| 数据级 | 删除 `SWOT_data/.cache/aviso/`，不影响任何已下载文件 | 即时 |
| 凭据级 | 删除 netrc 中 `tds-odatis.aviso.altimetry.fr` 条目 | 即时 |

**不变式**：AVISO 代码不写任何 PO.DAAC 的状态文件；两套下载目录按 collection 名天然隔离。

---

## 14. 风险登记表

| # | 风险 | 概率 | 影响 | 对策 |
| --- | --- | --- | --- | --- |
| R1 | 无版本控制，改坏无法回退 | 高 | 高 | M0 先 `git init` + 基线提交（最高优先级） |
| R2 | AVISO+ 限流/封禁（并发过高） | 中 | 高 | 默认 2 并发 + 信号量 + 缓存 + 退避 |
| R3 | TDS 目录结构变更 | 低 | 中 | 命名空间无关解析 + 缺字段降级 + 明确报错 |
| R4 | CalVal/science 周期混淆 | 中 | 中 | 两段式映射 + 单测 + UI 阶段标注 |
| R5 | reproc/forward 重复计数 | 高 | 中 | `(cycle,pass)` 去重，reproc 优先 |
| R6 | 无官方校验和 | 确定 | 低 | 长度校验 + 本地 SHA-256 清单 + UI 明示 |
| R7 | 空间过滤不精确 | 中 | 中 | 轨迹近似 + 开关 + 文案说明 |
| R8 | AVISO 账号未订阅产品 | 中 | 中 | 401/403/404 分类文案 + 注册链接 |
| R9 | 大结果集拖垮浏览器 | 中 | 中 | 单周期上限 + 60 列裁剪 + 分层抽样 |
| R10 | 旧队列状态不兼容 | 低 | 中 | `backend` 默认值 + 回放测试 |

---

## 15. 需要你拍板的三件事

1. **产品范围**：本期只做 `L3_LR_SSH` 四个子产品，还是把 `L3_LR_WIND_WAVE`
   （Light / Extended）一起纳入？后者机制相同，约 +0.5 人日。
2. **空间过滤精度**：接受「轨道几何近似」（内置 pass 足迹表，快），
   还是要求「逐文件精确」（OPeNDAP 读经纬度，慢 2–3 个数量级）？
   建议前者，并把后者做成可选增强。
3. **子集下载**：是否需要「只下载指定变量 / 空间范围」的 OPeNDAP 子集功能？
   对 250 m Unsmoothed（单文件 120 MB）价值很大，但需要额外验证服务端约束语法。

---

## 附录 A：实测记录（2026-11-26）

```text
$ curl -I https://tds-odatis.aviso.altimetry.fr/thredds/fileServer/.../Basic/reproc/cycle_001/SWOT_L3_LR_SSH_Basic_001_149_...nc
HTTP/1.1 401
WWW-Authenticate: Basic realm="Ldap Authentification"

$ curl .../l3_lr_ssh/catalog.xml           → 200, v2_0_1 / v3_0
$ curl .../v3_0/catalog.xml                → 200, Basic / Expert / Technical / Unsmoothed
$ curl .../v3_0/Basic/reproc/catalog.xml    → 200, 135 个 cycle（1–32, 474–578）
$ curl .../v3_0/Basic/forward/catalog.xml   → 200, 28 个 cycle（32–59）
$ curl .../v3_0/Basic/reproc/cycle_001/catalog.xml → 200, 409 个 .nc, 212 KB（早期周期不完整）
$ curl .../v3_0/Basic/reproc/cycle_020/catalog.xml → 200, 582 个 .nc
$ curl .../v3_0/Basic/reproc/cycle_474/catalog.xml → 200, 25 个 .nc（CalVal）
```

## 附录 B：AVISO+ 账号与订阅

1. 在 AVISO+ 网站注册账号（<https://www.aviso.altimetry.fr/>）；
2. 登录后在产品页勾选 **SWOT L3_LR_SSH**（Basic / Expert / Technical / Unsmoothed）；
3. 同一账号用于 TDS（HTTPS Basic）与 FTP/SFTP；
4. 未订阅时对应目录为空或 403/404——不是网络问题。

## 附录 C：引用与许可

> The SWOT L3_LR_SSH product, derived from the L2 SWOT KaRIn low rate ocean data
> products (NASA/JPL and CNES), is produced and made freely available by AVISO and
> DUACS teams as part of the DESMOS Science Team project.

| 子产品 | 版本 | DOI |
| --- | --- | --- |
| Basic | v3.0 | 10.24400/527896/A01-2023.017 |
| Expert | v3.0 | 10.24400/527896/A01-2023.018 |
| Technical | v3.0 | 10.24400/527896/A01-2025.009 |
| Unsmoothed | v3.0 | 10.24400/527896/A01-2024.003 |

许可：AVISO+ standard license agreement（注册后免费用于研究）。
界面需在数据集卡片与 README 中展示 DOI 与引用要求。
