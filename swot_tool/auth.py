"""NASA Earthdata 登录。

旧脚本把账号密码明写进 ``argparse`` 的默认值里，任何人打开文件就能看到，
而且每次运行都会把密码交给第三方库。这里改成：

1. 环境变量 ``EARTHDATA_USERNAME`` / ``EARTHDATA_PASSWORD``
2. ``~/.netrc``（Windows 下也可用 ``C:\\Users\\<user>\\_netrc``）
3. 交互式输入

``earthaccess`` 本身支持 ``strategy="netrc"`` / ``"environment"`` /
``"interactive"``，这里按顺序尝试，任一成功即停。
"""

from __future__ import annotations

import getpass
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ENV_USER = "EARTHDATA_USERNAME"
ENV_PASS = "EARTHDATA_PASSWORD"
ENV_TOKEN = "EARTHDATA_TOKEN"

NETRC_HOST = "urs.earthdata.nasa.gov"

_ENV_AUTH_LOCK = threading.Lock()


@dataclass
class AuthResult:
    """一次登录尝试的结果。"""

    ok: bool
    strategy: str = ""
    username: str = ""
    message: str = ""
    auth: Any = None
    # M27：**失败要分因**。
    # 以前无论「earthaccess 没装」「连不上 NASA」「URS 返回 5xx」还是
    # 「口令真的不对」，最终都落到同一句「用户名或口令不对」——
    # 界面据此显示「凭据被拒绝」，用户就去查密码，而密码本来就是对的。
    # kind 让界面（和日志）能说清**到底哪一环坏了**。
    kind: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "strategy": self.strategy,
            "username": self.username,
            "message": self.message,
            "kind": self.kind,
        }


# 失败原因分类（M27）
KIND_CREDENTIAL = "credential"   # NASA 真的拒了口令
KIND_NETWORK = "network"         # 连不上 NASA 登录服务
KIND_SERVICE = "service"         # NASA 登录服务返回了异常
KIND_MISSING = "missing"         # earthaccess 没装
KIND_NOCREDS = "nocreds"         # 压根没找到凭据
KIND_UNKNOWN = "unknown"         # 说不清


def _urs_tail(text: str, limit: int = 200) -> str:
    """从 earthaccess 的异常里取出 **URS 的原始回文**。

    诊断信息不能丢：M27 实施中一度把回文换成了人话（「NASA 拒绝了你的用户名或口令」），
    结果真机判据 D2（要看见 `invalid_credentials`）当场变红——
    **说人话 ≠ 有证据**。两样都要。
    """
    marker = "failed with:"
    if marker in text:
        tail = text.split(marker, 1)[1].strip()
        return tail[:limit]
    lines = [l for l in text.strip().splitlines() if l.strip()]
    return lines[-1][:limit] if lines else text[:limit]


