/* ═══════════════════════════════════════════════════════════════════════
   SWOT 控制台 — 前端逻辑
   ═══════════════════════════════════════════════════════════════════════ */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const state = {
  collections: [],
  groups: {},
  regions: [],           // 空间范围（来自 regions/ 目录里的 KML / GeoJSON 文件）
  patterns: [],
  results: null,
  selected: new Set(),
  cellFilter: null,       // { orbit: string|null, cycle: number|null }
  resultsCap: 600,        // 命中表当前展示条数上限（可分批展开）
  sort: { key: "start", dir: "asc" },   // 结果表列排序
  queue: { tasks: [], counts: {} },
  queueSelected: new Set(),            // 下载队列中被勾选的任务 ID
  land: null,
  plateView: null,
  /* 覆盖板相机（归一化墨卡托视口）。
     早前视图是空间范围的函数：范围一小，图就锁死在那块，
     用户既不能放大也不能缩小，更没有地方可平移——
     「看哪里」被强行等同于「查哪里」。
     相机独立出来之后：滚轮缩放、空地图拖拽平移都只动相机，
     **不碰空间范围**（除了显式的「框选」工具）。 */
  plateCam: null,
  plateMode: "pan",        // 覆盖板指针模式：pan（平移）/ draw（框选范围）
  plateDraw: null,         // 框选进行中的临时矩形
  entered: false,
  authSources: [],
  backends: {},
  diskFreeGb: null,
  downloadRoot: "",
  plateBase: "vector",      // 覆盖板底图图层：vector / osm / s2cloudless / esri / custom …
  plateCustomUrl: "",       // 自定义 XYZ 模板（只留在内存里，不落盘）
  plateTileGen: 0,          // 覆盖板瓦片图层的世代号：旧图层的回调不许改页脚
  plateTileInflight: 0,     // 覆盖板瓦片当前在飞的请求数（并发闸实效可被外部量到）
  avisoEnabled: false,      // 服务端是否开启 AVISO+ L3 数据源
  provider: "podaac",       // 当前检索数据源：podaac / aviso
  avisoProducts: [],
  avisoGroups: {},
  avisoVersions: [],
  avisoAuth: null,
  avisoAuthSources: [],
  catalogProvider: "all",   // 目录页数据源筛选：all / podaac / aviso
  podaacQuery: null,
  avisoQuery: null,
  resultsByProvider: {},
  loginTab: "podaac",
  ota: null,
  otaBusy: false,
  searchSeq: 0,
};

/* ─────────────────── 覆盖板底图图层 ───────────────────
 *
 * 默认是离线矢量底图：程序本体的零外网依赖不变。
 * 开源地图、地形与卫星影像是**可选层**——按需联网取瓦片，取不到就回落矢量底图。
 *
 * 瓦片 URL 模板对用户开放：{z} {x} {y} {-y} {s} 占位，
 * 天地图、内网 WMTS、自建 XYZ 都能接。
 * 自定义模板可能带密钥，只留在内存里，不写 localStorage。
 */
const PLATE_BASEMAPS = [
  {
    id: "vector",
    label: "离线矢量",
    kind: "vector",
    tone: "dark",
    credit: "Natural Earth 10m/50m · 离线内置",
  },
  {
    id: "osm",
    label: "OpenStreetMap 标准图",
    url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    maxZoom: 19,
    kind: "map",
    tone: "light",
    credit: "© OpenStreetMap 贡献者 (ODbL)",
  },
  {
    id: "osm-de",
    label: "OpenStreetMap 国际清晰图",
    url: "https://tile.openstreetmap.de/{z}/{x}/{y}.png",
    maxZoom: 18,
    kind: "map",
    tone: "light",
    credit: "© OpenStreetMap 贡献者 · OpenStreetMap.de",
  },
  {
    id: "osm-hot",
    label: "OSM 人道主义地图",
    url: "https://{s}.tile.openstreetmap.fr/hot/{z}/{x}/{y}.png",
    subdomains: ["a", "b", "c"],
    maxZoom: 19,
    kind: "map",
    tone: "light",
    credit: "© OpenStreetMap 贡献者 · Humanitarian OpenStreetMap Team",
  },
  {
    id: "cyclosm",
    label: "CyclOSM 地形等高线",
    url: "https://{s}.tile-cyclosm.openstreetmap.fr/cyclosm/{z}/{x}/{y}.png",
    subdomains: ["a", "b", "c"],
    maxZoom: 18,
    kind: "map",
    tone: "light",
    credit: "© OpenStreetMap 贡献者 · CyclOSM 地形渲染",
  },
  {
    id: "nasa-bluemarble",
    label: "NASA Blue Marble 地形海深",
    url: "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/BlueMarble_ShadedRelief_Bathymetry/default/GoogleMapsCompatible_Level8/{z}/{y}/{x}.jpeg",
    maxZoom: 8,
    kind: "sat",
    tone: "dark",
    credit: "NASA GIBS · Blue Marble Shaded Relief & Bathymetry",
  },
  {
    id: "nasa-viirs",
    label: "NASA VIIRS 真彩色影像",
    url: "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_SNPP_CorrectedReflectance_TrueColor/default/2025-07-01/GoogleMapsCompatible_Level9/{z}/{y}/{x}.jpg",
    maxZoom: 9,
    kind: "sat",
    tone: "dark",
    credit: "NASA GIBS · VIIRS SNPP 真彩色影像",
  },
  {
    id: "esri",
    label: "Esri 卫星影像",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    maxZoom: 19,
    kind: "sat",
    tone: "dark",
    credit: "Esri, Maxar, Earthstar Geographics 及 GIS 用户社区",
  },
  {
    id: "esri-topo",
    label: "Esri 世界地形图",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}",
    maxZoom: 19,
    kind: "map",
    tone: "light",
    credit: "Esri, HERE, Garmin, OpenStreetMap 贡献者及 GIS 用户社区",
  },
  {
    id: "esri-shaded",
    label: "Esri 地形晕渲图",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Shaded_Relief/MapServer/tile/{z}/{y}/{x}",
    maxZoom: 13,
    kind: "map",
    tone: "light",
    credit: "Esri · World Shaded Relief",
  },
  {
    id: "esri-phys",
    label: "Esri 自然地理底图",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Physical_Map/MapServer/tile/{z}/{y}/{x}",
    maxZoom: 8,
    kind: "map",
    tone: "light",
    credit: "Esri · US National Park Service",
  },
  {
    id: "esri-ocean",
    label: "Esri 海洋与海底地形",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/Ocean/World_Ocean_Base/MapServer/tile/{z}/{y}/{x}",
    maxZoom: 13,
    kind: "map",
    tone: "light",
    credit: "Esri, GEBCO, NOAA, Garmin 及 GIS 用户社区",
  },
  {
    id: "esri-natgeo",
    label: "National Geographic 地图",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/NatGeo_World_Map/MapServer/tile/{z}/{y}/{x}",
    maxZoom: 16,
    kind: "map",
    tone: "light",
    credit: "Esri, National Geographic, Garmin, HERE, UNEP-WCMC",
  },
  {
    id: "esri-dark",
    label: "Esri 深色灰底图",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
    maxZoom: 16,
    kind: "map",
    tone: "dark",
    credit: "Esri, HERE, Garmin, OpenStreetMap 贡献者",
  },
  {
    id: "esri-light",
    label: "Esri 浅色灰底图",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}",
    maxZoom: 16,
    kind: "map",
    tone: "light",
    credit: "Esri, HERE, Garmin, OpenStreetMap 贡献者",
  },
  {
    id: "custom",
    label: "自定义底图",
    url: "",
    maxZoom: 19,
    kind: "map",
    tone: "dark",
    credit: "自定义瓦片服务 · 归属声明请自行填写",
  },
];

/* 覆盖板瓦片请求的并发上限。
   实测（浏览器内，同一台机器、同一个 EOX 源）：
     2 并发 → 0.36 块/秒     6 并发 → 0.42 块/秒
     8 并发 → 0.40 块/秒    12 并发 → 1.10 块/秒
   一次把 40 块全打出去并不会更快，只是让服务端把请求摊到更慢的连接上；
   反而是限流到 12 路之后吞吐最好。 */
const PLATE_TILE_MAX_INFLIGHT = 12;
const PLATE_TILE_TIMEOUT_MS = 10000;
const PLATE_TILE_CACHE_MAX = 600;
const PLATE_TILE_CACHE = new Set();
let plateTileAbort = null;

function rememberPlateTile(url) {
  if (!url) return;
  if (PLATE_TILE_CACHE.has(url)) {
    PLATE_TILE_CACHE.delete(url);
  } else if (PLATE_TILE_CACHE.size >= PLATE_TILE_CACHE_MAX) {
    const oldest = PLATE_TILE_CACHE.values().next().value;
    if (oldest) PLATE_TILE_CACHE.delete(oldest);
  }
  PLATE_TILE_CACHE.add(url);
}

function cancelPlateTiles() {
  if (plateTileAbort) {
    plateTileAbort();
    plateTileAbort = null;
  }
  state.plateTileInflight = 0;
}

function isValidTileTemplate(url) {
  if (!url || !/^https?:\/\//i.test(url)) return false;
  return /\{z\}/.test(url) && /\{x\}/.test(url) && (/\{y\}/.test(url) || /\{-y\}/.test(url));
}

// 河名中译：Natural Earth 只给英文/拼音名，雅鲁藏布江流域补上常用的中文名。
// 键是 Natural Earth 的 name 属性精确值；未收录的河名退回英文原文。
const RIVER_CN = {
  // ── 雅鲁藏布江流域 ──
  "Yarlung": "雅鲁藏布江",
  "Brahmaputra": "布拉马普特拉河",
  "Dihang": "迪杭河",
  "Nu": "怒江",
  "Zayü": "察隅河",
  "Mamas": "马曼斯河",
  "Luhit": "卢希特河",
  "Tista": "提斯塔河",
  "Tongtian": "通天河",
  "Bogcang": "布格藏河",
  "Za": "扎曲",
  "Za’gya": "扎日耶河",
  "Dam": "达木河",
  "Zi": "资水",
  "Sapt": "萨特河",
  "Irrawaddy": "伊洛瓦底江",
  "Salween": "萨尔温江",
  "Mekong": "湄公河",
  "Lancang": "澜沧江",
  // ── 中国 ──
  "Amur": "黑龙江",
  "Heilong Jiang": "黑龙江",
  "Chang Jiang": "长江",
  "Songhua": "松花江",
  "Tumen": "图们江",
  "Tarim": "塔里木河",
  "Hai": "海河",
  "Huai": "淮河",
  "Wei": "渭河",
  "Gan": "赣江",
  "Wu": "吴淞江",
  "Tuo": "沱江",
  "Liu": "柳江",
  "Dadu": "大渡河",
  "Min": "岷江",
  "Jialing": "嘉陵江",
  "Yalong": "雅砻江",
  "Jinsha": "金沙江",
  "Nujiang": "怒江",
  "Huang": "黄河",
  "Han": "汉江",
  "Yangtze": "长江",
  "Di’er Songhua": "第二松花江",
  // ── 南亚 ──
  "Indus": "印度河",
  "Ganges": "恒河",
  "Kosi": "柯西河",
  "Gandak": "甘达克河",
  "Krishna": "克里希纳河",
  "Sutlej": "萨特莱杰河",
  "Ravi": "拉维河",
  "Beas": "比阿斯河",
  "Chenab": "切纳布河",
  "Jhelum": "杰赫勒姆河",
  "Narmada": "讷尔默达河",
  "Tapti": "塔普蒂河",
  "Mahaday": "马哈迪河",
  // ── 西亚 / 中亚 ──
  "Tigris": "底格里斯河",
  "Euphrates": "幼发拉底河",
  "Helmand": "赫尔曼德河",
  "Karun": "卡伦河",
  "Amu  Darya": "阿姆河",
  "Syr  Darya": "锡尔河",
  // ── 非洲 ──
  "Nile": "尼罗河",
  "Congo": "刚果河",
  "Niger": "尼日尔河",
  "Zambezi": "赞比西河",
  "Senegal": "塞内加尔河",
  "Gambia": "冈比亚河",
  "Volta": "沃尔塔河",
  "Chari": "沙里河",
  "Benue": "贝努埃河",
  "Omo": "奥莫河",
  "Tana": "塔纳河",
  "Awash": "阿瓦什河",
  "Orange": "奥兰治河",
  "Limpopo": "林波波河",
  "Abay": "青尼罗河",
  // ── 欧洲 ──
  "Danube": "多瑙河",
  "Volga": "伏尔加河",
  "Dnieper": "第聂伯河",
  "Dnepre": "第聂伯河",
  "Donets": "顿涅茨河",
  "Don": "顿河",
  "Ural": "乌拉尔河",
  "Rhine": "莱茵河",
  "Elbe": "易北河",
  "Seine": "塞纳河",
  "Garonne": "加龙河",
  "Loire": "卢瓦尔河",
  "Rhne": "罗讷河",
  "Rhône": "罗讷河",
  "Po": "波河",
  "Ebro": "埃布罗河",
  "Guadalquivir": "瓜达尔基维尔河",
  "Douro": "杜罗河",
  "Tejo": "塔霍河",
  "Vltava": "伏尔塔瓦河",
  "Oder": "奥得河",
  "Vistula": "维斯瓦河",
  "Dniepr": "第聂伯河",
  // ── 美洲 ──
  "Amazonas": "亚马逊河",
  "Ucayali": "乌卡亚利河",
  "Paraná": "巴拉那河",
  "Mississippi": "密西西比河",
  "Missouri": "密苏里河",
  "Arkansas": "阿肯色河",
  "Ohio": "俄亥俄河",
  "Tennessee": "田纳西河",
  "Columbia": "哥伦比亚河",
  "Colorado": "科罗拉多河",
  "Rio Grande": "格兰德河",
  "Yukon": "育空河",
  "Mackenzie": "麦肯齐河",
  "Nelson": "纳尔逊河",
  "Churchill": "丘吉尔河",
  "St. Lawrence": "圣劳伦斯河",
  "Hudson": "哈德逊河",
  "Murray": "墨累河",
  "Darling": "达令河",
  "Maranon": "马拉尼翁河",
  "Magdalena": "马格达莱纳河",
};

// ─────────────────────────── 工具 ───────────────────────────

// PO.DAAC 的 21 天重复周期：第 1 周期自 2023-07-12 起算。
// 这个基准必须与后端 swot_tool/granule.py 的 CYCLE_EPOCH 一致，
// 否则同一个周期在矩阵列头和相位环上会是两个数。
const CYCLE_EPOCH_MS = Date.UTC(2023, 6, 12);
const CYCLE_DAYS = 21;

/** 日期 → { cycle, phase }。 */
function cycleFromDate(d) {
  if (!(d instanceof Date) || isNaN(d)) return null;
  const ms = Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.floor((ms - CYCLE_EPOCH_MS) / 86400000);
  if (days < 0) return null;
  return { cycle: Math.floor(days / CYCLE_DAYS) + 1, phase: days % CYCLE_DAYS };
}

/** 时间窗覆盖的周期区间（不需要联网就能算出来，2023-07-12 之前不生成负周期）。 */
function cycleWindow(startISO, endISO) {
  if (!startISO || !endISO) return null;
  const s = new Date(startISO + "T00:00:00");
  const e = new Date(endISO + "T00:00:00");
  if (isNaN(s) || isNaN(e) || e < s) return null;
  const day = (d) => Math.floor((Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) - CYCLE_EPOCH_MS) / 86400000);
  const endDays = day(e);
  if (endDays < 0) return null;
  const startDays = Math.max(0, day(s));
  const first = Math.floor(startDays / CYCLE_DAYS) + 1;
  const last = Math.floor(endDays / CYCLE_DAYS) + 1;
  return { first, last, count: Math.max(1, last - first + 1) };
}

function fmtLon(v) {
  return `${Math.abs(v).toFixed(2)}°${v < 0 ? "W" : "E"}`;
}

function fmtLat(v) {
  return `${Math.abs(v).toFixed(2)}°${v < 0 ? "S" : "N"}`;
}

function fmtLonSpan(w, e) {
  const wDir = w < 0 ? "W" : "E";
  const eDir = e < 0 ? "W" : "E";
  return wDir === eDir
    ? `${Math.abs(w).toFixed(2)}–${Math.abs(e).toFixed(2)}°${eDir}`
    : `${fmtLon(w)}–${fmtLon(e)}`;
}

function fmtLatSpan(s, n) {
  const sDir = s < 0 ? "S" : "N";
  const nDir = n < 0 ? "S" : "N";
  return sDir === nDir
    ? `${Math.abs(s).toFixed(2)}–${Math.abs(n).toFixed(2)}°${nDir}`
    : `${fmtLat(s)}–${fmtLat(n)}`;
}

/** 体积拆成数字与单位：数值与单位贴合，不再出现「59.53  GB」这种双空格。 */
function sizeParts(mb) {
  if (!mb || mb <= 0) return { num: "—", unit: "" };
  if (mb < 1) return { num: (mb * 1024).toFixed(0), unit: "KB" };
  if (mb < 1024) return { num: mb.toFixed(1), unit: "MB" };
  if (mb < 1024 * 1024) return { num: (mb / 1024).toFixed(2), unit: "GB" };
  return { num: (mb / 1024 / 1024).toFixed(2), unit: "TB" };
}

function fmtSize(mb) {
  const p = sizeParts(mb);
  return p.unit ? `${p.num} ${p.unit}` : p.num;
}

/** 体积的 HTML 形态：数字用主字号，单位降一级并贴紧数字。 */
function sizeHtml(mb) {
  const p = sizeParts(mb);
  if (!p.unit) return escapeHtml(p.num);
  return `<span class="num">${escapeHtml(p.num)}</span><span class="unit">${p.unit}</span>`;
}

function fmtNum(n) {
  return n.toLocaleString("zh-CN");
}

function fmtTime(stamp) {
  if (!stamp || stamp.length < 15) return "—";
  return `${stamp.slice(0, 4)}-${stamp.slice(4, 6)}-${stamp.slice(6, 8)} ${stamp.slice(9, 11)}:${stamp.slice(11, 13)}`;
}

/**
 * 日期框上那层自绘的 ISO 文本。
 *
 * Chrome 的 input[type=date] 只按浏览器语言画分隔符：实测元素上的
 * lang="en-CA" / en-GB / sv-SE 全部无效，一律渲染成 2025/11/17，
 * 而同屏其它读数都是 2025-11-17 的破折号写法。
 * 原生控件的文字因此设为透明（编辑时用 :focus-within 反相露出），
 * 这里按 input.value（本身就是 ISO 串）画一层等宽文本盖在上面。
 */
function syncDateLabels() {
  ["#startDate", "#endDate"].forEach(sel => {
    const input = $(sel);
    const label = input && input.parentElement?.querySelector(".date-iso");
    if (!input || !label) return;
    const v = (input.value || "").trim();
    label.textContent = v || "不限";
    label.classList.toggle("is-empty", !v);
  });
}

/** 只有时刻（HH:MM）。结果表的「起始时间」拆成日期 + 时刻两行，
 *  一行塞不下——单行会溢出列宽，末尾的周期号会跟时刻粘成「11:4441」。 */
function fmtClock(stamp) {
  if (!stamp || stamp.length < 15) return "—";
  return `${stamp.slice(9, 11)}:${stamp.slice(11, 13)}`;
}

