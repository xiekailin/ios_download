from __future__ import annotations

from dataclasses import dataclass
from html import unescape
from ipaddress import ip_address
import math
import re
import socket
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.config import Settings
from app.core.errors import ProviderAppError
from app.domain.models import DeliveryMode, ExtractedMedia
from app.services.url_tools import detect_source_platform, resolve_download_url

_SPECIALIZED_PLATFORMS = frozenset({"wechat", "qstheory", "cctv", "cntv"})
_ALLOWED_PAGE_REQUEST_HOSTS = frozenset(
    {"mp.weixin.qq.com", "qstheory.cn", "cctv.com", "12371.cn", "vdn.apps.cntv.cn"}
)
_ALLOWED_PAGE_REQUEST_HOST_SUFFIXES = frozenset({"qstheory.cn", "cctv.com", "12371.cn"})
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_REQUEST_HEADERS = {
    "User-Agent": _USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
}
_AUTHOR_BY_PLATFORM = {
    "wechat": "\u5fae\u4fe1\u516c\u4f17\u53f7",
    "qstheory": "\u6c42\u662f\u7f51",
    "cctv": "\u592e\u89c6\u7f51",
    "cntv": "\u5171\u4ea7\u515a\u5458\u7f51",
}


def _ensure_allowed_page_request(request: httpx.Request) -> None:
    host = (request.url.host or "").lower()
    if request.url.scheme != "https" or (
        host not in _ALLOWED_PAGE_REQUEST_HOSTS
        and not any(
            host.endswith(f".{suffix}")
            for suffix in _ALLOWED_PAGE_REQUEST_HOST_SUFFIXES
        )
    ):
        raise ProviderAppError(
            "specialized page redirect target is not allowed",
            "网页跳转到了不受信任的地址，已停止解析。",
        )
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ProviderAppError(
            "specialized page host could not be resolved", "网页地址无法解析。"
        ) from exc
    addresses = {ip_address(info[4][0]) for info in infos}
    if not addresses or any(
        address.is_multicast or not address.is_global for address in addresses
    ):
        raise ProviderAppError(
            "specialized page host resolved to a blocked address",
            "网页地址指向了不安全的网络位置，已停止解析。",
        )


@dataclass(frozen=True, slots=True)
class CntvPageInfo:
    guid: str
    title: str


@dataclass(frozen=True, slots=True)
class DirectPageInfo:
    title: str
    video_url: str


@dataclass(frozen=True, slots=True)
class WechatPageInfo(DirectPageInfo):
    width: int
    height: int
    filesize: int
    format_id: int