def _classify_error(exc: BaseException) -> tuple[str, str]:
    """把 earthaccess / requests 的异常分成「口令不对」和「别的」。

    判据纪律：**提示只说已经发生的事**。说「口令不对」之前，
    得先排除「根本没问成 NASA」的所有可能。
    """
    text = str(exc)
    name = type(exc).__name__
    low = text.lower()

    # ① 依赖没装：跟凭据毫无关系
    if isinstance(exc, ImportError) or "no module named" in low:
        hint = ""
        try:
            venv = Path(__file__).resolve().parents[1] / ".venv" / "Scripts" / "python.exe"
            if venv.exists():
                hint = f"（当前解释器 {sys.executable} 里没有它；请改用 \"{venv}\" run.py 启动）"
        except Exception:  # noqa: BLE001
            hint = ""
        return KIND_MISSING, f"earthaccess 未安装：{text}{hint}"

    # ② 网络类：超时 / 连不上 / DNS 失败
    try:
        import requests  # noqa: PLC0415

        net_errors: tuple[type[BaseException], ...] = (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
        )
    except ImportError:  # pragma: no cover
        net_errors = ()
    if net_errors and isinstance(exc, net_errors):
        return KIND_NETWORK, f"连不上 NASA 登录服务（网络超时或被阻断）：{name}: {text}"
    if "timed out" in low or "connection" in low and "refused" in low:
        return KIND_NETWORK, f"连不上 NASA 登录服务（网络超时或被阻断）：{name}: {text}"

    # ③ URS 回了话：分清「口令不对」和「服务端异常」
    if "invalid_credentials" in low or "invalid user credentials" in low:
        return KIND_CREDENTIAL, f"NASA 拒绝了你的用户名或口令（URS 回文：{_urs_tail(text)}）"
    if "authentication with earthdata login failed" in low:
        # URS 有回文、但不是「凭据无效」——那是服务侧的问题。
        tail = text.strip().splitlines()[-1][:160]
        return KIND_SERVICE, f"NASA 登录服务返回了异常（不是你的口令不对）：{tail}"

    # ③b URS 明说「拒绝了凭据」，但没带可解析的回文 → 仍然是凭据问题
    # （判据要能解释反例：这条规则**只**认「URS + 拒绝」的组合，
    #   中文「连接被拒绝」这种网络错误不会被它误判成口令不对。）
    if ("拒绝" in text and "urs" in low) or ("rejected" in low and "credential" in low):
        return KIND_CREDENTIAL, "NASA 拒绝了你的用户名或口令"

    # ④ earthaccess 说「这条策略拿不到凭据」
    if "LoginStrategyUnavailable" in name:
        return KIND_NOCREDS, f"没找到可用的 Earthdata 凭据：{text}"

    return KIND_UNKNOWN, f"登录失败：{name}: {text}"


def is_auth_valid(auth_obj: Any) -> bool:
    """判断 earthaccess Auth 会话是否仍处于已认证且未过期状态。"""
    if auth_obj is None or not getattr(auth_obj, "authenticated", False):
        return False
    token = getattr(auth_obj, "token", None) or {}
    expires = token.get("expiration_date") if isinstance(token, dict) else None
    if expires:
        try:
            from datetime import datetime, timezone  # noqa: PLC0415

            text = str(expires).replace("Z", "+00:00")
            when = datetime.fromisoformat(text)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if when <= datetime.now(timezone.utc):
                return False
        except Exception:  # noqa: BLE001 - 解析不了就当它还有效，别白白丢会话
            pass
    return True


def _cached_session(earthaccess: Any) -> Any | None:
    """进程里已经**校验过**的会话；没有或已过期就返回 None。"""
    cached = getattr(earthaccess, "_auth", None)
    return cached if is_auth_valid(cached) else None


def _netrc_candidates() -> list[Path]:
    home = Path.home()
    out = [home / ".netrc", home / "_netrc"]
    # earthaccess 在 Windows 上默认读 %USERPROFILE%\_netrc
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        out.append(Path(userprofile) / "_netrc")
        out.append(Path(userprofile) / ".netrc")
    # 去重且保持顺序
    seen: set[str] = set()
    uniq: list[Path] = []
    for p in out:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    return uniq


def _read_netrc_entry(path: Path) -> tuple[str, str] | None:
    if not path.exists():
        return None
    try:
        import netrc  # noqa: PLC0415

        parsed = netrc.netrc(str(path))
    except (ImportError, OSError, Exception):  # noqa: BLE001
        return None
    entry = parsed.authenticators(NETRC_HOST)
    if entry and entry[0]:
        return entry[0], entry[2] or ""
    return None


def netrc_credentials() -> tuple[str, str] | None:
    """从 netrc 文件里取 Earthdata 凭据。

    只做「主机名匹配 + 取出用户名」，密码仅在内存里用于登录，
    绝不打印或写日志。
    """
    for path in _netrc_candidates():
        found = _read_netrc_entry(path)
        if found:
            return found
    return None