function fmtDate(stamp) {
  if (!stamp || stamp.length < 8) return "—";
  return `${stamp.slice(0, 4)}-${stamp.slice(4, 6)}-${stamp.slice(6, 8)}`;
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

let toastTimer = null;
function toast(msg, kind = "") {
  const el = $("#toast");
  el.textContent = msg;
  el.className = `toast is-visible ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = "toast"; }, 3800);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || data.message || `HTTP ${res.status}`);
  return data;
}

// ─────────────────────────── 初始化 ───────────────────────────

async function init() {
  wireStaticEvents();
  try {
    const s = await api("/api/state");
    state.regions = s.regions || [];
    state.patterns = s.patterns || [];
    state.authSources = s.auth_sources || [];
    state.backends = s.backends || {};
    state.diskFreeGb = s.disk_free_gb ?? null;
    state.downloadRoot = s.download_root || "";
    state.avisoEnabled = !!s.aviso_enabled;
    state.avisoAuthSources = s.aviso_auth_sources || [];
    toggleAvisoShellUI();
    renderRegions();
    renderPatterns();
    renderEnv();
    $("#mCollections").querySelector("[data-value]").textContent = fmtNum(s.catalog?.total ?? 0);
    $("#mCollections").querySelector(".metric-foot").textContent =
      `${s.catalog?.current ?? 0} 现行 · ${s.catalog?.legacy ?? 0} 遗留`;
  } catch (e) {
    toast(`初始化失败：${e.message}`, "is-error");
  }

  await loadCatalog();
  if (state.avisoEnabled) {
    loadAvisoCatalog();
    refreshAvisoAuth();
  }
  loadOtaStatus();
  loadBase();
  refreshAuth();
  connectEvents();
  /* 队列要**开页就拉一次**：
     徽标上的任务数是「此刻队列里有多少条」，不是「上次收到 SSE 事件时的数」。
     早前 init() 不拉队列，刷新页面后徽标停在 0（队列里明明有 2 条），
     要等某次 SSE 事件或手动切到队列视图才对——用户看着就是「数量没变化」。 */
  refreshQueue();
  applyDefaultFilters();
  renderMetrics();
  // 矩阵走完整的渲染路径：卡头读数要给出事实（周期数），
  // 空态分支自己会画出周期轴骨架
  renderMatrix();

  // 首屏入场：初始视图就是检索视图，不经过 switchView，
  // 动画就不会自己触发——这里手动放一次
  requestAnimationFrame(() => {
    const v = $('.view[data-view="search"]');
    if (!v) return;
    state.entered = true;
    v.classList.add("is-entering");
    setTimeout(() => v.classList.remove("is-entering"), 900);
  });
}

function toggleAvisoShellUI() {
  const on = !!state.avisoEnabled;
  if ($("#providerGroup")) $("#providerGroup").hidden = !on;
  if ($("#loginTabs")) $("#loginTabs").hidden = !on;
  if ($("#catalogProviderFilter")) $("#catalogProviderFilter").hidden = !on;
  if ($("#envAvisoRow")) $("#envAvisoRow").hidden = !on;
  if (!on && state.provider !== "podaac") {
    state.provider = "podaac";
  }
}

function updateCollectionsMetric() {
  const box = $("#mCollections");
  if (!box) return;
  const valEl = box.querySelector("[data-value]");
  const footEl = box.querySelector(".metric-foot");
  const podCount = state.collections.length;
  const aviCount = state.avisoEnabled ? state.avisoProducts.length : 0;
  if (state.avisoEnabled && aviCount > 0) {
    if (valEl) valEl.textContent = fmtNum(podCount + aviCount);
    if (footEl) footEl.textContent = `PO.DAAC ${podCount} · AVISO+ ${aviCount}`;
    return;
  }
  const cur = state.collections.filter(c => c.status !== "遗留").length;
  const leg = podCount - cur;
  if (valEl) valEl.textContent = fmtNum(podCount);
  if (footEl) footEl.textContent = `${cur} 现行 · ${leg} 遗留`;
}

async function loadCatalog(refresh = false) {
  try {
    const data = await api(`/api/catalog${refresh ? "?refresh=1" : ""}`);
    state.collections = [];
    state.groups = data.groups || {};
    for (const [name, items] of Object.entries(state.groups)) {
      for (const c of items) state.collections.push(c);
    }
    if (state.provider === "podaac") renderCollectionSelect();
    renderCatalogTable();
    updateCollectionsMetric();
    if (refresh) toast(`已从 CMR 刷新：${data.summary?.total ?? 0} 个集合`, "is-ok");
  } catch (e) {
    toast(`目录加载失败：${e.message}`, "is-error");
  }
}

async function loadAvisoCatalog(refresh = false) {
  if (!state.avisoEnabled) return;
  try {
    const data = await api(`/api/aviso/catalog${refresh ? "?refresh=1" : ""}`);
    state.avisoProducts = [];
    state.avisoGroups = data.groups || {};
    state.avisoVersions = data.versions || [];
    for (const [, items] of Object.entries(state.avisoGroups)) {
      for (const p of items) state.avisoProducts.push(p);
    }
    if (state.provider === "aviso") renderCollectionSelect();
    renderCatalogTable();
    updateCollectionsMetric();
    if (refresh) toast(`已刷新 AVISO+ 目录：${data.summary?.total ?? 0} 个子产品`, "is-ok");
  } catch (e) {
    if (refresh) toast(`AVISO+ 目录加载失败：${e.message}`, "is-error");
  }
}

async function loadBase() {
  try {
    const res = await fetch("/static/geo/basemap.json");
    const data = await res.json();
    state.base = {
      land: data.land?.features || [],
      rivers: data.rivers?.features || [],
      lakes: data.lakes?.features || [],
      borders: data.borders?.features || [],
    };
    renderPlate();
  } catch (e) {
    console.warn("底图加载失败", e);
  }
}

function updateAuthChip() {
  const chip = $("#authChip"), text = $("#authText");
  if (!chip || !text) return;

  if (state.provider === "aviso" && state.avisoEnabled) {
    const a = state.avisoAuth;
    chip.classList.remove("is-ok", "is-bad");
    if (a?.ok) {
      chip.classList.add("is-ok");
      text.textContent = a.username ? `AVISO+ · ${a.username}` : "AVISO+ 已连接";
      chip.title = a.message || "AVISO+ 凭据已连接";
    } else {
      chip.classList.add("is-bad");
      const kindMap = {
        credential: ["AVISO+ 凭据无效", "AVISO+ 用户名或密码被拒绝，请重新登录"],
        subscription: ["AVISO+ 未订阅", "当前 AVISO+ 账号尚未订阅 SWOT L3_LR_SSH"],
        network: ["连不上 AVISO+", "无法连接 AVISO+ TDS 校验凭据"],
        nocreds: ["AVISO+ 未登录", "AVISO+ 检索无需账号；点击配置账号以便下载"],
      };
      const [lbl, tip] = kindMap[a?.kind] || ["AVISO+ 未登录", a?.message || "可先匿名检索，下载前请登录 AVISO+"];
      text.textContent = lbl;
      chip.title = tip;
    }
    return;
  }

  const p = state.podaacAuth;
  if (!p) return;
  chip.classList.remove("is-ok", "is-bad");
  if (p.ok) {
    chip.classList.add("is-ok");
    text.textContent = p.username ? `已连接 · ${p.username}` : "已连接";
    chip.title = p.message || "";
  } else {
    chip.classList.add("is-bad");
    text.textContent = p.label || "未配置凭据";
    chip.title = p.tip || "";
  }
}

async function refreshAuth() {
  const chip = $("#authChip"), text = $("#authText");
  const sources = state.authSources || [];
  const ready = sources.some(s => s.available);

  // 先用本地凭据状态给出即时反馈，再在后台做一次真实登录
  if (ready) {
    state.podaacAuth = { ok: true, username: "", message: "凭据就绪 · 校验中" };
    if (state.provider === "podaac") {
      chip.classList.add("is-ok");
      text.textContent = "凭据就绪 · 校验中";
    }
  } else {
    state.podaacAuth = {
      ok: false,
      label: "未配置凭据",
      tip: "请设置 EARTHDATA_USERNAME / EARTHDATA_PASSWORD 环境变量，或在 netrc 中写入 urs.earthdata.nasa.gov 条目",
    };
    updateAuthChip();
    return;
  }
  try {
    const data = await api("/api/auth");
    if (data.auth?.ok) {
      state.podaacAuth = {
        ok: true,
        username: data.auth.username || "",
        message: data.auth.message || "",
      };
    } else {
      const KIND_TEXT = {
        missing:   ["缺少 earthaccess", "当前 Python 里没装 earthaccess，压根没法校验凭据。请用 .venv\\Scripts\\python.exe run.py 启动。"],
        network:   ["连不上 NASA", "连不上 NASA 登录服务（网络超时或被阻断），这次没能校验你的凭据——不是密码错了。请检查网络/代理。"],
        service:   ["NASA 服务异常", "NASA 登录服务暂时返回了异常，这次没能校验你的凭据——不是密码错了。稍后重试。"],
        credential:["凭据被拒绝", "NASA 拒绝了你的用户名或口令。若你刚改过 NASA 密码，请重新登录并勾选「同时更新本机凭据」。"],
        nocreds:   ["未配置凭据", "未找到 Earthdata 凭据：设置 EARTHDATA_USERNAME / EARTHDATA_PASSWORD，或在 netrc 里写入 urs.earthdata.nasa.gov 条目。"],
      };
      const kind = data.auth?.kind || "";
      const [label, tip] = KIND_TEXT[kind] || ["凭据未就绪", data.auth?.message || ""];
      state.podaacAuth = { ok: false, label, tip: tip || data.auth?.message || "" };
    }
    updateAuthChip();
  } catch (e) {
    state.podaacAuth = { ok: false, label: "检测失败", tip: e.message || "" };
    updateAuthChip();
  }
}

async function refreshAvisoAuth() {
  if (!state.avisoEnabled) return;
  const line = $("#avisoAuthStatusLine");
  try {
    const data = await api("/api/aviso/auth");
    state.avisoAuth = data.auth || null;
    state.avisoAuthSources = data.sources || state.avisoAuthSources;
    if (line) {
      line.classList.remove("is-ok", "is-warn");
      if (state.avisoAuth?.ok) {
        line.classList.add("is-ok");
        line.textContent = `状态：已连接（${state.avisoAuth.username}）`;
      } else {
        line.classList.add("is-warn");
        line.textContent = `状态：${state.avisoAuth?.message || "未配置（可先匿名检索）"}`;
      }
    }
    updateAuthChip();
    renderEnv();
  } catch (e) {
    if (line) line.textContent = `状态：检测失败（${e.message}）`;
  }
}

// ─────────────────────────── 表单 ───────────────────────────

function activeCollections() {
  return state.provider === "aviso" ? state.avisoProducts : state.collections;
}

function activeGroups() {
  return state.provider === "aviso" ? state.avisoGroups : state.groups;
}

function formatAvisoVersionLabel(v) {
  return "v" + String(v || "").replace(/^v/i, "").replace(/_/g, ".");
}

function renderAvisoVersions(c) {
  const sel = $("#avisoVersionSelect");
  if (!sel) return;
  const prev = sel.value;
  const versions = (c && c.available_versions && c.available_versions.length)
    ? c.available_versions
    : (state.avisoVersions.length ? state.avisoVersions : ["v3_0"]);
  sel.innerHTML = "";
  for (const v of versions) {
    const opt = document.createElement("option");
    opt.value = v;
    opt.textContent = formatAvisoVersionLabel(v);
    sel.appendChild(opt);
  }
  sel.value = versions.includes(prev) ? prev : versions[0];
}

function snapshotFormQuery() {
  return {
    collection: $("#collectionSelect")?.value || "",
    regionId: $("#regionSelect")?.value || "",
    bboxW: $("#bboxW")?.value || "",
    bboxS: $("#bboxS")?.value || "",
    bboxE: $("#bboxE")?.value || "",
    bboxN: $("#bboxN")?.value || "",
    start: $("#startDate")?.value || "",
    end: $("#endDate")?.value || "",
    patternSelect: $("#patternSelect")?.value || "",
    patternInput: $("#patternInput")?.value || "",
    cycle: $("#cycleInput")?.value || "",
    pass: $("#passInput")?.value || "",
    limit: $("#limitInput")?.value || "200",
    full: !!$("#fullMeta")?.checked,
    version: $("#avisoVersionSelect")?.value || "",
    useGeom: $("#avisoUseGeom")?.checked ?? true,
  };
}

function restoreFormQuery(snap) {
  if (!snap) return;
  if ($("#bboxW")) $("#bboxW").value = snap.bboxW ?? "";
  if ($("#bboxS")) $("#bboxS").value = snap.bboxS ?? "";
  if ($("#bboxE")) $("#bboxE").value = snap.bboxE ?? "";
  if ($("#bboxN")) $("#bboxN").value = snap.bboxN ?? "";
  if ($("#regionSelect") && snap.regionId !== undefined) $("#regionSelect").value = snap.regionId;
  if ($("#startDate") && snap.start !== undefined) $("#startDate").value = snap.start;
  if ($("#endDate") && snap.end !== undefined) $("#endDate").value = snap.end;
  if ($("#patternSelect") && snap.patternSelect !== undefined) $("#patternSelect").value = snap.patternSelect;
  if ($("#patternInput") && snap.patternInput !== undefined) $("#patternInput").value = snap.patternInput;
  if ($("#cycleInput") && snap.cycle !== undefined) $("#cycleInput").value = snap.cycle;
  if ($("#passInput") && snap.pass !== undefined) $("#passInput").value = snap.pass;
  if ($("#limitInput") && snap.limit !== undefined) $("#limitInput").value = snap.limit;
  if ($("#fullMeta") && snap.full !== undefined) $("#fullMeta").checked = !!snap.full;
  if ($("#avisoUseGeom") && snap.useGeom !== undefined) $("#avisoUseGeom").checked = !!snap.useGeom;
  syncDateLabels();
  syncRegionSelection();
  updateRegionTools();
}

function switchProvider(nextProvider, { preserveCollection = "" } = {}) {
  if (!state.avisoEnabled) nextProvider = "podaac";
  if (nextProvider !== "podaac" && nextProvider !== "aviso") return;
  if (nextProvider === state.provider) {
    if (preserveCollection) {
      $("#collectionSelect").value = preserveCollection;
      onCollectionChange();
    }
    return;
  }

  // 保存当前数据源的查询表单与检索结果
  const curSnap = snapshotFormQuery();
  if (state.provider === "aviso") state.avisoQuery = curSnap;
  else state.podaacQuery = curSnap;
  state.resultsByProvider[state.provider] = {
    results: state.results,
    selected: new Set(state.selected),
    cellFilter: state.cellFilter,
  };

  state.provider = nextProvider;
  const isAviso = nextProvider === "aviso";

  $$("#providerGroup .seg-btn").forEach(b => {
    b.classList.toggle("is-active", b.dataset.provider === nextProvider);
  });
  $$(".aviso-only").forEach(el => { el.hidden = !isAviso; });
  if ($("#patternWrap")) $("#patternWrap").hidden = isAviso;
  if ($("#filterGroupLabel")) $("#filterGroupLabel").textContent = isAviso ? "轨道与空间过滤" : "文件名过滤";

  const fullCb = $("#fullMeta");
  const fullLbl = $("#fullMetaLabel");
  if (fullCb) {
    fullCb.disabled = isAviso;
    fullCb.closest("label")?.classList.toggle("is-disabled", isAviso);
    fullCb.closest("label")?.setAttribute(
      "title",
      isAviso ? "AVISO+ 不提供官方 MD5 校验和，下载将按 Content-Length 校验" : ""
    );
  }
  if (fullLbl) {
    fullLbl.textContent = isAviso ? "AVISO+ 无官方 MD5（按长度校验）" : "完整元数据（含 MD5，较慢）";
  }

  const targetSnap = isAviso ? state.avisoQuery : state.podaacQuery;
  renderCollectionSelect();
  if (targetSnap) {
    restoreFormQuery(targetSnap);
    if (targetSnap.collection) $("#collectionSelect").value = targetSnap.collection;
    if (isAviso && targetSnap.version && $("#avisoVersionSelect")) {
      $("#avisoVersionSelect").value = targetSnap.version;
    }
  } else if (isAviso) {
    // 首次切到 AVISO+ 时默认切到海洋区域（如南海），避免停在陆地流域
    const scs = state.regions.find(x => x.id === "south_china_sea");
    if (scs) {
      applyRegion(scs);
      if ($("#regionSelect")) $("#regionSelect").value = scs.id;
      updateRegionTools();
    }
    if ($("#patternSelect")) $("#patternSelect").value = "";
    if ($("#patternInput")) $("#patternInput").value = "";
    if ($("#cycleInput")) $("#cycleInput").value = "";
    if ($("#passInput")) $("#passInput").value = "";
    if ($("#avisoUseGeom")) $("#avisoUseGeom").checked = true;
  }

  if (preserveCollection) {
    $("#collectionSelect").value = preserveCollection;
  }
  onCollectionChange();

  const savedRes = state.resultsByProvider[nextProvider];
  state.results = savedRes?.results || null;
  state.selected = savedRes?.selected ? new Set(savedRes.selected) : new Set();
  state.cellFilter = savedRes?.cellFilter || null;
  state.plateCam = null;

  updateAuthChip();
  renderBboxReadout();
  renderResults();
  renderMatrix();
  renderPlate();
  renderMetrics();
}

function renderCollectionSelect() {
  const sel = $("#collectionSelect");
  const current = sel.value;
  const groups = activeGroups();
  const list = activeCollections();
  sel.innerHTML = "";
  for (const [group, items] of Object.entries(groups)) {
    const og = document.createElement("optgroup");
    og.label = group;
    for (const c of items) {
      const opt = document.createElement("option");
      opt.value = c.short_name;
      opt.textContent = `${c.short_name}${c.status === "遗留" ? "  · 遗留" : ""}`;
      og.appendChild(opt);
    }
    sel.appendChild(og);
  }
  const preferred = current && list.some(c => c.short_name === current)
    ? current
    : (state.provider === "aviso"
        ? (list[0]?.short_name || "")
        : (list.find(c => c.short_name === "SWOT_L2_HR_PIXC_D")?.short_name || list[0]?.short_name));
  if (preferred) sel.value = preferred;
  onCollectionChange();
}

function onCollectionChange() {
  const sel = $("#collectionSelect");
  const c = activeCollections().find(x => x.short_name === sel.value);
  const name = $("#collectionName");
  const badges = $("#collectionBadges");
  badges.innerHTML = "";
  if (!c) { name.textContent = "选择一个集合开始检索"; sel.title = ""; renderQueryCard(); return; }

  if (state.provider === "aviso") {
    renderAvisoVersions(c);
  }

  // 中文名是研究者真正用来认集合的东西，英文摘要与 DOI 退到 title 里
  const doiLine = c.doi ? `\nDOI: ${c.doi}` : "";
  const citeLine = c.citation ? `\n引用: ${c.citation}` : "";
  name.textContent = c.name_cn || c.short_name;
  name.title = (c.summary || c.short_name) + doiLine + citeLine;
  sel.title = (c.summary || c.short_name) + doiLine;
  renderQueryCard();

  const add = (text, cls = "") => {
    const b = document.createElement("span");
    b.className = `badge ${cls}`;
    b.textContent = text;
    badges.appendChild(b);
  };
  if (c.provider === "aviso") add("AVISO+", "is-aviso");
  add(c.level);
  if (c.grid) add(c.grid);
  add(c.fmt || "—");
  if (c.provider !== "aviso") {
    add(c.status === "遗留" ? "遗留版本" : "现行版本", c.status === "遗留" ? "is-amber" : "is-cyan");
  }
  if (c.coverage) add(c.coverage);
}

/**
 * 空间范围下拉菜单。
 *
 * 范围是**文件**：内置区域来自项目里的 regions/*.kml，
 * 人工上传的 KML / GeoJSON 也落在同一个目录（服务端 regions/uploads/）。
 * 这里只负责把服务端给的范围列表摆出来。
 *
 * 选中某个范围 → 写入四个经纬框 → 相机重新绕着新范围配平。
 */
function renderRegions() {
  const sel = $("#regionSelect");
  if (!sel) return;
  const keep = sel.value;
  sel.innerHTML = "";
  // 「手动范围」占位：用户手改经纬度时，范围不再对应任何文件，
  // 下拉菜单得说清楚它现在是什么，而不是继续显示上一个区域（会骗人）。
  const manual = document.createElement("option");
  manual.value = "";
  manual.textContent = "手动范围";
  manual.disabled = true;
  sel.appendChild(manual);
  for (const r of state.regions) {
    const o = document.createElement("option");
    o.value = r.id;
    o.textContent = r.builtin ? r.label : `${r.label}（上传）`;
    o.title = r.hint || r.label;
    sel.appendChild(o);
  }
  if (keep && state.regions.some(r => r.id === keep)) sel.value = keep;
  updateRegionTools();
}

/** 当前选中的范围；下拉里选「手动范围」时返回 null。 */
function currentRegion() {
  const sel = $("#regionSelect");
  if (!sel || !sel.value) return null;
  return state.regions.find(r => r.id === sel.value) || null;
}

/** 删除按钮只在选中「已上传」的区域时可用——内置区域是仓库的一部分。 */
function updateRegionTools() {
  const del = $("#regionDelete");
  const r = currentRegion();
  if (del) {
    del.disabled = !(r && !r.builtin);
    del.title = r && !r.builtin
      ? `删除已上传的区域「${r.label}」`
      : "删除已上传的区域（内置区域不可删除）";
  }
}

/** 把一个范围写进表单，并让覆盖板与查询卡跟上。 */
function applyRegion(r) {
  if (!r) return;
  $("#bboxW").value = r.bbox[0];
  $("#bboxS").value = r.bbox[1];
  $("#bboxE").value = r.bbox[2];
  $("#bboxN").value = r.bbox[3];
  state.plateCam = null;   // 换了区域，相机重新绕着新范围配平
  renderBboxReadout();
  renderPlate();
  renderQueryCard();
  updateRegionTools();
}

/** 经纬框与某个区域文件是否逐位相同（用来判断「现在选的是不是它」）。 */
function sameBbox(a, b) {
  if (!a || !b || a.length !== 4 || b.length !== 4) return false;
  return a.every((v, i) => Math.abs(v - b[i]) < 1e-6);
}

/**
 * 经纬框变了 → 反查它还对不对应某个区域文件。
 * 对不上就落到「手动范围」，别让下拉菜单继续显示一个已经不代表当前范围的名字。
 */
function syncRegionSelection() {
  const sel = $("#regionSelect");
  if (!sel) return;
  const q = readQuery();
  let match = "";
  for (const r of state.regions) {
    if (sameBbox(r.bbox, q.bbox)) { match = r.id; break; }
  }
  sel.value = match;
  updateRegionTools();
}


function renderPatterns() {
  const sel = $("#patternSelect");
  sel.innerHTML = "";
  for (const p of state.patterns) {
    const opt = document.createElement("option");
    opt.value = p.pattern;
    opt.textContent = p.label;
    sel.appendChild(opt);
  }
  sel.addEventListener("change", () => {
    $("#patternInput").value = sel.value;
  });
}

function buildPattern() {
  const preset = $("#patternSelect")?.value || "";
  const typed = $("#patternInput").value.trim();
  const cycle = ($("#cycleInput").value || "").trim();
  const pass = ($("#passInput").value || "").trim();

  // 用户手写的通配符优先于预设
  if (typed && typed !== preset) return typed;
  if (state.provider === "aviso") {
    if (!cycle && !pass) return "";
    const pad = (v) => v.length === 1 ? `00${v}` : v.length === 2 ? `0${v}` : v;
    if (cycle && pass) return `*_${pad(cycle)}_${pad(pass)}_*`;
    if (cycle) return `*_${pad(cycle)}_*`;
    return `*_???_${pad(pass)}_*`;
  }
  if (!cycle && !pass) return preset;

  const pad = (v) => v.length === 1 ? `00${v}` : v.length === 2 ? `0${v}` : v;
  const cycStr = cycle ? pad(cycle) : "";
  const passStr = pass ? pad(pass) : "";
  const isPrefixPreset = /^\*(?:Reach|Node)\*$/i.test(preset);
  let prefix = "*";
  let suffix = "_*";
  if (preset) {
    if (isPrefixPreset) {
      prefix = preset.replace(/\*+$/, "");
    } else {
      suffix = preset.replace(/^\*+/, "");
      if (!suffix.startsWith("_")) suffix = `_${suffix}`;
    }
  }
  if (cycStr && passStr) return `${prefix}_${cycStr}_${passStr}${suffix}`;
  if (cycStr) return isPrefixPreset || !preset ? `${prefix}_${cycStr}${suffix}` : `${prefix}_${cycStr}_*${suffix}`;
  return `${prefix}_???_${passStr}${suffix}`;
}

function readQuery() {
  const num = (id) => {
    const v = parseFloat($(id).value);
    return Number.isFinite(v) ? v : null;
  };
  const w = num("#bboxW"), s = num("#bboxS"), e = num("#bboxE"), n = num("#bboxN");
  let bbox = null;
  if (w !== null && s !== null && e !== null && n !== null) {
    bbox = [w, Math.min(s, n), e, Math.max(s, n)];
  }
  const q = {
    collection: $("#collectionSelect").value,
    bbox,
    start: $("#startDate").value,
    end: $("#endDate").value,
    granule_pattern: buildPattern(),
    limit: parseInt($("#limitInput").value, 10) || 200,
    full: state.provider === "aviso" ? false : $("#fullMeta").checked,
    provider: state.provider,
  };
  if (state.provider === "aviso") {
    q.version = $("#avisoVersionSelect")?.value || "";
    q.use_geometry = $("#avisoUseGeom")?.checked ?? true;
  }
  return q;
}

/**
 * 空间范围读数：把四个经纬框换算成研究者真正在意的地面尺度。
 * 只填经纬度而没有距离，图上那格瓦片到底多大就无从判断。
 */
function renderBboxReadout() {
  const el = $("#bboxReadout");
  const deg = $("#bboxDeg"), km = $("#bboxKm");
  if (!el) return;
  const q = readQuery();
  if (!q.bbox) {
    deg.textContent = "未设定 · 全球检索";
    km.textContent = "";
    el.classList.add("is-muted");
    return;
  }
  el.classList.remove("is-muted");
  const [w, s, e, n] = q.bbox;
  const latC = (s + n) / 2;
  const lonSpan = e >= w ? (e - w) : (360 - (w - e));
  const kmLon = lonSpan * 111.32 * Math.cos(latC * Math.PI / 180);
  const kmLat = (n - s) * 110.57;
  deg.textContent = `${fmtLon(w)}–${fmtLon(e)} · ${fmtLat(s)}–${fmtLat(n)}`;
  km.textContent = `约 ${Math.round(kmLon)} × ${Math.round(kmLat)} km`;
}

function applyDefaultFilters() {
  const prefId = state.provider === "aviso" ? "south_china_sea" : "yarlung";
  const p = state.regions.find(x => x.id === prefId) || state.regions.find(x => x.id === "yarlung");
  if (p) {
    applyRegion(p);
    const sel = $("#regionSelect");
    if (sel) sel.value = p.id;
    updateRegionTools();
  }
  const today = new Date();
  const yearAgo = new Date(today.getTime() - 365 * 86400000);
  $("#endDate").value = today.toISOString().slice(0, 10);
  $("#startDate").value = yearAgo.toISOString().slice(0, 10);
  // 返回上限 / 完整元数据 / 文件名过滤也一并回到默认。
  //
  // 「重置」只复位经纬度和日期的话，用户把上限改成 50 之后点重置，
  // 上限还停在 50（实测如此）；文件名过滤更隐蔽——残留的 cycle/pass
  // 会把下一次检索收窄到几乎没有数据的子集，检索结果凭空变成 0 条。
  // 数据集不在此列：换数据集是独立的一次选择，重置不该替用户改掉它。
  $("#limitInput").value = "200";
  $("#fullMeta").checked = false;
  $("#patternSelect").value = "";
  $("#patternInput").value = "";
  $("#cycleInput").value = "";
  $("#passInput").value = "";
  if ($("#avisoUseGeom")) $("#avisoUseGeom").checked = true;
  syncDateLabels();
  renderBboxReadout();
  renderPlate();
  renderQueryCard();
  renderMatrixSkeleton();
}

// ─────────────────────────── 检索 ───────────────────────────

async function runSearch() {
  const btn = $("#runSearch");
  const query = readQuery();
  if (!query.collection) { toast("请先选择数据集", "is-error"); return; }

  const reqProvider = state.provider;
  const reqSeq = ++state.searchSeq;

  btn.disabled = true;
  const label = btn.querySelector("span");
  label.textContent = "检索中…";
  // 检索要按 21 天周期分窗分别查询，先把窗口数告诉用户，
  // 免得一个几十秒的等待看起来像卡住了
  const win = cycleWindow(query.start, query.end);
  if (reqProvider === "aviso") {
    $("#resultsEmptyText").textContent = "正在向 AVISO+ TDS 查询目录…";
  } else {
    $("#resultsEmptyText").textContent = win
      ? `正在向 NASA CMR 查询 ${win.count} 个 21 天周期窗口…`
      : "正在向 NASA CMR 查询…";
  }
  $("#resultsEmpty").hidden = false;

  // CMR 返回全量元数据，400 条往往要 30–60 秒；把耗时显示出来
  const started = Date.now();
  const tick = setInterval(() => {
    label.textContent = `检索中 ${((Date.now() - started) / 1000).toFixed(0)}s…`;
  }, 1000);

  try {
    const res = await api("/api/search", { method: "POST", body: query });
    if (reqSeq !== state.searchSeq) return;
    state.resultsByProvider[reqProvider] = {
      results: res,
      selected: new Set(),
      cellFilter: null,
    };
    if (state.provider !== reqProvider) return;
    state.results = res;
    state.selected.clear();
    state.cellFilter = null;
    state.resultsCap = 600;
    renderResults();
    renderMatrix();
    renderPlate();
    renderMetrics();

    if (res.error) {
      toast(res.error, "is-error");
      $("#resultsEmptyText").textContent = res.error;
    } else if (!res.granules.length) {
      $("#resultsEmptyText").textContent = res.message || "没有命中数据";
    } else {
      const legacyNote = res.message ? ` · ${res.message}` : "";
      const trunc = res.truncated
        ? ` · 命中 ${fmtNum(res.total_matched)}，已载入前 ${fmtNum(res.granules.length)} 条`
        : "";
      toast(`命中 ${fmtNum(res.total_matched)} 个文件${trunc}${legacyNote}`, "is-ok");
    }
  } catch (e) {
    if (reqSeq !== state.searchSeq || state.provider !== reqProvider) return;
    /* 检索失败必须把上一次的命中**清干净**。
       早前这里只弹一个 toast，state.results 原样留着——结果表、命中卡片、
       覆盖板照旧显示旧数据，看起来就像新条件也命中了那么多条。
       实测：CMR 全部周期窗口失败（服务端回 500）时，交互探针的 R1
       读到的还是上一次的 64 条，一条坏检索被判成了 PASS。
       失败就该长得像失败：旧命中清空、错误留在结果区里，不只靠一闪而过的提示条。 */
    state.results = null;
    state.selected.clear();
    state.cellFilter = null;
    renderResults();
    renderMatrix();
    renderPlate();
    renderMetrics();
    toast(`检索失败：${e.message}`, "is-error");
    $("#resultsEmpty").hidden = false;
    $("#resultsEmptyText").textContent = `检索失败：${e.message}`;
  } finally {
    clearInterval(tick);
    if (reqSeq === state.searchSeq) {
      btn.disabled = false;
      label.textContent = "执行检索";
    }
  }
}

/**
 * 右栏三块内容：
 *   · 本次查询——永远显示已知事实（数据集/范围/时间），不放「—」占位；
 *   · 命中统计——检索后才出现，未检索时整块收起；
 *   · 21 天相位——没有结果时显示「今天」的相位，不是空环。
 */
function renderMetrics() {
  renderQueryCard();
  renderHitsCard();
  renderPhase();
  renderCycleList();
}

/** 本次查询：集合、空间范围、时间范围，全部来自表单当前值。
 *
 *  折行规则：日期与周期区间**整段换行，绝不在中间断开**。
 *  「2025-11-17 → 2026-」/「11-17」这种断法会把区间读成两段无关的东西，
 *  而这是执行检索前必须看清的前置事实。
 */
function renderQueryCard() {
  const q = readQuery();
  const coll = $("#qCollection");
  if (coll) {
    const c = activeCollections().find(x => x.short_name === q.collection);
    const name = c ? (c.name_cn || "") : "";
    const verSuffix = (q.provider === "aviso" && q.version) ? ` · ${formatAvisoVersionLabel(q.version)}` : "";
    coll.innerHTML =
      `<span class="mono-id">${escapeHtml((q.collection || "—") + verSuffix)}</span>` +
      (name ? `<span class="sub">${escapeHtml(name)}</span>` : "");
    coll.title = q.collection || "";
  }

  const bboxEl = $("#qBbox");
  if (bboxEl) {
    if (q.bbox) {
      const [w, s, e, n] = q.bbox;
      bboxEl.innerHTML =
        `<span>${fmtLonSpan(w, e)}</span>` +
        `<span class="sub">${fmtLatSpan(s, n)}</span>`;
    } else {
      bboxEl.textContent = "未设定 · 全球检索";
    }
  }

  const timeEl = $("#qTime");
  if (timeEl) {
    const win = cycleWindow(q.start, q.end);
    // 起止各占一行：断行发生在箭头上，而不是日期中间
    const span = q.start && q.end
      ? `<span>${escapeHtml(q.start)}</span><span>→ ${escapeHtml(q.end)}</span>`
      : `<span>${escapeHtml(q.start || q.end || "不限")}</span>`;
    timeEl.innerHTML =
      span +
      (win
        ? `<span class="sub">${win.count} 个 21 天周期` +
          `<span class="nowrap">（${win.first}–${win.last}）</span></span>`
        : "");
  }
}

/** 命中统计：命中文件数、体量、覆盖轨道、覆盖周期。 */
function renderHitsCard() {
  const res = state.results;
  const card = $("#hitsCard");
  if (!card) return;
  if (!res) { card.hidden = true; return; }
  card.hidden = false;

  const hits = $("#mHits"), vol = $("#mVolume"), cycles = $("#mCycles");
  const setVal = (el, html) => {
    const node = el.querySelector("[data-value]");
    if (node.innerHTML === html) return;
    node.innerHTML = html;
    el.classList.add("is-updated");
    setTimeout(() => el.classList.remove("is-updated"), 1400);
  };

  const loaded = res.granules?.length || 0;
  setVal(hits, fmtNum(res.total_matched));
  // 数字已经在上面的大字里，副行不再重复一遍；
  // 只有被截断时才有新信息（取回的是样本，不是全量）。
  // 筛选态要补一句：这张卡的大字是**全量**，结果表里显示的是子集——
  // 不说清楚，两个数就是打架（早前这里恒写「已取回全部」）。
  const shownNow = visibleGranules().length;
  const filterNote = (state.cellFilter && shownNow !== loaded)
    ? ` · 当前筛选 ${fmtNum(shownNow)} 条`
    : "";
  $("#mHitsFoot").textContent = (res.truncated
    ? `已载入 ${fmtNum(loaded)} / ${fmtNum(res.total_matched)} 条`
    : "已取回全部") + filterNote;

  const bytes = (res.granules || []).reduce((s, g) => s + (g.size_mb || 0), 0);
  setVal(vol, sizeHtml(bytes));
  $("#mVolumeFoot").textContent = `${fmtNum(loaded)} 个文件的合计体量`;

  const axis = res.axis_cycles?.length ? res.axis_cycles : (res.cycles || []);
  const covered = res.cycles || [];
  setVal(cycles, fmtNum(covered.length));
  $("#mCyclesFoot").textContent = covered.length
    ? (axis.length > covered.length
        ? `时间窗 ${axis.length} 个周期，${covered.length} 个有覆盖`
        : `第 ${covered[0]}–${covered[covered.length - 1]} 周期`)
    : "无覆盖";

  const meta = $("#hitsMeta");
  if (meta) meta.textContent = `${res.took_seconds ?? 0}s · ${res.provider === "aviso" ? "AVISO+" : "CMR"}`;
}

/**
 * 21 天相位环。
 *
 * 锚点固定是「今天」：图例的已过 / 当前 / 未到只有相对今天才成立。
 * 检索后最新数据落在哪个周期，是另一条事实，另起一行写，
 * 不改环的锚点——否则同一只环在两种状态下说两件事。
 */
function renderPhase() {
  const el = $("#mPhase");
  const ring = $("#phaseRing");
  const node = el.querySelector("[data-value]");
  const foot = $("#mPhaseFoot");

  // 21 段圆环：每一段是一天，逆时针从 12 点起算
  const R = 44, C = 2 * Math.PI * R, SEG = C / 21, GAP = 2.4;
  const drawRing = (phase) => {
    if (!ring) return;
    let out = "";
    for (let i = 0; i < 21; i++) {
      const cls = i === phase ? "now" : (phase >= 0 && i < phase ? "on" : "");
      out += `<circle class="${cls}" cx="60" cy="60" r="${R}" ` +
        `stroke-dasharray="${(SEG - GAP).toFixed(2)} ${(C - SEG + GAP).toFixed(2)}" ` +
        `stroke-dashoffset="${(-i * SEG).toFixed(2)}"/>`;
    }
    ring.innerHTML = out;
  };

  const res = state.results;
  if (res?.provider === "aviso" && res.mission_phases?.length === 1 && res.mission_phases[0] === "calval") {
    node.textContent = "CalVal";
    foot.textContent = "校准轨（1 天重复）无 21 天相位";
    foot.title = "SWOT CalVal 快速采样阶段重复周期为 1 天，不适用 21 天相位环";
    drawRing(-1);
    return;
  }
  const latest = (res?.granules || [])
    .filter(g => g.start && g.cycle)
    .sort((a, b) => String(a.start).localeCompare(String(b.start)))
    .pop();

  // 相位环的锚点永远是「今天」。
  // 图例写的是已过 / 当前 / 未到，只有锚在今天，这三个词才有意义；
  // 检索前锚今天、检索后锚最新数据，同一只环在两种状态下说两件事。
  const today = cycleFromDate(new Date());
  if (!today) {
    node.textContent = "—";
    foot.textContent = "暂无数据";
    drawRing(-1);
    return;
  }
  node.textContent = `P${String(today.phase).padStart(2, "0")}`;
  const now = new Date();
  const todayLine = `今天 ${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")} · 第 ${today.cycle} 周期`;
  drawRing(today.phase);

  // 最新数据落在哪个周期是另一件事，另起一行交代，不改环的锚点
  if (latest) {
    const latestLine = `最新 ${fmtDate(latest.start)} · 第 ${latest.cycle} 周期`;
    foot.innerHTML = `<span>${escapeHtml(todayLine)}</span> <span>${escapeHtml(latestLine)}</span>`;
    foot.title = `${todayLine}；${latestLine}`;
  } else {
    foot.textContent = todayLine;
    foot.title = todayLine;
  }
}

/**
 * 右栏的周期轴：把每个周期的实际文件数摊开成可读的一列。
 * 检索前显示时间窗计划覆盖的周期，检索后显示真实计数——
 * 两种状态都是事实，不出现占位符。
 */
function renderCycleList() {
  const list = $("#cycleList");
  if (!list) return;
  const res = state.results;

  if (res && (res.axis_cycles?.length || res.cycles?.length)) {
    // 与矩阵同一个周期轴：右栏摊开的每个周期，都是矩阵里的一列
    const axis = res.axis_cycles?.length ? res.axis_cycles : res.cycles;
    const totals = res.cycle_totals || {};
    const truncated = new Set((res.truncated_cycles || []).map(Number));
    const max = Math.max(1, ...axis.map(c => Number(totals[c] ?? 0)));
    const today = cycleFromDate(new Date());
    const covered = res.cycles || [];
    const last = covered.length ? covered[covered.length - 1] : axis[axis.length - 1];
    list.innerHTML = axis.map(c => {
      const n = Number(totals[c] ?? 0);
      const pct = Math.round((n / max) * 100);
      const mark = (today && c === today.cycle) ? " is-current" : (c === last ? " is-current" : "");
      // 超出取样上限的周期，格内计数只是样本值——标「≥」，
      // 免得把下界读成确切的总数
      const over = truncated.has(c);
      const shown = over ? `≥${fmtNum(n)}` : fmtNum(n);
      const tip = n
        ? `第 ${c} 周期 · ${over ? "至少 " : ""}${n} 个文件`
        : `第 ${c} 周期 · 尚无数据`;
      return `<li class="${mark.trim()}" title="${escapeHtml(tip)}">` +
        `<b>${c}</b>` +
        `<span class="cycle-bar"><i style="height:${pct}%"></i></span>` +
        `<em>${shown}</em></li>`;
    }).join("");
    return;
  }

  const win = cycleWindow($("#startDate").value, $("#endDate").value);
  if (!win) {
    list.innerHTML = `<li class="cycle-sum">填入时间范围后，这里会列出该时间窗覆盖的 21 天周期。</li>`;
    return;
  }
  // 未检索时也把周期轴摆出来（空的条），
  // 而不是只写一句「时间窗覆盖 19 个周期」——
  // 那句话与矩阵卡底、右栏「本次查询」是同一件事的第三次复述，
  // 而这张卡叫「周期轴」，就该有一根轴。
  const today = cycleFromDate(new Date());
  const nums = [];
  for (let c = win.first; c <= win.last; c++) nums.push(c);
  list.innerHTML = nums.map(c =>
    `<li class="${today && c === today.cycle ? "is-current" : ""}" title="第 ${c} 周期">` +
    `<b>${c}</b>` +
    `<span class="cycle-bar"></span>` +
    `<em></em></li>`
  ).join("");
}

// ─────────────────────────── 覆盖矩阵 ───────────────────────────

/**
 * 覆盖矩阵。
 *
 * 口径：列 = 21 天周期，行 = 相对轨道 pass，格内数字 = 该格的文件数。
 * 周期轴来自服务端按周期分窗查到的**完整命中集**，
 * 不是「取回的前 N 条样本」——后者会把时间窗后半截的周期整段抹掉。
 */
function renderMatrix() {
  const res = state.results;
  const table = $("#matrixTable");
  const head = $("#matrixHead"), body = $("#matrixBody");
  const empty = $("#matrixEmpty");
  const legend = $("#matrixLegend");
  const filledEl = $("#matrixFilled"), metaEl = $("#matrixMeta");
  const scopeEl = $("#matrixScope");

  if (!res || !res.matrix || !Object.keys(res.matrix).length) {
    table.hidden = true;
    empty.hidden = false;
    if (legend) legend.hidden = true;
    // 空态也是事实：还没检索 = 一格覆盖都没有；
    // 时间窗是用户已经填好的，周期轴长度可以离线算出来。
    // 「— 格有覆盖 · 轨道 × 周期」是占位式读数，什么都没说。
    const win = cycleWindow($("#startDate").value, $("#endDate").value);
    if (filledEl) filledEl.textContent = "0";
    if (metaEl) metaEl.textContent = win ? `${win.count} 周期轴待检索` : "时间窗待设定";
    if (scopeEl) { scopeEl.textContent = ""; scopeEl.classList.remove("is-warn"); scopeEl.hidden = true; }
    renderMatrixSkeleton();
    return;
  }
  table.hidden = false;
  empty.hidden = true;
  if (legend) legend.hidden = false;

  const orbits = res.orbits || [];
  // 列轴用服务端给的完整周期轴（时间窗切出来的全部窗口），
  // 而不是「命中了哪些周期」——否则刚开始还没发布的当前周期
  // 会在检索后凭空消失，首屏骨架与检索结果对不上。
  const cycles = res.axis_cycles?.length ? res.axis_cycles : (res.cycles || []);
  const totals = res.cycle_totals || {};
  const truncated = new Set((res.truncated_cycles || []).map(Number));

  // 热力色阶：以全表最大命中数为 1.0
  let max = 0, filled = 0;
  for (const orbit of orbits) {
    const row = res.matrix[orbit] || {};
    for (const cycle of cycles) {
      const n = row[String(cycle)] || 0;
      if (n) filled++;
      if (n > max) max = n;
    }
  }

  // 读数抬到卡头：矩阵是这一屏的主角，「有多少格有覆盖」必须第一眼看到
  if (filledEl) filledEl.textContent = String(filled);
  if (metaEl) metaEl.textContent = `${orbits.length} 轨 × ${cycles.length} 周期`;

  const ax = $("#matrixAx");
  if (ax) {
    if (res.provider === "aviso") {
      const ph = res.mission_phases || [];
      ax.textContent = (ph.length === 1 && ph[0] === "calval")
        ? "CalVal 1 天周期"
        : (ph.includes("calval") ? "CalVal + 21 天周期" : "21 天周期");
    } else {
      ax.textContent = "21 天周期";
    }
    ax.colSpan = cycles.length || 1;
  }

  // 列头标出「当前 / 最近」：研究者关心的是「现在该取哪一景」
  const today = cycleFromDate(new Date());
  const coveredCycles = cycles.filter(c => Number(totals[c] ?? 0) > 0);
  const lastCycle = coveredCycles.length
    ? coveredCycles[coveredCycles.length - 1]
    : (cycles.length ? cycles[cycles.length - 1] : null);

  head.innerHTML = cycles.map(c => {
    const total = Number(totals[c] ?? 0);
    const over = truncated.has(c);
    const isNow = today && c === today.cycle;
    const isLast = c === lastCycle;
    const cls = isNow ? "is-current" : "";
    const note = over ? `<span class="col-note">≥${fmtNum(total)}</span>` : "";
    const bare = total === 0 ? " · 尚无数据（该周期还没有发布）" : " · 点击筛选该周期全部文件";
    const title = `第 ${c} 周期 · 该周期共 ${fmtNum(total)} 个文件` +
      bare +
      (over ? "（超出单周期取样上限，格内为样本值）" : "") +
      (isNow ? " · 当前周期" : (isLast ? " · 最近周期" : ""));
    return `<th class="${cls}" title="${escapeHtml(title)}">` +
      `<button type="button" class="matrix-axis-btn matrix-col-btn" data-cycle="${c}" aria-pressed="false"` +
      `${total === 0 ? " disabled" : ""}>${c}${note}</button></th>`;
  }).join("");

  body.innerHTML = orbits.map(orbit => {
    const row = res.matrix[orbit] || {};
    let rowTotal = 0;
    const cells = cycles.map(cycle => {
      const n = row[String(cycle)] || 0;
      rowTotal += n;
      const heat = n && max ? n / max : 0;
      // 背景亮度超过阈值后近白字读不清，换深墨字（阈值按对比度实测定在 0.6）
      const cls = n ? `cell has-data${heat >= 0.6 ? " is-hot" : ""}` : "cell is-empty";
      const semantic = n
        ? `pass ${orbit} · 第 ${cycle} 周期 · ${n} 个文件`
        : `pass ${orbit} · 第 ${cycle} 周期无覆盖`;
      // 语义走自绘轻提示与 aria-label，不再用原生 title
      return `<td><button class="${cls}" data-orbit="${orbit}" data-cycle="${cycle}" style="--heat:${heat.toFixed(3)}" aria-label="${escapeHtml(semantic)}">${n || "·"}</button></td>`;
    }).join("");
    const rowTitle = `pass ${orbit} · 共 ${fmtNum(rowTotal)} 个文件 · 点击筛选该轨道全部文件`;
    return `<tr><th><button type="button" class="matrix-axis-btn matrix-row-btn" data-orbit="${escapeHtml(orbit)}" aria-pressed="false" title="${escapeHtml(rowTitle)}">${escapeHtml(orbit)}</button></th>${cells}</tr>`;
  }).join("");

  // 仅在存在样本截断告警或 AVISO 特殊说明（裁剪/CalVal/失败周期）时展示说明，常规状态隐藏冗余小字
  if (scopeEl) {
    const showScope = truncated.size > 0 || !!res.matrix_capped
      || (res.failed_cycles && res.failed_cycles.length > 0)
      || (res.mission_phases && res.mission_phases.includes("calval"));
    scopeEl.textContent = res.scope_note || "";
    scopeEl.classList.toggle("is-warn", truncated.size > 0 || !!res.matrix_capped);
    scopeEl.hidden = !showScope || !scopeEl.textContent;
  }

  $$(".cell.has-data", body).forEach(cell => {
    cell.addEventListener("click", () => selectCell(cell));
    cell.addEventListener("mouseenter", () => {
      applyPlateFocus({ orbit: cell.dataset.orbit, cycle: +cell.dataset.cycle });
      showCellTip(cell);
    });
    cell.addEventListener("mouseleave", () => {
      hideCellTip();
      // 悬停只是临时预览：手一离开就回到「当前焦点」，
      // 不然选中的那一簇和悬停的那一簇会同时常亮
      applyPlateFocus();
    });
  });

  $$(".matrix-row-btn", body).forEach(btn => {
    const orbit = btn.dataset.orbit;
    btn.addEventListener("click", () => selectMatrixFilter({ orbit, cycle: null }));
    btn.addEventListener("mouseenter", () => applyPlateFocus({ orbit, cycle: null }));
    btn.addEventListener("mouseleave", () => applyPlateFocus());
  });

  $$(".matrix-col-btn:not(:disabled)", head).forEach(btn => {
    const cycle = +btn.dataset.cycle;
    btn.addEventListener("click", () => selectMatrixFilter({ orbit: null, cycle }));
    btn.addEventListener("mouseenter", () => applyPlateFocus({ orbit: null, cycle }));
    btn.addEventListener("mouseleave", () => applyPlateFocus());
  });

  fitMatrixColumns();
  syncMatrixFilterUI();
  syncMatrixSelection();
}

/** 根据已勾选的命中文件，为对应覆盖矩阵格子加上内边框强调类。 */
function syncMatrixSelection() {
  const selectedCells = new Set();
  for (const g of (state.results?.granules || [])) {
    if (!state.selected.has(g.granule_ur)) continue;
    selectedCells.add(`${g.pass || g.orbit || ""}|${g.cycle || ""}`);
  }
  $$("#matrixBody .cell.has-data").forEach(cell => {
    const key = `${cell.dataset.orbit || ""}|${cell.dataset.cycle || ""}`;
    cell.classList.toggle("has-selected", selectedCells.has(key));
  });
}

/**
 * 矩阵列宽自适应。
 *
 * 周期数随时间窗变化（一年 18 列、两个月 4 列），
 * 列宽按容器实测宽度等分——既不会把最右一列切掉，
 * 也不会在周期少的时候留下大片空列。
 */
function fitMatrixColumns() {
  const scroll = $("#matrixScroll");
  const head = $("#matrixHead");
  if (!scroll || !head) return;
  const cols = $$("th", head);
  if (!cols.length) return;
  const avail = scroll.clientWidth - 52;
  const w = Math.max(15, Math.floor(avail / cols.length));
  cols.forEach(th => { th.style.width = `${w}px`; });
}

/**
 * 检索前的周期轴骨架。
 *
 * 时间窗是用户已经填好的事实，周期号可以离线算出来——
 * 首屏因此不用是一个空框：周期轴先摆出来，执行检索后填入覆盖。
 */
function renderMatrixSkeleton() {
  const skel = $("#axisSkeleton");
  const cols = $("#axisSkelCols");
  const body = $("#axisSkelBody");
  const text = $("#matrixEmptyText");
  if (!skel || !cols || !body) return;

  const win = cycleWindow($("#startDate").value, $("#endDate").value);
  if (!win) {
    skel.hidden = true;
    if (text) text.textContent = "填入时间范围后，这里会先摆出 21 天周期轴，再按轨道填入覆盖情况";
    return;
  }
  skel.hidden = false;
  const n = Math.min(win.count, 24);
  const nums = [];
  for (let c = win.first; c < win.first + n; c++) nums.push(c);
  cols.innerHTML = nums.map(c => `<i>${c}</i>`).join("");
  // 空网格：真画出矩阵的形状（周期轴 × 空的行格）。
  // 只有一个空框的「占位板」在 480px 缩略图里读不出任何东西，
  // 一张空网格一眼就是「这里将是覆盖矩阵」。
  const ROWS = 14;
  const cells = "<i></i>".repeat(n);
  body.innerHTML = Array.from({ length: ROWS }, () =>
    `<div class="axis-skel-row"><span class="axis-skel-corner"></span>` +
    `<span class="axis-skel-cols">${cells}</span></div>`
  ).join("");
  body.style.setProperty("--skel-rows", ROWS);
  if (text) {
    text.textContent = `时间窗含 ${win.count} 个 21 天周期（${win.first}–${win.last}），执行检索后填入各轨道的覆盖情况`;
  }
}

/** 判断一条 granule 是否命中矩阵筛选条件（单格 / 整条 pass / 整个周期）。 */
function matchesCellFilter(g, f = state.cellFilter) {
  if (!f) return true;
  if (f.orbit != null && (g.pass || g.orbit) !== f.orbit) return false;
  if (f.cycle != null && g.cycle !== f.cycle) return false;
  return true;
}

/** 把当前矩阵筛选条件格式化成可读文本（支持 HTML 加粗或纯文本）。 */
function formatFilterLabel(f, html = false) {
  if (!f) return "";
  const passStr = f.orbit != null ? `pass ${html ? escapeHtml(f.orbit) : f.orbit}` : "";
  const passPart = passStr ? (html ? `<b>${passStr}</b>` : passStr) : "";
  const cycStr = f.cycle != null ? `第 ${f.cycle} 周期` : "";
  const cycPart = cycStr ? (html ? `<b>${cycStr}</b>` : cycStr) : "";
  if (passPart && cycPart) return `${passPart} · ${cycPart}`;
  if (passPart) return `${passPart} · 全部周期`;
  if (cycPart) return `${cycPart} · 全部 pass`;
  return "";
}

/** 同步覆盖矩阵的单格 / pass 行 / 周期列高亮状态。 */
function syncMatrixFilterUI() {
  const f = state.cellFilter;
  $$("#matrixBody .cell.has-data").forEach(cell => {
    const orb = cell.dataset.orbit;
    const cyc = +cell.dataset.cycle;
    const isExact = !!(f && f.orbit != null && f.cycle != null && orb === f.orbit && cyc === f.cycle);
    const isRow = !!(f && f.orbit != null && f.cycle == null && orb === f.orbit);
    const isCol = !!(f && f.orbit == null && f.cycle != null && cyc === f.cycle);
    cell.classList.toggle("is-selected", isExact);
    cell.classList.toggle("is-row-selected", isRow);
    cell.classList.toggle("is-col-selected", isCol);
  });
  $$("#matrixBody .matrix-row-btn").forEach(btn => {
    const active = !!(f && f.orbit != null && f.cycle == null && btn.dataset.orbit === f.orbit);
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
  $$("#matrixHead .matrix-col-btn").forEach(btn => {
    const active = !!(f && f.orbit == null && f.cycle != null && +btn.dataset.cycle === f.cycle);
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

/**
 * 矩阵筛选：支持单格（pass × 周期）、整条 pass 行、或整个周期列。
 * 再次点击同一项时取消筛选，回到全量。
 */
function selectMatrixFilter(next) {
  const orbit = next?.orbit ?? null;
  const cycle = next?.cycle ?? null;
  const same = state.cellFilter
    && (state.cellFilter.orbit ?? null) === orbit
    && (state.cellFilter.cycle ?? null) === cycle;
  state.cellFilter = same ? null : { orbit, cycle };
  syncMatrixFilterUI();
  renderResults();
  renderPlate();
  applyPlateFocus();
  renderHitsCard();
  updateFilterBar();
  focusPlateOnCell(state.cellFilter);
}

/**
 * 点矩阵格：委托给统一的矩阵筛选入口。
 */
function selectCell(cell) {
  selectMatrixFilter({ orbit: cell.dataset.orbit, cycle: +cell.dataset.cycle });
}

function visibleGranules() {
  const res = state.results;
  if (!res) return [];
  if (!state.cellFilter) return res.granules || [];
  return (res.granules || []).filter(g => matchesCellFilter(g, state.cellFilter));
}

/* ─────────────────── 焦点模型：矩阵 ↔ 命中文件 ↔ 覆盖板 ───────────────────
 *
 * 三个参与者说的是同一件事的三个切面：
 *   矩阵格   = 轨道 × 周期（哪一格里有数据）
 *   命中文件 = 检索结果的一条记录（pass + 瓦片 + 周期）
 *   瓦片足迹 = 覆盖板上的一个矩形（pass × 瓦片，跨周期合并）
 *
 * 它们之间必须有**同一把尺**：足迹键 = pass|tile。
 * 键一旦两端各写一份就会漂——表里写着 073R 的行在图上找不到框，
 * 点框也选不出对应的行。所以键只有一个产地（fpKey / granuleFpKey）。
 *
 * 任何时刻只允许一簇亮：「在一团亮里再亮一点」读不出谁被选中，
 * 「其余退后」才读得出。优先级由「最近的意图」决定：
 *   悬停预览 > 矩阵格筛选 > 结果行选中 > 足迹点选
 *
 * 两条通道，颜色分开：
 *   冷青（--accent）= **焦点**：此刻值得看的那一簇（悬停 / 矩阵格）
 *   淡黄（--amber）  = **选中**：用户自己挑出来的那几块文件
 * 混成一个颜色时，「正在看哪儿」与「挑中了什么」就分不开了。
 */

/** 瓦片编号：与结果表「区域」列显示的是同一个东西。 */
function fpTileOf(g) {
  return g.tile || g.region || g.subtype || "";
}

/** 足迹键：覆盖板矩形与结果行共用的唯一标识。 */
function fpKey(orbit, tile) {
  return `${orbit || ""}|${tile || ""}`;
}

/** 结果行 → 足迹键。 */
function granuleFpKey(g) {
  return fpKey(g.pass || g.orbit, fpTileOf(g));
}

/**
 * 覆盖板上的足迹集合：**全量命中**，不是当前筛选结果。
 *
 * 矩阵筛选是「看哪一格」，不是「把别的数据从图上抹掉」——
 * 抹掉之后覆盖板只剩几块碎色，板子等于空了。
 * 焦点负责指出「该看哪几块」，集合负责保留空间上下文。
 */
function plateGranules() {
  return (state.results?.granules) || [];
}

/** 当前结果表范围内的足迹键：表里看得见的才算数。 */
function scopeFpKeys() {
  return new Set(visibleGranules().map(granuleFpKey));
}

/**
 * 算出「现在该亮哪些足迹」。
 * keys 为 null = 没有焦点，全部瓦片按常态显示。
 *
 * 只管**焦点**（冷青）：悬停预览与矩阵格筛选。
 * 「已选中的文件」走另一条通道（淡黄，见 pickKeys）。
 */
function focusKeys(hoverTarget) {
  const filterKeys = (f) => {
    const keys = new Set();
    for (const g of plateGranules()) {
      if (matchesCellFilter(g, f)) keys.add(granuleFpKey(g));
    }
    return keys;
  };
  if (hoverTarget != null) {
    const target = typeof hoverTarget === "string"
      ? { orbit: hoverTarget, cycle: null }
      : hoverTarget;
    return { keys: filterKeys(target), why: "hover" };
  }
  if (state.cellFilter) return { keys: filterKeys(state.cellFilter), why: "cell" };
  return { keys: null, why: "none" };
}

/**
 * 已选中文件所在的瓦片足迹。
 *
 * 这是**用户挑出来的东西**，和「此刻值得看的那一簇」是两件事：
 * 前者用淡黄（琥珀）画，后者用冷青。
 * 一个通道一个颜色，用户扫一眼板子就知道自己挑的块在哪。
 */
function pickKeys() {
  const keys = new Set();
  for (const g of plateGranules()) {
    if (state.selected.has(g.granule_ur)) keys.add(granuleFpKey(g));
  }
  return keys;
}

/**
 * 把焦点刷到覆盖板的瓦片上（只刷类，不量几何）。
 *
 * 与 applyPlateFocus 分开是有原因的：renderPlate 每次重绘都要重新落一次高亮，
 * 而引线要量 getBoundingClientRect —— 拖动地图时每帧量几十次会拖慢重绘。
 */
function paintPlateFocus(hoverTarget = null) {
  const tiles = $$("#plate .tile");
  const group = $("#plate .tiles");
  const f = focusKeys(hoverTarget);
  const picks = pickKeys();
  const lit = [];
  const picked = [];
  tiles.forEach(t => {
    const key = fpKey(t.dataset.orbit, t.dataset.tile);
    const isPick = picks.has(key);
    const on = !!f.keys && f.keys.has(key);
    // 矩阵筛选 / 悬停焦点（is-lit）始终优先点亮目标瓦片，即使该瓦片已被勾选；
    // 解除矩阵焦点后，已选瓦片自动恢复完整琥珀色强调（is-picked）。
    t.classList.toggle("is-lit", on);
    t.classList.toggle("is-picked", isPick);
    if (on) lit.push(t);
    if (isPick) picked.push(t);
  });
  // 有挑中时其余瓦片也要退后：强调就是「其余退后」
  group?.classList.toggle("has-focus", lit.length > 0 || picked.length > 0);
  group?.classList.toggle("has-cell-focus", !!f.keys);
  return { lit, picked, why: f.why };
}

/**
 * 把焦点落到覆盖板上。
 *
 * 悬停只是临时预览：手一离开就回到「当前焦点」，
 * 不然选中的那一簇和悬停的那一簇会同时常亮。
 */
function applyPlateFocus(hoverTarget) {
  let target = null;
  if (hoverTarget) {
    if (hoverTarget.dataset) {
      target = {
        orbit: hoverTarget.dataset.orbit ?? null,
        cycle: hoverTarget.dataset.cycle ? +hoverTarget.dataset.cycle : null,
      };
    } else {
      target = hoverTarget;
    }
  }
  paintPlateFocus(target);
  updatePlateStatus();
}

/**
 * 矩阵格的自绘轻提示。
 *
 * 原生 title 的问题：要点住约一秒才出现，样式由系统决定（不跟本产品的
 * 色板与圆角），鼠标一动就消失。矩阵是主角，格子的语义是最高频的读数，
 * 提示必须跟手、跟色板。
 */
function showCellTip(cell) {
  const tip = $("#cellTip");
  if (!tip || !cell) return;
  const orbit = cell.dataset.orbit, cycle = cell.dataset.cycle;
  const n = (cell.textContent || "").trim();
  const has = cell.classList.contains("has-data");
  tip.innerHTML =
    `<b>pass ${escapeHtml(orbit)}</b> · 第 ${escapeHtml(cycle)} 周期<br>` +
    (has ? `<em>${escapeHtml(n)}</em> 个文件` : `<em>无覆盖</em>`);
  tip.hidden = false;
  const r = cell.getBoundingClientRect();
  const tr = tip.getBoundingClientRect();
  let left = r.left + r.width / 2 - tr.width / 2;
  // 提示框不许压住矩阵的行标列（pass 编号）——
  // 提示框有 150px 宽，居中放必然伸进左边那一列
  const firstCell = document.querySelector("#matrixBody .cell");
  const floor = firstCell ? firstCell.getBoundingClientRect().left : 0;
  left = Math.max(floor, Math.min(left, window.innerWidth - tr.width - 8));
  // 默认落在格子上方，但**不许压住矩阵的周期号表头**：
  // 表头是列轴，压住它比压住相邻格更容易让人读错列。
  // 上方放不下就落到格下，格下也放不下（最后一行）才回到上方。
  const head = $("#matrixHead");
  const headBottom = head ? head.getBoundingClientRect().bottom : 0;
  let top = r.top - tr.height - 9;
  if (top < headBottom + 4) top = r.bottom + 9;
  if (top + tr.height > window.innerHeight - 8) top = r.top - tr.height - 9;
  if (top < 8) top = Math.min(r.bottom + 9, window.innerHeight - tr.height - 8);
  tip.style.left = `${Math.round(left)}px`;
  tip.style.top = `${Math.round(top)}px`;
}

function hideCellTip() {
  const tip = $("#cellTip");
  if (tip) tip.hidden = true;
}

// ─────────────────────────── 覆盖板 ───────────────────────────

/** 在 ±180° 处把跨越反子午线的环拆成多段。 */
function splitAntimeridian(ring) {
  const pieces = [];
  let current = [];
  for (let i = 0; i < ring.length; i++) {
    const [lon, lat] = ring[i];
    if (current.length) {
      const prevLon = current[current.length - 1][0];
      if (Math.abs(lon - prevLon) > 180) {
        if (current.length > 2) pieces.push(current);
        current = [];
      }
    }
    current.push([lon, lat]);
  }
  if (current.length > 2) pieces.push(current);
  return pieces;
}

/** Sutherland–Hodgman：把多边形裁剪到矩形视口内。 */
function clipRect(poly, x0, x1, y0, y1) {
  const edges = [
    { inside: p => p[0] >= x0, intersect: (a, b) => [x0, a[1] + (b[1] - a[1]) * (x0 - a[0]) / (b[0] - a[0])] },
    { inside: p => p[0] <= x1, intersect: (a, b) => [x1, a[1] + (b[1] - a[1]) * (x1 - a[0]) / (b[0] - a[0])] },
    { inside: p => p[1] >= y0, intersect: (a, b) => [a[0] + (b[0] - a[0]) * (y0 - a[1]) / (b[1] - a[1]), y0] },
    { inside: p => p[1] <= y1, intersect: (a, b) => [a[0] + (b[0] - a[0]) * (y1 - a[1]) / (b[1] - a[1]), y1] },
  ];
  let output = poly;
  for (const edge of edges) {
    const input = output;
    output = [];
    if (!input.length) break;
    for (let i = 0; i < input.length; i++) {
      const cur = input[i];
      const prev = input[(i + input.length - 1) % input.length];
      const curIn = edge.inside(cur);
      const prevIn = edge.inside(prev);
      if (curIn) {
        if (!prevIn) output.push(edge.intersect(prev, cur));
        output.push(cur);
      } else if (prevIn) {
        output.push(edge.intersect(prev, cur));
      }
    }
  }
  return output;
}

/**
 * Liang–Barsky：把一条线段裁剪到矩形视口内。
 * 多边形裁剪（Sutherland–Hodgman）不能用于线——它会把折线
 * 当成闭合多边形处理，河道和国界必须走线段裁剪。
 */
function clipSegment(a, b, x0, x1, y0, y1) {
  let t0 = 0, t1 = 1;
  const dx = b[0] - a[0], dy = b[1] - a[1];
  const p = [-dx, dx, -dy, dy];
  const q = [a[0] - x0, x1 - a[0], a[1] - y0, y1 - a[1]];
  for (let i = 0; i < 4; i++) {
    if (p[i] === 0) {
      if (q[i] < 0) return null;
      continue;
    }
    const t = q[i] / p[i];
    if (p[i] < 0) {
      if (t > t1) return null;
      if (t > t0) t0 = t;
    } else {
      if (t < t0) return null;
      if (t < t1) t1 = t;
    }
  }
  return [
    [a[0] + t0 * dx, a[1] + t0 * dy],
    [a[0] + t1 * dx, a[1] + t1 * dy],
  ];
}

/** 折线裁剪：逐段裁剪后重新拼成连续的若干条线。 */
function clipPolyline(points, x0, x1, y0, y1) {
  const out = [];
  let cur = null;
  for (let i = 0; i < points.length - 1; i++) {
    const seg = clipSegment(points[i], points[i + 1], x0, x1, y0, y1);
    if (!seg) { cur = null; continue; }
    if (!cur) { cur = [seg[0], seg[1]]; out.push(cur); }
    else { cur.push(seg[1]); }
  }
  return out;
}

/** 取要素里的多边形组：每个元素是一个多边形（外环 + 内环）。 */
function geomPolygons(feat) {
  const g = feat.geometry || {};
  const c = g.coordinates || [];
  if (g.type === "Polygon") return [c];
  if (g.type === "MultiPolygon") return c;
  return [];
}

/** 取要素里的折线组。 */
function geomLines(feat) {
  const g = feat.geometry || {};
  const c = g.coordinates || [];
  if (g.type === "LineString") return [c];
  if (g.type === "MultiLineString") return c;
  return [];
}
/**
 * 覆盖板的几何。
 *
 * 画布的宽高比必须跟容器一致：投影比例变了，
 * 瓦片足迹就会被拉伸，研究者拿它对照河道时会判断错。
 * 所以 viewBox 的高度按容器实测比例算，而不是写死 200。
 */
function plateGeometry() {
  const W = 800;
  let H = 200;
  let cssW = W;            // 容器实测宽（CSS 像素）
  const wrap = $("#plateWrap");
  if (wrap) {
    const r = wrap.getBoundingClientRect();
    if (r.width > 40 && r.height > 40) {
      H = Math.max(90, Math.min(520, Math.round(W * (r.height / r.width))));
      cssW = r.width;
    }
  }
  // viewBox 的一个用户单位 = 多少个设备像素。
  // 瓦片层级按这个数取档：屏幕显示不出来的分辨率不必去下载。
  const dpr = Math.max(1, Math.min(3, (typeof window !== "undefined" && window.devicePixelRatio) || 1));
  return { W, H, cssW, dpr, pxPerUnit: (cssW / W) * dpr };
}

/* ─────────────────── Web 墨卡托（EPSG:3857） ───────────────────
 *
 * 为什么换投影：遥感影像瓦片（XYZ）统一是 Web 墨卡托。
 * 等角圆柱投影下没法用普通 <image> 贴瓦片——瓦片网格与经纬网对不上，
 * 想要卫星影像就必须落到墨卡托上。
 *
 * 换过来之后本地视图几乎没变：研究区中心在 29°N，
 * 墨卡托视口与原来的等角视口相差 0.04°（纬度带 26.477–31.512 vs 26.440–31.560），
 * 空间框宽高差 1.2%，目视无差别。
 *
 * 归一化坐标（0–1）：
 *   mx = (lon + 180) / 360                 横向：经度线性
 *   my = 0.5 − ln(tan(π/4 + φ/2)) / (2π)  纵向：墨卡托
 */
const MERC_LAT_LIMIT = 85.0511287798;   // 墨卡托的纬度上限（正方形世界）
const MX = lon => (lon + 180) / 360;
const MX_INV = mx => mx * 360 - 180;
const MY = lat => {
  const r = Math.max(-MERC_LAT_LIMIT, Math.min(MERC_LAT_LIMIT, lat)) * Math.PI / 180;
  return 0.5 - Math.log(Math.tan(Math.PI / 4 + r / 2)) / (2 * Math.PI);
};
const MY_INV = my => {
  const y = (0.5 - my) * 2 * Math.PI;
  return (2 * Math.atan(Math.exp(y)) - Math.PI / 2) * 180 / Math.PI;
};

/**
 * 覆盖板视口（Web 墨卡托）。
 *
 * 关键：纵向跨度按**墨卡托**算，不是按纬度线性算。
 * 墨卡托的纵向比例随纬度变化，若仍用纬度线性配平画布宽高比，
 * 大陆会被拉扁（高纬度拉得更狠）。
 *
 * 返回值同时带归一化坐标（mx0/mx1/my0/my1）与经纬度：
 * 瓦片网格要用归一化坐标，注记与审计要用经纬度。
 *
 * **相机与空间范围是分开的**：有相机就用相机（用户自己缩放/平移过的视角），
 * 没有才由空间范围配平出来（初始状态、换了区域或手改坐标之后）。
 */
function plateViewport() {
  if (state.plateCam) return state.plateCam;
  const q = readQuery();
  return q.bbox ? plateCamFromBbox(q.bbox) : plateCamWorld();
}

/** 相机 → 完整视口对象（含经纬度反算，供注记与命中测试用）。 */
function plateCamView(mx0, mx1, my0, my1) {
  return {
    mx0, mx1, my0, my1,
    lonMin: MX_INV(mx0), lonMax: MX_INV(mx1),
    latMin: MY_INV(my1), latMax: MY_INV(my0),
  };
}

/** 全球视图：横向铺满 360°，纵向按画布宽高比配平。 */
function plateCamWorld() {
  const { W, H } = plateGeometry();
  const ASPECT = H / W;
  let my0 = 0.5 - ASPECT / 2, my1 = 0.5 + ASPECT / 2;
  if (my0 < 0) { my1 -= my0; my0 = 0; }
  if (my1 > 1) { my0 -= (my1 - 1); my1 = 1; }
  return plateCamView(0, 1, my0, my1);
}

/**
 * 由空间范围配平出视口。
 *
 * 经度跨度：bbox 的 1.8 倍（留出周边上下文）；
 * 纵向跨度按画布宽高比配平（等方像素），且必须兜住 bbox 本身。
 */
function plateCamFromBbox(bbox) {
  const { W, H } = plateGeometry();
  const ASPECT = H / W;
  let [w, s, e, n] = bbox;
  // 跨反子午线的范围没有紧凑视口可言，直接给全球视图
  if (w > e || (e - w) > 180) return plateCamWorld();

  const lonC = (w + e) / 2;
  const latC = (s + n) / 2;
  let dmx = Math.max(4 / 360, (e - w) * 1.8 / 360);
  let dmy = dmx * ASPECT;
  const needMy = (MY(s) - MY(n)) * 1.6;
  if (dmy < needMy) {
    dmy = needMy;
    dmx = dmy / ASPECT;
  }
  const myC = MY(latC);
  let my0 = myC - dmy / 2, my1 = myC + dmy / 2;
  if (my0 < 0) { my1 -= my0; my0 = 0; }
  if (my1 > 1) { my0 -= (my1 - 1); my1 = 1; }
  const mx0 = MX(lonC) - dmx / 2, mx1 = MX(lonC) + dmx / 2;
  return plateCamView(mx0, mx1, my0, my1);
}

/* 相机夹取：横向不越世界（经度 −180~180），纵向不越墨卡托世界，
   跨度有下限（再小只剩一片色块）与上限（横向不超过整个世界）。 */
const PLATE_CAM_MIN = 0.004;   // ≈ 1.44° ≈ 160 km

function plateCamClamp(mx0, my0, dmx, dmy) {
  const { W, H } = plateGeometry();
  const ASPECT = H / W;
  dmx = Math.max(PLATE_CAM_MIN, Math.min(1, dmx));
  dmy = Math.max(PLATE_CAM_MIN, Math.min(1, dmy));
  // 纵向跨度按宽高比配平（等方像素），否则大陆会被拉扁
  dmy = Math.min(1, dmx * ASPECT);
  if (dmy < PLATE_CAM_MIN) dmy = PLATE_CAM_MIN;
  mx0 = Math.max(0, Math.min(1 - dmx, mx0));
  my0 = Math.max(0, Math.min(1 - dmy, my0));
  return plateCamView(mx0, mx0 + dmx, my0, my0 + dmy);
}

/**
 * 以光标为不动点缩放。
 *
 * 光标下的那个地物必须**留在原地**——否则用户滚轮缩放时，
 * 想放大的目标会从光标下跑掉，等于缩放失准。
 */
function plateCamZoom(view, at, k) {
  const dmx = (view.mx1 - view.mx0) * k;
  const dmy = (view.my1 - view.my0) * k;
  const mu = (at.mx - view.mx0) / (view.mx1 - view.mx0);
  const mv = (at.my - view.my0) / (view.my1 - view.my0);
  return plateCamClamp(at.mx - mu * dmx, at.my - mv * dmy, dmx, dmy);
}

/** 相机平移（拖拽地图）。位移在归一化坐标里做，跨纬度等距。 */
function plateCamPan(view, dmx, dmy) {
  return plateCamClamp(view.mx0 + dmx, view.my0 + dmy,
    view.mx1 - view.mx0, view.my1 - view.my0);
}

/**
 * 矩阵格点得深：把相机移到那一轨道的瓦片上。
 *
 * 只在「完全不在当前视野」时才动相机：
 * 用户自己摆好的视角不该被程序抢走，而足迹已经在画面里的时候，
 * 高亮本身就是足够的响应。
 *
 * 只动相机，不碰空间范围——M20 立的规矩：看哪儿不等于查哪儿。
 */
function focusPlateOnCell(filter) {
  if (!filter) return;
  const target = typeof filter === "string" ? { orbit: filter, cycle: null } : filter;
  const view = state.plateView || plateViewport();
  const boxes = [];
  for (const g of plateGranules()) {
    if (!matchesCellFilter(g, target)) continue;
    if (!g.bbox || g.bbox.length !== 4) continue;
    boxes.push(g.bbox);
  }
  if (!boxes.length) return;
  const inside = boxes.every(b =>
    b[0] >= view.lonMin && b[2] <= view.lonMax &&
    b[1] >= view.latMin && b[3] <= view.latMax);
  if (inside) return;
  const w = Math.min(...boxes.map(b => b[0]));
  const s = Math.min(...boxes.map(b => b[1]));
  const e = Math.max(...boxes.map(b => b[2]));
  const n = Math.max(...boxes.map(b => b[3]));
  state.plateCam = plateCamFromBbox([w, s, e, n]);
  renderPlate();
  applyPlateFocus();
}

/** 屏幕位置 → 归一化墨卡托坐标（缩放的锚点用它）。
 *
 * 复用 platePointerUser() 的换算，不再自己抄一份 viewBox 缩放与留边公式——
 * 两份口径各自漂移过一次，锚点就会偏一点，缩放就跟着偏。 */
function platePointerNorm(ev) {
  const view = state.plateView;
  const u = platePointerUser(ev);
  if (!view || !u) return null;
  return {
    mx: view.mx0 + (u.ux / u.W) * (view.mx1 - view.mx0),
    my: view.my0 + (u.uy / u.H) * (view.my1 - view.my0),
  };
}

/* ─────────────────── 覆盖板拖拽定界 ───────────────────
 *
 * 卡头与状态行一直写着「在覆盖板上拖动可调整空间范围」，
 * 但早前根本没有拖拽实现——用户拖了没有任何反应。
 * 这一段把那句承诺兑现掉。
 *
 * 三条纪律：
 * ① 拖拽期间**不整图重绘**。renderPlate() 会重建 innerHTML，
 *    手柄连同它身上的事件一起被销毁，拖到一半就断了。
 *    只就地改空间框的 x/y/width/height。
 * ② 释放后**视口冻结**在拖拽开始那一帧：用户框住的区域就是
 *    他要看的区域。改坐标输入框或点预设时才解冻。
 * ③ 框不能拖出视口：拖出界的部分在图上读不到，
 *    等于给了一个无效范围。
 */
let plateDrag = null;

/**
 * 墨卡托视口 → SVG 用户单位坐标。
 * 渲染与拖拽共用这一套换算，免得两套口径各自漂移。
 */
function plateProject(view, W, H) {
  const dmx = view.mx1 - view.mx0, dmy = view.my1 - view.my0;
  return {
    x: lon => ((MX(lon) - view.mx0) / dmx) * W,
    y: lat => ((MY(lat) - view.my0) / dmy) * H,
  };
}

/**
 * 指针事件 → 覆盖板经纬度。
 * viewBox 用 preserveAspectRatio="xMidYMid meet"，画面可能有留边，
 * 必须按实际缩放与留边换算，直接除以视口宽高会算歪。
 */
function platePointerLonLat(ev) {
  const view = state.plateView;
  const u = platePointerUser(ev);
  if (!view || !u) return null;
  return {
    lon: MX_INV(view.mx0 + (u.ux / u.W) * (view.mx1 - view.mx0)),
    lat: MY_INV(view.my0 + (u.uy / u.H) * (view.my1 - view.my0)),
  };
}

/**
 * 指针 → SVG 用户单位坐标（含留边修正）。
 *
 * viewBox 用 preserveAspectRatio="xMidYMid meet"，画面可能有留边，
 * 必须按实际缩放与留边换算，直接除以视口宽高会算歪。
 */
function platePointerUser(ev) {
  const svg = $("#plate");
  if (!svg) return null;
  const r = svg.getBoundingClientRect();
  const vb = (svg.getAttribute("viewBox") || "0 0 800 200").trim().split(/\s+/).map(Number);
  const scale = Math.min(r.width / vb[2], r.height / vb[3]) || 1;
  const offX = (r.width - vb[2] * scale) / 2;
  const offY = (r.height - vb[3] * scale) / 2;
  return {
    ux: (ev.clientX - r.left - offX) / scale,
    uy: (ev.clientY - r.top - offY) / scale,
    W: vb[2],
    H: vb[3],
  };
}

/** 把四元组写回坐标输入框（拖拽时实时同步，用户看得见数字在动）。 */
function setBboxInputs(box) {
  const vals = [box[0], box[1], box[2], box[3]].map(v => v.toFixed(3));
  ["#bboxW", "#bboxS", "#bboxE", "#bboxN"].forEach((sel, i) => {
    const el = $(sel);
    if (el) el.value = vals[i];
  });
}

/**
 * 覆盖板的指针接线：**框拖 / 平移 / 框选 / 滚轮缩放**。
 *
 * 挂在 <svg> 上而不是每次重绘后重新挂：renderPlate() 只换 innerHTML，
 * <svg> 本身一直在，事件不丢。
 *
 * 三种指针语义必须分清，否则用户没法既平移又画框：
 *   · 按在空间框上   → 移动已有范围（既有行为，闸门 G1–G4 守着）
 *   · 按在空地图上   → 平移相机（pan 模式）/ 画新范围（draw 模式）
 *   · 滚轮           → 以光标为中心缩放相机
 * 后两种**只动相机，不碰空间范围**——除了框选，那是用户明确要改范围。
 */
function wirePlateInteract() {
  const svg = $("#plate");
  if (!svg || svg.dataset.dragWired === "1") return;
  svg.dataset.dragWired = "1";

  /* ── 滚轮缩放（以光标为不动点） ── */
  svg.addEventListener("wheel", (ev) => {
    const view = state.plateView;
    const at = platePointerNorm(ev);
    if (!view || !at) return;
    ev.preventDefault();
    // 框选期间不缩放：renderPlate() 会重建 innerHTML，
    // 正在画的矩形会被连根拔掉，用户的半成品凭空消失。
    if (state.plateMode === "draw") return;
    // deltaY 的正负：向下滚 = 缩小（跟浏览器一致）
    const k = ev.deltaY > 0 ? 1.25 : 0.8;
    state.plateCam = plateCamZoom(view, at, k);
    renderPlate();
  }, { passive: false });

  svg.addEventListener("pointerdown", (ev) => {
    const t = ev.target;
    const onBox = t && t.classList
      && (t.classList.contains("bbox") || t.classList.contains("bbox-handle"));
    // 按在可点的瓦片足迹上：这一次按下**可能**是「点选这块框」，
    // 也可能是「从框上起手拖图」。两者在 pointerup 时才分得开。
    const onTile = !!(t && t.classList && t.classList.contains("tile")
      && t.dataset.focusable === "1");
    const view = state.plateView;
    if (!view) return;
    const q = readQuery();

    if (onBox) {
      /* ① 移动已有范围 */
      if (!q.bbox) return;
      if ((q.bbox[2] - q.bbox[0]) >= 350) return;   // 全球视图没有可拖的框
      const p = platePointerLonLat(ev);
      if (!p) return;
      const vb = svg.getAttribute("viewBox").trim().split(/\s+/).map(Number);
      plateDrag = {
        kind: "box",
        pointerId: ev.pointerId,
        startLon: p.lon,
        startLat: p.lat,
        // 起始框与当前框必须分开存。
        // 早前只存一个 box，每次 pointermove 就把它改写掉，
        // 下一帧再拿它当基准 —— 位移于是被**累加**：
        // 走了 k 步的位移是 δ·k(k+1)/2 而不是 δ·k。
        // 单步跳跃（探针早前就是这么测的）恰好看不出，
        // 真人拖拽 24 步却会一路冲到边界。
        startBox: q.bbox.slice(),
        box: q.bbox.slice(),
        view,
        W: vb[2],
        H: vb[3],
      };
      // ② 视口冻结在拖拽开始这一帧
      state.plateCam = { ...view };
      try { svg.setPointerCapture(ev.pointerId); } catch (e) { /* 捕获失败不影响使用 */ }
      svg.classList.add("is-dragging");
      ev.preventDefault();
      return;
    }

    /* ② 空地图按下：pan 模式平移，draw 模式画新范围 */
    const u = platePointerUser(ev);
    if (!u) return;
    try { svg.setPointerCapture(ev.pointerId); } catch (e) { /* 捕获失败不影响使用 */ }
    if (state.plateMode === "draw") {
      plateDrag = {
        kind: "draw",
        pointerId: ev.pointerId,
        startU: u,
        view,
        W: u.W,
        H: u.H,
      };
      state.plateDraw = { x0: u.ux, y0: u.uy, x1: u.ux, y1: u.uy };
      const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("class", "bbox-draw");
      rect.setAttribute("x", u.ux.toFixed(1));
      rect.setAttribute("y", u.uy.toFixed(1));
      rect.setAttribute("width", "0");
      rect.setAttribute("height", "0");
      svg.appendChild(rect);
      svg.classList.add("is-drawing");
    } else {
      plateDrag = {
        kind: "pan",
        pointerId: ev.pointerId,
        startU: u,
        cam: state.plateCam || { ...view },
        hitTile: onTile ? t : null,
        startClient: { x: ev.clientX, y: ev.clientY },
      };
      svg.classList.add("is-panning");
    }
    ev.preventDefault();
  });

  svg.addEventListener("pointermove", (ev) => {
    if (!plateDrag || ev.pointerId !== plateDrag.pointerId) return;
    const d0 = plateDrag;

    if (d0.kind === "pan") {
      /* 平移：整幅图要跟着走，所以重绘（限帧）。
         位移在归一化坐标里算，跨纬度才不会越拖越偏。 */
      const u = platePointerUser(ev);
      if (!u) return;
      const view = d0.cam;
      const sx = view.mx0 + (d0.startU.ux / d0.startU.W) * (view.mx1 - view.mx0);
      const sy = view.my0 + (d0.startU.uy / d0.startU.H) * (view.my1 - view.my0);
      const cx = view.mx0 + (u.ux / u.W) * (view.mx1 - view.mx0);
      const cy = view.my0 + (u.uy / u.H) * (view.my1 - view.my0);
      state.plateCam = plateCamPan(view, sx - cx, sy - cy);
      schedulePlateRepaint();
      ev.preventDefault();
      return;
    }

    if (d0.kind === "draw") {
      const u = platePointerUser(ev);
      if (!u || !state.plateDraw) return;
      state.plateDraw.x1 = u.ux;
      state.plateDraw.y1 = u.uy;
      const rect = svg.querySelector("rect.bbox-draw");
      if (rect) {
        const x = Math.min(state.plateDraw.x0, state.plateDraw.x1);
        const y = Math.min(state.plateDraw.y0, state.plateDraw.y1);
        rect.setAttribute("x", x.toFixed(1));
        rect.setAttribute("y", y.toFixed(1));
        rect.setAttribute("width", Math.abs(state.plateDraw.x1 - state.plateDraw.x0).toFixed(1));
        rect.setAttribute("height", Math.abs(state.plateDraw.y1 - state.plateDraw.y0).toFixed(1));
      }
      ev.preventDefault();
      return;
    }

    const p = platePointerLonLat(ev);
    if (!p) return;
    const [w0, s0, e0, n0] = d0.startBox;   // 基准永远是起始框，不是上一帧的框
    let dLon = p.lon - d0.startLon;
    let dLat = p.lat - d0.startLat;
    // ③ 框不拖出视口
    dLon = Math.max(d0.view.lonMin - w0, Math.min(d0.view.lonMax - e0, dLon));
    dLat = Math.max(d0.view.latMin - s0, Math.min(d0.view.latMax - n0, dLat));
    const box = [w0 + dLon, s0 + dLat, e0 + dLon, n0 + dLat];
    plateDrag.box = box;

    // ① 只就地改空间框，不整图重绘
    const P = plateProject(d0.view, d0.W, d0.H);
    const x = P.x(box[0]), y = P.y(box[3]);
    const tw = Math.max(1, P.x(box[2]) - x), th = Math.max(1, P.y(box[1]) - y);
    const rect = svg.querySelector("rect.bbox");
    if (rect) {
      rect.setAttribute("x", x.toFixed(1));
      rect.setAttribute("y", y.toFixed(1));
      rect.setAttribute("width", tw.toFixed(1));
      rect.setAttribute("height", th.toFixed(1));
    }
    const handle = svg.querySelector("rect.bbox-handle");
    if (handle) {
      handle.setAttribute("x", (x + tw / 2 - 2.5).toFixed(1));
      handle.setAttribute("y", (y + th / 2 - 2.5).toFixed(1));
    }
    setBboxInputs(box);
    renderBboxReadout();
    ev.preventDefault();
  });

  const endDrag = (ev) => {
    if (!plateDrag) return;
    if (ev && ev.pointerId !== plateDrag.pointerId) return;
    const d0 = plateDrag;
    const box = d0.box;
    plateDrag = null;
    svg.classList.remove("is-dragging");
    svg.classList.remove("is-panning");
    svg.classList.remove("is-drawing");
    try { svg.releasePointerCapture(ev.pointerId); } catch (e) { /* 已释放 */ }

    if (d0.kind === "draw") {
      /* 框选：把画的矩形换算成经纬度范围。
         换算用**拖拽开始那一帧的视口**——绘制期间视口不变，
         画完松手时矩形仍停在用户看到的位置。 */
      const dr = state.plateDraw
        || { x0: d0.startU.ux, y0: d0.startU.uy, x1: d0.startU.ux, y1: d0.startU.uy };
      const rect = svg.querySelector("rect.bbox-draw");
      if (rect) rect.remove();
      state.plateDraw = null;
      const ux0 = Math.min(dr.x0, dr.x1);
      const uy0 = Math.min(dr.y0, dr.y1);
      const ux1 = Math.max(dr.x0, dr.x1);
      const uy1 = Math.max(dr.y0, dr.y1);
      const ll = plateUserToLonLat(d0.view, d0.W, d0.H, ux0, uy0);
      const ur = plateUserToLonLat(d0.view, d0.W, d0.H, ux1, uy1);
      const nb = [
        Math.min(ll.lon, ur.lon),
        Math.min(ll.lat, ur.lat),
        Math.max(ll.lon, ur.lon),
        Math.max(ll.lat, ur.lat),
      ];
      setBboxInputs(nb);
      renderBboxReadout();
      syncRegionSelection();
      state.plateCam = { ...d0.view };   // 视口留在用户画的地方
      renderQueryCard();
      // 画完自动退回平移模式：下一次拖拽多半是想看图，不是想再画一次。
      // setPlateMode() 内部会 renderPlate()，状态行的提示语也跟着换。
      setPlateMode("pan");
      return;
    }

    if (d0.kind === "pan") {
      // 按在瓦片上、几乎没动 = 「点选这块足迹」，不是「拖图」。
      // 早前这里只管平移：点在瓦片上等于点了地图，
      // 屏幕上什么也不会发生——数据框因此「点不动」。
      const dx = ev ? ev.clientX - (d0.startClient?.x ?? 0) : 999;
      const dy = ev ? ev.clientY - (d0.startClient?.y ?? 0) : 999;
      if (d0.hitTile && Math.hypot(dx, dy) < 4) {
        selectFootprint(d0.hitTile);
        return;
      }
      renderPlate();
      return;
    }

    setBboxInputs(box);
    renderBboxReadout();
    syncRegionSelection();
    renderPlate();        // 视口已冻结：框留在用户放开的地方
    renderQueryCard();
  };
  svg.addEventListener("pointerup", endDrag);
  svg.addEventListener("pointercancel", endDrag);
}

/** 平移时按帧重绘：整幅图要跟着走，但一帧最多画一次。 */
let plateRepaintPending = false;
function schedulePlateRepaint() {
  if (plateRepaintPending) return;
  plateRepaintPending = true;
  requestAnimationFrame(() => {
    plateRepaintPending = false;
    renderPlate();
  });
}

/** SVG 用户单位 → 经纬度（框选换算用）。 */
function plateUserToLonLat(view, W, H, ux, uy) {
  return {
    lon: MX_INV(view.mx0 + (ux / W) * (view.mx1 - view.mx0)),
    lat: MY_INV(view.my0 + (uy / H) * (view.my1 - view.my0)),
  };
}

/** 覆盖板指针模式：pan（平移）/ draw（框选范围）。 */
function setPlateMode(mode) {
  state.plateMode = mode;
  const wrap = $("#plateWrap");
  if (wrap) wrap.classList.toggle("is-draw", mode === "draw");
  const btn = $("#plateDraw");
  if (btn) {
    btn.classList.toggle("is-on", mode === "draw");
    btn.setAttribute("aria-pressed", mode === "draw" ? "true" : "false");
    btn.title = mode === "draw"
      ? "退出框选范围"
      : "框选范围：在图上拖出一个矩形，它会成为新的空间范围";
  }
  // 状态行由 renderPlate() 统一写，这里只刷新一次（模式变了，提示语要跟着变）
  renderPlate();
}

/**
 * 文本宽度（单位：em）。
 * 等宽字体里数字/字母约 0.6em，全角（中文、°）约 1em。
 * 占位盒要框住真实文字，就得按真实字宽估，
 * 不能拿一个拍脑袋的系数——0.34em 会窄掉将近一倍。
 */
function textWidthEm(s) {
  let w = 0;
  for (const ch of String(s)) {
    w += ch.charCodeAt(0) > 0x2e80 ? 1 : 0.6;
  }
  return w;
}

/** 当前生效的底图源（自定义项的 URL 只从内存取）。 */
function plateBasemap() {  const id = state.plateBase || "vector";
  const src = PLATE_BASEMAPS.find(b => b.id === id) || PLATE_BASEMAPS[0];
  if (src.id === "custom") return { ...src, url: (state.plateCustomUrl || "").trim() };
  return src;
}

/**
 * 卫星瓦片的铺排计划。
 *
 * 层级 z 的取法：**让影像像素数对上屏幕像素数**——
 * 目标像素宽 = pxPerUnit × W（pxPerUnit = 画布 CSS 宽 ÷ viewBox 宽 × 设备像素比），
 * z = ceil(log2(targetPx / (256 × dmx)))。
 * 太小影像发糊，太大瓦片块数暴涨（本地视图 z=10 要 470 块）。
 * 另外设总块数上限 400，超了就降一层。
 *
 * 早前这里固定按 2 倍过采样取档（与屏幕密度无关），
 * 实测在 1 倍屏上白下载一倍多的像素（瓦片数 40 → 6/15，
 * 卫星影像铺满从 97 秒降到 4.5 秒）。
 *
 * 瓦片在墨卡托归一化坐标里是正方形网格（x 与 y 同为 2^z 分之一），
 * 画布上的宽高由 mx/my 跨度决定——因为纵向跨度是按画布宽高比配平的，
 * 瓦片在屏幕上仍是正方形，不会被拉扁。
 */
function plateTilePlan(view, W, H, src, pxPerUnit) {
  if (!src || !isValidTileTemplate(src.url)) return null;
  const dmx = view.mx1 - view.mx0;
  const dmy = view.my1 - view.my0;
  if (!(dmx > 0) || !(dmy > 0)) return null;
  const countAt = (zz) => {
    const nx = Math.ceil(view.mx1 * 2 ** zz) - Math.floor(view.mx0 * 2 ** zz);
    const ny = Math.ceil(view.my1 * 2 ** zz) - Math.floor(view.my0 * 2 ** zz);
    return Math.max(0, nx) * Math.max(0, ny);
  };
  // 层级：让影像像素数对上屏幕像素数。
  // 原来固定按 2 倍过采样取档——在 1 倍屏上等于白下载一倍多的像素
  // （实测瓦片数 40 → 6（1 倍屏）/ 15（2 倍屏），
  //  卫星影像铺满从 97 秒降到 4.5 秒）。
  const targetPx = (pxPerUnit || 1) * W;
  let z = Math.ceil(Math.log2(targetPx / (256 * dmx)));
  z = Math.max(0, Math.min(src.maxZoom ?? 19, z));
  while (z > 0 && countAt(z) > 400) z--;
  const n = 2 ** z;
  const x0 = Math.floor(view.mx0 * n), x1 = Math.ceil(view.mx1 * n);
  const y0 = Math.max(0, Math.floor(view.my0 * n));
  const y1 = Math.min(n, Math.ceil(view.my1 * n));
  const sxPerTile = W / dmx / n;
  const syPerTile = H / dmy / n;
  const subs = src.subdomains && src.subdomains.length ? src.subdomains : ["a", "b", "c"];
  const tiles = [];
  for (let y = y0; y < y1; y++) {
    const tmsY = n - 1 - y;
    for (let x = x0; x < x1; x++) {
      const tx = ((x % n) + n) % n;
      const sub = subs[(tx + y) % subs.length];
      tiles.push({
        x: tx, y, z,
        sx: (x / n - view.mx0) * (W / dmx),
        sy: (y / n - view.my0) * (H / dmy),
        sw: sxPerTile, sh: syPerTile,
        url: src.url
          .replace(/\{s\}/g, sub)
          .replace(/\{z\}/g, String(z))
          .replace(/\{x\}/g, String(tx))
          .replace(/\{-y\}/g, String(tmsY))
          .replace(/\{y\}/g, String(y)),
      });
    }
  }
  return { z, tiles };
}

function renderPlate() {
  const svg = $("#plate");
  if (!svg) return;
  const { W, H, pxPerUnit } = plateGeometry();
  const view = plateViewport();
  state.plateView = view;
  const { lonMin, lonMax, latMin, latMax, my0, my1 } = view;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);

  // 注记字号按屏幕像素换算：SVG 的 px 是用户单位，
  // 画布放大（全球视图）时固定字号会被缩成 6px 的蚂蚁字。
  // --label-k = 屏幕像素 / 用户单位，除以它才是真实屏幕像素。
  //
  // SVG 是 preserveAspectRatio="xMidYMid meet"：实际缩放取宽高两个比值的**小者**。
  // 早前只按宽度算（W / 容器宽），而容器高那条比值更小，
  // 换算出来标注落到屏幕上只有 12.987px——差 0.013px 也在 13px 下限之下。
  // 这里按 min() 反推（等价于取 max 的倒数），并留 1% 余量抵掉 H 取整误差。
  const wrapRect = $("#plateWrap")?.getBoundingClientRect();
  const labelK = wrapRect && wrapRect.width > 40 && wrapRect.height > 40
    ? Math.max(W / wrapRect.width, H / wrapRect.height) * 1.01
    : 1;
  state.plateLabelK = labelK;
  svg.style.setProperty("--label-k", labelK.toFixed(3));

  // 横向：经度在墨卡托里线性；纵向必须走 MY()，墨卡托的纵向比例随纬度变化。
  // 与拖拽定界共用 plateProject()——两套换算各自漂移过一次，
  // 拖动时框与鼠标就会对不上。
  const { x: px, y: py } = plateProject(view, W, H);
  // 空间框的经纬度：框要画在瓦片**下面**，所以这一行得先于瓦片取。
  const qb = readQuery().bbox;

  // 比例尺先算：它决定叠加注记的位置与宽度，
  // 河名注记要让开这些注记——顺序反了，避让算的就是旧位置。
  const bar = $("#plateScaleBar"), barText = $("#plateScaleText");
  let barKm = null;
  if (bar && barText) {
    const rect = svg.getBoundingClientRect();
    const scale = Math.min(rect.width / W, rect.height / H) || 1;

    // 全球视图的比例尺要挪到赤道线上。
    // 等角圆柱投影的全球图底沿落在极点之外，那里的水平比例 cos→0，
    // 画在底沿的条子读数没有意义（实测误差 97%）。
    // 挪到赤道后，条子正好落在它所描述的纬线上。
    const worldView = (lonMax - lonMin) >= 350;
    $("#plateWrap")?.classList.toggle("is-world", worldView);

    // 比例尺画在哪儿，就算哪儿的地面距离——不是地图中心的。
    // 早前按中心纬度算，可比例尺压在底沿：本地视图差 1.5%、南海差 3.8%，
    // 全球视图落点在 -88°、cos 只剩 0.03，误差 97%。
    //
    // 落点纬度必须走**墨卡托反算**：墨卡托里纵向比例随纬度变化，
    // 按纬度线性插值在低纬几乎无差（本地视图 0.03%），
    // 到高纬就偏了——70–80°N 实测偏 0.88°，比例尺误差 3.47%，超 0.8% 的预算。
    // SWOT 覆盖到 81.5°N，这是可达场景，不能留。
    const barBox = bar.parentElement?.getBoundingClientRect();
    const barLat = barBox
      ? MY_INV(my0 + (1 - (((rect.bottom - (barBox.top + barBox.height / 2)) / scale) / H)) * (my1 - my0))
      : (latMin + latMax) / 2;
    // 每个 SVG 单位对应多少公里（水平方向按 cos(lat) 收缩）
    const kmPerUnit = 111.32 * Math.cos(barLat * Math.PI / 180) * (lonMax - lonMin) / W;
    const kmPerPx = kmPerUnit / scale;
    // 取「画得下」的那一档：28–118px。
    // 早前下限靠拉伸凑（Math.max(28, px)），条子被拉长却还标着原数值，
    // 读数直接作废；这里改成从下限里挑一档真正能画出来的数值。
    const nice = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];
    let km = null, pxLen = 0;
    for (const k of nice) {
      const p = k / kmPerPx;
      if (p > 118) break;
      if (p >= 28) { km = k; pxLen = p; }
    }
    if (km === null) { km = nice[0]; pxLen = Math.abs(km / kmPerPx); }
    barKm = km;
    bar.style.width = `${pxLen.toFixed(1)}px`;
    barText.textContent = `${km} km`;
  }

  const parts = [];

  // 海面：陆地要有明度差才读得出海岸，全球视图下尤其重要
  parts.push(`<rect class="sea" x="0" y="0" width="${W}" height="${H}"/>`);

  // 经纬网
  //
  // 两处曾经各错一次，都是「看着不太对」的来源：
  // ① 经纬线必须包成真正的 <path>。早前这里把 "M x 0 L x H" 当字符串直接塞进
  //    <g class="graticule">，浏览器按文本节点处理——**一条网格线都没画出来**
  //    （实测 g.graticule path 数量 = 0，截图上地图里也没有网格）。
  // ② 网格与标注要压在底图**之上**。早前它们排在 land/lake 之前，
  //    不透明的陆地面把网格线和经纬度标注整层盖掉：本地视图里
  //    标注在 DOM 里查得到，却一个像素都看不见。
  const gratLines = [];
  const gratLabels = [];
  const gratBoxes = [];      // 标注的占位盒：河名注记要让开它们
  const axisFont = 13 * labelK;
  // 网格密度跟着视口跨度走：范围小就加密，否则一张 10° 宽的图上
  // 只有两条经线，根本没法用它去核对瓦片落在哪条经纬线上。
  const lonSpan = lonMax - lonMin, latSpan = latMax - latMin;
  const lonStep = lonSpan > 120 ? 30 : lonSpan > 40 ? 15 : lonSpan > 12 ? 5 : 2;
  const latStep = latSpan > 80 ? 30 : latSpan > 25 ? 10 : latSpan > 8 ? 5 : 2;
  // 线少时每条都标，线多时隔一条标，别让标注挤成一排。
  const lonLons = [];
  for (let lon = Math.ceil(lonMin / lonStep) * lonStep; lon <= lonMax; lon += lonStep) lonLons.push(lon);
  const lonLabelEvery = lonLons.length <= 7 ? 1 : 2;
  const lats = [];
  for (let lat = Math.ceil(latMin / latStep) * latStep; lat <= latMax; lat += latStep) lats.push(lat);
  const latLabelEvery = lats.length <= 7 ? 1 : 2;

  lonLons.forEach((lon, i) => {
    const lx = px(lon);
    gratLines.push(`M ${lx.toFixed(1)} 0 L ${lx.toFixed(1)} ${H}`);
    // 贴边的经度标注会被面板边缘切掉半个字，只留画得下的那些
    if (i % lonLabelEvery === 0 && Math.abs(lon) <= 180 && lx > 30 && lx < W - 30) {
      const txt = lon === 0 ? "0°" : `${Math.abs(lon)}°${lon > 0 ? "E" : "W"}`;
      // 经度标注排在**上沿**：底沿整条留给比例尺与投影注记，
      // 两层挤在同一条边上会互相压字（实测纵向重叠 4.2px）。
      // 基线偏移按 labelK 换算，任何投影尺度下都留得住字身；
      // 上沿留出 19px 是为了让引线能从地图顶边横穿过去。
      const ay = 19 * labelK;
      gratLabels.push(`<text class="axis-label" x="${lx.toFixed(1)}" y="${ay.toFixed(1)}" text-anchor="middle">${txt}</text>`);
      // 占位盒外扩 8 个用户单位：河名注记不该贴着坐标标注排。
      // 宽度按**实际字宽**估：等宽字体里数字/字母约 0.6em，全角约 1em。
      // 早前一律按 0.34em 估，窄了将近一倍，占位盒框不住真实文字——
      // 全球视图里「60°N」与「麦肯齐河」实测只剩 2.5px 间隙。
      const w = textWidthEm(txt) * axisFont;
      gratBoxes.push({ x0: lx - w / 2 - 8, x1: lx + w / 2 + 8, y0: ay - axisFont - 8, y1: ay + axisFont * 0.3 + 8 });
    }
  });
  lats.forEach((lat, i) => {
    const ly = py(lat);
    gratLines.push(`M 0 ${ly.toFixed(1)} L ${W} ${ly.toFixed(1)}`);
    // 纬度标注贴左沿，偏移同样按 labelK 换算，跟经度标注一套口径
    if (i % latLabelEvery === 0 && Math.abs(lat) <= 85 && ly > 14 * labelK && ly < H - 14 * labelK) {
      const txt = lat === 0 ? "0°" : `${Math.abs(lat)}°${lat > 0 ? "N" : "S"}`;
      const ax = 5 * labelK, ay = ly - 4 * labelK;
      gratLabels.push(`<text class="axis-label" x="${ax.toFixed(1)}" y="${ay.toFixed(1)}">${txt}</text>`);
      const w = textWidthEm(txt) * axisFont;
      gratBoxes.push({ x0: ax - 10, x1: ax + w + 8, y0: ay - axisFont - 8, y1: ay + axisFont * 0.3 + 8 });
    }
  });

  // ── 底图 ──
  // 雅鲁藏布江流域远离海岸，所以底图不用海岸线，改用
  // 「陆地填充 + 湖泊 + 河道中心线 + 国界」这一套水文/地理参照图层。
  const base = state.base || {};
  const toPath = (pts) => pts.map(([lon, lat]) => `${px(lon).toFixed(1)},${py(lat).toFixed(1)}`).join("L");

  // 陆地填充：多边形裁剪 + evenodd 填充规则（内环挖空）
  const landPaths = [];
  for (const f of base.land || []) {
    for (const poly of geomPolygons(f)) {
      for (const ring of poly) {
        for (const piece of splitAntimeridian(ring)) {
          const clipped = clipRect(piece, lonMin, lonMax, latMin, latMax);
          if (clipped.length < 3) continue;
          landPaths.push("M" + toPath(clipped) + "Z");
        }
      }
    }
  }
  if (landPaths.length) {
    parts.push(`<path class="land" fill-rule="evenodd" d="${landPaths.join(" ")}"/>`);
  }

  // ── 卫星影像层 ──
  //
  // 插在陆地面之上、河道与国界之下：
  // ① 影像要盖住不透明的陆地面才看得见；
  // ② 河道、国界留在影像之上，研究者才能对着河核对边界；
  // ③ 瓦片取不到时，底下那层离线矢量底图原样还在——回落是白送的。
  const basemap = plateBasemap();
  const tilePlan = basemap.url ? plateTilePlan(view, W, H, basemap, pxPerUnit) : null;
  if (tilePlan && tilePlan.tiles.length) {
    // 命中内存缓存的瓦片直接带 href + opacity:1，平移缩放时不再闪黑重刷；
    // 未命中缓存的只把地址放进 data-src，由下面的预载调度闸按并发上限派发。
    const imgs = tilePlan.tiles.map(t => {
      const hit = PLATE_TILE_CACHE.has(t.url);
      const esc = escapeHtml(t.url);
      return `<image class="plate-tile-img" x="${t.sx.toFixed(2)}" y="${t.sy.toFixed(2)}" ` +
        `width="${t.sw.toFixed(2)}" height="${t.sh.toFixed(2)}" preserveAspectRatio="none" ` +
        (hit ? `href="${esc}" style="opacity:1" data-cached="1"` : `style="opacity:0" data-src="${esc}"`) +
        `/>`;
    }).join("");
    parts.push(`<g class="plate-tiles">${imgs}</g>`);
  }

  // 湖泊：面
  const lakePaths = [];
  for (const f of base.lakes || []) {
    for (const poly of geomPolygons(f)) {
      for (const ring of poly) {
        for (const piece of splitAntimeridian(ring)) {
          const clipped = clipRect(piece, lonMin, lonMax, latMin, latMax);
          if (clipped.length < 3) continue;
          lakePaths.push("M" + toPath(clipped) + "Z");
        }
      }
    }
  }
  if (lakePaths.length) {
    parts.push(`<path class="lake" fill-rule="evenodd" d="${lakePaths.join(" ")}"/>`);
  }

  // 河道与国界：线，走 Liang–Barsky 逐段裁剪
  const lineLayer = (feats, cls) => {
    const d = [];
    for (const f of feats) {
      for (const line of geomLines(f)) {
        for (const piece of splitAntimeridian(line)) {
          for (const seg of clipPolyline(piece, lonMin, lonMax, latMin, latMax)) {
            if (seg.length < 2) continue;
            d.push("M" + toPath(seg));
          }
        }
      }
    }
    if (d.length) parts.push(`<path class="${cls}" d="${d.join(" ")}"/>`);
  };
  lineLayer(base.borders || [], "border");
  // 全球尺度下河网是一整片高密度细纹，会盖过主角——
  // 范围一大就把它压到安静层级（第五轮评审问题 5）。
  const wideView = (lonMax - lonMin) > 120;
  lineLayer(base.rivers || [], wideView ? "river is-quiet" : "river");

  // 经纬网压在底图之上、瓦片之下：网格要看得见（否则地图没有坐标参照），
  // 但不能盖住瓦片足迹——瓦片才是这块板的主角。
  if (gratLines.length) {
    parts.push(`<g class="graticule">${gratLines.map(d => `<path d="${d}"/>`).join("")}</g>`);
  }

  // 命中瓦片
  //
  // 同一个 pass 的同一块瓦片，在每个 21 天周期都会再出现一次。
  // 18 个周期叠在一起就是一块死青色，底图和河道全被盖住——
  // 所以这里按「pass × 瓦片」去重，只画足迹本身，周期维交给矩阵。
  //
  // 集合取**全量命中**而不是当前筛选结果：矩阵筛选是「看哪一格」，
  // 不是「把别的数据从图上抹掉」——抹掉之后板上只剩几块碎色，板子等于空了。
  // 该亮哪几块由焦点模型决定，不靠删元素。
  //
  // 每个矩形带上命中条数与周期列表：「这块框里到底有多少文件」
  // 是点下去之前就该知道的，不该点完了才猜。
  const tiles = [];
  const scope = scopeFpKeys();
  const seen = new Map();
  for (const g of plateGranules()) {
    if (!g.bbox || g.bbox.length !== 4) continue;
    const key = granuleFpKey(g);
    let rec = seen.get(key);
    if (!rec) {
      rec = { g, count: 0, cycles: [] };
      seen.set(key, rec);
    }
    rec.count++;
    if (g.cycle && !rec.cycles.includes(g.cycle)) rec.cycles.push(g.cycle);
  }
  for (const [key, rec] of seen) {
    const g = rec.g;
    const pass = g.pass || g.orbit;
    const tile = fpTileOf(g);
    const [w, s, e, n] = g.bbox;
    const y = py(n);
    // 瓦片足迹必须是真实几何。早前用 Math.max(2, …) 兜底，
    // 全球视图里 1° 只有 2.2 个用户单位，被撑到 2 之后反投影回去能差 0.44°——
    // 框比它该在的位置偏了一整格。细瓦片看不见由描边负责，
    // 几何不能为了好看而改。
    const th = py(s) - y;
    // 当前结果表里有没有这个框里的文件：有才可点（点了要选得出东西）
    const focusable = scope.has(key);
    const cyc = rec.cycles.sort((a, b) => a - b).join(",");
    const tip = `pass ${pass} · 瓦片 ${tile || "—"} · ${rec.count} 个文件 · 周期 ${cyc || "—"}\n${g.title || ""}`;
    const segs = w > e ? [[w, 180], [-180, e]] : [[w, e]];
    for (const [sw, se] of segs) {
      const x = px(sw);
      const tw = px(se) - x;
      if (tw <= 0) continue;
      tiles.push(
        `<rect class="tile${focusable ? " is-focusable" : ""}" x="${x.toFixed(3)}" y="${y.toFixed(3)}" width="${tw.toFixed(3)}" height="${th.toFixed(3)}" ` +
        `data-orbit="${pass}" data-tile="${tile}" data-count="${rec.count}" data-cycles="${cyc}" ` +
        `data-focusable="${focusable ? "1" : "0"}"><title>${escapeHtml(tip)}</title></rect>`
      );
    }
  }
  // 空间框画在瓦片**下面**。
  //
  // 框是一大片半透明矩形，盖在瓦片上时会把瓦片的点击整个吃掉——
  // 落在瓦片上的那一下被框接走，框开始拖动范围：
  // 「点数据框没反应」就是这么来的（早前框在上、瓦片在下）。
  // 框挪到下面，瓦片才点得到；框本身照样能拖（框内空白处仍然是框）。
  const qbSpan = qb ? (qb[0] > qb[2] ? 360 - qb[0] + qb[2] : qb[2] - qb[0]) : 0;
  if (qb && qbSpan < 350) {
    const [bw, bs, be, bn] = qb;
    const by = py(bn);
    const bth = Math.max(1, py(bs) - by);
    const segs = bw > be ? [[bw, 180], [-180, be]] : [[bw, be]];
    for (const [sw, se] of segs) {
      const bx = px(sw);
      const btw = Math.max(1, px(se) - bx);
      parts.push(
        `<rect class="bbox" x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${btw.toFixed(1)}" height="${bth.toFixed(1)}"/>`
      );
    }
  }

  parts.push(`<g class="tiles">${tiles.join("")}</g>`);

  // 经纬度标注压在瓦片之上：它承担的是「读数」，不能被瓦片的高亮吃掉。
  if (gratLabels.length) {
    parts.push(`<g class="graticule-labels">${gratLabels.join("")}</g>`);
  }

  // ── 地理注记：河名 ──
  // 瓦片云只回答「哪里有数据」，河名才回答「这是哪条河」。
  const labels = [];
  // 经纬度标注先占位：河名注记要让开它们，否则上沿的「90°E」和河名会压在一起。
  const placed = gratBoxes.slice();
  const cand = [];
  for (const f of base.rivers || []) {
    const nm = (f.properties || {}).name;
    if (!nm) continue;
    let bestLen = 0, bestPt = null, bestSeg = null;
    for (const line of geomLines(f)) {
      for (const piece of splitAntimeridian(line)) {
        for (const seg of clipPolyline(piece, lonMin, lonMax, latMin, latMax)) {
          let len = 0;
          for (let i = 1; i < seg.length; i++) {
            len += Math.hypot(px(seg[i][0]) - px(seg[i - 1][0]), py(seg[i][1]) - py(seg[i - 1][1]));
          }
          if (len > bestLen) {
            bestLen = len;
            bestPt = seg[Math.floor(seg.length / 2)];
            bestSeg = seg;
          }
        }
      }
    }
    if (bestLen > 34 && bestPt) cand.push({ nm, len: bestLen, pt: bestPt, seg: bestSeg });
  }
  cand.sort((a, b) => b.len - a.len);
  const named = new Set();
  // 先画有中文名的，再考虑英文原名。
  // Natural Earth 的河名里只有一小部分有中文写法，
  // 不这么排的话，全球视图里会混进 "Lower Tunguska" 这种英文地名。
  const ordered = [
    ...cand.filter(c => RIVER_CN[c.nm]),
    ...cand.filter(c => !RIVER_CN[c.nm]),
  ];
  // 注记按屏幕像素定大小：--label-k = 画布宽 / 用户单位宽，
  // 让 13px 的河名在任何投影尺度下都真的是 13px（全球视图下画布放大，
  // 固定字号会被缩成 6px 的蚂蚁字）。
  const riverPx = 13 * (state.plateLabelK || 1);
  // 全球视图只留一级地名：范围一大，一屏塞五个河名必然互相压叠
  const maxLabels = (lonMax - lonMin) > 120 ? 2 : 5;
  // 叠加注记（比例尺 / 中心读数 / 投影说明）是 HTML 层的，会盖住 SVG 里的河名。
  // 把它们的盒子换算到 SVG 用户单位，河名落点直接让开。
  const wrapBox = $("#plateWrap")?.getBoundingClientRect();
  const annotBoxes = wrapBox ? [...document.querySelectorAll(".plate-annot")].map(a => {
    const r = a.getBoundingClientRect();
    const s = wrapBox.width / W;   // 用户单位 → CSS 像素
    return {
      x0: (r.left - wrapBox.left) / s, x1: (r.right - wrapBox.left) / s,
      y0: (r.top - wrapBox.top) / s, y1: (r.bottom - wrapBox.top) / s,
    };
  }) : [];
  // 经纬度标注所在的上沿带：河名落点太靠上就跟它们挤在同一行，
  // 读起来像是坐标的一部分（实测「94°E 怒江」并排）。
  const axisBand = 19 * labelK + axisFont * 0.3 + 8;
  for (const c of ordered) {
    if (named.has(c.nm) || labels.length >= maxLabels) continue;
    const text = RIVER_CN[c.nm] || c.nm;
    // 落点太靠上就沿河往下挪一点，挪到刚好躲开标注带——
    // 注记仍然落在河上，只是不再跟经度标注并排。
    // 判据用文字盒**上沿**（py - riverPx），不是视觉中心：
    // 用中心判会让文字的上半截仍压在「96°E」上（实测被丢弃）。
    let pt = c.pt;
    if (c.seg && py(pt[1]) - riverPx < axisBand) {
      let best = null, bestGap = Infinity;
      for (const s of c.seg) {
        const gap = py(s[1]) - riverPx - axisBand;
        if (gap >= 0 && gap < bestGap) { bestGap = gap; best = s; }
      }
      if (best) pt = best;
    }
    const x = px(pt[0]), y = py(pt[1]);
    // 边缘让位给叠加注记（比例尺 / 中心坐标 / 投影说明）
    if (x < 70 || x > W - 150 || y < 24 || y > H - 24) continue;
    const half = text.length * riverPx * 0.56 + 4;
    const box = { x0: x - half, x1: x + half, y0: y - riverPx, y1: y + riverPx * .3 };
    if (placed.some(p => !(box.x1 < p.x0 || box.x0 > p.x1 || box.y1 < p.y0 || box.y0 > p.y1))) continue;
    // 也要让开 HTML 叠加注记（比例尺 / 中心读数 / 投影说明）
    if (annotBoxes.some(p => !(box.x1 < p.x0 || box.x0 > p.x1 || box.y1 < p.y0 || box.y0 > p.y1))) continue;
    placed.push(box);
    named.add(c.nm);
    labels.push(
      `<text class="river-label" x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="middle">${escapeHtml(text)}</text>`
    );
  }
  if (labels.length) parts.push(`<g class="river-labels">${labels.join("")}</g>`);

  // 空间框：全球范围时框线与面板边缘重合，画出来只是一条多余的边，直接省略
  const q = readQuery();
  const qSpan = q.bbox ? (q.bbox[0] > q.bbox[2] ? 360 - q.bbox[0] + q.bbox[2] : q.bbox[2] - q.bbox[0]) : 0;
  if (q.bbox && qSpan < 350) {
    const [w, s, e, n] = q.bbox;
    const y = py(n);
    const th = Math.max(1, py(s) - y);
    // 手柄留在最上层：它就那么一小块，必须永远抓得到
    const segs = w > e ? [[w, 180], [-180, e]] : [[w, e]];
    for (const [sw, se] of segs) {
      const x = px(sw);
      const tw = Math.max(1, px(se) - x);
      parts.push(
        `<rect class="bbox-handle" x="${(x + tw / 2 - 2.5).toFixed(1)}" y="${(y + th / 2 - 2.5).toFixed(1)}" width="5" height="5" rx="1"/>`
      );
    }
  }

  svg.innerHTML = parts.join("");

  // 重绘后焦点要重新落一次：innerHTML 一换，
  // 之前点亮的瓦片就退回常态了（平移一次，高亮就没了）。
  // 这里只刷高亮类，不画引线——引线要量几何，放到 applyPlateFocus 里。
  paintPlateFocus();

  // ── 栅格底图：并发预载 + 缓存 + 超时重试 + 离线回落 ──
  cancelPlateTiles();
  const gen = ++state.plateTileGen;
  const stale = () => gen !== state.plateTileGen;
  svg.classList.remove("has-raster", "is-map-raster", "is-light-raster");
  const setPlateLoading = (text) => {
    const el = $("#plateLoading");
    if (!el) return;
    el.textContent = text || "";
    el.hidden = !text;
  };
  const syncRasterClasses = (loadedCount) => {
    const on = loadedCount > 0 && basemap.kind !== "vector";
    svg.classList.toggle("has-raster", on);
    svg.classList.toggle("is-map-raster", on && basemap.kind === "map");
    svg.classList.toggle("is-light-raster", on && basemap.tone === "light");
  };

  const tileGroup = svg.querySelector(".plate-tiles");
  if (tileGroup) {
    const imgs = [...tileGroup.querySelectorAll("image")];
    const uncached = imgs.filter(im => !im.dataset.cached);
    const total = imgs.length;
    let ok = imgs.length - uncached.length;
    let bad = 0;
    syncRasterClasses(ok);

    const activeLoaders = new Set();
    const activeTimers = new Set();
    let aborted = false;
    plateTileAbort = () => {
      aborted = true;
      for (const timer of activeTimers) clearTimeout(timer);
      activeTimers.clear();
      for (const loader of activeLoaders) {
        loader.onload = null;
        loader.onerror = null;
        loader.src = "";
      }
      activeLoaders.clear();
    };

    const report = () => {
      if (aborted || stale()) return;
      syncRasterClasses(ok);
      if (bad === total) {
        setPlateLoading("");
        setPlateFoot(`${basemap.label} 不可用（超时或被网络拦截）· 已回落离线矢量底图`, basemap.credit, true);
        return;
      }
      if (ok + bad < total) {
        const msg = `${basemap.label} 加载中 · ${ok}/${total} 块`;
        setPlateLoading(msg);
        setPlateFoot(msg, basemap.credit, false);
        return;
      }
      setPlateLoading("");
      setPlateFoot(
        bad ? `${basemap.label} · 已就位 ${ok}/${total} 块（${bad} 块未取回）`
            : `${basemap.label} · ${total} 块已就位`,
        basemap.credit, !!bad
      );
    };

    if (!uncached.length) {
      report();
    } else {
      let inflight = 0;
      const setInflight = (n) => { inflight = Math.max(0, n); state.plateTileInflight = inflight; };
      setInflight(0);
      const queue = [];
      const pump = () => {
        if (aborted || stale()) return;
        while (inflight < PLATE_TILE_MAX_INFLIGHT && queue.length) {
          const job = queue.shift();
          job.start();
        }
      };

      uncached.forEach(im => {
        const orig = im.getAttribute("data-src") || "";
        let attempt = 0;
        let done = false;
        const loadUrl = (url) => {
          if (done || aborted || stale()) return;
          setInflight(inflight + 1);
          const loader = new Image();
          loader.referrerPolicy = "no-referrer";
          activeLoaders.add(loader);
          let settled = false;
          const finishAttempt = () => {
            if (settled) return false;
            settled = true;
            clearTimeout(timer);
            activeTimers.delete(timer);
            activeLoaders.delete(loader);
            loader.onload = null;
            loader.onerror = null;
            setInflight(inflight - 1);
            return true;
          };
          const handleFail = () => {
            if (!finishAttempt() || done || aborted || stale()) return;
            if (attempt < 1 && orig) {
              attempt++;
              const sep = orig.includes("?") ? "&" : "?";
              const retryTimer = setTimeout(() => {
                activeTimers.delete(retryTimer);
                if (done || aborted || stale()) return;
                queue.push({ start: () => loadUrl(`${orig}${sep}retry=${attempt}`) });
                pump();
              }, 700);
              activeTimers.add(retryTimer);
              pump();
              return;
            }
            done = true;
            bad++;
            report();
            pump();
          };
          const timer = setTimeout(() => {
            loader.src = "";
            handleFail();
          }, PLATE_TILE_TIMEOUT_MS);
          activeTimers.add(timer);

          loader.onload = () => {
            if (!finishAttempt() || done || aborted || stale()) return;
            done = true;
            rememberPlateTile(orig);
            im.setAttribute("href", url);
            im.style.opacity = "1";
            ok++;
            report();
            pump();
          };
          loader.onerror = handleFail;
          loader.src = url;
        };

        if (!orig) {
          bad++;
        } else {
          queue.push({ start: () => loadUrl(orig) });
        }
      });
      pump();
      report();
    }
  } else {
    setPlateLoading("");
  }

  // ── 叠加注记：比例尺 / 视口中心 / 投影说明 ──
  // 用 HTML 叠加而不是画进 SVG，这样注记不随地图缩放变形，文字始终清晰。
  const latC = (latMin + latMax) / 2;
  const lonC = (lonMin + lonMax) / 2;
  const center = $("#plateCenter");
  if (center) {
    center.textContent = `${fmtLon(lonC)} · ${fmtLat(latC)}`;
  }
  const proj = $("#plateProj");
  if (proj) {
    // 只说投影方式：中心纬度已经写在右下角「93.75°E · 29.00°N」里，
    // 再写一遍「中心纬 29.0°N」是同一件事说两遍
    proj.textContent = "Web 墨卡托";
  }

  // 比例尺已在本函数开头算完（位置与宽度都要先定下来，
  // 河名注记要按它最终的位置来避让）。

  const hasResults = !!(state.results && (state.results.granules || []).length);
  const hasBbox = !!q.bbox;
  // 「全球视图」看的是**相机**不是查询范围：用户点「显示全球」之后，
  // 范围仍是雅鲁藏布江，但画面已经是全球。
  // 早前按 bbox 判(global)，点完按钮比例尺还按本地视图摆在底沿——
  // 而全球视图的底沿落在极区，那里的水平比例 cos→0，读数误差达 97%。
  // 判据与上面 is-world 的那条保持同一口径。
  const camIsWorld = (view.lonMax - view.lonMin) >= 350;
  const emptyVisible = !(hasResults || hasBbox);
  $("#plateEmpty").hidden = !emptyVisible;
  // 空状态下把覆盖板注记收起来：没有空间范围时图就是全球底图，
  // 比例尺读数没有意义，而且它正好横在居中的空态文案上（实测压字）。
  $("#plateWrap")?.classList.toggle("is-empty", emptyVisible);
  // 状态行：矢量图层说覆盖板在显示什么；自定义未填模板时给出输入指引；瓦片图层的状态由回调写。
  if (!tileGroup) {
    if (state.plateBase === "custom") {
      setPlateFoot("请输入含 {z} {x} {y} 占位的 http(s) 瓦片模板", basemap.credit, false);
    } else {
      updatePlateStatus();
    }
  }
}

/**
 * 覆盖板状态行：显示什么 + 当前焦点在哪。
 *
 * 焦点必须写进状态行：高亮是一大片色块，
 * 「亮的是哪一格」只靠颜色是读不出来的。
 */
function updatePlateStatus() {
  // 卫星图层的状态由瓦片加载回调写（它报的是取图进度），这里不抢
  if (!$("#plate") || $("#plate .plate-tiles")) return;
  const q = readQuery();
  const view = state.plateView || plateViewport();
  const basemap = plateBasemap();
  const hasResults = !!(state.results && (state.results.granules || []).length);
  const hasBbox = !!q.bbox;
  // 「全球视图」看的是**相机**不是查询范围：用户点「显示全球」之后，
  // 范围仍是雅鲁藏布江，但画面已经是全球。
  const camIsWorld = (view.lonMax - view.lonMin) >= 350;
  /* 状态行也是「当前能做什么」的提示位：
     覆盖板现在是可交互的地图（平移 / 缩放 / 框选），
     模式不同，能做的事也不同，提示语要跟着变。 */
  const hint = state.plateMode === "draw"
    ? "框选范围：拖出矩形即新范围"
    : (hasBbox
      ? "拖动平移 · 滚轮缩放 · 拖框移范围"
      : "先选数据集与空间范围，再执行检索");
  const hits = hasResults ? `${fmtNum(state.results.granules.length)} 条命中` : "";
  const note = plateFocusNote();
  setPlateFoot(
    // 框选时提示语最要紧：它告诉用户「这一拖是画框，不是平移」。
    state.plateMode === "draw"
      ? (hits ? `${hits} · ${hint}` : hint)
      : (hasResults
        ? `${hits} · 覆盖板显示瓦片足迹${note ? " · " + note : ""}`
        : (camIsWorld ? `全球视图 · ${hint}` : hint)),
    basemap.credit, false
  );
}

/** 焦点说明：高亮的是哪一簇、挑中的是哪几块。 */
function plateFocusNote() {
  const f = focusKeys(null);
  const picks = pickKeys();
  const notes = [];
  if (f.keys && f.keys.size) {
    if (f.why === "cell" && state.cellFilter) {
      notes.push(`高亮 ${formatFilterLabel(state.cellFilter, false)} 的 ${f.keys.size} 块瓦片`);
    } else {
      notes.push(`高亮 ${f.keys.size} 块瓦片`);
    }
  }
  if (picks.size) {
    notes.push(`已选 ${state.selected.size} 个文件 · 强调 ${picks.size} 块瓦片`);
  }
  return notes.join(" · ");
}

/**
 * 覆盖板页脚：左边一行状态，右边一行归属声明。
 * 归属声明是瓦片服务的使用条件，必须一直挂在图上。
 */
function setPlateFoot(status, credit, warn) {
  const s = $("#plateMeta");
  if (s) {
    s.textContent = status;
    s.classList.toggle("is-warn", !!warn);
  }
  const c = $("#plateCredit");
  if (c) c.textContent = credit || "";
  const foot = $(".plate-foot");
  if (foot) {
    foot.hidden = (state.plateBase || "vector") === "vector" && !warn;
  }
}

// ─────────────────────────── 结果表 ───────────────────────────

// 记录当前结果表对应的筛选源，用于判断「换源了没有」——只有换源才播淡入，
// 勾选、全选这类同源刷新不该让整张表闪一下。
let resultsSourceKey = null;

/**
 * 文件名的结构（PO.DAAC 的 granule 标题）：
 *
 *   SWOT_L2_HR_PIXC_<周期>_<pass>_<瓦片>_<起>_<止>_PID0_01.nc
 *
 * 除末尾的 PID 外，每一段都已经有自己的列：
 * 周期在「周期」列、pass 在「pass」列、瓦片在「区域」列、
 * 起止时间在「起始时间」列。PID0_01 在同一批结果里是常量。
 *
 * 所以结果表不再摆「文件」列——那一列只能重复同一串前缀，
 * 再把真正区分彼此的尾巴截掉。完整文件名留在整行的 title 里，
 * 下载队列里也照常显示全名。
 */

// 列排序：体积 / 起始时间 / 周期
const SORTERS = {
  start: (a, b) => String(a.start || "").localeCompare(String(b.start || "")),
  cycle: (a, b) => (a.cycle || 0) - (b.cycle || 0),
  size: (a, b) => (a.size_mb || 0) - (b.size_mb || 0),
};

function sortedGranules() {
  const rows = visibleGranules().slice();
  const cmp = SORTERS[state.sort.key] || SORTERS.start;
  const sign = state.sort.dir === "desc" ? -1 : 1;
  rows.sort((a, b) => cmp(a, b) * sign);
  return rows;
}

function updateSortIndicators() {
  $$("#resultsTable th.sortable").forEach(th => {
    const on = th.dataset.sort === state.sort.key;
    th.classList.toggle("is-sorted", on);
    th.classList.toggle("is-desc", on && state.sort.dir === "desc");
  });
}

/* ─────────────────── 筛选条 · 足迹选择 · 焦点回执 ─────────────────── */

/**
 * 筛选条：说清「现在看的是子集」，并给一个出口。
 *
 * 只写「6 条」而不写「共 652 条」，用户没法判断 6 是全部还是子集；
 * 更糟的是左下命中统计还写着 652，两个数打架，谁也不敢信。
 *
 * 筛选条同时给「显示全部」——早前唯一的出口是「再点一次同一格」，
 * 那个约定既没有视觉提示，也和「再点一次 = 取消」这种隐性习惯绑死。
 */
function updateFilterBar() {
  const bar = $("#resultsFilter");
  if (!bar) return;
  const note = $("#filterNote");
  const clear = $("#matrixClear");
  const total = (state.results?.granules || []).length;
  const shown = visibleGranules().length;
  const f = state.cellFilter;
  // 矩阵卡头也留一个出口：点格子的地方必须能取消，
  // 否则用户得把眼睛移到「命中文件」卡里去找那个按钮。
  if (clear) clear.hidden = !f;
  if (!f || !total) {
    bar.hidden = true;
    if (note) note.textContent = "";
    return;
  }
  bar.hidden = false;
  if (note) {
    note.innerHTML =
      `已筛选：${formatFilterLabel(f, true)} · ` +
      `${fmtNum(shown)} 条 / 共 ${fmtNum(total)} 条`;
  }
}

/** 回到全量：清掉矩阵格 / 行 / 列的筛选，矩阵 / 结果表 / 覆盖板三处一起复位。 */
function clearCellFilter() {
  if (!state.cellFilter) return;
  state.cellFilter = null;
  syncMatrixFilterUI();
  renderResults();
  renderPlate();
  applyPlateFocus();
  renderHitsCard();
  updateFilterBar();
}

/**
 * 点覆盖板上的一块瓦片足迹 → 选中对应的命中文件。
 *
 * 「对应」的口径：同一块足迹（pass × 瓦片）下的全部文件。
 * 足迹跨周期合并（周期维归矩阵），所以这里选的是**当前结果表范围内**
 * 落在同一块足迹里的所有行——点一块框，勾上它名下的一批文件。
 */
function selectFootprint(rect) {
  if (!rect) return;
  const orbit = rect.dataset.orbit;
  const tile = rect.dataset.tile || "";
  const key = fpKey(orbit, tile);
  const rows = visibleGranules().filter(g => granuleFpKey(g) === key);
  if (!rows.length) return;
  for (const g of rows) state.selected.add(g.granule_ur);
  renderResults();
  applyPlateFocus();
  scrollToSelectedRow(rows[0].granule_ur);
}

/** 把命中的行滚进视野并闪一下：点完框必须看得见「选中了什么」。 */
function scrollToSelectedRow(ur) {
  const tr = $(`#resultsBody tr[data-ur="${CSS.escape(ur)}"]`);
  if (!tr) return;
  tr.scrollIntoView({ block: "nearest" });
  tr.classList.remove("is-flash");
  void tr.offsetWidth;
  tr.classList.add("is-flash");
  setTimeout(() => tr.classList.remove("is-flash"), 900);
}

function renderResults() {
  const body = $("#resultsBody");
  const empty = $("#resultsEmpty");
  const meta = $("#resultsMeta");
  const rows = sortedGranules();
  const sourceKey = state.cellFilter
    ? `${state.cellFilter.orbit ?? "*"}|${state.cellFilter.cycle ?? "*"}`
    : "all";

  if (!rows.length) {
    body.innerHTML = "";
    body.classList.remove("is-swapping");
    resultsSourceKey = sourceKey;
    state.resultsCap = 600;
    const more = $("#resultsMore");
    if (more) more.hidden = true;
    empty.hidden = false;
    $("#resultsEmptyText").textContent = state.results
      ? (state.cellFilter ? `${formatFilterLabel(state.cellFilter, false)} 没有文件` : "没有命中数据")
      : "还没有检索结果";
    setMeta(meta, "—");
    updateQueueButton();
    updateFilterBar();
    return;
  }
  empty.hidden = true;

  if (sourceKey !== resultsSourceKey) state.resultsCap = 600;
  const shown = rows.slice(0, state.resultsCap);

  // 换源做成一个看得见的物理动作：旧行先沉下去淡出，
  // 新行再从矩阵那一侧（左侧）推入。原先只是整体淡入 220ms，
  // 实拍里 260ms 后画面已经完全静止，用户察觉不到「表换了源」。
  const changed = sourceKey !== resultsSourceKey && body.children.length > 0;
  const paint = () => {
    body.innerHTML = shown.map(g => {
      const checked = state.selected.has(g.granule_ur);
      // 文件名整条留在行上：SWOT 的文件名是
      // <产品>_<周期>_<pass>_<瓦片>_<起>_<止>_PID0_01.nc，
      // 除 PID 外每一段都已经有自己的列（周期 / pass / 区域 / 起始时间），
      // 再摆一列只会把同一串前缀重复一遍，然后把区分度截掉。
      return `<tr class="${checked ? "is-selected" : ""}" data-ur="${escapeHtml(g.granule_ur)}" title="${escapeHtml(g.title)}">
      <td class="col-check"><input type="checkbox" ${checked ? "checked" : ""} aria-label="选择文件"></td>
      <td class="col-orbit mono-cell">${escapeHtml(g.pass || g.orbit || "—")}</td>
      <td class="col-tile mono-cell">${escapeHtml(g.tile || g.region || g.subtype || "—")}</td>
      <td class="col-time mono-cell"><span class="cell-time"><span>${escapeHtml(fmtDate(g.start))}</span> <span>${escapeHtml(fmtClock(g.start))}</span></span></td>
      <td class="col-cycle mono-cell">${g.cycle || "—"}</td>
      <td class="col-size mono-cell">${sizeHtml(g.size_mb)}</td>
    </tr>`;
    }).join("");

    const totalMb = rows.reduce((s, g) => s + (g.size_mb || 0), 0);
    const capped = rows.length > shown.length;
    // 卡头只放条数：体量在左下「命中统计」卡里，避免和按钮挤在一起被截断。
    // 筛选态必须把「当前几条 / 一共几条」一起写出来——
    // 只写「6 条」，用户没法判断 6 是全部还是子集。
    const totalAll = (state.results?.granules || []).length;
    const filtered = rows.length !== totalAll;
    setMeta(meta, filtered
      ? `${fmtNum(rows.length)} 条 / 共 ${fmtNum(totalAll)} 条`
      : `${fmtNum(rows.length)} 条`);
    if (meta) {
      meta.title = `${fmtSize(totalMb)}` + (capped
        ? `；表格显示前 ${shown.length} 条（共 ${fmtNum(rows.length)} 条），矩阵按完整命中集统计`
        : (filtered ? `；当前按矩阵格筛选，全量 ${fmtNum(totalAll)} 条` : ""));
    }

    $$("#resultsBody input[type=checkbox]").forEach(cb => {
      cb.addEventListener("change", () => {
        const tr = cb.closest("tr");
        const ur = tr.dataset.ur;
        if (cb.checked) state.selected.add(ur); else state.selected.delete(ur);
        tr.classList.toggle("is-selected", cb.checked);
        updateQueueButton();
        // 选中态要广播给覆盖板：勾一行，图上那块框就得亮起来
        applyPlateFocus();
      });
    });
    // 整行也能点：用户看的是「这一行」，不是「这一行左边那个小方块」。
    // 复选框与按钮自己处理点击，冒泡上来的这一下不能再改一次选中，
    // 否则点复选框等于「加一次减一次」，永远选不上。
    $$("#resultsBody tr").forEach(tr => {
      tr.addEventListener("click", (ev) => {
        if (ev.target.closest("input, button, a")) return;
        const ur = tr.dataset.ur;
        const on = !state.selected.has(ur);
        if (on) state.selected.add(ur); else state.selected.delete(ur);
        const cb = tr.querySelector("input[type=checkbox]");
        if (cb) cb.checked = on;
        tr.classList.toggle("is-selected", on);
        updateQueueButton();
        applyPlateFocus();
      });
    });

    updateQueueButton();
    updateFilterBar();
    const more = $("#resultsMore"), moreBtn = $("#loadMoreResults"), moreNote = $("#resultsMoreNote");
    if (more) {
      if (capped) {
        const nextBatch = Math.min(600, rows.length - shown.length);
        if (moreBtn) moreBtn.textContent = `再显示 ${nextBatch} 条`;
        if (moreNote) moreNote.textContent = `已显示 ${fmtNum(shown.length)} / 共 ${fmtNum(rows.length)} 条`;
        more.hidden = false;
      } else {
        more.hidden = true;
      }
    }
  };

  if (changed) {
    resultsSourceKey = sourceKey;
    body.classList.remove("is-entering", "is-swapping");
    body.classList.add("is-leaving");
    // 旧行淡出 120ms，新行在 60ms 就接上：
    // 原来的 150ms 空档会让整张表在换源的那一瞬空掉（动效序列 +90ms 帧可见）。
    setTimeout(() => {
      body.classList.remove("is-leaving");
      paint();
      // 强制回流后再加上入场类，保证同一格连点也有一帧动画
      void body.offsetWidth;
      body.classList.add("is-entering");
      setTimeout(() => body.classList.remove("is-entering"), 520);
    }, 60);
    return;
  }

  resultsSourceKey = sourceKey;
  paint();
}

/** 写入计数并给一次短促高亮：换源时表头数字也要参与动效。 */
function setMeta(el, text) {
  if (!el) return;
  if (el.textContent === text) return;
  el.textContent = text;
  el.classList.remove("is-updated");
  void el.offsetWidth;
  el.classList.add("is-updated");
}

function updateQueueButton() {
  const btn = $("#queueSelected");
  const n = state.selected.size;
  btn.disabled = n === 0;
  btn.querySelector("span").textContent = n ? `加入队列 (${n})` : "加入队列";

  const rows = visibleGranules();
  let checkedVisible = 0;
  for (const g of rows) {
    if (state.selected.has(g.granule_ur)) checkedVisible++;
  }
  const all = rows.length > 0 && checkedVisible === rows.length;
  const checkAll = $("#checkAll");
  if (checkAll) {
    checkAll.disabled = rows.length === 0;
    checkAll.checked = all;
    checkAll.indeterminate = checkedVisible > 0 && !all;
  }
  const selectAll = $("#selectAll");
  if (selectAll) {
    selectAll.disabled = rows.length === 0;
    selectAll.textContent = all ? "取消全选" : "全选";
  }
  syncMatrixSelection();
}

async function enqueueSelected() {
  const res = state.results;
  if (!res || !state.selected.size) return;
  const chosen = (res.granules || []).filter(g => state.selected.has(g.granule_ur));
  if (!chosen.length) return;
  const total = chosen.reduce((s, g) => s + (g.size_mb || 0), 0);
  const backend = res.provider === "aviso" ? "aviso" : "earthaccess";
  try {
    const r = await api("/api/download", {
      method: "POST",
      body: { granules: chosen, collection: res.resolved_collection || res.collection, backend },
    });
    /* 去重是后端的决定（M29）：同一文件已在队列或已下完时不会重复排。
       界面必须说清楚「跳过了几个」——写成「已加入 N 个」而实际是 0 个，
       用户会以为点了没反应。 */
    const skipped = r.skipped || 0;
    const queuedMb = typeof r.queued_mb === "number" ? r.queued_mb : total;
    if (!r.count) {
      toast(`这些文件已在队列或已下载，无需重复加入${skipped ? `（跳过 ${skipped} 个）` : ""}`, "is-ok");
    } else {
      toast(`已加入队列：${r.count} 个文件 · 约 ${fmtSize(queuedMb)}${skipped ? ` · 跳过 ${skipped} 个已存在` : ""}`, "is-ok");
    }
    openDrawer();
    refreshQueue();
  } catch (e) {
    toast(`加入队列失败：${e.message}`, "is-error");
  }
}

// ─────────────────────────── 队列 ───────────────────────────

async function refreshQueue() {
  try {
    const q = await api("/api/queue");
    state.queue = q;
    renderQueue();
    renderDrawer();
    const badge = $("#queueBadge");
    /* 徽标跟卡片里的「N 个任务」必须是同一个口径。
       早前徽标显示的是「进行中数，没有进行中才回退到总数」——
       同一个队列在同一屏上出现两个数（徽标 64 / 卡片 190），
       而且加任务时徽标反而变小，看着像任务被弄丢了。 */
    if (q.total) { badge.hidden = false; badge.textContent = String(q.total); }
    else {
      /* 队列空了：徽标要**藏起来**，而且不能留着上一轮的数字。
         M26：原来只设 hidden、没清 textContent，一旦有别处的样式把
         [hidden] 压住，界面就会一直挂着旧数字（实测清空后仍显示「1」）。 */
      badge.hidden = true;
      badge.textContent = "";
    }
    $("#queueMeta").textContent = q.total
      ? `${q.total} 个任务 · 已下载 ${fmtSize(q.done_mb)} / 预计 ${fmtSize(q.total_mb)}`
      : "队列为空";
  } catch (e) {
    console.warn(e);
  }
}

function statusLabel(s) {
  return { queued: "排队中", running: "下载中", paused: "已暂停", done: "已完成", error: "失败", cancelled: "已取消" }[s] || s;
}

/** 实时网速（M29）：只有真正在下载且已经量到速度时才显示。 */
function speedText(t) {
  return t.status === "running" && t.speed_mbps > 0
    ? ` · ${t.speed_mbps.toFixed(1)} MB/s`
    : "";
}

/** 同步下载队列的勾选状态（#queueCheckAll、清空/删除所选、暂停/继续所选）。 */
function syncQueueSelectionUI() {
  const tasks = state.queue.tasks || [];
  const clearBtn = $("#clearQueue"), pauseBtn = $("#pauseQueue"), resumeBtn = $("#resumeQueue");
  const checkAll = $("#queueCheckAll");
  const validIds = new Set(tasks.map(t => t.id));
  for (const id of [...state.queueSelected]) {
    if (!validIds.has(id)) state.queueSelected.delete(id);
  }
  const selCount = state.queueSelected.size;
  if (checkAll) {
    checkAll.disabled = tasks.length === 0;
    checkAll.checked = tasks.length > 0 && selCount === tasks.length;
    checkAll.indeterminate = selCount > 0 && selCount < tasks.length;
  }
  if (clearBtn) {
    clearBtn.disabled = tasks.length === 0;
    clearBtn.textContent = selCount > 0 ? `删除所选 (${selCount})` : "清空队列";
  }
  const pendingAll = tasks.filter(t => t.status === "queued" || t.status === "running").length;
  const pausedAll = tasks.filter(t => t.status === "paused").length;
  const selTasks = selCount > 0 ? tasks.filter(t => state.queueSelected.has(t.id)) : [];
  const selPending = selTasks.filter(t => t.status === "queued" || t.status === "running").length;
  const selPaused = selTasks.filter(t => t.status === "paused").length;

  if (pauseBtn) {
    if (selCount > 0 && selPending > 0) {
      pauseBtn.textContent = `暂停所选 (${selPending})`;
      pauseBtn.disabled = false;
      pauseBtn.dataset.scope = "selected";
    } else {
      pauseBtn.textContent = "全部暂停";
      pauseBtn.disabled = pendingAll === 0;
      pauseBtn.dataset.scope = "all";
    }
  }
  if (resumeBtn) {
    if (selCount > 0 && selPaused > 0) {
      resumeBtn.textContent = `继续所选 (${selPaused})`;
      resumeBtn.disabled = false;
      resumeBtn.dataset.scope = "selected";
    } else {
      resumeBtn.textContent = "全部继续";
      resumeBtn.disabled = pausedAll === 0;
      resumeBtn.dataset.scope = "all";
    }
  }
}

function renderQueue() {
  const body = $("#queueBody");
  const empty = $("#queueEmpty");
  const table = $("#queueTable");
  const card = $("#queueCard");
  const tasks = state.queue.tasks || [];

  if (!tasks.length) {
    state.queueSelected.clear();
    body.innerHTML = "";
    if (table) table.hidden = true;
    empty.hidden = false;
    // 空队列时面板按内容收高：一块 99% 空的桌板不如没有桌板
    card?.classList.add("is-empty");
    syncQueueSelectionUI();
    return;
  }
  if (table) table.hidden = false;
  empty.hidden = true;
  card?.classList.remove("is-empty");

  const taskIds = new Set(tasks.map(t => t.id));
  for (const id of [...state.queueSelected]) {
    if (!taskIds.has(id)) state.queueSelected.delete(id);
  }

  body.innerHTML = tasks.map(t => {
    const checked = state.queueSelected.has(t.id);
    const avTag = t.backend === "aviso" ? `<span class="backend-tag">AVISO</span>` : "";
    return `
    <tr class="${checked ? "is-selected" : ""}" data-id="${t.id}">
      <td class="col-check"><input type="checkbox" class="queue-cb" data-id="${t.id}" ${checked ? "checked" : ""} aria-label="选择任务"></td>
      <td class="col-file"><span class="cell-file" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</span></td>
      <td class="col-status"><span class="status-pill is-${t.status}">${statusLabel(t.status)}</span>
        ${t.status === "running" ? (t.pause_requested
          ? `<button class="row-btn" disabled title="正在停下，等当前分块写完">暂停中…</button>`
          : `<button class="row-btn" data-act="pause" data-id="${t.id}" title="暂停下载（已下载的部分会保留，可随时继续）">暂停</button>`) : ""}
        ${t.status === "paused" ? `<button class="row-btn" data-act="resume" data-id="${t.id}" title="从已下载的位置继续（断点续传）">继续</button>` : ""}
        ${t.status === "queued" ? `<button class="row-btn" data-act="pause" data-id="${t.id}" title="暂停此任务（还没开始下载，可随时继续）">暂停</button>` : ""}
        ${t.status === "error" || t.status === "cancelled" ? `<button class="row-btn" data-act="retry" data-id="${t.id}" title="按原参数重新入队（已存在且确实是完整的文件自动跳过）">重试</button>` : ""}
        ${t.status === "done" ? `<button class="row-btn" data-act="reveal" data-id="${t.id}" title="打开所在目录并定位到该文件">查看文件</button>` : ""}
        <button class="row-btn row-btn-del" data-act="delete" data-id="${t.id}" title="从队列中删除此条目（未完成的任务会顺带清掉半截文件；已完成的文件不动）" aria-label="删除此条目"><svg class="ico"><use href="#i-trash"/></svg></button>
        ${t.message && t.status === "error" ? `<div class="cell-sub">${escapeHtml(t.message)}</div>` : ""}</td>
      <td class="col-size mono-cell">${sizeHtml(t.size_mb)}</td>
      <td class="col-prog">
        <div class="progress ${t.status === "running" && !t.received_mb ? "is-indeterminate" : ""}">
          <i style="width:${Math.round((t.status === "done" ? 1 : t.progress) * 100)}%"></i>
        </div>
        <div class="cell-sub">${escapeHtml((t.message || "") + speedText(t))}${avTag}</div>
      </td>
    </tr>`;
  }).join("");
  syncQueueSelectionUI();
}

function renderDrawer() {
  const body = $("#drawerBody");
  const tasks = state.queue.tasks;
  if (!tasks.length) {
    body.innerHTML = `<p class="field-hint" style="padding:14px">暂无下载任务。</p>`;
    return;
  }
  body.innerHTML = tasks.map(t => `
    <div class="dl-item ${t.status === "done" ? "is-done" : ""} ${t.status === "error" ? "is-error" : ""}">
      <span class="dl-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</span>
      <div class="progress ${t.status === "running" && !t.received_mb ? "is-indeterminate" : ""}">
        <i style="width:${Math.round((t.status === "done" ? 1 : t.progress) * 100)}%"></i>
      </div>
      <div class="dl-meta"><span>${t.backend === "aviso" ? "AVISO+ · " : ""}${statusLabel(t.status)}${speedText(t)}</span><span>${fmtSize(t.size_mb)}</span></div>
    </div>`).join("");
}

function openDrawer() { $("#drawer").classList.add("is-open"); $("#drawer").setAttribute("aria-hidden", "false"); }
function closeDrawer() { $("#drawer").classList.remove("is-open"); $("#drawer").setAttribute("aria-hidden", "true"); }

// ─────────────────────────── 目录视图 ───────────────────────────

/**
 * 目录表「说明」列。
 * 自动发现的集合只有 CMR 的英文标题，直接摆出来整列就变成英文墙；
 * 遗留版本另有一条中文备注（何时冻结、现行版本是谁），比英文标题有用得多。
 */
function catalogDesc(c) {
  const s = (c.summary || "").trim();
  if (s && !/^[A-Za-z]/.test(s)) return s;
  const note = (c.note || "").trim();
  if (note) return note;
  const best = (c.best_for || "").trim();
  if (best) return `适用于${best}`;
  return "—";
}

/**
 * 目录页的摘要条：这批集合由什么构成。
 *
 * 目录视图只有一张通栏表格，读者看不出「112 个集合该怎么选」。
 * 摘要条把格式分布、现行/遗留、可检索比例直接讲清楚，
 * 也给这一屏一个收尾，而不是把内容全塞进表格里就结束。
 */
function renderCatalogSummary(items) {
  const el = $("#catalogSummary");
  if (!el) return;
  const byFmt = new Map();
  let legacy = 0;
  let avisoCnt = 0;
  let podaacCnt = 0;
  for (const c of items) {
    const f = (c.fmt || "未标注");
    byFmt.set(f, (byFmt.get(f) || 0) + 1);
    if (c.status === "遗留") legacy++;
    if (c.provider === "aviso") avisoCnt++;
    else podaacCnt++;
  }
  const fmts = [...byFmt.entries()].sort((a, b) => b[1] - a[1]);
  const parts = [];
  if (state.avisoEnabled && state.catalogProvider === "all" && avisoCnt > 0) {
    parts.push(`<span class="cs-item">PO.DAAC <b>${podaacCnt}</b></span>`);
    parts.push(`<span class="cs-item">AVISO+ <b>${avisoCnt}</b></span>`);
  }
  if (legacy) parts.push(`<span class="cs-item"><b>${legacy}</b> 个遗留版本</span>`);
  for (const [f, n] of fmts.slice(0, 4)) {
    parts.push(`<span class="cs-item">${escapeHtml(f)} <b>${n}</b></span>`);
  }
  el.innerHTML = parts.join("");
  el.hidden = !items.length;
}

function renderCatalogTable() {
  const body = $("#catalogBody");
  const q = ($("#catalogSearch").value || "").trim().toLowerCase();
  const showLegacy = $("#showLegacy").checked;
  const provFilter = state.avisoEnabled ? (state.catalogProvider || "all") : "podaac";

  const titleEl = $("#catalogCardTitle");
  if (titleEl) {
    titleEl.textContent = provFilter === "aviso"
      ? "AVISO+ 海洋 L3 产品目录"
      : (state.avisoEnabled && provFilter === "all" ? "SWOT 数据集目录" : "PO.DAAC 数据集目录");
  }

  let baseItems = [];
  if (provFilter === "aviso") {
    baseItems = [...state.avisoProducts];
  } else if (provFilter === "all" && state.avisoEnabled) {
    baseItems = [...state.collections, ...state.avisoProducts];
  } else {
    baseItems = [...state.collections];
  }

  let items = baseItems;
  if (!showLegacy) items = items.filter(c => c.status !== "遗留");
  if (q) {
    items = items.filter(c =>
      c.short_name.toLowerCase().includes(q) ||
      (c.name_cn || "").toLowerCase().includes(q) ||
      (c.doi || "").toLowerCase().includes(q) ||
      (c.summary || "").toLowerCase().includes(q) ||
      (c.best_for || "").toLowerCase().includes(q)
    );
  }

  $("#catalogMeta").textContent = `${items.length} / ${baseItems.length} 个集合`;
  renderCatalogSummary(items);
  if (!items.length) {
    body.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--text-3);padding:26px">没有匹配的集合</td></tr>`;
    return;
  }

  body.innerHTML = items.map(c => {
    const isAviso = c.provider === "aviso";
    const nameTip = c.doi ? `${c.short_name}\nDOI: ${c.doi}` : c.short_name;
    const ext = isAviso && c.doi
      ? `<a class="link-act link-ext" href="https://doi.org/${escapeHtml(c.doi)}" target="_blank" rel="noopener noreferrer" title="打开 AVISO+ DOI: ${escapeHtml(c.doi)}">DOI ↗</a>`
      : (c.landing_page
        ? `<a class="link-act link-ext" href="${escapeHtml(c.landing_page)}" target="_blank" rel="noopener noreferrer" title="打开 NASA PO.DAAC 官方数据集主页${c.doi ? `（DOI: ${escapeHtml(c.doi)}）` : ""}">官网 ↗</a>`
        : "");
    const lvlTag = c.level && c.level !== "L2"
      ? `<span class="lvl-tag is-${c.level.toLowerCase()}">${escapeHtml(c.level)}</span>`
      : "";
    const provTag = isAviso ? `<span class="lvl-tag is-aviso">AVISO+</span>` : "";
    return `
    <tr>
      <td class="col-name" title="${escapeHtml(nameTip)}"><span class="cell-name">${escapeHtml(c.short_name)}</span>${lvlTag}${provTag}</td>
      <td class="col-cn" title="${escapeHtml(c.name_cn || "")}">${escapeHtml(c.name_cn || "—")}</td>
      <td class="col-fmt mono-cell" title="${escapeHtml(c.fmt || "")}">${escapeHtml(c.fmt || "—")}</td>
      <td class="col-cov" title="${escapeHtml(c.coverage || "")}">${escapeHtml(c.coverage || "—")}</td>
      <td class="col-sum" title="${escapeHtml(c.summary || "")}">${escapeHtml(catalogDesc(c))}</td>
      <td class="col-act">${ext}<button class="link-act" data-open="${escapeHtml(c.short_name)}" data-provider="${isAviso ? "aviso" : "podaac"}" title="用 ${escapeHtml(c.short_name)} 执行检索">用于检索 →</button></td>
    </tr>`;
  }).join("");

  $$("#catalogBody button[data-open]").forEach(btn => {
    btn.addEventListener("click", () => {
      const targetProv = btn.dataset.provider || "podaac";
      if (state.avisoEnabled) {
        switchProvider(targetProv, { preserveCollection: btn.dataset.open });
      } else {
        $("#collectionSelect").value = btn.dataset.open;
        onCollectionChange();
      }
      switchView("search");
      toast(`已切换到 ${btn.dataset.open}`);
    });
  });
}

// ─────────────────────────── 下载环境 ───────────────────────────

/** 队列视图右侧的「下载环境」卡：凭据、目录、磁盘、后端一次讲清。 */
function renderEnv() {
  const auth = $("#envAuth"), root = $("#envRoot");
  const disk = $("#envDisk"), backend = $("#envBackend");
  if (!auth) return;

  const sources = (state.authSources || []).filter(s => s.available);
  auth.textContent = sources.length
    ? sources.map(s => s.label || s.id).join(" · ")
    : "未找到";
  auth.title = sources.length
    ? sources.map(s => s.detail || "").join("\n")
    : "设置 EARTHDATA_USERNAME / EARTHDATA_PASSWORD，或在 netrc 中写入 urs.earthdata.nasa.gov 条目";
  auth.classList.toggle("is-warn", !sources.length);

  const avEl = $("#envAvisoAuth");
  if (avEl && state.avisoEnabled) {
    const a = state.avisoAuth;
    const avSources = (state.avisoAuthSources || []).filter(s => s.available);
    if (a?.ok) {
      avEl.textContent = `已连接（${a.username}）`;
      avEl.title = a.message || "";
      avEl.classList.remove("is-warn");
    } else if (a?.kind === "credential") {
      avEl.textContent = "凭据无效（请重新登录）";
      avEl.title = a.message || "";
      avEl.classList.add("is-warn");
    } else if (a?.kind === "subscription") {
      avEl.textContent = "未订阅 SWOT L3_LR_SSH";
      avEl.title = a.message || "";
      avEl.classList.add("is-warn");
    } else if (avSources.length) {
      avEl.textContent = avSources.map(s => s.label || s.id).join(" · ");
      avEl.title = avSources.map(s => s.detail || "").join("\n");
      avEl.classList.remove("is-warn");
    } else {
      avEl.textContent = "未配置（检索无需账号）";
      avEl.title = "设置 AVISO_USERNAME / AVISO_PASSWORD，或在顶栏凭据中登录 AVISO+";
      avEl.classList.add("is-warn");
    }
  }

  root.textContent = state.downloadRoot || "—";
  disk.textContent = state.diskFreeGb == null ? "—" : `${state.diskFreeGb} GB`;
  const b = state.backends || {};
  const eaText = b.earthaccess ? "earthaccess 可用" : "earthaccess 不可用";
  backend.textContent = state.avisoEnabled ? `${eaText} · AVISO+ HTTP Basic (≤2 并发)` : eaText;
}

// ─────────────────────────── 外观与主题 ───────────────────────────

// 外观模式：跟随系统（默认）/ 浅色 / 深色；与 index.html 首帧引导一致。
const MODE_KEYS = ["system", "light", "dark"];
const MODE_META = {
  system: { icon: "#i-monitor", label: "跟随系统" },
  light:  { icon: "#i-sun",     label: "浅色" },
  dark:   { icon: "#i-moon",    label: "深色" },
};
const modeMediaQuery = window.matchMedia?.("(prefers-color-scheme: light)") || null;

function currentMode() {
  try {
    const m = localStorage.getItem("swot-mode") || "system";
    return MODE_KEYS.includes(m) ? m : "system";
  } catch (e) {
    return "system";
  }
}

function resolveMode(mode) {
  if (mode === "light" || mode === "dark") return mode;
  return modeMediaQuery?.matches ? "light" : "dark";
}

/** 切换外观模式：更新 data-mode、持久化、同步按钮图标与菜单选中态。 */
function applyMode(mode, { persist = true } = {}) {
  if (!MODE_KEYS.includes(mode)) mode = "system";
  const effective = resolveMode(mode);
  if (effective === "light") document.documentElement.setAttribute("data-mode", "light");
  else document.documentElement.removeAttribute("data-mode");
  if (persist) {
    try { localStorage.setItem("swot-mode", mode); } catch (e) { /* 忽略存储失败 */ }
  }
  const meta = MODE_META[mode] || MODE_META.system;
  const iconUse = $("#modeBtnIcon");
  if (iconUse) iconUse.setAttribute("href", meta.icon);
  const btn = $("#modeBtn");
  if (btn) {
    const effText = mode === "system" ? `（当前${effective === "light" ? "浅色" : "深色"}）` : "";
    btn.title = `外观模式：${meta.label}${effText}`;
  }
  $$("#modeMenu .mode-item").forEach(b => {
    const active = b.dataset.modeKey === mode;
    b.classList.toggle("is-active", active);
    b.setAttribute("aria-checked", String(active));
  });
}

function toggleModeMenu(open) {
  const menu = $("#modeMenu"), btn = $("#modeBtn");
  if (!menu || !btn) return;
  const show = open ?? menu.hidden;
  if (show && !$("#themeMenu")?.hidden) toggleThemeMenu(false);
  menu.hidden = !show;
  btn.setAttribute("aria-expanded", String(show));
  if (show) {
    (menu.querySelector(".mode-item.is-active") || menu.querySelector(".mode-item"))?.focus();
  }
}

// 与 index.html 引导脚本同一份白名单；cyan 是默认主题（无 data-theme 属性）。
const THEME_KEYS = ["cyan", "violet", "jade", "amber-gold", "rose", "azure"];

function currentTheme() {
  const t = document.documentElement.getAttribute("data-theme");
  return THEME_KEYS.includes(t) ? t : "cyan";
}

/** 切换主题：设 data-theme、持久化、同步菜单选中态。 */
function applyTheme(key) {
  if (!THEME_KEYS.includes(key)) key = "cyan";
  if (key === "cyan") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", key);
  try { localStorage.setItem("swot-theme", key); } catch (e) { /* 忽略存储失败 */ }
  $$("#themeMenu .theme-item").forEach(b => {
    b.classList.toggle("is-active", b.dataset.themeKey === key);
    b.setAttribute("aria-checked", String(b.dataset.themeKey === key));
  });
}

function toggleThemeMenu(open) {
  const menu = $("#themeMenu"), btn = $("#themeBtn");
  if (!menu || !btn) return;
  const show = open ?? menu.hidden;
  if (show && !$("#modeMenu")?.hidden) toggleModeMenu(false);
  menu.hidden = !show;
  btn.setAttribute("aria-expanded", String(show));
  // 打开即聚焦当前项：键盘用户 Tab 到按钮 → Enter → 方向键就能在项间移动，
  // 不用先补一次 Tab 进菜单（探针实测抓过焦点断链）
  if (show) {
    (menu.querySelector(".theme-item.is-active") || menu.querySelector(".theme-item"))?.focus();
  }
}

// ─────────────────────────── 登录浮层（M5） ───────────────────────────

function switchLoginTab(tab) {
  const next = (tab === "aviso" && state.avisoEnabled) ? "aviso" : "podaac";
  state.loginTab = next;
  $$("#loginTabs .login-tab").forEach(btn => {
    const on = btn.dataset.loginTab === next;
    btn.classList.toggle("is-active", on);
    btn.setAttribute("aria-selected", String(on));
  });
  if ($("#loginPanePodaac")) $("#loginPanePodaac").hidden = next !== "podaac";
  if ($("#loginPaneAviso")) $("#loginPaneAviso").hidden = next !== "aviso";
}

function toggleLoginPop(open) {
  const pop = $("#loginPop"), chip = $("#authChip");
  if (!pop || !chip) return;
  const show = open ?? pop.hidden;
  pop.hidden = !show;
  chip.setAttribute("aria-expanded", String(show));
  if (show) {
    (state.loginTab === "aviso" ? $("#avisoLoginUser") : $("#loginUser"))?.focus();
  }
}

async function submitLogin() {
  const btn = $("#loginGo"), errEl = $("#loginErr");
  const username = $("#loginUser").value.trim();
  const password = $("#loginPass").value;
  errEl.hidden = true;
  if (!username || !password) {
    errEl.textContent = "请输入用户名与密码";
    errEl.hidden = false;
    return;
  }
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = "登录中…";
  try {
    const persist = !!$("#loginPersist")?.checked;
    const res = await api("/api/auth/login", { method: "POST", body: { username, password, persist } });
    if (res.auth?.ok) {
      $("#loginPass").value = "";
      if ($("#loginPersist")) $("#loginPersist").checked = false;
      toggleLoginPop(false);
      /* 用后端给的话，别自己造一句「已连接」。
         M26：后端会说明这次到底用的是什么——
         「你输入的密码没通过，已改用本机凭据」还是
         「本机 netrc 里存的是另一组密码；这次已按你刚输入的这组登录 NASA」。
         M26b：那句「NASA 那边还有有效令牌，本次并没有真正校验你输入的密码」
         是按误判写的，已经删掉——显式登录现在每次都真校验口令。
         用户需要的正是这句实话。 */
      const msg = String(res.auth.message || "");
      const who = res.auth.username || username;
      toast(msg.includes(who) ? msg : `${msg || "已连接 NASA Earthdata"}（${who}）`, "is-ok");
      state.authSources = res.sources || state.authSources;
      refreshAuth();
      renderEnv();
    } else {
      errEl.textContent = res.auth?.message || "Earthdata 拒绝了该凭据";
      errEl.hidden = false;
    }
  } catch (e) {
    errEl.textContent = `登录请求失败：${e.message}`;
    errEl.hidden = false;
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

async function submitAvisoLogin() {
  const btn = $("#avisoLoginGo"), errEl = $("#avisoLoginErr");
  const username = ($("#avisoLoginUser")?.value || "").trim();
  const password = $("#avisoLoginPass")?.value || "";
  if (errEl) errEl.hidden = true;
  if (!username || !password) {
    if (errEl) {
      errEl.textContent = "请输入 AVISO+ 注册邮箱与密码";
      errEl.hidden = false;
    }
    return;
  }
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = "校验中…";
  try {
    const persist = !!$("#avisoLoginPersist")?.checked;
    const res = await api("/api/aviso/auth/login", {
      method: "POST",
      body: { username, password, persist },
    });
    if (res.auth?.ok) {
      if ($("#avisoLoginPass")) $("#avisoLoginPass").value = "";
      if ($("#avisoLoginPersist")) $("#avisoLoginPersist").checked = false;
      state.avisoAuth = res.auth;
      state.avisoAuthSources = res.sources || state.avisoAuthSources;
      const line = $("#avisoAuthStatusLine");
      if (line) {
        line.classList.remove("is-warn");
        line.classList.add("is-ok");
        line.textContent = `状态：已连接（${res.auth.username || username}）`;
      }
      toggleLoginPop(false);
      toast(res.auth.message || `已连接 AVISO+（${username}）`, "is-ok");
      updateAuthChip();
      renderEnv();
    } else if (errEl) {
      errEl.textContent = res.auth?.message || "AVISO+ 登录失败";
      errEl.hidden = false;
    }
  } catch (e) {
    if (errEl) {
      errEl.textContent = `登录请求失败：${e.message}`;
      errEl.hidden = false;
    }
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

// ─────────────────────────── 视图切换 ───────────────────────────

function switchView(name) {
  $$(".view-tab").forEach(t => {
    const on = t.dataset.view === name;
    t.classList.toggle("is-active", on);
    t.setAttribute("aria-selected", String(on));
  });
  $$(".view").forEach(v => { v.hidden = v.dataset.view !== name; });
  // 只有检索视图需要左侧参数栏；目录/队列挂着同一套空间/时间表单是无关噪音
  // 注意：.body 是 <div class="body">，不是 <body> 元素——挂错地方这行等于没写
  $("#appBody").classList.toggle("no-panel", name !== "search");
  if (!state.entered) {
    state.entered = true;
    const v = $(`.view[data-view="${name}"]`);
    v.classList.add("is-entering");
    setTimeout(() => v.classList.remove("is-entering"), 900);
  }
  if (name === "queue") refreshQueue();
  if (name === "catalog") renderCatalogTable();
}

/**
 * 上传一份区域文件（KML / GeoJSON）。
 *
 * 走**文本**而不是 multipart：浏览器用 File 读成文本再 POST，
 * 服务端就不用处理分片与边界，解析失败也能把原因原样带回界面。
 *
 * 解析失败由服务端拦下（不落盘），错误文案直接显示——
 * 用户要知道的是「这个文件哪里不对」，不是「上传失败」。
 */
async function uploadRegionFile(file) {
  const btn = $("#regionUpload");
  if (btn) btn.disabled = true;
  try {
    const content = await file.text();
    const res = await api("/api/regions/upload", {
      method: "POST",
      body: { filename: file.name, content },
    });
    state.regions = res.regions || [];
    renderRegions();
    const sel = $("#regionSelect");
    if (sel && res.region) {
      sel.value = res.region.id;
      applyRegion(res.region);
    }
    toast(`已导入区域「${(res.region && res.region.label) || file.name}」`, "is-ok");
  } catch (e) {
    toast(`导入失败：${e.message}`, "is-error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

// ─────────────────────────── 事件绑定 ───────────────────────────

function wireStaticEvents() {
  $$("#providerGroup .seg-btn").forEach(btn => {
    btn.addEventListener("click", () => switchProvider(btn.dataset.provider));
  });
  $("#avisoVersionSelect")?.addEventListener("change", renderQueryCard);
  $("#collectionSelect").addEventListener("change", onCollectionChange);
  $("#runSearch").addEventListener("click", runSearch);

  // ── 空间范围：下拉选区 · 上传文件 · 删除已上传 ──
  const regionSel = $("#regionSelect");
  if (regionSel) {
    regionSel.addEventListener("change", () => {
      const r = currentRegion();
      if (!r) return;
      applyRegion(r);
    });
  }
  const regionFile = $("#regionFile");
  const regionUpload = $("#regionUpload");
  if (regionUpload && regionFile) {
    regionUpload.addEventListener("click", () => regionFile.click());
    regionFile.addEventListener("change", async () => {
      const file = regionFile.files && regionFile.files[0];
      regionFile.value = "";          // 允许连续选同一个文件
      if (!file) return;
      await uploadRegionFile(file);
    });
  }
  const regionDelete = $("#regionDelete");
  if (regionDelete) {
    regionDelete.addEventListener("click", async () => {
      const r = currentRegion();
      if (!r || r.builtin) return;
      try {
        const res = await api("/api/regions/delete", { method: "POST", body: { id: r.id } });
        state.regions = res.regions || [];
        renderRegions();
        // 删掉的正是当前选中的区域 → 落到默认范围，别留一个空框
        const sel = $("#regionSelect");
        if (sel && !state.regions.some(x => x.id === r.id)) {
          const fallback = state.regions.find(x => x.id === "yarlung") || state.regions[0];
          if (fallback) {
            sel.value = fallback.id;
            applyRegion(fallback);
          } else {
            syncRegionSelection();
          }
        }
        toast(`已删除区域「${r.label}」`, "is-ok");
      } catch (e) {
        toast(`删除失败：${e.message}`, "is-error");
      }
    });
  }

  $("#resetFilters").addEventListener("click", () => {
    applyDefaultFilters();
    toast("已恢复默认范围与参数（数据集不变）");
  });

  $$(".view-tab").forEach(t => t.addEventListener("click", () => switchView(t.dataset.view)));

  $("#closeDrawer").addEventListener("click", closeDrawer);

  // 外观模式切换器（M35）：跟随系统（默认）/ 浅色 / 深色，监听系统主题实时同步
  $("#modeBtn")?.addEventListener("click", () => toggleModeMenu());
  $$("#modeMenu .mode-item").forEach(item => {
    item.addEventListener("click", () => {
      applyMode(item.dataset.modeKey);
      toggleModeMenu(false);
      $("#modeBtn").focus();
    });
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".mode-wrap") && !$("#modeMenu")?.hidden) toggleModeMenu(false);
  });
  $("#modeMenu")?.addEventListener("keydown", (e) => {
    const items = $$("#modeMenu .mode-item");
    const idx = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = e.key === "ArrowDown"
        ? items[(idx + 1) % items.length]
        : items[(idx - 1 + items.length) % items.length];
      next.focus();
    }
  });
  modeMediaQuery?.addEventListener?.("change", () => {
    if (currentMode() === "system") applyMode("system", { persist: false });
  });
  applyMode(currentMode(), { persist: false });

  // 主题切换器：按钮开关菜单、菜单项即选即切、Esc / 点击外部关闭、方向键在项间移动
  $("#themeBtn").addEventListener("click", () => toggleThemeMenu());
  $$("#themeMenu .theme-item").forEach(item => {
    item.addEventListener("click", () => {
      applyTheme(item.dataset.themeKey);
      toggleThemeMenu(false);
      $("#themeBtn").focus();
    });
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".theme-wrap") && !$("#themeMenu").hidden) toggleThemeMenu(false);
  });
  $("#themeMenu").addEventListener("keydown", (e) => {
    const items = $$("#themeMenu .theme-item");
    const idx = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = e.key === "ArrowDown"
        ? items[(idx + 1) % items.length]
        : items[(idx - 1 + items.length) % items.length];
      next.focus();
    }
  });
  applyTheme(currentTheme());

  // 登录浮层（M5 + AVISO+）：凭据缺失/被拒时点凭据章弹出；Esc 与点击外部关闭，Enter 提交
  $$("#loginTabs .login-tab").forEach(tab => {
    tab.addEventListener("click", () => switchLoginTab(tab.dataset.loginTab));
  });
  $("#authChip").addEventListener("click", () => {
    const ttl = document.querySelector("#loginPanePodaac .login-title");
    if (ttl) ttl.textContent = state.podaacAuth?.ok ? "Earthdata 已连接 · 切换账号" : "Earthdata 登录";
    const avTtl = $("#avisoLoginTitle");
    if (avTtl) avTtl.textContent = state.avisoAuth?.ok ? "AVISO+ 已连接 · 切换账号" : "AVISO+ 登录";
    switchLoginTab(state.avisoEnabled ? state.provider : "podaac");
    toggleLoginPop();
  });
  $("#loginGo").addEventListener("click", submitLogin);
  $("#avisoLoginGo")?.addEventListener("click", submitAvisoLogin);
  $("#loginPop").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.tagName === "INPUT") {
      e.preventDefault();
      if (state.loginTab === "aviso") submitAvisoLogin();
      else submitLogin();
    }
  });
  document.addEventListener("click", (e) => {
    const pop = $("#loginPop");
    if (pop && !pop.hidden && !e.target.closest(".login-wrap")) toggleLoginPop(false);
  });

  $("#queueSelected").addEventListener("click", enqueueSelected);

  // 筛选条的出口：回到全量命中。
  // 早前唯一的出口是「再点一次同一格」，那个约定没有视觉提示，
  // 用户一旦忘了自己点过哪一格，就再也回不到全量。
  // 矩阵卡头也挂同一个出口：点格子的地方必须能取消。
  $("#showAll")?.addEventListener("click", clearCellFilter);
  $("#matrixClear")?.addEventListener("click", clearCellFilter);

  $("#selectAll").addEventListener("click", () => {
    const rows = visibleGranules();
    const all = rows.every(g => state.selected.has(g.granule_ur));
    for (const g of rows) {
      if (all) state.selected.delete(g.granule_ur);
      else state.selected.add(g.granule_ur);
    }
    renderResults();
    applyPlateFocus();
  });

  $("#checkAll").addEventListener("change", (e) => {
    const rows = visibleGranules();
    for (const g of rows) {
      if (e.target.checked) state.selected.add(g.granule_ur);
      else state.selected.delete(g.granule_ur);
    }
    renderResults();
    applyPlateFocus();
  });

  $("#loadMoreResults")?.addEventListener("click", () => {
    state.resultsCap += 600;
    renderResults();
  });

  // 列排序：再点一次换方向，换列则从体积/时间方向重新起
  $$("#resultsTable th.sortable").forEach(th => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.sort.key === key) {
        state.sort.dir = state.sort.dir === "asc" ? "desc" : "asc";
      } else {
        state.sort = { key, dir: key === "size" ? "desc" : "asc" };
      }
      updateSortIndicators();
      renderResults();
    });
  });
  updateSortIndicators();

  $("#refreshCatalog").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.classList.add("is-spinning");
    if (state.avisoEnabled) {
      await Promise.all([loadCatalog(true), loadAvisoCatalog(true)]);
    } else {
      await loadCatalog(true);
    }
    btn.classList.remove("is-spinning");
  });

  $$("#catalogProviderFilter .seg-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      state.catalogProvider = btn.dataset.catProvider || "all";
      $$("#catalogProviderFilter .seg-btn").forEach(b => {
        b.classList.toggle("is-active", b === btn);
      });
      renderCatalogTable();
    });
  });
  $("#catalogSearch").addEventListener("input", renderCatalogTable);
  $("#showLegacy").addEventListener("change", renderCatalogTable);

  const goSearch = $("#goSearch");
  if (goSearch) goSearch.addEventListener("click", () => switchView("search"));

  $("#queueCheckAll")?.addEventListener("change", (e) => {
    const tasks = state.queue.tasks || [];
    if (e.target.checked) {
      for (const t of tasks) state.queueSelected.add(t.id);
    } else {
      state.queueSelected.clear();
    }
    $$("#queueBody tr").forEach(tr => {
      const on = state.queueSelected.has(tr.dataset.id);
      tr.classList.toggle("is-selected", on);
      const cb = tr.querySelector(".queue-cb");
      if (cb) cb.checked = on;
    });
    syncQueueSelectionUI();
  });

  $("#clearQueue").addEventListener("click", async () => {
    const ids = [...state.queueSelected];
    try {
      if (ids.length > 0) {
        const res = await api("/api/queue/delete", { method: "POST", body: { ids } });
        state.queueSelected.clear();
        toast(`已从队列删除 ${res.removed || ids.length} 个所选条目`, "is-ok");
      } else {
        const res = await api("/api/queue/clear", { method: "POST", body: { all: true } });
        state.queueSelected.clear();
        toast(res.removed ? `已清空队列（共 ${res.removed} 个条目）` : "队列已是空的", "is-ok");
      }
    } catch (err) {
      toast(`${ids.length > 0 ? "删除" : "清空"}失败：${err.message}`, "is-error");
    }
    refreshQueue();
  });
  $("#pauseQueue").addEventListener("click", async () => {
    const selected = $("#pauseQueue").dataset.scope === "selected" && state.queueSelected.size > 0;
    try {
      const res = await api("/api/queue/pause-all", {
        method: "POST",
        body: selected ? { ids: [...state.queueSelected] } : {},
      });
      toast(res.count ? `已暂停 ${res.count} 个任务（已下载部分保留）` : "没有可暂停的任务", "is-ok");
    } catch (err) {
      toast(`暂停失败：${err.message}`, "is-error");
    }
    refreshQueue();
  });

  $("#resumeQueue").addEventListener("click", async () => {
    const selected = $("#resumeQueue").dataset.scope === "selected" && state.queueSelected.size > 0;
    try {
      const res = await api("/api/queue/resume-all", {
        method: "POST",
        body: selected ? { ids: [...state.queueSelected] } : {},
      });
      const pending = res.pending ? `；${res.pending} 个还在停下，稍后再点一次` : "";
      toast(res.count ? `已继续 ${res.count} 个任务（断点续传）${pending}` : "没有可继续的任务", "is-ok");
    } catch (err) {
      toast(`继续失败：${err.message}`, "is-error");
    }
    refreshQueue();
  });

  // 行级操作（M6）+ 行勾选（M37）：事件委托，行随 SSE 频繁重渲染
  $("#queueBody").addEventListener("change", (e) => {
    const cb = e.target.closest(".queue-cb");
    if (!cb) return;
    const id = cb.dataset.id;
    if (cb.checked) state.queueSelected.add(id); else state.queueSelected.delete(id);
    cb.closest("tr")?.classList.toggle("is-selected", cb.checked);
    syncQueueSelectionUI();
  });

  $("#queueBody").addEventListener("click", async (e) => {
    const btn = e.target.closest(".row-btn");
    if (!btn) {
      if (e.target.closest("input, button, a")) return;
      const tr = e.target.closest("tr[data-id]");
      if (!tr) return;
      const id = tr.dataset.id;
      const on = !state.queueSelected.has(id);
      if (on) state.queueSelected.add(id); else state.queueSelected.delete(id);
      const cb = tr.querySelector(".queue-cb");
      if (cb) cb.checked = on;
      tr.classList.toggle("is-selected", on);
      syncQueueSelectionUI();
      return;
    }
    const id = btn.dataset.id;
    const act = btn.dataset.act;
    try {
      if (act === "pause") {
        const res = await api("/api/queue/pause", { method: "POST", body: { id } });
        toast(res.message || "已暂停", res.ok ? "is-ok" : "");
      } else if (act === "resume") {
        const res = await api("/api/queue/resume", { method: "POST", body: { id } });
        toast(res.message || "已继续下载", res.ok ? "is-ok" : "");
      } else if (act === "retry") {
        /* 重试是**原地复位**同一个条目（后端不新建）。
           点第二遍时它已经在队列里了，后端会回「已在队列中」——不弹红色报错。 */
        const res = await api("/api/queue/retry", { method: "POST", body: { id } });
        toast(res.message || (res.ok ? "已重新入队" : "未重试"), res.ok ? "is-ok" : "");
      } else if (act === "delete") {
        await api("/api/queue/delete", { method: "POST", body: { id } });
        toast("已从队列中删除", "is-ok");
      } else if (act === "reveal") {
        const res = await api("/api/queue/reveal", { method: "POST", body: { id } });
        toast(`已打开所在目录：${res.path || ""}`, "is-ok");
      }
    } catch (err) {
      const what = act === "reveal" ? "定位文件" : "操作";
      toast(`${what}失败：${err.message}`, "is-error");
    }
    // 徽标 / 卡头「N 个任务」/ 表格行数必须同源同刻更新
    refreshQueue();
  });

  // 空间输入变化 → 覆盖板跟随，查询卡同步
  ["#bboxW", "#bboxS", "#bboxE", "#bboxN"].forEach(sel =>
    $(sel).addEventListener("input", () => {
      // 手改经纬度 → 范围不再对应任何区域文件，下拉菜单落到「手动范围」
      syncRegionSelection();
      state.plateCam = null;   // 手改坐标 → 相机重新绕着新范围配平
      renderBboxReadout();
      renderPlate();
      renderQueryCard();
    })
  );

  // 覆盖板的交互接线：框拖定界 / 空地图平移 / 框选新范围 / 滚轮缩放
  wirePlateInteract();

  // 覆盖板工具条：框选范围 · 回到范围 · 显示全球
  //
  // 三个按钮做的都是「看哪儿」，不是「查哪儿」：
  // 缩放与平移只动相机，绝不碰空间范围——用户放大看看别的流域，
  // 不该把查询条件也改了。只有「框选」是用户明确要改范围。
  const drawBtn = $("#plateDraw");
  if (drawBtn) {
    drawBtn.addEventListener("click", () => {
      setPlateMode(state.plateMode === "draw" ? "pan" : "draw");
    });
  }
  const fitBtn = $("#plateFit");
  if (fitBtn) {
    fitBtn.addEventListener("click", () => {
      const q = readQuery();
      state.plateCam = q.bbox ? plateCamFromBbox(q.bbox) : plateCamWorld();
      renderPlate();
    });
  }
  const worldBtn = $("#plateWorld");
  if (worldBtn) {
    worldBtn.addEventListener("click", () => {
      state.plateCam = plateCamWorld();
      renderPlate();
    });
  }

  // 覆盖板底图图层：矢量 ⇄ 卫星影像
  //
  // 默认仍是离线矢量层——卫星层要联网，是用户主动开的才去取。
  const baseSel = $("#plateBaseSelect");
  const customRow = $("#plateCustomRow");
  const customUrl = $("#plateCustomUrl");
  if (baseSel) {
    baseSel.value = state.plateBase || "vector";
    baseSel.addEventListener("change", () => {
      state.plateBase = baseSel.value;
      if (customRow) customRow.hidden = state.plateBase !== "custom";
      renderPlate();
    });
  }
  if (customUrl) {
    // 自定义模板可能带密钥：只留在内存里，不写 localStorage
    customUrl.value = state.plateCustomUrl || "";
    let customTimer = null;
    const applyCustom = () => {
      clearTimeout(customTimer);
      state.plateCustomUrl = customUrl.value;
      if (state.plateBase === "custom") renderPlate();
    };
    customUrl.addEventListener("input", () => {
      clearTimeout(customTimer);
      state.plateCustomUrl = customUrl.value;
      customTimer = setTimeout(applyCustom, 250);
    });
    customUrl.addEventListener("change", applyCustom);
    customUrl.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); applyCustom(); }
    });
  }
  if (customRow) customRow.hidden = (state.plateBase || "vector") !== "custom";

  // 时间输入变化 → 周期轴骨架与查询卡同步（周期号是离线算的）
  ["#startDate", "#endDate"].forEach(sel =>
    $(sel).addEventListener("change", () => {
      syncDateLabels();
      renderQueryCard();
      // 时间窗变了，卡头读数（周期数）跟着变
      renderMatrix();
      renderCycleList();
    })
  );

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeDrawer();
      // Esc 关主题菜单是全局路径：键盘开菜单后焦点仍在按钮上，
      // 处理器只有挂在 document 上才接得到（探针实测抓过这个缺陷）
      if (!$("#modeMenu")?.hidden) { toggleModeMenu(false); $("#modeBtn")?.focus(); }
      if (!$("#themeMenu").hidden) { toggleThemeMenu(false); $("#themeBtn").focus(); }
      // 登录浮层同理（M5）
      if (!$("#loginPop").hidden) { toggleLoginPop(false); $("#authChip").focus(); }
      if (!$("#otaPop")?.hidden) { toggleOtaPop(false); $("#otaChip")?.focus(); }
    }
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") { runSearch(); }
  });

  // 窗口尺寸变化 → 覆盖板重绘（画布比例变了，投影得跟着变）
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      renderPlate();
      fitMatrixColumns();
    }, 180);
  });

  wireOtaEvents();
}

