from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from ipaddress import ip_address
import math
import secrets
import socket
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from app.core.config import Settings
from app.core.errors import AppError, ProviderAppError
from app.domain.models import DeliveryMode, ExtractedMedia
from app.services.url_tools import (
    extract_wechat_channels_id,
    normalize_extraction_source_url,
    resolve_download_url,
)
from app.services.wechat_channels_cookies import WechatChannelsCookieService


_PARSE_RESULT_URL = "https://yuanbao.tencent.com/api/weixin/get_parse_result"
_FEED_INFO_URL = "https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info"
_FEED_PAGE_URL = "https://channels.weixin.qq.com/finder-preview/pages/feed"
_ALLOWED_API_HOSTS = frozenset({"yuanbao.tencent.com", "channels.weixin.qq.com"})
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_YUANBAO_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    "Content-Type": "application/json",
    "Origin": "https://yuanbao.tencent.com",
    "Referer": "https://yuanbao.tencent.com/",
    "User-Agent": _USER_AGENT,
    "X-Requested-With": "XMLHttpRequest",
    "x-language": "zh-CN",
    "x-platform": "mac",
    "x-source": "web",
    "x-webversion": "2.69.0",
}
_CHANNELS_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    "Content-Type": "application/json",
    "Origin": "https://channels.weixin.qq.com",
    "Referer": "https://channels.weixin.qq.com/finder-preview/pages/feed",
    "User-Agent": _USER_AGENT,
    "X-Requested-With": "XMLHttpRequest",
}
_VIDEO_KEYS = (
    "videoUrl",
    "video_url",
    "rawVideoUrl",
    "raw_video_url",
    "h264Url",
    "h264_url",
    "h264",
    "downloadUrl",
    "download_url",
    "mp4Url",
    "mp4_url",
)
_TITLE_KEYS = ("title", "description", "desc", "feedDesc", "feed_desc", "text")
_AUTHOR_KEYS = ("nickname", "nickName", "author", "authorName", "author_name", "username")
_COVER_KEYS = ("coverUrl", "cover_url", "cover", "thumbUrl", "thumbnail")


def _ensure_allowed_api_request(request: httpx.Request) -> None:
    """Reject redirects and requests outside the two Tencent API hosts."""
    host = (request.url.host or "").lower()
    if request.url.scheme != "https" or host not in _ALLOWED_API_HOSTS:
        raise ProviderAppError(
            "wechat channels API target is not allowed",
            "微信视频号解析跳转到了不受信任的地址，已停止解析。",
        )
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ProviderAppError(
            "wechat channels API host could not be resolved", "微信视频号解析地址无法解析。"
        ) from exc
    addresses = {ip_address(info[4][0]) for info in infos}
    if not addresses or any(address.is_multicast or not address.is_global for address in addresses):
        raise ProviderAppError(
            "wechat channels API host resolved to a blocked address",
            "微信视频号解析地址指向了不安全的网络位置，已停止解析。",
        )


def clean_video_url(value: str) -> str:
    """Keep only the signed parameters needed by a Channels video URL."""
    raw = value.strip()
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return ""
    query = parse_qsl(parsed.query, keep_blank_values=True)
    if not query:
        return raw
    kept = [(key, val) for key, val in query if key.lower() in {"encfilekey", "token"} and val]
    if not kept:
        return raw
    return urlunparse(parsed._replace(query=urlencode(kept, doseq=True), fragment=""))


@dataclass(frozen=True, slots=True)
class _VideoCandidate:
    url: str
    score: tuple[float, float, float]
    priority: int