def env_credentials() -> tuple[str, str] | None:
    user = os.environ.get(ENV_USER)
    pwd = os.environ.get(ENV_PASS)
    if user and pwd:
        return user, pwd
    return None


def netrc_credential_file() -> Path | None:
    """指出 Earthdata 凭据实际来自哪个文件（只报路径，不回传内容）。

    Windows 上 earthaccess 默认读 ``%USERPROFILE%\\_netrc``（**下划线**），
    而 ``podaac-data-subscriber`` 只认 ``~/.netrc``（**点**）——两者不一致。
    适配层需要知道到底是哪一个文件在起作用，才能把它转成订阅器认得的形状。
    """
    for path in _netrc_candidates():
        if _read_netrc_entry(path) is not None:
            return path
    return None


def credential_sources() -> list[dict[str, Any]]:
    """列出凭据来源状态，用于界面上的「凭据」诊断面板。"""
    sources = []
    env = env_credentials()
    sources.append(
        {
            "id": "environment",
            "label": f"环境变量 {ENV_USER} / {ENV_PASS}",
            "available": env is not None,
            "detail": (f"已找到用户 {env[0]}" if env else "未设置"),
        }
    )
    for path in _netrc_candidates():
        exists = path.exists()
        entry = _read_netrc_entry(path) if exists else None
        has = entry is not None
        sources.append(
            {
                "id": f"netrc:{path.name}",
                "label": f"netrc · {path}",
                "available": has,
                "detail": ("含 urs.earthdata.nasa.gov 条目" if has else ("文件存在但无 Earthdata 条目" if exists else "文件不存在")),
            }
        )
    token = os.environ.get(ENV_TOKEN)
    sources.append(
        {
            "id": "token",
            "label": f"环境变量 {ENV_TOKEN}",
            "available": bool(token),
            "detail": "已设置" if token else "未设置",
        }
    )
    return sources


def login(interactive: bool = False, persist: bool = False) -> AuthResult:
    """按 已缓存会话 → env → netrc → 令牌 → 交互 的顺序尝试登录。"""
    try:
        import earthaccess  # noqa: PLC0415
    except ImportError as exc:
        kind, message = _classify_error(exc)
        return AuthResult(False, message=message, kind=kind)

    # 0) 进程里已经有**校验过**的会话 → 直接用，不再打网络。
    # M27：以前每次开页都要真打一次 URS（earthaccess 硬编码 10 秒超时），
    # 网络一抖就把「连不上」说成「凭据被拒绝」。有会话就别再去问 NASA 了。
    cached = _cached_session(earthaccess)
    if cached is not None:
        return AuthResult(
            True,
            strategy="cached",
            username=getattr(cached, "username", "") or "",
            message="已连接 NASA Earthdata",
            auth=cached,
        )

    last: AuthResult | None = None
    found = False

    # 1) 显式环境变量
    creds = env_credentials()
    found = creds is not None
    if creds:
        result = _try_login(earthaccess, strategy="password", username=creds[0], password=creds[1])
        if result.ok:
            return result
        last = result

    # 2) netrc
    creds = netrc_credentials()
    found = found or creds is not None
    if creds:
        result = _try_login(earthaccess, strategy="password", username=creds[0], password=creds[1])
        if result.ok:
            return result
        last = result
        # 再问一次「netrc 策略」：**不能省**。
        # `netrc_credentials()` 读的是 `_netrc_candidates()` 里第一个匹配的文件，
        # 而 netrc 策略读的是 **earthaccess 自己**按平台规则挑的那份——两者可能不是同一份。
        # （M27 实施中一度按「同一组口令问两次没意义」把它省掉了，
        #   结果 M26 的 Q7/Q7b/Q10 三条判据当场变红——回落分支真的走不到了。）
        alt = _try_login(earthaccess, strategy="netrc")
        if alt.ok:
            return alt
        last = alt

    # 3) 令牌兜底：环境里有 EARTHDATA_TOKEN 时它就是有效凭据
    # （earthaccess 的 _get_credentials 拿到令牌就直接判定已认证，不发请求）。
    if os.environ.get(ENV_TOKEN):
        result = _try_login(earthaccess, strategy="environment")
        if result.ok:
            return result
        last = result

    # 4) 交互式
    if interactive:
        try:
            username = input("NASA Earthdata 用户名: ").strip()
        except (EOFError, KeyboardInterrupt):
            return AuthResult(False, message="已取消登录", kind=KIND_UNKNOWN)
        if not username:
            return AuthResult(False, message="未提供用户名", kind=KIND_NOCREDS)
        try:
            password = getpass.getpass("NASA Earthdata 密码: ").strip()
        except (EOFError, KeyboardInterrupt):
            return AuthResult(False, message="已取消登录", kind=KIND_UNKNOWN)
        result = _try_login(earthaccess, strategy="password", username=username, password=password)
        if result.ok and persist:
            _persist_netrc(username, password)
        return result

    return AuthResult(
        False,
        message=_failure_message(last, found),
        kind=last.kind if last is not None else KIND_NOCREDS,
    )