// ─────────────────────────── OTA 远程升级 ───────────────────────────

async function otaFetchJson(path, options = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  let data = null;
  try {
    data = await resp.json();
  } catch (e) {
    data = null;
  }
  return { ok: resp.ok, status: resp.status, data };
}

function toggleOtaPop(show) {
  const pop = $("#otaPop");
  const chip = $("#otaChip");
  if (!pop || !chip) return;
  const open = typeof show === "boolean" ? show : pop.hidden;
  pop.hidden = !open;
  chip.setAttribute("aria-expanded", open ? "true" : "false");
  if (open) {
    if (!$("#loginPop")?.hidden && typeof toggleLoginPop === "function") toggleLoginPop(false);
    syncOtaSourceInputs();
  }
}

function syncOtaSourceRows() {
  const mode = $("#otaSourceMode")?.value || "github";
  const repoRow = $("#otaRepoRow");
  const urlRow = $("#otaUrlRow");
  if (repoRow) repoRow.hidden = mode !== "github";
  if (urlRow) urlRow.hidden = mode !== "manifest";
}

function syncOtaSourceInputs() {
  const cfg = state.ota?.config;
  if (!cfg) return;
  const srcForm = $("#otaSourceDetails");
  if (srcForm && srcForm.contains(document.activeElement)) return;
  if ($("#otaSourceMode")) $("#otaSourceMode").value = cfg.source_mode || "github";
  if ($("#otaGithubRepo")) $("#otaGithubRepo").value = cfg.github_repo || "";
  if ($("#otaManifestUrl")) $("#otaManifestUrl").value = cfg.manifest_url || "";
  if ($("#otaAutoCheck")) $("#otaAutoCheck").checked = Boolean(cfg.auto_check);
  if ($("#otaAllowPre")) $("#otaAllowPre").checked = Boolean(cfg.allow_prerelease);
  syncOtaSourceRows();
}

