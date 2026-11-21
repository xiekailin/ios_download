from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
import os
from pathlib import Path
import sys
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.core.errors import ProviderAppError

PlaywrightFactory = Callable[[], AbstractContextManager[Any]]

_DETAIL_PATH = "/aweme/v1/web/aweme/detail/"
_VIDEO_PAGE_URL = "https://www.douyin.com/video/{video_id}"
# 优先使用本机已安装的 Chrome（无需随包分发 Chromium），其次才是 Playwright 自带浏览器。
_BROWSER_CHANNELS: tuple[str | None, ...] = ("chrome", None)
_LAUNCH_ARGS = ("--autoplay-policy=user-gesture-required", "--mute-audio")
# 页面偶尔不发详情请求（风控/网络抖动），换一个全新的浏览器重试一次通常即可恢复。
_MAX_ATTEMPTS = 2


class _CaptureTimeout(ProviderAppError):
    """详情响应在时限内没有出现；只有这种失败值得重试。"""


class DouyinBrowserCapture:
    """用无头浏览器打开抖音网页版，截获页面自己发出的 aweme/detail 响应。

    抖音网页详情接口带有只有真实浏览器才能生成的签名，yt-dlp 和直接发 HTTP 请求都会被 403，
    而浏览器能正常拿到包含全部画质播放地址的 JSON。浏览器使用全新的临时配置，不读取用户的
    Cookie，也不经过代理（抖音是国内服务）。
    """

    def __init__(
        self,
        *,
        playwright_factory: PlaywrightFactory | None = None,
        timeout_seconds: float = 40.0,
        poll_interval_ms: int = 200,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        self._playwright_factory = playwright_factory
        self._timeout_seconds = max(1.0, timeout_seconds)
        self._poll_interval_ms = max(1, poll_interval_ms)
        self._monotonic = monotonic or time.monotonic

    def fetch_detail(self, video_id: str) -> dict[str, Any]:
        """返回 `aweme_detail` 字典；视频不存在/不可见时抛出带中文提示的 ProviderAppError。"""
        factory = self._playwright_factory or self._load_playwright_factory()
        attempt_timeout = max(5.0, self._timeout_seconds / _MAX_ATTEMPTS)
        for attempt in range(_MAX_ATTEMPTS):
            try:
                return self._fetch_once(factory, video_id, attempt_timeout)
            except _CaptureTimeout:
                if attempt == _MAX_ATTEMPTS - 1:
                    raise
        raise AssertionError("unreachable")

    def _fetch_once(self, factory: PlaywrightFactory, video_id: str, timeout_seconds: float) -> dict[str, Any]:
        outcome: dict[str, Any] = {}

        def on_response(response: Any) -> None:
            if outcome:
                return
            try:
                url = str(response.url)
                parsed = urlparse(url)
                if not parsed.path.rstrip("/").endswith(_DETAIL_PATH.rstrip("/")):
                    return
                if parse_qs(parsed.query).get("aweme_id", [""])[0] != video_id:
                    return
                body = response.json()
            except Exception:
                return
            if not isinstance(body, dict):
                return
            detail = body.get("aweme_detail")
            if isinstance(detail, dict) and detail:
                outcome["detail"] = detail
            else:
                outcome["missing"] = True

        browser: Any | None = None
        context: Any | None = None
        try:
            with factory() as playwright:
                browser = self._launch_browser(playwright)
                try:
                    context = browser.new_context(
                        viewport={"width": 1280, "height": 900},
                        locale="zh-CN",
                    )
                    page = context.new_page()
                    page.on("response", on_response)
                    deadline = self._monotonic() + timeout_seconds
                    try:
                        page.goto(
                            _VIDEO_PAGE_URL.format(video_id=video_id),
                            wait_until="domcontentloaded",
                            timeout=int(timeout_seconds * 1000),
                        )
                    except Exception as exc:
                        if not outcome:
                            raise ProviderAppError(
                                "douyin page navigation failed",
                                "打开抖音页面失败，请检查网络后重试。",
                            ) from exc
                    while not outcome and self._monotonic() < deadline:
                        page.wait_for_timeout(self._poll_interval_ms)
                finally:
                    # 拿到 JSON 后立即关闭，避免页面自动播放继续消耗流量。
                    self._close_quietly(context)
                    self._close_quietly(browser)
        except ProviderAppError:
            raise
        except Exception as exc:
            raise ProviderAppError(
                "douyin browser capture failed",
                "抖音页面解析失败，请稍后重试。",
            ) from exc

        detail = outcome.get("detail")
        if isinstance(detail, dict):
            return detail
        if outcome.get("missing"):
            raise ProviderAppError(
                "douyin detail is empty",
                "该抖音视频不存在、已删除或当前不可见。",
            )
        raise _CaptureTimeout(
            "douyin detail response not captured",
            "抖音页面解析超时，可能触发了人机验证，请稍后重试。",
        )

    def _launch_browser(self, playwright: Any) -> Any:
        last_error: Exception | None = None
        for channel in _BROWSER_CHANNELS:
            options: dict[str, Any] = {"headless": True, "args": list(_LAUNCH_ARGS)}
            if channel:
                options["channel"] = channel
            try:
                return playwright.chromium.launch(**options)
            except Exception as exc:
                last_error = exc
        raise ProviderAppError(
            f"browser unavailable for douyin capture: {last_error}",
            "抖音解析需要浏览器组件，请先安装 Google Chrome 后重试。",
        ) from last_error

    @staticmethod
    def _close_quietly(target: Any | None) -> None:
        if target is None:
            return
        try:
            target.close()
        except Exception:
            pass

    def _load_playwright_factory(self) -> PlaywrightFactory:
        if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
            bundled_browsers = Path(sys.executable).resolve().parent / "playwright-browsers"
            if bundled_browsers.is_dir():
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(bundled_browsers)
        try:
            from playwright.sync_api import sync_playwright
        except (ImportError, ModuleNotFoundError) as exc:
            raise ProviderAppError(
                f"playwright is unavailable: {exc}",
                "抖音解析需要浏览器组件，请先安装 Google Chrome 后重试。",
            ) from exc
        return sync_playwright
