from __future__ import annotations

from contextlib import contextmanager
from ipaddress import ip_address
import os
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

import httpx

from app.core.config import Settings
from app.core.errors import DownloadAppError, ProviderAppError
from app.domain.models import DeliveryMode, ExtractedMedia
from app.extractors.douyin_browser_provider import (
    DouyinBrowserProvider,
    _resolve_short_link,
    douyin_video_id_from_url,
)
from app.extractors.selector import ProviderSelector
from app.services.douyin_browser_capture import DouyinBrowserCapture
from app.services.media_downloader import MediaDownloader
from app.services.url_tools import is_public_download_address, resolve_download_url

VIDEO_ID = "7707082094212128758"
DETAIL_URL = (
    "https://www.douyin.com/aweme/v1/web/aweme/detail/"
    f"?device_platform=webapp&aid=6383&aweme_id={VIDEO_ID}"
)
FAKE_DNS = [(2, 1, 6, "", ("1.1.1.1", 443))]


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _FakeResponse:
    def __init__(self, url: str, body: Any = None, *, invalid_json: bool = False) -> None:
        self.url = url
        self._body = body
        self._invalid_json = invalid_json

    def json(self) -> Any:
        if self._invalid_json:
            raise ValueError("not json")
        return self._body


class _FakePage:
    def __init__(
        self,
        responses: list[_FakeResponse],
        clock: _FakeClock,
        *,
        goto_error: Exception | None = None,
        responses_per_visit: list[list[_FakeResponse]] | None = None,
    ) -> None:
        self._responses = responses
        self._responses_per_visit = responses_per_visit
        self._clock = clock
        self._goto_error = goto_error
        self._handlers: list[Any] = []
        self.visited: list[str] = []
        self.waited_ms = 0

    def on(self, event: str, handler: Any) -> None:
        if event == "response":
            self._handlers.append(handler)

    def goto(self, url: str, **_: Any) -> None:
        visit_index = len(self.visited)
        self.visited.append(url)
        responses = self._responses
        if self._responses_per_visit is not None:
            responses = self._responses_per_visit[visit_index] if visit_index < len(self._responses_per_visit) else []
        for response in responses:
            for handler in self._handlers:
                handler(response)
        if self._goto_error is not None:
            raise self._goto_error

    def wait_for_timeout(self, ms: int) -> None:
        self.waited_ms += ms
        self._clock.now += ms / 1000


class _FakeContext:
    def __init__(self, page: _FakePage) -> None:
        self._page = page
        self.closed = False

    def new_page(self) -> _FakePage:
        return self._page

    def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    def __init__(self, page: _FakePage) -> None:
        self.context = _FakeContext(page)
        self.closed = False

    def new_context(self, **_: Any) -> _FakeContext:
        return self.context

    def close(self) -> None:
        self.closed = True


class _FakeChromium:
    def __init__(self, page: _FakePage, *, failing_channels: set[str | None]) -> None:
        self._page = page
        self._failing = failing_channels
        self.launch_calls: list[dict[str, Any]] = []
        self.browser: _FakeBrowser | None = None

    def launch(self, **options: Any) -> _FakeBrowser:
        self.launch_calls.append(options)
        if options.get("channel") in self._failing:
            raise RuntimeError("browser not installed")
        self.browser = _FakeBrowser(self._page)
        return self.browser


class _FakePlaywright:
    def __init__(self, chromium: _FakeChromium) -> None:
        self.chromium = chromium


def _capture_with(
    responses: list[_FakeResponse],
    *,
    failing_channels: set[str | None] | None = None,
    goto_error: Exception | None = None,
    timeout_seconds: float = 5.0,
    responses_per_visit: list[list[_FakeResponse]] | None = None,
) -> tuple[DouyinBrowserCapture, _FakePage, _FakeChromium]:
    clock = _FakeClock()
    page = _FakePage(responses, clock, goto_error=goto_error, responses_per_visit=responses_per_visit)
    chromium = _FakeChromium(page, failing_channels=failing_channels or set())

    @contextmanager
    def factory():
        yield _FakePlaywright(chromium)

    capture = DouyinBrowserCapture(
        playwright_factory=factory,
        timeout_seconds=timeout_seconds,
        poll_interval_ms=100,
        monotonic=clock,
    )
    return capture, page, chromium


