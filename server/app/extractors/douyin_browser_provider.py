from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.core.config import Settings
from app.core.errors import ProviderAppError
from app.domain.models import ExtractedMedia
from app.services.douyin_browser_capture import DouyinBrowserCapture
from app.services.url_tools import detect_source_platform, resolve_download_url

_VIDEO_ID_RE = re.compile(r"^\d{5,30}$")
_PATH_ID_RE = re.compile(r"^/(?:share/)?video/(\d{5,30})/?$")
_SHORT_LINK_MAX_HOPS = 4
# 部分 CDN 节点（同一画质的第一个地址常见）没有 Referer 会返回 403。
_DOWNLOAD_REFERER = "https://www.douyin.com/"
_MOBILE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1"
)

ShortLinkResolver = Callable[[str], str]


@dataclass(frozen=True, slots=True)
class _Candidate:
    urls: tuple[str, ...]
    height: int
    bitrate: int
    is_h265: bool


def douyin_video_id_from_url(url: str) -> str | None:
    """从 /video/<ID>、/share/video/<ID> 形式的抖音链接中取出视频 ID（不处理短链）。"""
    match = _PATH_ID_RE.match(urlparse(url.strip()).path)
    return match.group(1) if match else None


def _resolve_short_link(url: str, *, timeout: float) -> str:
    """跟随 v.douyin.com 短链的跳转，返回带视频 ID 的最终地址。每一跳都必须仍在抖音域名内。"""
    current = url
    # 抖音是国内服务，直连访问，不使用环境/配置里的境外代理。
    with httpx.Client(
        headers={"User-Agent": _MOBILE_USER_AGENT},
        follow_redirects=False,
        timeout=timeout,
        trust_env=False,
    ) as client:
        for _ in range(_SHORT_LINK_MAX_HOPS):
            if douyin_video_id_from_url(current):
                return current
            response = client.get(current)
            location = response.headers.get("location")
            if not location or response.status_code not in {301, 302, 303, 307, 308}:
                break
            current = urljoin(current, location)
            if detect_source_platform(current) != "douyin" and not _is_douyin_share_host(current):
                raise ProviderAppError("unexpected douyin redirect target", "该分享链接无法识别，请确认链接来自抖音。")
    if douyin_video_id_from_url(current):
        return current
    raise ProviderAppError("douyin short link did not resolve to a video", "该抖音分享链接已失效或无法识别。")


def _is_douyin_share_host(url: str) -> bool:
    return (urlparse(url).hostname or "").lower() in {"www.iesdouyin.com", "m.douyin.com", "www.douyin.com"}


class DouyinBrowserProvider:
    """yt-dlp 被抖音风控拦截（403/需要 Cookie）时的回退方案：用浏览器取得视频直链后走普通直连下载。"""

    name = "douyin-browser"

    def __init__(
        self,
        settings: Settings,
        *,
        capture: DouyinBrowserCapture | None = None,
        short_link_resolver: ShortLinkResolver | None = None,
    ) -> None:
        self._settings = settings
        self._capture = capture or DouyinBrowserCapture(
            timeout_seconds=float(min(max(settings.provider_timeout_seconds, 10), 60)),
        )
        self._short_link_resolver = short_link_resolver or (
            lambda value: _resolve_short_link(value, timeout=float(min(max(settings.provider_timeout_seconds, 5), 20)))
        )

    def can_handle(self, url: str) -> bool:
        return detect_source_platform(url) == "douyin"

    def extract(self, url: str) -> ExtractedMedia:
        video_id = self._video_id(url)
        detail = self._capture.fetch_detail(video_id)
        video = detail.get("video")
        if not isinstance(video, dict):
            raise ProviderAppError("douyin detail has no video", "该抖音内容不是视频（可能是图文），暂不支持下载。")

        webpage_url = f"https://www.douyin.com/video/{video_id}"
        for candidate in self._ordered_candidates(video):
            for raw_url in candidate.urls:
                try:
                    resolved = resolve_download_url(raw_url, source_url=webpage_url)
                except ProviderAppError:
                    continue
                return ExtractedMedia(
                    provider=self.name,
                    title=self._title(detail, video_id),
                    author_handle=self._author(detail),
                    thumbnail_url=self._thumbnail(video),
                    direct_url=resolved.url,
                    direct_url_addresses=resolved.addresses,
                    webpage_url=webpage_url,
                    file_extension="mp4",
                    request_headers=(("Referer", _DOWNLOAD_REFERER),),
                    media_id=video_id,
                    duration_seconds=self._duration_seconds(detail, video),
                )
        raise ProviderAppError("douyin detail has no downloadable url", "该抖音视频没有可下载的视频地址。")

    def _video_id(self, url: str) -> str:
        video_id = douyin_video_id_from_url(url)
        if video_id is None:
            video_id = douyin_video_id_from_url(self._short_link_resolver(url))
        if video_id is None or not _VIDEO_ID_RE.match(video_id):
            raise ProviderAppError("douyin video id not found", "该抖音分享链接无法识别。")
        return video_id

    @staticmethod
    def _ordered_candidates(video: dict[str, Any]) -> list[_Candidate]:
        """H.264 优先（兼容性好），其次分辨率高、码率高者优先；顶层 play_addr 只作最后的兜底。"""
        ranked: list[_Candidate] = []
        for item in video.get("bit_rate") or []:
            if not isinstance(item, dict) or not isinstance(item.get("play_addr"), dict):
                continue
            candidate = _candidate_from(item["play_addr"], is_h265=bool(item.get("is_h265")), bitrate=_as_int(item.get("bit_rate")))
            if candidate is not None:
                ranked.append(candidate)
        ranked.sort(key=lambda c: (not c.is_h265, c.height, c.bitrate), reverse=True)
        if isinstance(video.get("play_addr"), dict):
            fallback = _candidate_from(video["play_addr"], is_h265=False, bitrate=0)
            if fallback is not None:
                ranked.append(fallback)
        return ranked

    @staticmethod
    def _title(detail: dict[str, Any], video_id: str) -> str:
        desc = detail.get("desc")
        if isinstance(desc, str) and desc.strip():
            return desc.strip()
        return f"抖音视频 {video_id}"

    @staticmethod
    def _author(detail: dict[str, Any]) -> str | None:
        author = detail.get("author")
        if isinstance(author, dict):
            for key in ("nickname", "unique_id", "short_id"):
                value = author.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    @staticmethod
    def _thumbnail(video: dict[str, Any]) -> str | None:
        cover = video.get("cover")
        urls = cover.get("url_list") if isinstance(cover, dict) else None
        if isinstance(urls, list):
            for value in urls:
                if isinstance(value, str) and value.startswith("https://"):
                    return value
        return None

    @staticmethod
    def _duration_seconds(detail: dict[str, Any], video: dict[str, Any]) -> float | None:
        for value in (video.get("duration"), detail.get("duration")):
            millis = _as_int(value)
            if millis > 0:
                return millis / 1000
        return None


def _candidate_from(play_addr: dict[str, Any], *, is_h265: bool, bitrate: int) -> _Candidate | None:
    urls = tuple(u for u in (play_addr.get("url_list") or []) if isinstance(u, str) and u)
    if not urls:
        return None
    return _Candidate(urls=urls, height=_as_int(play_addr.get("height")), bitrate=bitrate, is_h265=is_h265)


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return 0