def _extract_meta_content(page_html: str, property_name: str) -> str:
    escaped_property = re.escape(property_name)
    patterns = (
        rf'<meta[^>]+(?:property|name)=["\']{escaped_property}["\'][^>]+content=["\']([^"\']+)["\']',
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{escaped_property}["\']',
    )
    for pattern in patterns:
        match = re.search(pattern, page_html, flags=re.IGNORECASE)
        if match:
            return unescape(match.group(1))
    return ""


def _extract_title(page_html: str, fallback: str) -> str:
    title_match = re.search(
        r"<title[^>]*>([\s\S]*?)</title>", page_html, flags=re.IGNORECASE
    )
    raw_title = (
        _extract_meta_content(page_html, "og:title")
        or unescape(title_match.group(1) if title_match else "")
        or fallback
    )
    title = re.sub(r"^\s*\[\u89c6\u9891\]\s*", "", raw_title)
    title = re.sub(
        r"\s*[-_|]\s*(?:CCTV|\u592e\u89c6\u7f51).*?$", "", title, flags=re.IGNORECASE
    )
    return re.sub(r"\s+", " ", title).strip()


def parse_cntv_page(page_html: str) -> CntvPageInfo:
    patterns = (
        r"\bvar\s+guid\s*=\s*[\"']([a-f\d]{32})[\"']",
        r"\bvideoCenterId\s*[:=]\s*[\"']([a-f\d]{32})[\"']",
        r"fmspic/[^\"']*/([a-f\d]{32})-(?:1|180|300)\.jpg",
    )
    guid = next(
        (
            match.group(1)
            for pattern in patterns
            if (match := re.search(pattern, page_html, flags=re.IGNORECASE)) is not None
        ),
        None,
    )
    if guid is None:
        raise ProviderAppError(
            "CNTV video GUID not found",
            "\u6ca1\u6709\u627e\u5230\u592e\u89c6\u89c6\u9891\u6807\u8bc6\uff0c\u7f51\u9875\u7ed3\u6784\u53ef\u80fd\u5df2\u66f4\u65b0\u3002",
        )
    return CntvPageInfo(
        guid=guid, title=_extract_title(page_html, "\u592e\u89c6\u89c6\u9891")
    )


def parse_qstheory_page(page_html: str) -> DirectPageInfo:
    match = re.search(
        r"\bvideo_src=[\"']([^\"']+)[\"']", page_html, flags=re.IGNORECASE
    )
    if match is None:
        raise ProviderAppError(
            "Qstheory video source not found",
            "\u6ca1\u6709\u627e\u5230\u6c42\u662f\u7f51\u9875\u4e2d\u7684\u89c6\u9891\u6e90\u3002",
        )
    video_url = unescape(match.group(1))
    if video_url.startswith("//"):
        video_url = f"https:{video_url}"
    return DirectPageInfo(
        title=_extract_title(page_html, "\u6c42\u662f\u89c6\u9891"), video_url=video_url
    )


def _read_number(block: str, key: str) -> int:
    match = re.search(
        rf"\b{re.escape(key)}\s*:\s*['\"]?([\d.]+)", block, flags=re.IGNORECASE
    )
    if match is None:
        return 0
    try:
        return int(float(match.group(1)))
    except ValueError:
        return 0


def _decode_wechat_url(value: str) -> str:
    decoded = unescape(value)
    decoded = re.sub(r"\\x26(?:amp;)?", "&", decoded, flags=re.IGNORECASE)
    decoded = re.sub(r"\\u0026", "&", decoded, flags=re.IGNORECASE)
    return re.sub(r"^http:", "https:", decoded, flags=re.IGNORECASE)


def parse_wechat_page(page_html: str) -> WechatPageInfo:
    renditions: list[WechatPageInfo] = []
    for object_match in re.finditer(
        r"\{[^{}]*\bformat_id\s*:[^{}]*\}", page_html, flags=re.IGNORECASE
    ):
        block = object_match.group(0)
        url_match = re.search(
            r"\burl\s*:\s*\(?[\"']([^\"']+)[\"']", block, flags=re.IGNORECASE
        )
        width = _read_number(block, "width")
        height = _read_number(block, "height")
        if url_match is None or width <= 0 or height <= 0:
            continue
        renditions.append(
            WechatPageInfo(
                title=_extract_title(page_html, "\u5fae\u4fe1\u89c6\u9891"),
                video_url=_decode_wechat_url(url_match.group(1)),
                width=width,
                height=height,
                filesize=_read_number(block, "filesize"),
                format_id=_read_number(block, "format_id"),
            )
        )
    if not renditions:
        raise ProviderAppError(
            "WeChat video source not found",
            "\u672a\u627e\u5230\u5fae\u4fe1\u89c6\u9891\u6e90\uff1b\u5982\u679c\u9875\u9762\u8981\u6c42\u9a8c\u8bc1\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002",
        )
    return max(
        renditions,
        key=lambda rendition: (rendition.width * rendition.height, rendition.filesize),
    )


class SpecializedPageProvider:
    name = "specialized-page"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def can_handle(self, url: str) -> bool:
        return detect_source_platform(url) in _SPECIALIZED_PLATFORMS

    def extract(self, url: str) -> ExtractedMedia:
        platform = detect_source_platform(url)
        if platform not in _SPECIALIZED_PLATFORMS:
            raise ProviderAppError("unsupported specialized page URL")

        try:
            with httpx.Client(
                headers=_REQUEST_HEADERS,
                follow_redirects=True,
                timeout=self._settings.provider_timeout_seconds,
                proxy=self._settings.ytdlp_proxy or None,
                event_hooks={"request": [_ensure_allowed_page_request]},
            ) as client:
                page_html = self._get_text(client, url)
                if platform == "wechat":
                    return self._direct_media(
                        url, platform=platform, parsed=parse_wechat_page(page_html)
                    )
                if platform == "qstheory":
                    return self._direct_media(
                        url, platform=platform, parsed=parse_qstheory_page(page_html)
                    )
                return self._cntv_media(
                    client, url, platform=platform, parsed=parse_cntv_page(page_html)
                )
        except ProviderAppError:
            raise
        except (ImportError, ValueError, httpx.HTTPError) as exc:
            raise ProviderAppError(
                "specialized page HTTP client setup failed",
                "网页请求组件或代理配置不可用，请检查代理设置。",
            ) from exc

    def _get_text(self, client: httpx.Client, url: str) -> str:
        response = self._get_response(client, url)
        return response.text

    def _get_response(self, client: httpx.Client, url: str) -> httpx.Response:
        try:
            response = client.get(url)
            response.raise_for_status()
            return response
        except httpx.TimeoutException as exc:
            raise ProviderAppError(
                "specialized page request timed out",
                "\u7f51\u9875\u8bfb\u53d6\u8d85\u65f6\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002",
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise ProviderAppError(
                f"specialized page request failed (HTTP {exc.response.status_code})",
                "\u7f51\u9875\u62d2\u7edd\u8bbf\u95ee\u6216\u6682\u65f6\u4e0d\u53ef\u7528\u3002",
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderAppError(
                "specialized page request failed",
                "\u7f51\u9875\u8bfb\u53d6\u5931\u8d25\uff0c\u8bf7\u68c0\u67e5\u7f51\u7edc\u540e\u91cd\u8bd5\u3002",
            ) from exc

    def _direct_media(
        self, url: str, *, platform: str, parsed: DirectPageInfo
    ) -> ExtractedMedia:
        resolved = resolve_download_url(parsed.video_url, source_url=url)
        suffix = urlparse(resolved.url).path.rsplit(".", maxsplit=1)
        extension = suffix[-1].lower() if len(suffix) == 2 and suffix[-1] else "mp4"
        return ExtractedMedia(
            provider=self.name,
            title=parsed.title,
            author_handle=_AUTHOR_BY_PLATFORM[platform],
            thumbnail_url=None,
            direct_url=resolved.url,
            direct_url_addresses=resolved.addresses,
            webpage_url=url,
            file_extension=extension,
            delivery_mode=DeliveryMode.DIRECT,
            request_headers=(("Referer", url),),
        )

    def _cntv_media(
        self,
        client: httpx.Client,
        url: str,
        *,
        platform: str,
        parsed: CntvPageInfo,
    ) -> ExtractedMedia:
        metadata_url = (
            f"https://vdn.apps.cntv.cn/api/getHttpVideoInfo.do?pid={parsed.guid}"
        )
        response = self._get_response(client, metadata_url)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderAppError("invalid CNTV metadata response") from exc
        if not isinstance(payload, dict):
            raise ProviderAppError("invalid CNTV metadata response")

        metadata_title = payload.get("title")
        title = (
            _normalize_cntv_title(metadata_title)
            if isinstance(metadata_title, str)
            else ""
        )
        video = payload.get("video")
        duration = (
            _positive_float(video.get("totalLength"))
            if isinstance(video, dict)
            else None
        )
        return ExtractedMedia(
            provider=self.name,
            title=title or parsed.title,
            author_handle=_AUTHOR_BY_PLATFORM[platform],
            thumbnail_url=None,
            direct_url=None,
            webpage_url=url,
            file_extension="mp4",
            delivery_mode=DeliveryMode.DELEGATE_CNTV_CAPTURE,
            media_id=parsed.guid,
            duration_seconds=duration,
        )


def _normalize_cntv_title(value: str) -> str:
    return re.sub(r"^\s*\[\u89c6\u9891\]\s*", "", unescape(value)).strip()


def _positive_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None