function renderOtaUI() {
  const wrap = $("#otaWrap");
  if (!wrap) return;
  const st = state.ota;
  if (!st || !st.enabled) {
    wrap.hidden = true;
    return;
  }
  wrap.hidden = false;

  const verTxt = st.version ? `v${st.version}` : "v—";
  if ($("#otaChipVer")) $("#otaChipVer").textContent = verTxt;
  if ($("#otaPopTitle")) $("#otaPopTitle").textContent = `SWOT 控制台 ${verTxt}`;

  const chip = $("#otaChip");
  const tag = $("#otaChipTag");
  const hasUpdate = Boolean(st.update_available);
  const rolledBack = st.phase === "rolled_back";
  const hasErr = st.phase === "error";

  if (chip) {
    chip.classList.toggle("is-update", hasUpdate && !hasErr);
    chip.classList.toggle("is-warn", rolledBack || hasErr);
    chip.classList.toggle("is-ok", !hasUpdate && !rolledBack && !hasErr && Boolean(st.config?.configured));
  }
  if (tag) {
    tag.hidden = !(hasUpdate || rolledBack);
    tag.textContent = rolledBack ? "已回滚" : "有更新";
  }

  const sub = $("#otaPopSub");
  if (sub) {
    const cfg = st.config || {};
    if (!cfg.configured) {
      sub.textContent = "未配置更新源 · 点击下方设置开启检查";
    } else if (st.phase === "checking") {
      sub.textContent = "正在检查远端版本…";
    } else if (st.phase === "downloading") {
      sub.textContent = "正在下载更新包并校验 SHA-256…";
    } else if (st.ready_to_install) {
      sub.textContent = `v${st.staged_version} 已校验就绪，可重启安装`;
    } else if (hasUpdate) {
      sub.textContent = `发现新版本 v${st.latest_release?.version || ""}`;
    } else if (st.phase === "up_to_date") {
      sub.textContent = "当前已是最新版本";
    } else {
      sub.textContent = cfg.source_mode === "github"
        ? `GitHub · ${cfg.github_repo}`
        : `Manifest · ${cfg.manifest_url}`;
    }
  }

  const alertEl = $("#otaAlert");
  const alertMsgEl = $("#otaAlertMsg");
  const ackBtnEl = $("#otaAckBtn");
  if (alertEl) {
    const errMsg = st.last_error || st.compat_error || "";
    const hasUnackedResult = Boolean(st.last_result && !st.last_result.acknowledged);
    let showAck = false;
    if (rolledBack && st.last_result?.error && hasUnackedResult) {
      alertEl.hidden = false;
      alertEl.classList.remove("is-error");
      if (alertMsgEl) alertMsgEl.textContent = st.last_result.error;
      showAck = true;
    } else if (errMsg) {
      alertEl.hidden = false;
      alertEl.classList.add("is-error");
      if (alertMsgEl) alertMsgEl.textContent = errMsg;
    } else if (st.last_result?.ok && st.last_result?.version === st.version && hasUnackedResult) {
      alertEl.hidden = false;
      alertEl.classList.remove("is-error");
      if (alertMsgEl) alertMsgEl.textContent = `上次${st.last_result.action === "rollback" ? "回滚" : "更新"}已生效（v${st.version}）。`;
      showAck = true;
    } else {
      alertEl.hidden = true;
      if (alertMsgEl) alertMsgEl.textContent = "";
    }
    if (ackBtnEl) ackBtnEl.hidden = !showAck;
  }

  const relBox = $("#otaReleaseBox");
  const rel = st.latest_release;
  if (relBox) {
    if (rel && hasUpdate) {
      relBox.hidden = false;
      if ($("#otaRelVer")) $("#otaRelVer").textContent = `v${rel.version}`;
      if ($("#otaRelMeta")) {
        const sizeMb = rel.size_bytes > 0 ? `${(rel.size_bytes / 1048576).toFixed(2)} MB` : "";
        $("#otaRelMeta").textContent = [rel.source === "github" ? "GitHub" : "HTTPS", sizeMb].filter(Boolean).join(" · ");
      }
      if ($("#otaRelNotes")) $("#otaRelNotes").textContent = rel.notes || "（该发行版未附带详细说明）";

      const isDl = st.phase === "downloading";
      const ready = Boolean(st.ready_to_install && st.staged_version === rel.version);
      const progWrap = $("#otaProgWrap");
      if (progWrap) {
        progWrap.hidden = !isDl;
        const pct = Math.max(0, Math.min(100, Number(st.progress?.percent || 0)));
        if ($("#otaProgFill")) $("#otaProgFill").style.width = `${pct}%`;
        if ($("#otaProgTxt")) $("#otaProgTxt").textContent = `${pct.toFixed(0)}%`;
      }
      const prepBtn = $("#otaPrepareBtn");
      const applyBtn = $("#otaApplyBtn");
      if (prepBtn) {
        prepBtn.hidden = ready;
        prepBtn.disabled = isDl || Boolean(state.otaBusy) || !st.compatible;
        prepBtn.textContent = isDl ? "下载校验中…" : "下载并校验";
      }
      if (applyBtn) {
        applyBtn.hidden = !ready;
        applyBtn.disabled = st.phase === "restarting" || Boolean(state.otaBusy);
        applyBtn.textContent = st.phase === "restarting" ? "正在重启…" : "确认安装并重启";
      }
    } else {
      relBox.hidden = true;
    }
  }

  const chkBtn = $("#otaCheckBtn");
  if (chkBtn) {
    chkBtn.disabled = !st.config?.configured || st.phase === "checking" || st.phase === "downloading" || Boolean(state.otaBusy);
  }

  syncOtaSourceInputs();

  const bList = $("#otaBackupList");
  if (bList) {
    const backups = Array.isArray(st.backups) ? st.backups : [];
    if (!backups.length) {
      bList.innerHTML = `<div class="ota-backup-empty">暂无本地备份（执行升级时将自动保存最近 3 份）</div>`;
    } else {
      bList.innerHTML = backups.map((b) => {
        const tm = escapeHtml((b.created_at || "").replace("T", " ").replace("Z", " UTC"));
        const ver = escapeHtml(b.version || "?");
        const id = escapeHtml(b.id || "");
        return `<div class="ota-backup-row">
          <div><strong class="mono">v${ver}</strong><div class="ota-sub">${tm}</div></div>
          <button type="button" class="btn btn-sm ota-rb-btn" data-backup-id="${id}">回滚此版</button>
        </div>`;
      }).join("");
      bList.querySelectorAll(".ota-rb-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          rollbackOtaBackup(btn.getAttribute("data-backup-id") || "");
        });
      });
    }
  }
}