def _detail(video: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "aweme_id": VIDEO_ID,
        "desc": "30岁以后最重要的事。 #实用干货分享",
        "author": {"nickname": "墨钊老师"},
        "video": video
        if video is not None
        else {
            "duration": 1012300,
            "cover": {"url_list": ["https://p3-pc-sign.douyinpic.com/cover.jpeg"]},
            "bit_rate": [
                {
                    "gear_name": "normal_1080_0",
                    "bit_rate": 1950857,
                    "is_h265": 0,
                    "play_addr": {
                        "height": 1920,
                        "width": 1080,
                        "data_size": 246856628,
                        "url_list": ["https://v11-weba.douyinvod.com/a/video.mp4?x=1", "https://v26-web.douyinvod.com/b/video.mp4"],
                    },
                },
            ],
        },
    }
    payload.update(extra)
    return payload


class DouyinBrowserCaptureTests(unittest.TestCase):
    def test_returns_detail_and_closes_browser_without_waiting_for_timeout(self) -> None:
        capture, page, chromium = _capture_with(
            [_FakeResponse(DETAIL_URL, {"status_code": 0, "aweme_detail": _detail()})]
        )

        detail = capture.fetch_detail(VIDEO_ID)

        self.assertEqual(detail["aweme_id"], VIDEO_ID)
        self.assertEqual(page.visited, [f"https://www.douyin.com/video/{VIDEO_ID}"])
        # 拿到 JSON 后不应再等待，也不能把浏览器留在后台继续播放。
        self.assertEqual(page.waited_ms, 0)
        assert chromium.browser is not None
        self.assertTrue(chromium.browser.closed)
        self.assertTrue(chromium.browser.context.closed)

    def test_prefers_installed_chrome_then_falls_back_to_bundled_chromium(self) -> None:
        capture, _, chromium = _capture_with(
            [_FakeResponse(DETAIL_URL, {"aweme_detail": _detail()})],
            failing_channels={"chrome"},
        )

        capture.fetch_detail(VIDEO_ID)

        self.assertEqual([call.get("channel") for call in chromium.launch_calls], ["chrome", None])
        self.assertTrue(all(call["headless"] is True for call in chromium.launch_calls))

    def test_reports_missing_browser_with_actionable_message(self) -> None:
        capture, _, _ = _capture_with([], failing_channels={"chrome", None})

        with self.assertRaises(ProviderAppError) as caught:
            capture.fetch_detail(VIDEO_ID)

        self.assertIn("Google Chrome", caught.exception.user_message)

    def test_ignores_detail_responses_for_other_videos_and_non_json(self) -> None:
        other_url = DETAIL_URL.replace(VIDEO_ID, "123456789012345")
        capture, _, _ = _capture_with(
            [
                _FakeResponse(other_url, {"aweme_detail": _detail(aweme_id="123456789012345")}),
                _FakeResponse(DETAIL_URL, invalid_json=True),
                _FakeResponse("https://www.douyin.com/aweme/v1/web/comment/list/?aweme_id=" + VIDEO_ID, {"comments": []}),
                _FakeResponse(DETAIL_URL, {"status_code": 0, "aweme_detail": _detail()}),
            ]
        )

        self.assertEqual(capture.fetch_detail(VIDEO_ID)["aweme_id"], VIDEO_ID)

    def test_empty_detail_means_video_is_unavailable(self) -> None:
        capture, _, _ = _capture_with([_FakeResponse(DETAIL_URL, {"status_code": 0, "aweme_detail": None})])

        with self.assertRaises(ProviderAppError) as caught:
            capture.fetch_detail(VIDEO_ID)

        self.assertIn("不存在", caught.exception.user_message)

    def test_times_out_when_detail_response_never_arrives(self) -> None:
        capture, page, chromium = _capture_with([], timeout_seconds=12.0)

        with self.assertRaises(ProviderAppError) as caught:
            capture.fetch_detail(VIDEO_ID)

        self.assertIn("超时", caught.exception.user_message)
        # 两次尝试，每次最多等总时限的一半。
        self.assertEqual(len(page.visited), 2)
        self.assertGreaterEqual(page.waited_ms, 12000)
        assert chromium.browser is not None
        self.assertTrue(chromium.browser.closed)

    def test_retries_once_with_a_fresh_browser_when_first_attempt_times_out(self) -> None:
        good = _FakeResponse(DETAIL_URL, {"status_code": 0, "aweme_detail": _detail()})
        capture, page, chromium = _capture_with([], timeout_seconds=12.0, responses_per_visit=[[], [good]])

        detail = capture.fetch_detail(VIDEO_ID)

        self.assertEqual(detail["aweme_id"], VIDEO_ID)
        self.assertEqual(len(page.visited), 2)
        self.assertEqual(len(chromium.launch_calls), 2)

    def test_unavailable_video_is_not_retried(self) -> None:
        empty = _FakeResponse(DETAIL_URL, {"status_code": 0, "aweme_detail": None})
        capture, page, _ = _capture_with([], responses_per_visit=[[empty], [empty]])

        with self.assertRaises(ProviderAppError):
            capture.fetch_detail(VIDEO_ID)

        self.assertEqual(len(page.visited), 1)

    def test_navigation_error_without_detail_is_reported(self) -> None:
        capture, _, _ = _capture_with([], goto_error=TimeoutError("net::ERR"))

        with self.assertRaises(ProviderAppError) as caught:
            capture.fetch_detail(VIDEO_ID)

        self.assertIn("打开抖音页面失败", caught.exception.user_message)

    def test_navigation_error_after_detail_captured_is_tolerated(self) -> None:
        # 页面在 domcontentloaded 前超时，但详情响应已经拿到，仍应成功。
        capture, _, _ = _capture_with(
            [_FakeResponse(DETAIL_URL, {"aweme_detail": _detail()})],
            goto_error=TimeoutError("slow page"),
        )

        self.assertEqual(capture.fetch_detail(VIDEO_ID)["aweme_id"], VIDEO_ID)