def _failure_message(last: AuthResult | None, found: bool) -> str:
    """把失败原因说清楚——**不猜**是哪一环坏了。

    判据纪律：提示只说已经发生的事。
    「没能校验」和「校验了、不对」是两回事，不能混成一句「口令不对」。
    """
    kind = last.kind if last is not None else KIND_NOCREDS
    if kind == KIND_CREDENTIAL:
        return (
            "找到了 Earthdata 凭据，但 NASA 没有认（用户名或口令不对）。"
            "若你刚改过 NASA 密码，请在界面重新登录，并勾选"
            "「同时更新本机凭据（netrc）」把新密码写回 netrc。"
        )
    if kind == KIND_NETWORK:
        return (
            "连不上 NASA 登录服务（网络超时或被阻断），**这次没能校验你的凭据**——"
            "不是密码错了。请检查网络/代理后重试。"
        )
    if kind == KIND_SERVICE:
        return (
            "NASA 登录服务暂时返回了异常，**这次没能校验你的凭据**——"
            "不是密码错了。稍后重试即可。"
        )
    if kind == KIND_MISSING:
        return last.message if last is not None else "earthaccess 未安装"
    if kind == KIND_NOCREDS:
        return (
            "未找到 Earthdata 凭据。请设置环境变量 "
            f"{ENV_USER} / {ENV_PASS}，或在 netrc 中写入 machine {NETRC_HOST} 条目。"
        )
    if last is not None and found:
        # 说不出是哪一环坏了 → **不猜**，但也得给得出下一步。
        return (
            f"{last.message}。找到了 Earthdata 凭据，但这次没能确认 NASA 是否认它——"
            "请在界面重新登录；若你刚改过 NASA 密码，"
            "勾选「同时更新本机凭据（netrc）」把新密码写回 netrc。"
        )
    return last.message if last is not None else "登录失败"


