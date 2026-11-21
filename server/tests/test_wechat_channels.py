from __future__ import annotations

# ruff: noqa: E402 -- keep direct unittest execution working before app imports.

from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.core.config import Settings
from app.core.errors import ProviderAppError, ValidationAppError
from app.api.deps import build_container
from app.main import app
from app.domain.models import DeliveryMode
from app.extractors.wechat_channels_provider import WechatChannelsProvider
from app.services.url_tools import (
    detect_source_platform,
    normalize_extraction_source_url,
    normalize_source_url,
)
from app.services.wechat_channels_cookies import WechatChannelsCookieService


def _response(url: str, *, payload: object, status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code, request=httpx.Request("POST", url), json=payload)


class WechatChannelsUrlTests(unittest.TestCase):
    def test_normalizes_both_share_url_forms_and_preserves_id(self) -> None:
        first = "https://weixin.qq.com/sph/abcDEF_123"
        second = "https://channels.weixin.qq.com/finder-preview/pages/sph?id=abcDEF_123"
        self.assertEqual(detect_source_platform(first), "wechat_channels")
        self.assertEqual(detect_source_platform(second), "wechat_channels")
        self.assertEqual(normalize_source_url(first), first)
        self.assertEqual(normalize_source_url(second), second)
        self.assertEqual(normalize_extraction_source_url(second), second)

    def test_rejects_phishing_credentials_port_and_multi_segment_id(self) -> None:
        cases = (
            "https://weixin.qq.com.evil.test/sph/abc",
            "https://user:pass@weixin.qq.com/sph/abc",
            "https://weixin.qq.com:8443/sph/abc",
            "https://weixin.qq.com/sph/a/b",
            "https://channels.weixin.qq.com/finder-preview/pages/sph?id=a%2Fb",
        )
        for value in cases:
            with self.subTest(value=value):
                with self.assertRaises(ValidationAppError):
                    normalize_source_url(value)