class _StubCapture:
    def __init__(self, detail: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self._detail = detail
        self._error = error
        self.requested: list[str] = []

    def fetch_detail(self, video_id: str) -> dict[str, Any]:
        self.requested.append(video_id)
        if self._error is not None:
            raise self._error
        assert self._detail is not None
        return self._detail


def _provider(capture: _StubCapture, resolver: Any = None) -> DouyinBrowserProvider:
    return DouyinBrowserProvider(
        Settings(provider_timeout_seconds=5),
        capture=capture,  # type: ignore[arg-type]
        short_link_resolver=resolver,
    )


class DouyinBrowserProviderTests(unittest.TestCase):
    def test_extracts_direct_download_with_metadata(self) -> None:
        capture = _StubCapture(_detail())
        with patch("app.services.url_tools.socket.getaddrinfo", return_value=FAKE_DNS):
            media = _provider(capture).extract(f"https://www.douyin.com/video/{VIDEO_ID}")

        self.assertEqual(capture.requested, [VIDEO_ID])
        self.assertEqual(media.provider, "douyin-browser")
        self.assertEqual(media.delivery_mode, DeliveryMode.DIRECT)
        self.assertEqual(media.direct_url, "https://v11-weba.douyinvod.com/a/video.mp4?x=1")
        self.assertEqual(media.direct_url_addresses, ("1.1.1.1",))
        self.assertEqual(media.title, "30岁以后最重要的事。 #实用干货分享")
        self.assertEqual(media.author_handle, "墨钊老师")
        self.assertEqual(media.thumbnail_url, "https://p3-pc-sign.douyinpic.com/cover.jpeg")
        self.assertEqual(media.webpage_url, f"https://www.douyin.com/video/{VIDEO_ID}")
        self.assertEqual(media.media_id, VIDEO_ID)
        self.assertEqual(media.file_extension, "mp4")
        # 部分 CDN 节点没有 Referer 会 403，下载器必须带上。
        self.assertEqual(media.request_headers, (("Referer", "https://www.douyin.com/"),))
        self.assertAlmostEqual(media.duration_seconds or 0, 1012.3)

    def test_prefers_h264_then_highest_resolution_and_bitrate(self) -> None:
        def entry(url: str, *, height: int, bitrate: int, h265: int) -> dict[str, Any]:
            return {
                "bit_rate": bitrate,
                "is_h265": h265,
                "play_addr": {"height": height, "url_list": [f"https://v1.douyinvod.com/{url}.mp4"]},
            }

        video = {
            "bit_rate": [
                entry("h265_1080", height=1920, bitrate=3_000_000, h265=1),
                entry("h264_720", height=1280, bitrate=1_000_000, h265=0),
                entry("h264_1080_low", height=1920, bitrate=900_000, h265=0),
                entry("h264_1080_high", height=1920, bitrate=1_900_000, h265=0),
            ]
        }
        with patch("app.services.url_tools.socket.getaddrinfo", return_value=FAKE_DNS):
            media = _provider(_StubCapture(_detail(video))).extract(f"https://www.douyin.com/video/{VIDEO_ID}")

        self.assertEqual(media.direct_url, "https://v1.douyinvod.com/h264_1080_high.mp4")

    def test_top_level_play_addr_is_only_a_last_resort(self) -> None:
        video = {
            "bit_rate": [
                {"bit_rate": 1_000_000, "is_h265": 0, "play_addr": {"height": 1280, "url_list": ["https://v1.douyinvod.com/ranked.mp4"]}},
            ],
            # 真实响应里顶层 play_addr 带 data_size（字节数），不能被当作码率排到最前。
            "play_addr": {"height": 1920, "data_size": 246856628, "url_list": ["https://v1.douyinvod.com/top_level.mp4"]},
        }
        with patch("app.services.url_tools.socket.getaddrinfo", return_value=FAKE_DNS):
            media = _provider(_StubCapture(_detail(video))).extract(f"https://www.douyin.com/video/{VIDEO_ID}")

        self.assertEqual(media.direct_url, "https://v1.douyinvod.com/ranked.mp4")

    def test_skips_urls_that_fail_download_host_validation(self) -> None:
        video = {
            "bit_rate": [
                {
                    "bit_rate": 2_000_000,
                    "is_h265": 0,
                    "play_addr": {
                        "height": 1920,
                        "url_list": [
                            "http://v1.douyinvod.com/insecure.mp4",
                            "https://evil.example.com/other.mp4",
                            "https://v2.douyinvod.com/ok.mp4",
                        ],
                    },
                }
            ]
        }
        with patch("app.services.url_tools.socket.getaddrinfo", return_value=FAKE_DNS):
            media = _provider(_StubCapture(_detail(video))).extract(f"https://www.douyin.com/video/{VIDEO_ID}")

        self.assertEqual(media.direct_url, "https://v2.douyinvod.com/ok.mp4")

    def test_falls_back_to_top_level_play_addr(self) -> None:
        video = {"play_addr": {"height": 1280, "url_list": ["https://v3.douyinvod.com/plain.mp4"]}}
        with patch("app.services.url_tools.socket.getaddrinfo", return_value=FAKE_DNS):
            media = _provider(_StubCapture(_detail(video))).extract(f"https://www.douyin.com/video/{VIDEO_ID}")

        self.assertEqual(media.direct_url, "https://v3.douyinvod.com/plain.mp4")

    def test_rejects_post_without_downloadable_video_url(self) -> None:
        provider = _provider(_StubCapture(_detail({"bit_rate": [], "play_addr": {"url_list": []}})))
        with self.assertRaises(ProviderAppError) as caught:
            provider.extract(f"https://www.douyin.com/video/{VIDEO_ID}")
        self.assertIn("没有可下载的视频地址", caught.exception.user_message)

    def test_rejects_image_post_without_video_object(self) -> None:
        detail = _detail()
        detail.pop("video")
        with self.assertRaises(ProviderAppError) as caught:
            _provider(_StubCapture(detail)).extract(f"https://www.douyin.com/video/{VIDEO_ID}")
        self.assertIn("图文", caught.exception.user_message)

    def test_capture_errors_propagate_with_user_message(self) -> None:
        error = ProviderAppError("douyin detail is empty", "该抖音视频不存在、已删除或当前不可见。")
        with self.assertRaises(ProviderAppError) as caught:
            _provider(_StubCapture(error=error)).extract(f"https://www.douyin.com/video/{VIDEO_ID}")
        self.assertIs(caught.exception, error)

    def test_resolves_video_id_for_share_and_short_links(self) -> None:
        resolved: list[str] = []

        def resolver(value: str) -> str:
            resolved.append(value)
            return f"https://www.iesdouyin.com/share/video/{VIDEO_ID}/?region=CN"

        capture = _StubCapture(_detail())
        provider = _provider(capture, resolver)
        with patch("app.services.url_tools.socket.getaddrinfo", return_value=FAKE_DNS):
            provider.extract(f"https://m.douyin.com/share/video/{VIDEO_ID}/")
            provider.extract("https://v.douyin.com/NT69COQ6jls/")

        self.assertEqual(capture.requested, [VIDEO_ID, VIDEO_ID])
        # 只有短链才需要解析跳转，/video/ 与 /share/video/ 直接取 ID。
        self.assertEqual(resolved, ["https://v.douyin.com/NT69COQ6jls/"])

    def test_short_link_resolving_to_non_video_is_rejected(self) -> None:
        provider = _provider(_StubCapture(_detail()), lambda _value: "https://www.iesdouyin.com/share/user/1")
        with self.assertRaises(ProviderAppError):
            provider.extract("https://v.douyin.com/abc123/")

    def test_can_handle_only_douyin_urls(self) -> None:
        provider = _provider(_StubCapture(_detail()))
        self.assertTrue(provider.can_handle(f"https://www.douyin.com/video/{VIDEO_ID}"))
        self.assertTrue(provider.can_handle("https://v.douyin.com/NT69COQ6jls/"))
        self.assertFalse(provider.can_handle("https://x.com/demo/status/123"))
        self.assertFalse(provider.can_handle("https://www.douyin.com/user/demo"))

    def test_video_id_from_url(self) -> None:
        self.assertEqual(douyin_video_id_from_url(f"https://www.douyin.com/video/{VIDEO_ID}"), VIDEO_ID)
        self.assertEqual(douyin_video_id_from_url(f"https://www.iesdouyin.com/share/video/{VIDEO_ID}/?a=1"), VIDEO_ID)
        self.assertIsNone(douyin_video_id_from_url("https://v.douyin.com/NT69COQ6jls/"))
        self.assertIsNone(douyin_video_id_from_url("https://www.douyin.com/video/abc"))


class ProxyFakeIpAddressTests(unittest.TestCase):
    """Clash/Surge 的 fake-ip DNS 会把域名解析到 198.18.0.0/15，白名单域名下载不能因此被误拦。"""

    def test_allowlisted_host_resolving_to_fake_ip_is_accepted(self) -> None:
        fake_ip_dns = [(2, 1, 6, "", ("198.18.0.49", 443))]
        with patch("app.services.url_tools.socket.getaddrinfo", return_value=fake_ip_dns):
            resolved = resolve_download_url(
                "https://v26-weba.douyinvod.com/a/video.mp4",
                source_url=f"https://www.douyin.com/video/{VIDEO_ID}",
            )
        self.assertEqual(resolved.addresses, ("198.18.0.49",))

    def test_only_the_fake_ip_range_is_additionally_allowed(self) -> None:
        for blocked in ("10.0.0.1", "127.0.0.1", "169.254.169.254", "192.168.1.1", "100.64.0.1", "::1", "fd00::1", "224.0.0.1"):
            with self.subTest(address=blocked):
                self.assertFalse(is_public_download_address(ip_address(blocked)))
        for allowed in ("1.1.1.1", "198.18.0.49", "198.19.255.254", "2606:4700::1"):
            with self.subTest(address=allowed):
                self.assertTrue(is_public_download_address(ip_address(allowed)))
        self.assertTrue(is_public_download_address(ip_address("198.20.0.1")))

    def test_private_address_for_allowlisted_host_is_still_blocked(self) -> None:
        private_dns = [(2, 1, 6, "", ("10.0.0.8", 443))]
        with patch("app.services.url_tools.socket.getaddrinfo", return_value=private_dns):
            with self.assertRaises(ProviderAppError):
                resolve_download_url(
                    "https://v26-weba.douyinvod.com/a/video.mp4",
                    source_url=f"https://www.douyin.com/video/{VIDEO_ID}",
                )

    def test_downloader_accepts_fake_ip_but_rejects_private_pinned_addresses(self) -> None:
        downloader = MediaDownloader()
        self.assertEqual(downloader._validate_allowed_address("198.18.0.49"), "198.18.0.49")
        with self.assertRaises(DownloadAppError):
            downloader._validate_allowed_address("10.0.0.8")


class ShortLinkResolverTests(unittest.TestCase):
    def _patched_client(self, handler: Any) -> Any:
        real_client = httpx.Client

        def factory(**kwargs: Any) -> httpx.Client:
            return real_client(transport=httpx.MockTransport(handler), **kwargs)

        return patch("app.extractors.douyin_browser_provider.httpx.Client", side_effect=factory)

    def test_follows_redirect_to_share_page_with_video_id(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                302,
                headers={"location": f"https://www.iesdouyin.com/share/video/{VIDEO_ID}/?region=CN"},
            )

        with self._patched_client(handler):
            result = _resolve_short_link("https://v.douyin.com/NT69COQ6jls/", timeout=5)

        self.assertEqual(douyin_video_id_from_url(result), VIDEO_ID)

    def test_rejects_redirect_to_foreign_host(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "https://evil.example.com/share/video/12345678"})

        with self._patched_client(handler):
            with self.assertRaises(ProviderAppError):
                _resolve_short_link("https://v.douyin.com/NT69COQ6jls/", timeout=5)

    def test_rejects_short_link_that_never_reaches_a_video(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="expired")

        with self._patched_client(handler):
            with self.assertRaises(ProviderAppError):
                _resolve_short_link("https://v.douyin.com/NT69COQ6jls/", timeout=5)