def login_with_credentials(username: str, password: str, persist: bool = False) -> AuthResult:
    """用显式凭据登录（界面登录用，M5）。

    凭据只在内存中交给 earthaccess，绝不打印、不写日志、不落盘。

    M26 两件事：

    1. **显式凭据被 URS 拒绝时自动回落到本机 netrc**。
       旧实现只报一句「Earthdata 拒绝了该凭据」，用户看着像凭据坏了——
       可他本机 netrc 里的凭据明明是好的（实测仍在下载大文件）。
    2. **写盘必须由用户显式勾选**（``persist``）。
       默认不动用户磁盘上的凭据文件——改凭据是用户自己的决定。

    M26b 更正一件事：**「登录成功」现在等于「NASA 认了这组口令」**。
    第一轮把「输错密码也显示已连接」归因成「URS 令牌复用时不校验口令」，
    那个归因**是错的**——真机复核证明 URS 每次都校验口令
    （错密码 → 401 ``invalid_credentials``）；真正的原因是
    **earthaccess 客户端的模块级会话缓存**：进程登录过一次之后，
    ``earthaccess.login()`` 直接返回缓存会话，**根本不向 NASA 发请求**。
    现在显式凭据一律用**全新会话**去校验（见 :func:`_try_login`），
    所以「成功」=「NASA 认了这组口令」，写回 netrc 也就不会存下没验过的密码。
    """
    try:
        import earthaccess  # noqa: PLC0415
    except ImportError as exc:
        kind, message = _classify_error(exc)
        return AuthResult(False, message=message, kind=kind)

    result = _try_login(earthaccess, strategy="password", username=username, password=password)
    if result.ok:
        message = "已连接 NASA Earthdata"
        same = netrc_credentials()
        if same and same[0] == username and same[1] == password:
            message += "（本机 netrc 已是这组凭据）"
        elif same and same[0] == username:
            # M26b：这句话原来是「NASA 那边还有有效令牌，本次并没有真正校验你输入的密码」。
            # 那个说法是**错的**，而且是我自己写错的：第一轮把「输错密码也显示已连接」
            # 归因成「URS 令牌复用不校验口令」，真机一跑就露馅——那是
            # **earthaccess 客户端的模块级会话缓存**（进程登录过就不再发请求），
            # URS 这一侧其实每次都校验口令（错密码 → 401 invalid_credentials）。
            # 现在显式登录用的是**全新会话**，成功就意味着 NASA 认了这组口令。
            message += (
                "（本机 netrc 里存的是同一账号的**另一组密码**；"
                "这次已按你刚输入的这组登录 NASA。"
                "若要把新密码写回本机，请勾选「同时更新本机凭据」再登录一次）"
            )
        if persist:
            try:
                saved = _persist_netrc(username, password)
            except Exception:  # noqa: BLE001 - 存盘失败不该让登录整体失败
                saved = []
            if saved:
                message += f"；新凭据已写入 {saved[0].name}"
            else:
                message += "；本机凭据写入失败（目录不可写？）"
        return AuthResult(
            True,
            strategy=result.strategy,
            username=result.username,
            message=message,
            auth=result.auth,
        )

    # 回落：已缓存会话 → 环境变量 → netrc → 令牌（不交互，界面场景不能等 stdin）
    fallback = login(interactive=False)
    if fallback.ok:
        # 回落用的是**哪一组**凭据，得说准：
        # 本机 netrc 那组 →「本机凭据」；已经连着的那个会话 →「已连接的会话」。
        # （判据 R2a 要的是「已改用本机凭据」这几个字——别为了"更精确"把关键词丢了。）
        netrc = netrc_credentials()
        same_as_netrc = bool(netrc) and netrc[0] == fallback.username
        source = "本机凭据" if same_as_netrc else "本机已连接的会话"
        return AuthResult(
            True,
            strategy=fallback.strategy,
            username=fallback.username,
            message=(
                f"你输入的密码未通过 NASA 校验，已改用{source}（{fallback.username}）连接。"
                "下载不受影响。"
            ),
            auth=fallback.auth,
        )
    # M27：失败也要分因——「没能问成 NASA」和「问成了、NASA 不认」不是一回事。
    if result.kind in (KIND_NETWORK, KIND_SERVICE):
        tail = "；本机凭据这条路也走不通（同一个 NASA 登录服务）。"
    elif result.kind == KIND_CREDENTIAL:
        tail = (
            "；本机 netrc 里的凭据也未通过校验。"
            "若你刚改过 NASA 密码，请确认 netrc 里的密码已更新"
            "（在界面重新登录会用新密码写回 netrc）。"
        )
    elif result.kind == KIND_MISSING:
        tail = "；本机凭据这条路也走不通（当前环境缺 earthaccess）。"
    else:
        tail = "；本机凭据也没能连上。"
    return AuthResult(
        False,
        strategy=result.strategy,
        message=f"{result.message}{tail}",
        kind=result.kind,
    )