async function loadOtaStatus() {
  try {
    const res = await otaFetchJson("/api/ota/status");
    if (res.status === 404 || !res.ok || !res.data) {
      state.ota = null;
      renderOtaUI();
      return;
    }
    state.ota = res.data;
    renderOtaUI();
  } catch (e) {
    /* 禁用 OTA 时保持静默 */
  }
}

async function saveOtaConfig() {
  const payload = {
    source_mode: $("#otaSourceMode")?.value || "github",
    github_repo: ($("#otaGithubRepo")?.value || "").trim(),
    manifest_url: ($("#otaManifestUrl")?.value || "").trim(),
    auto_check: Boolean($("#otaAutoCheck")?.checked),
    allow_prerelease: Boolean($("#otaAllowPre")?.checked),
  };
  const res = await otaFetchJson("/api/ota/config", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    toast(res.data?.error || "保存更新源配置失败", "is-error");
    return;
  }
  state.ota = res.data;
  renderOtaUI();
  toast("OTA 更新源设置已保存", "is-ok");
}

async function acknowledgeOtaResult() {
  const res = await otaFetchJson("/api/ota/ack", { method: "POST", body: "{}" });
  if (res.ok && res.data) {
    state.ota = res.data;
    renderOtaUI();
  }
}

async function checkOtaUpdates() {
  state.otaBusy = true;
  renderOtaUI();
  try {
    const res = await otaFetchJson("/api/ota/check", { method: "POST", body: "{}" });
    if (!res.ok) {
      toast(res.data?.error || "检查更新失败", "is-error");
      await loadOtaStatus();
      return;
    }
    state.ota = res.data;
    renderOtaUI();
    if (res.data?.update_available) {
      toast(`发现新版本 v${res.data.latest_release?.version}`, "is-ok");
    } else {
      toast("当前已是最新版本", "is-ok");
    }
  } finally {
    state.otaBusy = false;
    renderOtaUI();
  }
}