class WechatChannelsCookieTests(unittest.TestCase):
    def test_accepts_only_yuanbao_tencent_domains_and_secure_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cookies.txt"
            service = WechatChannelsCookieService(
                Settings(wechat_channels_cookies_file=path, wechat_channels_cookies_max_bytes=1024)
            )
            content = (
                b"# Netscape HTTP Cookie File\n"
                b"yuanbao.tencent.com\tTRUE\t/\tFALSE\t4102444800\tsession\tvalue\n"
            )
            status = service.save(content)
            self.assertTrue(status.is_configured)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(status.file_size, len(content))

            with self.assertRaises(ValidationAppError):
                service.save(b"evil.test\tTRUE\t/\tFALSE\t4102444800\tx\ty\n")

    def test_rejects_missing_or_expired_cookie_with_clear_message(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = WechatChannelsCookieService(
                Settings(wechat_channels_cookies_file=Path(directory) / "cookies.txt")
            )
            with self.assertRaisesRegex(ValidationAppError, "Cookie"):
                service.save(b"# Netscape HTTP Cookie File\n")
            with self.assertRaisesRegex(ValidationAppError, "过期"):
                service.save(b"yuanbao.tencent.com\tTRUE\t/\tFALSE\t1\tsession\tvalue\n")

    def test_load_cookies_filters_expired_supported_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cookies.txt"
            service = WechatChannelsCookieService(Settings(wechat_channels_cookies_file=path))
            content = (
                b"yuanbao.tencent.com\tTRUE\t/\tFALSE\t1\tstale\told\n"
                b"yuanbao.tencent.com\tTRUE\t/\tFALSE\t4102444800\tlive\tnew\n"
            )
            service.save(content)
            self.assertEqual(service.load_cookies(), [("yuanbao.tencent.com", "/", "live", "new")])


class WechatChannelsProviderTests(unittest.TestCase):
    def test_uses_two_apis_and_selects_highest_safe_video_url(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cookie_path = Path(directory) / "cookies.txt"
            cookie_path.write_text(
                "yuanbao.tencent.com\tTRUE\t/\tFALSE\t4102444800\tsession\tvalue\n",
                encoding="utf-8",
            )
            settings = Settings(wechat_channels_cookies_file=cookie_path, provider_timeout_seconds=5)
            provider = WechatChannelsProvider(settings)
            share_url = "https://weixin.qq.com/sph/abc123"
            client = MagicMock()
            client.post.side_effect = [
                _response(
                    "https://yuanbao.tencent.com/api/weixin/get_parse_result",
                    payload={
                        "code": 0,
                        "data": {
                            "playable_url": "https://channels.weixin.qq.com/finder-preview/pages/feed?eid=feed-eid&token=general-token"
                        },
                    },
                ),
                _response(
                "https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info",
                payload={
                    "errCode": 0,
                    "data": {
                        "feedInfo": {
                            "description": "测试视频",
                            "coverUrl": "https://qpic.cn/cover.jpg",
                            "videoUrl": "https://finder.video.qq.com/video.mp4?encfilekey=k&token=t&junk=x",
                            "width": 1920,
                            "height": 1080,
                            "h264VideoInfo": {
                                "videoUrl": "https://finder.video.qq.com/fallback.mp4",
                                "width": 1280,
                                "height": 720,
                            },
                        },
                        "authorInfo": {"nickname": "作者"},
                    },
                },
                )
            ]
            with patch("app.extractors.wechat_channels_provider.httpx.Client") as factory, patch(
                "app.extractors.wechat_channels_provider.resolve_download_url"
            ) as resolver:
                factory.return_value.__enter__.return_value = client
                resolver.return_value = MagicMock(url="https://finder.video.qq.com/video.mp4?encfilekey=k&token=t", addresses=("1.1.1.1",))
                extracted = provider.extract(share_url)

            self.assertEqual(extracted.provider, "wechat-channels")
            self.assertEqual(extracted.delivery_mode, DeliveryMode.DIRECT)
            self.assertEqual(extracted.direct_url, "https://finder.video.qq.com/video.mp4?encfilekey=k&token=t")
            self.assertEqual(extracted.title, "测试视频")
            self.assertEqual(extracted.author_handle, "作者")
            self.assertEqual(
                extracted.request_headers,
                (("Referer", "https://channels.weixin.qq.com/"),),
            )
            self.assertEqual(client.post.call_count, 2)
            self.assertEqual(
                client.post.call_args_list[0].kwargs["json"],
                {"type": "video_channel_url", "url": share_url, "scene": 1},
            )
            self.assertEqual(
                client.post.call_args_list[1].kwargs["json"],
                {"baseReq": {"generalToken": "general-token"}, "exportId": "feed-eid"},
            )
            feed_request_url = str(client.post.call_args_list[1].args[0])
            self.assertRegex(feed_request_url, r"\?_rid=[0-9a-f]+-[0-9a-f]{8}&")
            self.assertIn(
                "_pageUrl=https%3A%2F%2Fchannels.weixin.qq.com%2Ffinder-preview%2Fpages%2Ffeed",
                feed_request_url,
            )
            yuanbao_headers = client.post.call_args_list[0].kwargs["headers"]
            self.assertEqual(yuanbao_headers["Origin"], "https://yuanbao.tencent.com")
            self.assertEqual(yuanbao_headers["Referer"], "https://yuanbao.tencent.com/")
            self.assertEqual(yuanbao_headers["Content-Type"], "application/json")
            self.assertEqual(yuanbao_headers["X-Requested-With"], "XMLHttpRequest")
            channels_headers = client.post.call_args_list[1].kwargs["headers"]
            self.assertEqual(channels_headers["Origin"], "https://channels.weixin.qq.com")
            self.assertEqual(channels_headers["Content-Type"], "application/json")
            self.assertIn("token=general-token", channels_headers["Referer"])
            self.assertIn("eid=feed-eid", channels_headers["Referer"])

    def test_prefers_h264_video_when_candidates_have_no_quality_metadata(self) -> None:
        provider = WechatChannelsProvider(Settings())
        feed_payload = {
            "errCode": 0,
            "data": {
                "feedInfo": {
                    "videoUrl": "https://finder.video.qq.com/default.mp4?encfilekey=k&token=t",
                    "h264VideoInfo": {
                        "videoUrl": "https://finder.video.qq.com/h264.mp4?encfilekey=k2&token=t2"
                    },
                    "h265VideoInfo": {
                        "videoUrl": "https://finder.video.qq.com/h265.mp4?encfilekey=k3&token=t3"
                    },
                }
            },
        }

        def resolved(value: str, *, source_url: str) -> MagicMock:
            return MagicMock(url=value, addresses=("1.1.1.1",))

        with patch.object(provider._cookies, "load_cookies", return_value=[]), patch.object(
            provider,
            "_request_parse_result",
            return_value={"data": {"playable_url": "https://channels.weixin.qq.com/feed?eid=e&token=t"}},
        ), patch.object(provider, "_request_feed_info", return_value=feed_payload), patch(
            "app.extractors.wechat_channels_provider.resolve_download_url", side_effect=resolved
        ):
            extracted = provider.extract("https://weixin.qq.com/sph/abc")

        self.assertIn("/h264.mp4", extracted.direct_url)

    def test_explicit_unauthorized_and_no_video_errors_are_not_silenced(self) -> None:
        provider = WechatChannelsProvider(Settings())
        with patch.object(provider._cookies, "load_cookies", return_value=[]), patch.object(
            provider, "_request_parse_result", side_effect=ProviderAppError("unauthorized", "Cookie 已失效。")
        ):
            with self.assertRaisesRegex(ProviderAppError, "unauthorized"):
                provider.extract("https://weixin.qq.com/sph/abc123")

    def test_missing_cookie_is_reported_before_network(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            provider = WechatChannelsProvider(
                Settings(wechat_channels_cookies_file=Path(directory) / "missing.txt")
            )
            with self.assertRaisesRegex(ProviderAppError, "macOS"):
                provider.extract("https://weixin.qq.com/sph/abc123")

    def test_api_401_and_no_video_are_explicit_errors(self) -> None:
        provider = WechatChannelsProvider(Settings())
        unauthorized = httpx.Response(
            401,
            request=httpx.Request("POST", "https://yuanbao.tencent.com/api/weixin/get_parse_result"),
        )
        client = MagicMock()
        client.post.return_value = unauthorized
        with self.assertRaisesRegex(ProviderAppError, "Cookie"):
            provider._request_parse_result(client, "https://weixin.qq.com/sph/abc")

        bad_code = MagicMock()
        bad_code.post.return_value = _response(
            "https://yuanbao.tencent.com/api/weixin/get_parse_result",
            payload={"code": 42, "data": {}},
        )
        with self.assertRaisesRegex(ProviderAppError, "code"):
            provider._request_parse_result(bad_code, "https://weixin.qq.com/sph/abc")

        fallback = provider._parse_result_context(
            {
                "code": 0,
                "data": {
                    "playable_url": "https://channels.weixin.qq.com/feed?token=t",
                    "wx_export_id": "fallback-eid",
                },
            }
        )
        self.assertEqual(fallback, ("t", "fallback-eid"))

        bad_feed = MagicMock()
        bad_feed.post.return_value = _response(
            "https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info",
            payload={"errCode": 7, "data": {}},
        )
        with self.assertRaisesRegex(ProviderAppError, "errCode"):
            provider._request_feed_info(bad_feed, "token", "eid")

        with self.assertRaisesRegex(ProviderAppError, "没有可下载"):
            with patch.object(provider._cookies, "load_cookies", return_value=[]), patch.object(
                provider,
                "_request_parse_result",
                return_value={"data": {"playable_url": "https://channels.weixin.qq.com/feed?eid=e&token=t"}},
            ), patch.object(provider, "_request_feed_info", return_value={"errCode": 0, "data": {"feedInfo": {}}}):
                provider.extract("https://weixin.qq.com/sph/abc")

    def test_clean_video_url_keeps_https_url_when_signed_keys_are_absent(self) -> None:
        from app.extractors.wechat_channels_provider import clean_video_url

        self.assertEqual(
            clean_video_url("https://finder.video.qq.com/video.mp4?foo=bar"),
            "https://finder.video.qq.com/video.mp4?foo=bar",
        )
        self.assertEqual(
            clean_video_url("https://finder.video.qq.com/video.mp4?encfilekey=k&token=t&foo=bar"),
            "https://finder.video.qq.com/video.mp4?encfilekey=k&token=t",
        )

    def test_unsafe_video_url_is_not_selected(self) -> None:
        provider = WechatChannelsProvider(Settings())
        with patch.object(provider._cookies, "load_cookies", return_value=[]), patch.object(
            provider,
            "_request_parse_result",
            return_value={"data": {"playable_url": "https://channels.weixin.qq.com/feed?eid=e&token=t"}},
        ), patch.object(
            provider,
            "_request_feed_info",
            return_value={"errCode": 0, "data": {"feedInfo": {"videoUrl": "https://evil.example/video.mp4"}}},
        ):
            with self.assertRaisesRegex(ProviderAppError, "没有可下载"):
                provider.extract("https://weixin.qq.com/sph/abc")


class WechatChannelsCookieApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        base = Path(self.temp_dir.name)
        self._old_env = {key: os.environ.get(key) for key in (
            "XDL_DATA_DIR", "XDL_DATABASE_PATH", "XDL_ARTIFACTS_DIR", "XDL_BOOTSTRAP_CODE",
            "XDL_LOCAL_SECRET", "XDL_WORKER_ENABLED",
        )}
        os.environ.update(
            XDL_DATA_DIR=str(base / "data"),
            XDL_DATABASE_PATH=str(base / "data" / "app.db"),
            XDL_ARTIFACTS_DIR=str(base / "artifacts"),
            XDL_BOOTSTRAP_CODE="test-bootstrap",
            XDL_LOCAL_SECRET="test-local-secret",
            XDL_WORKER_ENABLED="false",
        )
        self.container = build_container()
        app.state.container = self.container
        self.client = TestClient(app)
        self.local_headers = {"X-XDownloader-Local-Secret": "test-local-secret"}

    def tearDown(self) -> None:
        self.container.close()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp_dir.cleanup()

    def _token(self, platform: str) -> str:
        response = self.client.post(
            "/api/v1/devices/register",
            headers=self.local_headers,
            json={"device_name": "Test", "platform": platform, "app_version": "1.0"},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["data"]["access_token"]

    def test_cookie_management_is_mac_only(self) -> None:
        ios_headers = {
            **self.local_headers,
            "Authorization": f"Bearer {self._token('ios')}",
        }
        mac_headers = {
            **self.local_headers,
            "Authorization": f"Bearer {self._token('macos')}",
        }
        payload = b"yuanbao.tencent.com\tTRUE\t/\tFALSE\t4102444800\ts\tv\n"
        self.assertEqual(
            self.client.post("/api/v1/wechat-channels/cookies", headers=ios_headers, files={"file": ("cookies.txt", payload)}).status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/api/v1/wechat-channels/cookies/status", headers=ios_headers).status_code,
            200,
        )
        self.assertEqual(
            self.client.post("/api/v1/wechat-channels/cookies", headers=mac_headers, files={"file": ("cookies.txt", payload)}).status_code,
            200,
        )
        self.assertTrue(self.client.get("/api/v1/wechat-channels/cookies/status", headers=mac_headers).json()["data"]["is_configured"])