def _try_login(earthaccess: Any, strategy: str, username: str = "", password: str = "") -> AuthResult:
    kwargs: dict[str, Any] = {"strategy": strategy}
    restore: dict[str, str | None] = {}
    explicit = bool(username and password)
    try:
        with _ENV_AUTH_LOCK:
            if explicit:
                for key, value in ((ENV_USER, username), (ENV_PASS, password)):
                    restore[key] = os.environ.get(key)
                    os.environ[key] = value
                restore[ENV_TOKEN] = os.environ.get(ENV_TOKEN)
                os.environ.pop(ENV_TOKEN, None)
                kwargs["strategy"] = "environment"
            try:
                if explicit:
                    fresh = earthaccess.Auth()
                    logged = fresh.login(**kwargs)
                    auth = logged if logged is not None else fresh
                else:
                    cached = _cached_session(earthaccess)
                    auth = cached if cached is not None else earthaccess.login(**kwargs)
            finally:
                for key, value in restore.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
    except Exception as exc:  # noqa: BLE001 - earthaccess 会抛多种异常
        kind, message = _classify_error(exc)
        return AuthResult(False, strategy=strategy, message=message, kind=kind)
    if auth is not None and getattr(auth, "authenticated", False):
        if explicit:
            try:
                earthaccess._auth = auth  # noqa: SLF001 - 公开 API 做不到，只能换掉单例
            except Exception:  # noqa: BLE001 - 换不掉也不该让登录失败
                pass
        return AuthResult(
            True,
            strategy=strategy,
            username=username or getattr(auth, "username", "") or "",
            message="已连接 NASA Earthdata",
            auth=auth,
        )
    return AuthResult(False, strategy=strategy, message="Earthdata 拒绝了该凭据", kind=KIND_CREDENTIAL)


def persist_netrc_entry(host: str, username: str, password: str) -> list[Path]:
    """原子更新 netrc 中指定主机条目，保留其他主机、default 与 macdef 宏定义。"""
    import netrc  # noqa: PLC0415

    candidates: list[Path] = []
    home = Path.home()
    candidates.extend([home / ".netrc", home / "_netrc"])
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        up = Path(userprofile)
        candidates.extend([up / "_netrc", up / ".netrc"])
    seen: set[str] = set()
    targets: list[Path] = []
    for p in candidates:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            targets.append(p)

    written: list[Path] = []
    for path in targets:
        try:
            hosts: dict[str, tuple[str, str | None, str | None]] = {}
            macros: dict[str, list[str]] = {}
            if path.exists():
                try:
                    parsed = netrc.netrc(str(path))
                    hosts = dict(parsed.hosts)
                    macros = dict(parsed.macros)
                except (OSError, netrc.NetrcParseError):
                    hosts = {}
                    macros = {}
            hosts[host] = (username, "", password)
            lines: list[str] = []
            for h_name, entry in hosts.items():
                login_u, account, pwd = entry
                lines.append("default" if h_name == "default" else f"machine {h_name}")
                if login_u:
                    lines.append(f"\tlogin {login_u}")
                if account:
                    lines.append(f"\taccount {account}")
                if pwd:
                    lines.append(f"\tpassword {pwd}")
                lines.append("")
            for m_name, m_lines in macros.items():
                lines.append(f"macdef {m_name}")
                for ml in m_lines:
                    lines.append(ml.rstrip("\r\n"))
                lines.append("")
            content = ("\n".join(lines) + "\n") if lines else ""
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(content)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, path)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            written.append(path)
        except OSError:
            continue
    return written


def _persist_netrc(username: str, password: str) -> list[Path]:
    """把 Earthdata 凭据写入 netrc（权限 600）。仅在用户显式要求时调用。"""
    return persist_netrc_entry(NETRC_HOST, username, password)