async function prepareOtaUpdate() {
  state.otaBusy = true;
  renderOtaUI();
  try {
    const res = await otaFetchJson("/api/ota/prepare", {
      method: "POST",
      body: JSON.stringify({ async: true }),
    });
    if (!res.ok) {
      toast(res.data?.error || "启动下载失败", "is-error");
      return;
    }
    state.ota = res.data;
    renderOtaUI();
    toast("已开始下载并校验更新包…", "is-ok");
  } finally {
    state.otaBusy = false;
    renderOtaUI();
  }
}

async function waitForOtaRestart(expectedVersion, actionLabel, prevFinishedAt = "") {
  toast(`${actionLabel}，正在重启服务至 v${expectedVersion}…`, "is-ok");
  const deadline = Date.now() + 35000;
  let sawDisconnect = false;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 900));
    try {
      const res = await otaFetchJson("/api/ota/status");
      if (!res.ok || !res.data) {
        sawDisconnect = true;
        continue;
      }
      const curFinished = res.data.last_result?.finished_at || "";
      const restarted =
        res.data.phase !== "restarting" &&
        (sawDisconnect || (curFinished && curFinished !== prevFinishedAt));
      if (restarted) {
        state.ota = res.data;
        renderOtaUI();
        toast(`服务已恢复（当前版本 v${res.data.version}），即将刷新界面…`, "is-ok");
        setTimeout(() => window.location.reload(), 650);
        return;
      }
    } catch (e) {
      /* 服务重启期间连接中断属正常现象，标记已断开并继续轮询 */
      sawDisconnect = true;
    }
  }
  toast("服务重启超时，请检查本地终端输出或手动刷新页面", "is-error");
}