class _FailingYtDlp:
    name = "yt-dlp"

    def __init__(self, error: Exception) -> None:
        self._error = error

    def can_handle(self, url: str) -> bool:
        return True

    def extract(self, url: str) -> ExtractedMedia:
        raise self._error


class DouyinFallbackSelectionTests(unittest.TestCase):
    def test_selector_falls_back_to_browser_when_ytdlp_is_blocked(self) -> None:
        blocked = ProviderAppError("yt-dlp login verification required", "该平台需要登录验证。")
        selector = ProviderSelector([_FailingYtDlp(blocked), _provider(_StubCapture(_detail()))])  # type: ignore[list-item]

        with patch("app.services.url_tools.socket.getaddrinfo", return_value=FAKE_DNS):
            media = selector.extract(f"https://www.douyin.com/video/{VIDEO_ID}")

        self.assertEqual(media.provider, "douyin-browser")

    def test_browser_error_replaces_generic_ytdlp_error(self) -> None:
        blocked = ProviderAppError("yt-dlp login verification required", "该平台需要登录验证。")
        unavailable = ProviderAppError("douyin detail is empty", "该抖音视频不存在、已删除或当前不可见。")
        selector = ProviderSelector([_FailingYtDlp(blocked), _provider(_StubCapture(error=unavailable))])  # type: ignore[list-item]

        with self.assertRaises(ProviderAppError) as caught:
            selector.extract(f"https://www.douyin.com/video/{VIDEO_ID}")

        self.assertIn("不存在", caught.exception.user_message)

    def test_browser_provider_is_not_used_for_other_platforms(self) -> None:
        blocked = ProviderAppError("yt-dlp login verification required", "该平台需要登录验证。")
        capture = _StubCapture(_detail())
        selector = ProviderSelector([_FailingYtDlp(blocked), _provider(capture)])  # type: ignore[list-item]

        with self.assertRaises(ProviderAppError) as caught:
            selector.extract("https://x.com/demo/status/123")

        self.assertIs(caught.exception, blocked)
        self.assertEqual(capture.requested, [])

    def test_container_registers_browser_provider_after_ytdlp(self) -> None:
        from app.api import deps

        captured: list[list[Any]] = []

        def record_selector(providers: list[Any]) -> ProviderSelector:
            captured.append(providers)
            return ProviderSelector(providers)

        with tempfile.TemporaryDirectory() as data_dir:
            environment = {"XDL_DATA_DIR": data_dir, "XDL_DATABASE_PATH": f"{data_dir}/app.db", "XDL_WORKER_ENABLED": "false"}
            with patch.dict(os.environ, environment), patch.object(deps, "ProviderSelector", side_effect=record_selector):
                container = deps.build_container()
                container.close()

        names = [provider.name for provider in captured[0]]
        self.assertIn("yt-dlp", names)
        self.assertIn("douyin-browser", names)
        self.assertLess(names.index("yt-dlp"), names.index("douyin-browser"))


if __name__ == "__main__":
    unittest.main()
