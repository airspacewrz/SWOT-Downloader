"""OTA 版本比较、配置校验与双源 Manifest 拉取单元测试（全离线）。"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import tempfile
import threading
import unittest
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
import urllib.request

from swot_tool.ota import current_version, is_enabled
from swot_tool.ota.config import (
    DEFAULT_GITHUB_REPO,
    OtaConfig,
    _normalize_config,
    auth_token,
    load_config,
    parse_bool,
    save_config,
    validate_github_repo,
    validate_url,
)
from swot_tool.ota.downloader import (
    _SafeAuthRedirectHandler as DlRedirectHandler,
    _download_headers_for,
)
from swot_tool.ota.manifest import (
    OtaError,
    _SafeAuthRedirectHandler as ManifestRedirectHandler,
    check_min_python,
    compare_semver,
    fetch_latest_release,
    is_newer_version,
    parse_manifest_dict,
    parse_semver,
)


class SemVerAndCompatTests(unittest.TestCase):
    def test_semver_ordering_and_prerelease(self) -> None:
        self.assertEqual(parse_semver("v1.2.3+build.9").normalized, "1.2.3")
        self.assertTrue(is_newer_version("1.1.0", "1.0.0"))
        self.assertTrue(is_newer_version("v1.0.1", "1.0.0"))
        self.assertFalse(is_newer_version("1.0.0", "1.0.0"))
        self.assertFalse(is_newer_version("0.9.9", "1.0.0"))

        # SemVer 2.0.0 预发布优先级规则
        self.assertEqual(compare_semver("1.2.0-rc.1", "1.2.0"), -1)
        self.assertEqual(compare_semver("1.2.0-1", "1.2.0-alpha"), -1)
        self.assertEqual(compare_semver("1.2.0-alpha.1", "1.2.0-alpha.beta"), -1)
        self.assertEqual(compare_semver("1.2.0-beta.2", "1.2.0-rc.1"), -1)

    def test_invalid_semver_rejected(self) -> None:
        for bad in ("", "1.2", "v1.02.0", "1.0.0-01", "latest"):
            with self.assertRaises(OtaError):
                parse_semver(bad)

    def test_min_python_check(self) -> None:
        ok, msg = check_min_python("3.10", current=(3, 13, 5))
        self.assertTrue(ok)
        self.assertEqual(msg, "")

        ok2, msg2 = check_min_python("3.99", current=(3, 13, 5))
        self.assertFalse(ok2)
        self.assertIn("3.99", msg2)

        ok3, msg3 = check_min_python("invalid", current=(3, 13, 5))
        self.assertFalse(ok3)
        self.assertIn("min_python", msg3)


class ConfigAndFlagTests(unittest.TestCase):
    def test_feature_flag_respects_env(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SWOT_ENABLE_OTA", None)
            from swot_tool import ota as ota_pkg

            self.assertEqual(is_enabled(), ota_pkg.DEFAULT_ENABLED)
        with mock.patch.dict(os.environ, {"SWOT_ENABLE_OTA": "1"}):
            self.assertTrue(is_enabled())
        with mock.patch.dict(os.environ, {"SWOT_ENABLE_OTA": "0"}):
            self.assertFalse(is_enabled())
        self.assertTrue(current_version())

    def test_url_and_repo_validation(self) -> None:
        self.assertEqual(validate_url("https://example.com/ota.json"), "https://example.com/ota.json")
        self.assertEqual(validate_url("http://127.0.0.1:9999/ota.json"), "http://127.0.0.1:9999/ota.json")
        self.assertEqual(validate_url("http://localhost:8080/ota.json"), "http://localhost:8080/ota.json")

        for bad_url in (
            "",
            "http://example.com/ota.json",
            "file:///C:/ota.json",
            "ftp://example.com/a.zip",
            "javascript:alert(1)",
        ):
            with self.assertRaises(ValueError):
                validate_url(bad_url)

        self.assertEqual(validate_github_repo("my-org/swot-console"), "my-org/swot-console")
        self.assertEqual(validate_github_repo("", allow_empty=True), "")
        for bad_repo in ("onlyone", "a/b/c", "../evil", "https://github.com/a/b", "a/b c"):
            with self.assertRaises(ValueError):
                validate_github_repo(bad_repo)

    def test_config_persistence_never_stores_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            default_cfg = load_config(root)
            self.assertEqual(default_cfg.github_repo, DEFAULT_GITHUB_REPO)
            self.assertEqual(default_cfg.github_repo, "airspacewrz/SWOT-Downloader")
            self.assertTrue(default_cfg.is_configured())
            self.assertFalse(OtaConfig(source_mode="github", github_repo="").is_configured())
            self.assertFalse(OtaConfig(source_mode="disabled").is_configured())

            with mock.patch.dict(os.environ, {"SWOT_OTA_TOKEN": "ghp_secret_test_value"}):
                self.assertEqual(auth_token(), "ghp_secret_test_value")
                saved = save_config(
                    root,
                    OtaConfig(
                        source_mode="github",
                        github_repo="owner/repo",
                        auto_check=True,
                        allow_prerelease=False,
                        check_interval_hours=12,
                    ),
                )
                self.assertTrue(saved.is_configured())
                raw_text = (root / ".ota" / "config.json").read_text(encoding="utf-8")
                self.assertNotIn("ghp_secret_test_value", raw_text)
                self.assertNotIn("token", raw_text.lower())

            reloaded = load_config(root)
            self.assertEqual(reloaded.github_repo, "owner/repo")
            self.assertEqual(reloaded.check_interval_hours, 12)

    def test_parse_bool_and_normalize_config(self) -> None:
        for val in (True, 1, "true", "TRUE", "1", "yes", "on"):
            self.assertIs(parse_bool(val), True)
        for val in (False, 0, "false", "FALSE", "0", "no", "off"):
            self.assertIs(parse_bool(val), False)
        for bad in ("maybe", "", None, 2, [], {}):
            with self.assertRaises(ValueError):
                parse_bool(bad, field_name="auto_check")

        cfg = _normalize_config({
            "source_mode": "github",
            "github_repo": "owner/repo",
            "auto_check": "false",
            "allow_prerelease": "0",
        })
        self.assertIs(cfg.auto_check, False)
        self.assertIs(cfg.allow_prerelease, False)

        # 非法字符串应回退到默认值而非按非空串误判为 True
        cfg_fallback = _normalize_config({"auto_check": "maybe", "allow_prerelease": "invalid"})
        self.assertIs(cfg_fallback.auto_check, True)
        self.assertIs(cfg_fallback.allow_prerelease, False)


class ManifestAndSourceFetchTests(unittest.TestCase):
    VALID_SHA = hashlib.sha256(b"dummy-zip-bytes").hexdigest()

    def test_parse_manifest_requires_sha256_and_https(self) -> None:
        rel = parse_manifest_dict({
            "version": "1.2.0",
            "asset_url": "https://cdn.example.com/swot-1.2.0.zip",
            "sha256": self.VALID_SHA,
            "size_bytes": 1234,
            "min_python": "3.10",
            "notes": "- 修复若干问题",
        })
        self.assertEqual(rel.version, "1.2.0")
        self.assertEqual(rel.sha256, self.VALID_SHA)

        with self.assertRaises(OtaError) as ctx1:
            parse_manifest_dict({
                "version": "1.2.0",
                "asset_url": "https://cdn.example.com/swot-1.2.0.zip",
            })
        self.assertEqual(ctx1.exception.code, "missing_sha256")

        with self.assertRaises(OtaError) as ctx2:
            parse_manifest_dict({
                "version": "1.2.0",
                "asset_url": "http://cdn.example.com/swot-1.2.0.zip",
                "sha256": self.VALID_SHA,
            })
        self.assertEqual(ctx2.exception.code, "invalid_manifest")

        with self.assertRaises(OtaError) as ctx3:
            parse_manifest_dict({
                "version": "1.2.0-beta.1",
                "asset_url": "https://cdn.example.com/swot-1.2.0-beta.1.zip",
                "sha256": self.VALID_SHA,
            }, allow_prerelease=False)
        self.assertEqual(ctx3.exception.code, "prerelease_disallowed")

    def test_fetch_github_release_via_manifest_asset_and_fallback_sha(self) -> None:
        # 场景 A：GitHub Release 附带 ota-manifest.json
        release_with_manifest = {
            "tag_name": "v1.3.0",
            "prerelease": False,
            "draft": False,
            "body": "Release notes from GitHub",
            "published_at": "2026-11-26T00:00:00Z",
            "html_url": "https://github.com/org/swot/releases/tag/v1.3.0",
            "assets": [
                {
                    "name": "ota-manifest.json",
                    "browser_download_url": "https://github.com/org/swot/releases/download/v1.3.0/ota-manifest.json",
                }
            ],
        }
        manifest_bytes = json.dumps({
            "version": "1.3.0",
            "asset_url": "https://github.com/org/swot/releases/download/v1.3.0/swot-1.3.0.zip",
            "sha256": self.VALID_SHA,
            "min_python": "3.10",
        }).encode("utf-8")

        def fetcher_a(url: str, _hdrs: dict[str, str], _timeout: float) -> bytes:
            if url.endswith("/releases/latest"):
                return json.dumps(release_with_manifest).encode("utf-8")
            if url.endswith("/ota-manifest.json"):
                return manifest_bytes
            raise AssertionError(f"unexpected url: {url}")

        cfg = OtaConfig(source_mode="github", github_repo="org/swot")
        rel_a = fetch_latest_release(cfg, fetcher=fetcher_a)
        self.assertEqual(rel_a.version, "1.3.0")
        self.assertEqual(rel_a.notes, "Release notes from GitHub")
        self.assertEqual(rel_a.source, "github")

        # 场景 B：GitHub Release 无 ota-manifest.json，但有成对 .zip + .sha256
        release_pair = {
            "tag_name": "v1.4.0",
            "prerelease": False,
            "draft": False,
            "body": "Pair notes",
            "assets": [
                {
                    "name": "swot-console-1.4.0.zip",
                    "size": 999,
                    "browser_download_url": "https://github.com/org/swot/releases/download/v1.4.0/swot-console-1.4.0.zip",
                },
                {
                    "name": "swot-console-1.4.0.zip.sha256",
                    "browser_download_url": "https://github.com/org/swot/releases/download/v1.4.0/swot-console-1.4.0.zip.sha256",
                },
            ],
        }

        def fetcher_b(url: str, _hdrs: dict[str, str], _timeout: float) -> bytes:
            if url.endswith("/releases/latest"):
                return json.dumps(release_pair).encode("utf-8")
            if url.endswith(".sha256"):
                return f"{self.VALID_SHA}  swot-console-1.4.0.zip\n".encode("utf-8")
            raise AssertionError(f"unexpected url: {url}")

        rel_b = fetch_latest_release(cfg, fetcher=fetcher_b)
        self.assertEqual(rel_b.version, "1.4.0")
        self.assertEqual(rel_b.sha256, self.VALID_SHA)
        self.assertEqual(rel_b.size_bytes, 999)

        # 场景 C：GitHub Release 只有 .zip 没有 .sha256 -> 严格拒绝
        release_no_sha = {
            "tag_name": "v1.5.0",
            "prerelease": False,
            "draft": False,
            "assets": [
                {
                    "name": "swot-console-1.5.0.zip",
                    "browser_download_url": "https://github.com/org/swot/releases/download/v1.5.0/swot-console-1.5.0.zip",
                }
            ],
        }
        with self.assertRaises(OtaError) as ctx:
            fetch_latest_release(
                cfg,
                fetcher=lambda _u, _h, _t: json.dumps(release_no_sha).encode("utf-8"),
            )
        self.assertEqual(ctx.exception.code, "missing_sha256")

    def test_fetch_custom_manifest_over_loopback_gzip_http(self) -> None:
        payload = gzip.compress(json.dumps({
            "version": "2.0.0",
            "asset_url": "https://cdn.example.com/swot-2.0.0.zip",
            "sha256": self.VALID_SHA,
            "notes": "Gzip 响应正常解压",
        }).encode("utf-8"))

        class MockHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/ota-manifest.json":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                elif self.path == "/rate-limit":
                    self.send_response(403)
                    self.send_header("X-RateLimit-Remaining", "0")
                    self.end_headers()
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        srv = HTTPServer(("127.0.0.1", 0), MockHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            cfg = OtaConfig(source_mode="manifest", manifest_url=f"http://127.0.0.1:{port}/ota-manifest.json")
            rel = fetch_latest_release(cfg)
            self.assertEqual(rel.version, "2.0.0")
            self.assertEqual(rel.notes, "Gzip 响应正常解压")

            cfg_rl = OtaConfig(source_mode="manifest", manifest_url=f"http://127.0.0.1:{port}/rate-limit")
            with self.assertRaises(OtaError) as ctx:
                fetch_latest_release(cfg_rl)
            self.assertEqual(ctx.exception.code, "rate_limited")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_private_repo_api_asset_urls_and_headers(self) -> None:
        manifest_api_url = "https://api.github.com/repos/org/priv/releases/assets/101"
        zip_api_url = "https://api.github.com/repos/org/priv/releases/assets/102"
        sha_api_url = "https://api.github.com/repos/org/priv/releases/assets/103"

        release_manifest = {
            "tag_name": "v1.6.0",
            "prerelease": False,
            "draft": False,
            "body": "Private release",
            "assets": [
                {
                    "name": "ota-manifest.json",
                    "url": manifest_api_url,
                    "browser_download_url": "https://github.com/org/priv/releases/download/v1.6.0/ota-manifest.json",
                },
                {
                    "name": "swot-console-1.6.0.zip",
                    "url": zip_api_url,
                    "browser_download_url": "https://github.com/org/priv/releases/download/v1.6.0/swot-console-1.6.0.zip",
                },
            ],
        }
        manifest_bytes = json.dumps({
            "version": "1.6.0",
            "asset_url": "https://github.com/org/priv/releases/download/v1.6.0/swot-console-1.6.0.zip",
            "sha256": self.VALID_SHA,
            "min_python": "3.12",
        }).encode("utf-8")

        calls: list[tuple[str, dict[str, str]]] = []

        def fetcher_manifest(url: str, hdrs: dict[str, str], _timeout: float) -> bytes:
            calls.append((url, dict(hdrs)))
            if url.endswith("/releases/latest"):
                return json.dumps(release_manifest).encode("utf-8")
            if url == manifest_api_url:
                return manifest_bytes
            raise AssertionError(f"unexpected url: {url}")

        with mock.patch.dict(os.environ, {"SWOT_OTA_TOKEN": "ghp_priv_secret"}):
            cfg = OtaConfig(source_mode="github", github_repo="org/priv")
            rel = fetch_latest_release(cfg, fetcher=fetcher_manifest)
            self.assertEqual(rel.asset_url, zip_api_url)
            self.assertEqual(calls[1][0], manifest_api_url)
            self.assertEqual(calls[1][1].get("Accept"), "application/octet-stream")
            self.assertEqual(calls[1][1].get("Authorization"), "Bearer ghp_priv_secret")

            dl_hdrs = _download_headers_for(zip_api_url)
            self.assertEqual(dl_hdrs["Accept"], "application/octet-stream")
            self.assertEqual(dl_hdrs["Authorization"], "Bearer ghp_priv_secret")

            # Fallback .zip + .sha256 pair on private repo also uses API asset URLs
            release_pair = {
                "tag_name": "v1.7.0",
                "prerelease": False,
                "draft": False,
                "assets": [
                    {
                        "name": "swot-console-1.7.0.zip",
                        "size": 555,
                        "url": zip_api_url,
                        "browser_download_url": "https://github.com/org/priv/releases/download/v1.7.0/swot-console-1.7.0.zip",
                    },
                    {
                        "name": "swot-console-1.7.0.zip.sha256",
                        "url": sha_api_url,
                        "browser_download_url": "https://github.com/org/priv/releases/download/v1.7.0/swot-console-1.7.0.zip.sha256",
                    },
                ],
            }
            pair_calls: list[tuple[str, dict[str, str]]] = []

            def fetcher_pair(url: str, hdrs: dict[str, str], _timeout: float) -> bytes:
                pair_calls.append((url, dict(hdrs)))
                if url.endswith("/releases/latest"):
                    return json.dumps(release_pair).encode("utf-8")
                if url == sha_api_url:
                    return f"{self.VALID_SHA}  swot-console-1.7.0.zip\n".encode("utf-8")
                raise AssertionError(f"unexpected url: {url}")

            rel_pair = fetch_latest_release(cfg, fetcher=fetcher_pair)
            self.assertEqual(rel_pair.asset_url, zip_api_url)
            self.assertEqual(pair_calls[1][0], sha_api_url)
            self.assertEqual(pair_calls[1][1].get("Accept"), "application/octet-stream")
            self.assertEqual(pair_calls[1][1].get("Authorization"), "Bearer ghp_priv_secret")

    def test_cross_host_redirect_strips_authorization_and_accept(self) -> None:
        for handler_cls in (ManifestRedirectHandler, DlRedirectHandler):
            handler = handler_cls()
            req = urllib.request.Request(
                "https://api.github.com/repos/org/repo/releases/assets/1",
                headers={
                    "Authorization": "Bearer secret_tok",
                    "Accept": "application/octet-stream",
                },
                method="GET",
            )
            msg = Message()

            same_host = handler.redirect_request(
                req, None, 302, "Found", msg, "https://api.github.com/other/path"
            )
            self.assertIsNotNone(same_host)
            self.assertEqual(same_host.get_header("Authorization"), "Bearer secret_tok")
            self.assertEqual(same_host.get_header("Accept"), "application/octet-stream")

            cross_host = handler.redirect_request(
                req, None, 302, "Found", msg, "https://objects.githubusercontent.com/signed/blob"
            )
            self.assertIsNotNone(cross_host)
            self.assertFalse(cross_host.has_header("Authorization"))
            self.assertFalse(cross_host.has_header("Accept"))

    def test_allow_prerelease_picks_highest_semver_and_skips_invalid(self) -> None:
        releases_payload = [
            {
                "tag_name": "v9.0.0",
                "draft": True,
                "prerelease": False,
                "assets": [
                    {"name": "a.zip", "browser_download_url": "https://example.com/9.zip"},
                    {"name": "a.zip.sha256", "browser_download_url": "https://example.com/9.sha256"},
                ],
            },
            {
                "tag_name": "nightly",
                "draft": False,
                "prerelease": True,
                "assets": [],
            },
            {
                "tag_name": "v1.2.0-rc.1",
                "draft": False,
                "prerelease": True,
                "assets": [
                    {"name": "swot-1.2.0-rc.1.zip", "browser_download_url": "https://github.com/o/r/releases/download/v1.2.0-rc.1/swot-1.2.0-rc.1.zip"},
                    {"name": "swot-1.2.0-rc.1.zip.sha256", "browser_download_url": "https://github.com/o/r/releases/download/v1.2.0-rc.1/swot-1.2.0-rc.1.zip.sha256"},
                ],
            },
            {
                "tag_name": "v1.1.0",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {"name": "swot-1.1.0.zip", "browser_download_url": "https://github.com/o/r/releases/download/v1.1.0/swot-1.1.0.zip"},
                    {"name": "swot-1.1.0.zip.sha256", "browser_download_url": "https://github.com/o/r/releases/download/v1.1.0/swot-1.1.0.zip.sha256"},
                ],
            },
            {
                "tag_name": "v1.2.0-rc.2",
                "draft": False,
                "prerelease": True,
                "assets": [
                    {"name": "swot-1.2.0-rc.2.zip", "browser_download_url": "https://github.com/o/r/releases/download/v1.2.0-rc.2/swot-1.2.0-rc.2.zip"},
                    {"name": "swot-1.2.0-rc.2.zip.sha256", "browser_download_url": "https://github.com/o/r/releases/download/v1.2.0-rc.2/swot-1.2.0-rc.2.zip.sha256"},
                ],
            },
        ]

        def fetcher(url: str, _hdrs: dict[str, str], _timeout: float) -> bytes:
            if "/releases?per_page=10" in url:
                return json.dumps(releases_payload).encode("utf-8")
            if url.endswith("swot-1.2.0-rc.2.zip.sha256"):
                return f"{self.VALID_SHA}  swot-1.2.0-rc.2.zip\n".encode("utf-8")
            raise AssertionError(f"unexpected url: {url}")

        cfg = OtaConfig(source_mode="github", github_repo="o/r", allow_prerelease=True)
        rel = fetch_latest_release(cfg, fetcher=fetcher)
        self.assertEqual(rel.version, "1.2.0-rc.2")
        self.assertTrue(rel.prerelease)


if __name__ == "__main__":
    unittest.main()