async function postRestartAction(endpoint, basePayload, expectedVersion, actionLabel) {
  const prevFinishedAt = state.ota?.last_result?.finished_at || "";
  let payload = { ...basePayload, pause_downloads: false };
  let res = await otaFetchJson(endpoint, { method: "POST", body: JSON.stringify(payload) });
  if (res.status === 409 && res.data?.code === "downloads_active") {
    const ok = window.confirm(
      `当前有 ${res.data.active_downloads || 1} 个下载任务正在进行中。\n是否先安全暂停全部下载并立即重启完成${actionLabel}？`
    );
    if (!ok) return;
    payload = { ...basePayload, pause_downloads: true };
    res = await otaFetchJson(endpoint, { method: "POST", body: JSON.stringify(payload) });
  }
  if (!res.ok) {
    toast(res.data?.error || `${actionLabel}失败`, "is-error");
    await loadOtaStatus();
    return;
  }
  await waitForOtaRestart(res.data?.target_version || expectedVersion, actionLabel, prevFinishedAt);
}

async function applyOtaUpdate() {
  const st = state.ota;
  if (!st?.ready_to_install) return;
  const targetVer = st.staged_version;
  if (!window.confirm(`确认将控制台升级为 v${targetVer} 并重启本地服务？\n（升级前将自动备份当前版本，您的 SWOT_data 数据不会受到任何影响）`)) {
    return;
  }
  await postRestartAction("/api/ota/apply", {}, targetVer, "安装更新");
}