def _iter_dicts(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_dicts(child)


def _first_string(payload: Any, keys: tuple[str, ...]) -> str | None:
    wanted = {key.lower() for key in keys}
    for item in _iter_dicts(payload):
        for key, value in item.items():
            if key.lower() in wanted and isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _number(item: dict[str, Any], keys: tuple[str, ...]) -> float:
    wanted = {key.lower() for key in keys}
    for key, value in item.items():
        if key.lower() not in wanted:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number > 0:
            return number
    return 0.0


def _video_candidates(payload: Any) -> list[_VideoCandidate]:
    candidates: list[_VideoCandidate] = []
    seen_urls: set[str] = set()
    priorities = {key.lower(): index for index, key in enumerate(_VIDEO_KEYS)}
    preferred_payloads: list[Any] = []
    if isinstance(payload, dict):
        preferred_payloads.extend(
            payload.get(key) for key in ("h264VideoInfo", "h265VideoInfo") if isinstance(payload.get(key), dict)
        )
    preferred_payloads.append(payload)
    for preferred_payload in preferred_payloads:
        for item in _iter_dicts(preferred_payload):
            width = _number(item, ("width",))
            height = _number(item, ("height",))
            bitrate = _number(item, ("bitrate", "bitRate"))
            size = _number(item, ("size", "fileSize", "filesize"))
            for key, value in item.items():
                if key.lower() not in priorities or not isinstance(value, str) or not value.strip():
                    continue
                cleaned = clean_video_url(value) if key.lower() in {"videourl", "video_url"} else value.strip()
                if not cleaned or cleaned in seen_urls:
                    continue
                seen_urls.add(cleaned)
                candidates.append(
                    _VideoCandidate(
                        url=cleaned,
                        score=(width * height, bitrate, size),
                        priority=priorities[key.lower()],
                    )
                )
    return candidates


def _find_feed_id(payload: Any) -> str | None:
    id_keys = {"feedid", "feed_id", "finderfeedid", "objectid", "object_id"}
    for item in _iter_dicts(payload):
        for key, value in item.items():
            if key.lower() in id_keys and isinstance(value, (str, int)) and str(value).strip():
                return str(value).strip()
            if isinstance(value, str) and key.lower() in {"url", "shareurl", "share_url"}:
                parsed = urlparse(value)
                query_id = dict(parse_qsl(parsed.query, keep_blank_values=True)).get("id")
                if query_id:
                    return query_id
    return None


class WechatChannelsProvider:
    name = "wechat-channels"
    # ProviderSelector uses this marker so an explicit Yuanbao/API error is
    # never hidden by a later yt-dlp provider.
    stop_on_error = True

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._cookies = WechatChannelsCookieService(settings)

    def can_handle(self, url: str) -> bool:
        try:
            return bool(extract_wechat_channels_id(url))
        except Exception:
            return False

    def extract(self, url: str) -> ExtractedMedia:
        normalized_url = normalize_extraction_source_url(url)
        try:
            cookies = self._cookies.load_cookies()
        except AppError:
            message = self._cookies.validation_message() or "请先在 macOS 后端上传有效的元宝 cookies.txt。"
            raise ProviderAppError("wechat channels cookies are unavailable", message)
        try:
            with httpx.Client(
                headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
                cookies=self._httpx_cookies(cookies),
                follow_redirects=True,
                timeout=self._settings.provider_timeout_seconds,
                proxy=self._settings.ytdlp_proxy or None,
                event_hooks={"request": [_ensure_allowed_api_request]},
            ) as client:
                parse_payload = self._request_parse_result(client, normalized_url)
                general_token, export_id = self._parse_result_context(parse_payload)
                feed_payload = self._request_feed_info(client, general_token, export_id)
        except ProviderAppError:
            raise
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise ProviderAppError(
                "wechat channels API request failed",
                "微信视频号解析请求失败，请稍后重试。",
            ) from exc

        feed_data = feed_payload["data"]
        feed_info = feed_data["feedInfo"]
        author_info = feed_data.get("authorInfo") or {}
        candidates = sorted(_video_candidates(feed_info), key=lambda c: (c.score, -c.priority), reverse=True)
        selected: tuple[str, tuple[str, ...]] | None = None
        for candidate in candidates:
            try:
                resolved = resolve_download_url(candidate.url, source_url=normalized_url)
            except ProviderAppError:
                continue
            selected = (resolved.url, resolved.addresses)
            break
        if selected is None:
            raise ProviderAppError(
                "wechat channels feed has no downloadable video",
                "该视频没有可下载的视频资源。",
            )
        title = _first_string(feed_info, _TITLE_KEYS)
        author = _first_string(author_info, _AUTHOR_KEYS)
        cover = _first_string(feed_info, _COVER_KEYS)
        thumbnail = self._safe_thumbnail(cover, normalized_url) if cover else None
        return ExtractedMedia(
            provider=self.name,
            title=title,
            author_handle=author,
            thumbnail_url=thumbnail,
            direct_url=selected[0],
            direct_url_addresses=selected[1],
            webpage_url=normalized_url,
            file_extension="mp4",
            delivery_mode=DeliveryMode.DIRECT,
            request_headers=(("Referer", "https://channels.weixin.qq.com/"),),
            media_id=export_id,
        )

    def _request_parse_result(self, client: httpx.Client, url: str) -> Any:
        response = client.post(
            _PARSE_RESULT_URL,
            json={"type": "video_channel_url", "url": url, "scene": 1},
            headers=_YUANBAO_HEADERS,
        )
        if response.status_code in {401, 403}:
            raise ProviderAppError(
                "yuanbao cookies were rejected",
                "元宝 Cookie 已失效或无权限，请重新上传 cookies.txt。",
            )
        if response.status_code >= 400:
            raise ProviderAppError(
                f"yuanbao parse API returned HTTP {response.status_code}",
                "元宝解析服务暂时不可用，请稍后重试。",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderAppError("invalid yuanbao parse response", "元宝解析返回格式不正确。") from exc
        if not isinstance(payload, dict):
            raise ProviderAppError("invalid yuanbao parse response", "元宝解析返回格式不正确。")
        if "code" not in payload:
            raise ProviderAppError("yuanbao parse response code missing", "元宝解析返回缺少状态码。")
        if payload.get("code") not in {0, "0"}:
            raise ProviderAppError(
                f"yuanbao parse API returned code {payload.get('code')!r}",
                "元宝解析未成功，请重新登录元宝后重试。",
            )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ProviderAppError("yuanbao parse response data missing", "元宝解析返回缺少数据。")
        playable_url = data.get("playable_url")
        if not isinstance(playable_url, str) or not playable_url.strip():
            raise ProviderAppError(
                "yuanbao parse response playable_url missing",
                "元宝解析返回缺少 playable_url。",
            )
        parsed_playable_url = urlparse(playable_url)
        if (
            parsed_playable_url.scheme.lower() != "https"
            or parsed_playable_url.username
            or parsed_playable_url.password
            or (parsed_playable_url.port not in {None, 443})
            or (parsed_playable_url.hostname or "").lower() not in _ALLOWED_API_HOSTS
        ):
            raise ProviderAppError(
                "yuanbao parse response playable_url is not allowed",
                "元宝解析返回了不受信任的地址。",
            )
        return payload

    def _request_feed_info(self, client: httpx.Client, general_token: str, export_id: str) -> Any:
        request_id = f"{int(time.time()):x}-{secrets.token_hex(4)}"
        request_url = f"{_FEED_INFO_URL}?{urlencode({'_rid': request_id, '_pageUrl': _FEED_PAGE_URL})}"
        referer_query = urlencode(
            {
                "entry_card_type": "48",
                "comment_scene": "39",
                "appid": "0",
                "token": general_token,
                "entry_scene": "0",
                "eid": export_id,
            }
        )
        response = client.post(
            request_url,
            json={"baseReq": {"generalToken": general_token}, "exportId": export_id},
            headers={**_CHANNELS_HEADERS, "Referer": f"{_FEED_PAGE_URL}?{referer_query}"},
        )
        if response.status_code in {401, 403}:
            raise ProviderAppError(
                "finder feed API rejected cookies",
                "元宝 Cookie 已失效或无权限，请重新上传 cookies.txt。",
            )
        if response.status_code >= 400:
            raise ProviderAppError(
                f"finder feed API returned HTTP {response.status_code}",
                "微信视频号资源暂时不可用，请稍后重试。",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderAppError("invalid finder feed response", "微信视频号资源返回格式不正确。") from exc
        if not isinstance(payload, dict):
            raise ProviderAppError("invalid finder feed response", "微信视频号资源返回格式不正确。")
        if "errCode" not in payload:
            raise ProviderAppError("finder feed response errCode missing", "微信视频号资源返回缺少状态码。")
        if payload.get("errCode") not in {0, "0"}:
            raise ProviderAppError(
                f"finder feed API returned errCode {payload.get('errCode')!r}",
                "微信视频号资源解析未成功，请稍后重试。",
            )
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("feedInfo"), dict):
            raise ProviderAppError("finder feed response feedInfo missing", "微信视频号资源返回缺少视频信息。")
        return payload

    @staticmethod
    def _parse_result_context(payload: dict[str, Any]) -> tuple[str, str]:
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ProviderAppError("yuanbao parse response data missing", "元宝解析返回缺少数据。")
        playable_url = data.get("playable_url")
        if not isinstance(playable_url, str) or not playable_url.strip():
            raise ProviderAppError("yuanbao parse response playable_url missing", "元宝解析返回缺少 playable_url。")
        parsed = urlparse(playable_url)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        general_token = query.get("token", "").strip()
        export_id = query.get("eid", "").strip()
        if not export_id:
            fallback = data.get("wx_export_id")
            if isinstance(fallback, (str, int)):
                export_id = str(fallback).strip()
        if not general_token or not export_id:
            raise ProviderAppError(
                "yuanbao parse response token/eid missing",
                "元宝解析返回缺少 token 或 eid。",
            )
        return general_token, export_id

    @staticmethod
    def _httpx_cookies(cookies: Iterable[tuple[str, str, str, str]]) -> httpx.Cookies:
        result = httpx.Cookies()
        for domain, path, name, value in cookies:
            result.set(name, value, domain=domain.lstrip("."), path=path or "/")
        return result

    @staticmethod
    def _safe_thumbnail(value: str, source_url: str) -> str | None:
        try:
            return resolve_download_url(value, source_url=source_url).url
        except ProviderAppError:
            return None
