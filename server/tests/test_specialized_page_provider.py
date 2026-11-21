from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

import httpx

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.core.config import Settings
from app.core.errors import ProviderAppError
from app.domain.models import DeliveryMode
from app.extractors.specialized_page_provider import (
    SpecializedPageProvider,
    _ensure_allowed_page_request,
    parse_cntv_page,
    parse_qstheory_page,
    parse_wechat_page,
)
from app.services.url_tools import ResolvedDownloadURL


def _response(
    url: str,
    *,
    status_code: int = 200,
    text: str = "",
    json_data: object | None = None,
) -> httpx.Response:
    request = httpx.Request("GET", url)
    if json_data is not None:
        return httpx.Response(status_code, request=request, json=json_data)
    return httpx.Response(status_code, request=request, text=text)


class SpecializedPageParserTests(unittest.TestCase):
    def test_parse_cntv_page_supports_guid_patterns_and_normalizes_title(self) -> None:
        cases = [
            'var guid = "e942b1e45ceb41a2a4d7cbb3f515d932";',
            "videoCenterId: 'e942b1e45ceb41a2a4d7cbb3f515d932'",
            "https://p.example/fmspic/a/e942b1e45ceb41a2a4d7cbb3f515d932-180.jpg",
        ]

        for body in cases:
            with self.subTest(body=body):
                parsed = parse_cntv_page(
                    f'<meta content="[\u89c6\u9891] \u5e94\u6025 &amp; \u6d4b\u8bd5 - CCTV" property="og:title"><script>{body}</script>'
                )

                self.assertEqual(parsed.guid, "e942b1e45ceb41a2a4d7cbb3f515d932")
                self.assertEqual(parsed.title, "\u5e94\u6025 & \u6d4b\u8bd5")

    def test_parse_qstheory_page_decodes_entity_and_protocol_relative_url(self) -> None:
        parsed = parse_qstheory_page(
            '<meta property="og:title" content="\u4e00\u8d77 &amp; \u5b66\u4e60">'
            '<span video_src="//vod.example.com/high.mp4?x=1&amp;y=2"></span>'
        )

        self.assertEqual(parsed.title, "\u4e00\u8d77 & \u5b66\u4e60")
        self.assertEqual(parsed.video_url, "https://vod.example.com/high.mp4?x=1&y=2")

    def test_parse_wechat_page_selects_highest_pixels_then_largest_file(self) -> None:
        html = r"""
            <meta property="og:title" content="微信 &amp; 视频">
            { format_id: '1', width: '1920', height: '1080', filesize: '10',
              url: 'http://mpvideo.qpic.cn/smaller.mp4?x=1\x26amp;y=2' }
            { format_id: '2', width: '1280', height: '720', filesize: '999999',
              url: 'https://mpvideo.qpic.cn/low.mp4' }
            { format_id: '3', width: '1920', height: '1080', filesize: '20',
              url: 'http://mpvideo.qpic.cn/best.mp4?x=1\u0026y=2' }
        """

        parsed = parse_wechat_page(html)

        self.assertEqual(parsed.title, "\u5fae\u4fe1 & \u89c6\u9891")
        self.assertEqual(parsed.video_url, "https://mpvideo.qpic.cn/best.mp4?x=1&y=2")
        self.assertEqual(parsed.format_id, 3)
        self.assertEqual(
            (parsed.width, parsed.height, parsed.filesize), (1920, 1080, 20)
        )

    def test_parsers_report_missing_media_clearly(self) -> None:
        cases = [
            (
                parse_cntv_page,
                "\u6ca1\u6709\u627e\u5230\u592e\u89c6\u89c6\u9891\u6807\u8bc6",
            ),
            (
                parse_qstheory_page,
                "\u6ca1\u6709\u627e\u5230\u6c42\u662f\u7f51\u9875\u4e2d\u7684\u89c6\u9891\u6e90",
            ),
            (parse_wechat_page, "\u672a\u627e\u5230\u5fae\u4fe1\u89c6\u9891\u6e90"),
        ]

        for parser, message in cases:
            with self.subTest(parser=parser.__name__):
                with self.assertRaisesRegex(ProviderAppError, message):
                    parser("<html></html>")


class SpecializedPageProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings(provider_timeout_seconds=5)
        self.provider = SpecializedPageProvider(self.settings)

    @patch("app.extractors.specialized_page_provider.detect_source_platform")
    def test_can_handle_only_specialized_platforms(
        self, detect_source_platform: MagicMock
    ) -> None:
        for platform in ("wechat", "qstheory", "cctv", "cntv"):
            with self.subTest(platform=platform):
                detect_source_platform.return_value = platform
                self.assertTrue(self.provider.can_handle("https://example.com/video"))

        detect_source_platform.return_value = "youtube"
        self.assertFalse(self.provider.can_handle("https://example.com/video"))

    @patch("app.extractors.specialized_page_provider.resolve_download_url")
    @patch("app.extractors.specialized_page_provider.detect_source_platform")
    @patch("app.extractors.specialized_page_provider.httpx.Client")
    def test_extracts_wechat_direct_media_with_referer(
        self,
        client_factory: MagicMock,
        detect_source_platform: MagicMock,
        resolve_download_url: MagicMock,
    ) -> None:
        url = "https://mp.weixin.qq.com/s/demo"
        detect_source_platform.return_value = "wechat"
        client = client_factory.return_value.__enter__.return_value
        client.get.return_value = _response(
            url,
            text="""
                <meta property="og:title" content="\u516c\u5f00\u8bfe">
                { format_id: '10002', width: '1280', height: '720', filesize: '99',
                  url: 'https://mpvideo.qpic.cn/high.mp4' }
            """,
        )
        resolve_download_url.return_value = ResolvedDownloadURL(
            url="https://mpvideo.qpic.cn/high.mp4",
            host="mpvideo.qpic.cn",
            port=443,
            path_and_query="/high.mp4",
            addresses=("1.1.1.1",),
        )

        extracted = self.provider.extract(url)

        self.assertEqual(extracted.delivery_mode, DeliveryMode.DIRECT)
        self.assertEqual(extracted.direct_url, "https://mpvideo.qpic.cn/high.mp4")
        self.assertEqual(extracted.direct_url_addresses, ("1.1.1.1",))
        self.assertEqual(extracted.webpage_url, url)
        self.assertEqual(extracted.title, "\u516c\u5f00\u8bfe")
        self.assertEqual(extracted.author_handle, "\u5fae\u4fe1\u516c\u4f17\u53f7")
        self.assertEqual(extracted.request_headers, (("Referer", url),))
        resolve_download_url.assert_called_once_with(
            "https://mpvideo.qpic.cn/high.mp4", source_url=url
        )
        self._assert_http_client_configuration(client_factory)

    @patch("app.extractors.specialized_page_provider.resolve_download_url")
    @patch("app.extractors.specialized_page_provider.detect_source_platform")
    @patch("app.extractors.specialized_page_provider.httpx.Client")
    def test_extracts_qstheory_direct_media(
        self,
        client_factory: MagicMock,
        detect_source_platform: MagicMock,
        resolve_download_url: MagicMock,
    ) -> None:
        url = "https://www.qstheory.cn/2026/demo.htm"
        detect_source_platform.return_value = "qstheory"
        client = client_factory.return_value.__enter__.return_value
        client.get.return_value = _response(
            url,
            text='<title>\u6c42\u662f\u4e13\u9898</title><span video_src="https://vod.qstheory.cn/demo.mp4"></span>',
        )
        resolve_download_url.return_value = ResolvedDownloadURL(
            url="https://vod.qstheory.cn/demo.mp4",
            host="vod.qstheory.cn",
            port=443,
            path_and_query="/demo.mp4",
            addresses=("1.1.1.1",),
        )

        extracted = self.provider.extract(url)

        self.assertEqual(extracted.delivery_mode, DeliveryMode.DIRECT)
        self.assertEqual(extracted.author_handle, "\u6c42\u662f\u7f51")
        self.assertEqual(extracted.request_headers, (("Referer", url),))
        resolve_download_url.assert_called_once_with(
            "https://vod.qstheory.cn/demo.mp4", source_url=url
        )

    @patch("app.extractors.specialized_page_provider.detect_source_platform")
    @patch("app.extractors.specialized_page_provider.httpx.Client")
    def test_extracts_cntv_capture_metadata(
        self,
        client_factory: MagicMock,
        detect_source_platform: MagicMock,
    ) -> None:
        url = "https://tv.cctv.com/2026/demo.shtml"
        guid = "e942b1e45ceb41a2a4d7cbb3f515d932"
        metadata_url = f"https://vdn.apps.cntv.cn/api/getHttpVideoInfo.do?pid={guid}"
        detect_source_platform.return_value = "cctv"
        client = client_factory.return_value.__enter__.return_value
        client.get.side_effect = [
            _response(
                url,
                text=f'<title>\u9875\u9762\u6807\u9898</title><script>var guid = "{guid}";</script>',
            ),
            _response(
                metadata_url,
                json_data={
                    "title": "[\u89c6\u9891] \u5143\u6570\u636e\u6807\u9898",
                    "video": {"totalLength": "12.5"},
                },
            ),
        ]

        extracted = self.provider.extract(url)

        self.assertEqual(extracted.delivery_mode, DeliveryMode.DELEGATE_CNTV_CAPTURE)
        self.assertIsNone(extracted.direct_url)
        self.assertEqual(extracted.webpage_url, url)
        self.assertEqual(extracted.media_id, guid)
        self.assertEqual(extracted.duration_seconds, 12.5)
        self.assertEqual(extracted.title, "\u5143\u6570\u636e\u6807\u9898")
        self.assertEqual(extracted.author_handle, "\u592e\u89c6\u7f51")
        self.assertEqual(client.get.call_args_list[1].args, (metadata_url,))

    @patch(
        "app.extractors.specialized_page_provider.detect_source_platform",
        return_value="cntv",
    )
    @patch("app.extractors.specialized_page_provider.httpx.Client")
    def test_cntv_uses_page_title_when_metadata_title_or_duration_is_invalid(
        self,
        client_factory: MagicMock,
        _detect_source_platform: MagicMock,
    ) -> None:
        url = "https://www.12371.cn/2026/demo.shtml"
        guid = "e942b1e45ceb41a2a4d7cbb3f515d932"
        client = client_factory.return_value.__enter__.return_value
        client.get.side_effect = [
            _response(
                url,
                text=f'<title>\u9875\u9762\u6807\u9898</title><script>videoCenterId: "{guid}"</script>',
            ),
            _response(
                "https://vdn.apps.cntv.cn/api/getHttpVideoInfo.do",
                json_data={"title": "", "video": {"totalLength": "bad"}},
            ),
        ]

        extracted = self.provider.extract(url)

        self.assertEqual(extracted.title, "\u9875\u9762\u6807\u9898")
        self.assertIsNone(extracted.duration_seconds)
        self.assertEqual(extracted.author_handle, "\u5171\u4ea7\u515a\u5458\u7f51")

    @patch(
        "app.extractors.specialized_page_provider.detect_source_platform",
        return_value="wechat",
    )
    @patch("app.extractors.specialized_page_provider.httpx.Client")
    def test_maps_httpx_timeout_and_http_errors(
        self,
        client_factory: MagicMock,
        _detect_source_platform: MagicMock,
    ) -> None:
        client = client_factory.return_value.__enter__.return_value
        url = "https://mp.weixin.qq.com/s/demo"
        errors = [
            httpx.TimeoutException("slow", request=httpx.Request("GET", url)),
            httpx.HTTPStatusError(
                "forbidden",
                request=httpx.Request("GET", url),
                response=_response(url, status_code=403),
            ),
            httpx.RequestError("offline", request=httpx.Request("GET", url)),
        ]

        for error in errors:
            with self.subTest(error=type(error).__name__):
                client.get.side_effect = error
                with self.assertRaises(ProviderAppError) as context:
                    self.provider.extract(url)
                self.assertEqual(context.exception.code, "provider_error")

    @patch(
        "app.extractors.specialized_page_provider.detect_source_platform",
        return_value="wechat",
    )
    @patch("app.extractors.specialized_page_provider.httpx.Client")
    def test_http_client_receives_configured_proxy(
        self,
        client_factory: MagicMock,
        _detect_source_platform: MagicMock,
    ) -> None:
        url = "https://mp.weixin.qq.com/s/demo"
        provider = SpecializedPageProvider(
            Settings(provider_timeout_seconds=5, ytdlp_proxy="http://127.0.0.1:7897")
        )
        client = client_factory.return_value.__enter__.return_value
        client.get.return_value = _response(url, text="<html></html>")

        with self.assertRaises(ProviderAppError):
            provider.extract(url)

        self.assertEqual(
            client_factory.call_args.kwargs["proxy"], "http://127.0.0.1:7897"
        )

    @patch("app.extractors.specialized_page_provider.socket.getaddrinfo")
    def test_page_request_hook_blocks_unsafe_redirect_targets(
        self, getaddrinfo: MagicMock
    ) -> None:
        getaddrinfo.return_value = [(None, None, None, None, ("8.8.8.8", 443))]
        _ensure_allowed_page_request(
            httpx.Request("GET", "https://tv.cctv.com/video/demo.shtml")
        )
        _ensure_allowed_page_request(
            httpx.Request("GET", "https://vdn.apps.cntv.cn/api/demo")
        )

        with self.assertRaises(ProviderAppError):
            _ensure_allowed_page_request(
                httpx.Request("GET", "http://127.0.0.1/internal")
            )

        with self.assertRaises(ProviderAppError):
            _ensure_allowed_page_request(
                httpx.Request("GET", "https://attacker.example/redirect")
            )

        getaddrinfo.return_value = [(None, None, None, None, ("127.0.0.1", 443))]
        with self.assertRaises(ProviderAppError):
            _ensure_allowed_page_request(
                httpx.Request("GET", "https://tv.cctv.com/internal")
            )

    @patch(
        "app.extractors.specialized_page_provider.detect_source_platform",
        return_value="wechat",
    )
    @patch(
        "app.extractors.specialized_page_provider.httpx.Client",
        side_effect=ImportError("missing socksio"),
    )
    def test_maps_proxy_transport_setup_failure(
        self,
        _client_factory: MagicMock,
        _detect_source_platform: MagicMock,
    ) -> None:
        with self.assertRaises(ProviderAppError) as raised:
            self.provider.extract("https://mp.weixin.qq.com/s/demo")

        self.assertIn("代理", raised.exception.user_message)

    def _assert_http_client_configuration(self, client_factory: MagicMock) -> None:
        kwargs = client_factory.call_args.kwargs
        self.assertTrue(kwargs["follow_redirects"])
        self.assertEqual(kwargs["timeout"], 5)
        self.assertIn("Mozilla/5.0", kwargs["headers"]["User-Agent"])
        self.assertIn("text/html", kwargs["headers"]["Accept"])
        self.assertIn("zh-CN", kwargs["headers"]["Accept-Language"])
        self.assertIn(_ensure_allowed_page_request, kwargs["event_hooks"]["request"])


if __name__ == "__main__":
    unittest.main()