async function rollbackOtaBackup(backupId) {
  if (!backupId) return;
  if (!window.confirm(`确认从备份 ${backupId} 回滚并重启控制台？`)) {
    return;
  }
  await postRestartAction("/api/ota/rollback", { backup_id: backupId }, "", "版本回滚");
}

function wireOtaEvents() {
  const chip = $("#otaChip");
  const pop = $("#otaPop");
  if (!chip || !pop) return;

  chip.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleOtaPop();
  });
  document.addEventListener("click", (e) => {
    if (!pop.hidden && !$("#otaWrap")?.contains(e.target)) {
      toggleOtaPop(false);
    }
  });
  $("#otaSourceMode")?.addEventListener("change", syncOtaSourceRows);
  $("#otaSaveCfgBtn")?.addEventListener("click", saveOtaConfig);
  $("#otaAckBtn")?.addEventListener("click", acknowledgeOtaResult);
  $("#otaCheckBtn")?.addEventListener("click", checkOtaUpdates);
  $("#otaPrepareBtn")?.addEventListener("click", prepareOtaUpdate);
  $("#otaApplyBtn")?.addEventListener("click", applyOtaUpdate);
}

// ─────────────────────────── SSE ───────────────────────────

/* 队列刷新合并（M33）：一个进度事件就整表重拉，6 路并发时会把渲染打满。
   120ms 内的多条事件只触发一次刷新；其它按钮/操作仍走即时 refreshQueue()。 */
let queueRefreshTimer = null;
function scheduleQueueRefresh() {
  if (queueRefreshTimer) return;
  queueRefreshTimer = setTimeout(() => {
    queueRefreshTimer = null;
    refreshQueue();
  }, 120);
}

function connectEvents() {
  if (!window.EventSource) return;
  const es = new EventSource("/api/events");
  es.onmessage = (ev) => {
    try {
      const data = JSON.parse(ev.data);
      if (data.type === "ota" && data.status) {
        state.ota = data.status;
        renderOtaUI();
        return;
      }
      if (data.type === "task" || data.type === "enqueued" || data.type === "cleared"
          || data.type === "cancelled" || data.type === "paused_all"
          || data.type === "resumed_all" || data.type === "deleted") {
        scheduleQueueRefresh();
      }
    } catch (e) { /* 忽略坏帧 */ }
  };
  es.onerror = () => { /* 浏览器会自动重连 */ };
}

document.addEventListener("DOMContentLoaded", init);
