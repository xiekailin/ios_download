from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, IPv6Address, ip_address, ip_network
import re
import socket
from urllib.parse import ParseResult, parse_qsl, unquote, urlencode, urljoin, urlparse, urlunparse

from app.core.errors import ProviderAppError, ValidationAppError

IPAddress = IPv4Address | IPv6Address
_YOUTUBE_VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
_INVALID_PERCENT_ENCODING_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")


@dataclass(frozen=True, slots=True)
class ResolvedDownloadURL:
    url: str
    host: str
    port: int
    path_and_query: str
    addresses: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SourcePlatformConfig:
    source_hosts: frozenset[str]
    source_host_suffixes: frozenset[str]
    download_hosts: frozenset[str]
    download_host_suffixes: frozenset[str]
    path_matches: Callable[[str, str], bool]


def _matches_x_path(_: str, path: str) -> bool:
    return "/status/" in path


def _matches_single_value_path(path: str, prefix: str) -> bool:
    if not path.startswith(prefix):
        return False
    value = path.removeprefix(prefix)
    if value.endswith("/"):
        value = value[:-1]
    for _ in range(8):
        if not value or "/" in value or "\\" in value or _INVALID_PERCENT_ENCODING_RE.search(value):
            return False
        decoded_value = unquote(value)
        if decoded_value == value:
            return True
        value = decoded_value
    return False


def _matches_douyin_path(host: str, path: str) -> bool:
    if host == "www.douyin.com":
        return _matches_single_value_path(path, "/video/")
    if host in {"m.douyin.com", "www.iesdouyin.com"}:
        return _matches_single_value_path(path, "/share/video/")
    return _matches_single_value_path(path, "/")


def _matches_pipixia_path(host: str, path: str) -> bool:
    if host == "h5.pipix.com":
        return _matches_single_value_path(path, "/s/")
    if host == "www.pipix.com":
        return _matches_single_value_path(path, "/item/")
    return False


def _matches_xiaohongshu_path(host: str, path: str) -> bool:
    normalized_path = path.rstrip("/")
    if host == "www.xiaohongshu.com":
        return normalized_path.startswith("/explore/") or normalized_path.startswith("/discovery/item/")
    return normalized_path not in {"", "/"}


def _matches_bilibili_path(host: str, path: str) -> bool:
    normalized_path = path.rstrip("/")
    return host == "www.bilibili.com" and normalized_path.startswith("/video/BV")


def _matches_youtube_path(host: str, path: str) -> bool:
    normalized_path = path.rstrip("/")
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        return normalized_path == "/watch" or normalized_path.startswith("/shorts/")
    if host != "youtu.be":
        return False
    short_id = path.strip("/")
    return bool(short_id) and "/" not in short_id


def _matches_non_root_path(_: str, path: str) -> bool:
    return path not in {"", "/"}


def _matches_wechat_path(_: str, path: str) -> bool:
    return _matches_single_value_path(path, "/s/")


def _matches_wechat_channels_path(host: str, path: str) -> bool:
    normalized_path = path.rstrip("/") or "/"
    if host == "weixin.qq.com":
        return _matches_single_value_path(path, "/sph/")
    return normalized_path == "/finder-preview/pages/sph"


def _youtube_video_id(parsed: ParseResult) -> str:
    host = (parsed.hostname or "").lower()
    candidate = ""
    if host == "youtu.be":
        short_id = parsed.path.strip("/")
        if short_id and "/" not in short_id:
            candidate = short_id
    elif parsed.path.rstrip("/") == "/watch":
        candidate = dict(parse_qsl(parsed.query, keep_blank_values=True)).get("v", "")
    elif parsed.path.startswith("/shorts/"):
        candidate = parsed.path.removeprefix("/shorts/").split("/", maxsplit=1)[0]
    if not _YOUTUBE_VIDEO_ID_RE.fullmatch(candidate):
        return ""
    return candidate


_SOURCE_PLATFORMS: dict[str, SourcePlatformConfig] = {
    "x": SourcePlatformConfig(
        source_hosts=frozenset({"x.com", "www.x.com", "twitter.com", "www.twitter.com"}),
        source_host_suffixes=frozenset(),
        download_hosts=frozenset({"video.twimg.com", "video-cf.twimg.com", "pbs.twimg.com"}),
        download_host_suffixes=frozenset(),
        path_matches=_matches_x_path,
    ),
    "douyin": SourcePlatformConfig(
        source_hosts=frozenset({"www.douyin.com", "m.douyin.com", "www.iesdouyin.com", "v.douyin.com"}),
        source_host_suffixes=frozenset(),
        download_hosts=frozenset({"api-play-hl.amemv.com"}),
        download_host_suffixes=frozenset({"douyinvod.com"}),
        path_matches=_matches_douyin_path,
    ),
    "pipixia": SourcePlatformConfig(
        source_hosts=frozenset({"h5.pipix.com", "www.pipix.com"}),
        source_host_suffixes=frozenset(),
        download_hosts=frozenset(),
        download_host_suffixes=frozenset(),
        path_matches=_matches_pipixia_path,
    ),
    "xiaohongshu": SourcePlatformConfig(
        source_hosts=frozenset({"www.xiaohongshu.com", "xhslink.com", "www.xhslink.com"}),
        source_host_suffixes=frozenset(),
        download_hosts=frozenset(
            {
                "sns-video-ak.xhscdn.com",
                "sns-video-hw.xhscdn.com",
                "sns-img-ak.xhscdn.com",
                "sns-img-hw.xhscdn.com",
                "sns-bak-v1.xhscdn.com",
                "sns-bak-v6.xhscdn.com",
            }
        ),
        download_host_suffixes=frozenset(),
        path_matches=_matches_xiaohongshu_path,
    ),
    "bilibili": SourcePlatformConfig(
        source_hosts=frozenset({"www.bilibili.com"}),
        source_host_suffixes=frozenset(),
        download_hosts=frozenset(),
        download_host_suffixes=frozenset(),
        path_matches=_matches_bilibili_path,
    ),
    "youtube": SourcePlatformConfig(
        source_hosts=frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}),
        source_host_suffixes=frozenset(),
        download_hosts=frozenset(),
        download_host_suffixes=frozenset(),
        path_matches=_matches_youtube_path,
    ),
    "wechat": SourcePlatformConfig(
        source_hosts=frozenset({"mp.weixin.qq.com"}),
        source_host_suffixes=frozenset(),
        download_hosts=frozenset(),
        download_host_suffixes=frozenset({"qpic.cn", "qq.com"}),
        path_matches=_matches_wechat_path,
    ),
    "wechat_channels": SourcePlatformConfig(
        source_hosts=frozenset({"weixin.qq.com", "channels.weixin.qq.com"}),
        source_host_suffixes=frozenset(),
        download_hosts=frozenset({
            "finder.video.qq.com",
            "video.qq.com",
            "finder.video.weixin.qq.com",
            "vweixinf.tc.qq.com",
            "wxapp.tc.qq.com",
            "mpvideo.qpic.cn",
            "qpic.cn",
        }),
        download_host_suffixes=frozenset(),
        path_matches=_matches_wechat_channels_path,
    ),
    "qstheory": SourcePlatformConfig(
        source_hosts=frozenset({"qstheory.cn"}),
        source_host_suffixes=frozenset({"qstheory.cn"}),
        download_hosts=frozenset({"qstheory.cn"}),
        download_host_suffixes=frozenset({"qstheory.cn", "v.news.cn"}),
        path_matches=_matches_non_root_path,
    ),
    "cctv": SourcePlatformConfig(
        source_hosts=frozenset({"cctv.com"}),
        source_host_suffixes=frozenset({"cctv.com"}),
        download_hosts=frozenset(),
        download_host_suffixes=frozenset(),
        path_matches=_matches_non_root_path,
    ),
    "cntv": SourcePlatformConfig(
        source_hosts=frozenset({"12371.cn"}),
        source_host_suffixes=frozenset({"12371.cn"}),
        download_hosts=frozenset(),
        download_host_suffixes=frozenset(),
        path_matches=_matches_non_root_path,
    ),
}
_SUPPORTED_SOURCE_HOSTS = frozenset(host for config in _SOURCE_PLATFORMS.values() for host in config.source_hosts)
_SUPPORTED_SOURCE_HOST_SUFFIXES = frozenset(
    suffix for config in _SOURCE_PLATFORMS.values() for suffix in config.source_host_suffixes
)
_ALL_ALLOWED_DOWNLOAD_HOSTS = frozenset(host for config in _SOURCE_PLATFORMS.values() for host in config.download_hosts)
_ALL_ALLOWED_DOWNLOAD_HOST_SUFFIXES = frozenset(suffix for config in _SOURCE_PLATFORMS.values() for suffix in config.download_host_suffixes)


def _canonicalize_douyin_modal_url(parsed: ParseResult) -> ParseResult:
    """抖音精选/推荐/搜索/主页等页面以 `?modal_id=<视频ID>` 弹窗播放，改写为标准的 /video/<ID> 链接。"""
    if (parsed.hostname or "").lower() != "www.douyin.com" or "modal_id" not in parsed.query:
        return parsed
    if _matches_douyin_path("www.douyin.com", parsed.path or "/"):
        return parsed
    values = [value for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key == "modal_id"]
    if len(values) != 1 or not values[0].isascii() or not values[0].isdigit():
        return parsed
    return parsed._replace(path=f"/video/{values[0]}", query="", params="", fragment="")


def detect_source_platform(raw_url: str) -> str | None:
    parsed = urlparse(raw_url.strip())
    if parsed.scheme not in {"http", "https"}:
        return None
    return _detect_source_platform_from_parsed(_canonicalize_douyin_modal_url(parsed))


def is_supported_source_url(raw_url: str) -> bool:
    return detect_source_platform(raw_url) is not None


def normalize_source_url(raw_url: str) -> str:
    return _normalize_source_url(raw_url, for_extraction=False)


def normalize_extraction_source_url(raw_url: str) -> str:
    return _normalize_source_url(raw_url, for_extraction=True)


def extract_wechat_channels_id(raw_url: str) -> str:
    """Return the single opaque id from a supported Channels share URL."""
    parsed = urlparse(raw_url.strip())
    if detect_source_platform(raw_url) != "wechat_channels":
        raise ValidationAppError("unsupported WeChat Channels URL", "请提供有效的微信视频号分享链接。")
    host = (parsed.hostname or "").lower()
    if host == "weixin.qq.com":
        value = parsed.path.removeprefix("/sph/").rstrip("/")
    else:
        values = [value for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key == "id"]
        value = values[0] if len(values) == 1 else ""
    if not _is_single_url_value(value):
        raise ValidationAppError("invalid WeChat Channels share id", "微信视频号分享链接格式不正确。")
    return unquote(value)


def _normalize_source_url(raw_url: str, *, for_extraction: bool) -> str:
    parsed = urlparse(raw_url.strip())
    if parsed.scheme in {"http", "https"}:
        parsed = _canonicalize_douyin_modal_url(parsed)
    if parsed.scheme not in {"http", "https"}:
        raise ValidationAppError("invalid URL scheme", "链接格式不正确。")
    if parsed.username or parsed.password:
        raise ValidationAppError("unsupported URL credentials", "链接格式不正确。")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValidationAppError("invalid URL port", "链接格式不正确。") from exc
    if port not in {None, 80, 443}:
        raise ValidationAppError("unsupported URL port", "链接格式不正确。")

    host = parsed.hostname
    if not host:
        raise ValidationAppError("missing host", "链接格式不正确。")
    normalized_host = host.lower()
    platform = _detect_source_platform_from_parsed(parsed)
    if platform is None:
        if not _is_supported_source_host(normalized_host):
            raise ValidationAppError(
                "unsupported host",
                "目前只支持 X、抖音、皮皮虾、小红书、Bilibili、YouTube、微信、求是、央视和共产党员网公开链接。",
            )
        raise ValidationAppError("unsupported source URL", "请提供公开分享链接。")

    normalized_query = _normalize_source_query(parsed, platform=platform, for_extraction=for_extraction)
    normalized_path = parsed.path
    normalized_netloc = normalized_host
    if platform == "bilibili" and normalized_path != "/":
        normalized_path = normalized_path.rstrip("/")
    elif platform == "youtube":
        normalized_netloc = "www.youtube.com"
        normalized_path, normalized_query = _normalize_youtube_target(parsed)
    elif platform == "wechat_channels":
        normalized_path = normalized_path.rstrip("/") or "/"
    normalized = parsed._replace(
        scheme="https",
        netloc=normalized_netloc,
        path=normalized_path,
        query=normalized_query,
        fragment="",
    )
    return urlunparse(normalized)


def validate_download_url(raw_url: str, *, source_url: str | None = None) -> str:
    return resolve_download_url(raw_url, source_url=source_url).url


def _normalize_source_query(parsed: ParseResult, *, platform: str, for_extraction: bool) -> str:
    if platform == "xiaohongshu":
        if not for_extraction:
            return ""
        kept_keys = {"xsec_token"}
    elif platform == "bilibili":
        kept_keys = {"p"}
    elif platform == "youtube":
        return ""
    elif platform == "wechat_channels":
        # The finder-preview variant carries the only required value in `id`.
        # Drop tracking parameters while retaining that value for extraction and
        # for job de-duplication.
        items = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key == "id"]
        if parsed.hostname and parsed.hostname.lower() == "channels.weixin.qq.com":
            if len(items) != 1 or not _is_single_url_value(items[0][1]):
                raise ValidationAppError("invalid WeChat Channels share id", "微信视频号分享链接格式不正确。")
            return urlencode(items)
        return ""
    else:
        return ""
    kept_items = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key in kept_keys]
    return urlencode(kept_items, doseq=True)


def _normalize_youtube_target(parsed: ParseResult) -> tuple[str, str]:
    video_id = _youtube_video_id(parsed)
    if not video_id:
        raise ValidationAppError("unsupported source URL", "请提供公开分享链接。")
    return "/watch", urlencode({"v": video_id})


def allowed_download_hosts_for_source_url(raw_url: str) -> frozenset[str]:
    platform = detect_source_platform(raw_url)
    if platform is None:
        raise ProviderAppError("unsupported source URL")
    return _SOURCE_PLATFORMS[platform].download_hosts


def allowed_download_host_suffixes_for_source_url(raw_url: str) -> frozenset[str]:
    platform = detect_source_platform(raw_url)
    if platform is None:
        raise ProviderAppError("unsupported source URL")
    return _SOURCE_PLATFORMS[platform].download_host_suffixes


def resolve_download_url(
    raw_url: str,
    *,
    base_url: str | None = None,
    source_url: str | None = None,
    allowed_hosts: frozenset[str] | set[str] | None = None,
    allowed_host_suffixes: frozenset[str] | set[str] | None = None,
) -> ResolvedDownloadURL:
    candidate_url = urljoin(base_url, raw_url.strip()) if base_url else raw_url.strip()
    _ensure_no_control_chars(candidate_url)
    parsed = urlparse(candidate_url)
    host = parsed.hostname
    if not host:
        raise ProviderAppError("download URL missing host")
    if parsed.username or parsed.password:
        raise ProviderAppError("download URL must not include credentials")
    _ensure_no_control_chars(host)
    _ensure_no_control_chars(parsed.path)
    _ensure_no_control_chars(parsed.params)
    _ensure_no_control_chars(parsed.query)

    normalized_host = host.lower()
    if normalized_host in {"localhost", "localhost.localdomain"}:
        raise ProviderAppError("download URL points to localhost")
    source_platform = _resolve_source_platform(source_url=source_url, base_url=base_url)
    active_allowed_hosts = _resolve_allowed_download_hosts(
        source_url=source_url,
        base_url=base_url,
        allowed_hosts=allowed_hosts,
    )
    if allowed_hosts is not None and allowed_host_suffixes is None:
        active_allowed_host_suffixes = frozenset()
    else:
        active_allowed_host_suffixes = _resolve_allowed_download_host_suffixes(
            source_url=source_url,
            base_url=base_url,
            allowed_host_suffixes=allowed_host_suffixes,
        )
    if not _is_allowed_download_host(
        normalized_host,
        active_allowed_hosts,
        active_allowed_host_suffixes,
    ):
        raise ProviderAppError("download URL host is not allowed")
    if parsed.scheme == "http":
        if source_platform != "xiaohongshu":
            raise ProviderAppError("download URL must use HTTPS")
        parsed = parsed._replace(scheme="https")
    elif parsed.scheme != "https":
        raise ProviderAppError("download URL must use HTTPS")

    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise ProviderAppError("download URL port is invalid") from exc
    if port != 443:
        raise ProviderAppError("download URL port is not allowed")

    addresses = _resolve_addresses(normalized_host, port)
    for address in addresses:
        if not is_public_download_address(address):
            raise ProviderAppError("download URL points to a blocked address")

    normalized = parsed._replace(fragment="")
    path_and_query = urlunparse(("", "", parsed.path or "/", parsed.params, parsed.query, ""))
    return ResolvedDownloadURL(
        url=urlunparse(normalized),
        host=normalized_host,
        port=port,
        path_and_query=path_and_query,
        addresses=tuple(str(address) for address in addresses),
    )


def _detect_source_platform_from_parsed(parsed: ParseResult) -> str | None:
    host = parsed.hostname
    if not host:
        return None
    normalized_host = host.lower()
    path = parsed.path or "/"
    for name, config in _SOURCE_PLATFORMS.items():
        host_matches = normalized_host in config.source_hosts or any(
            normalized_host.endswith(f".{suffix}") for suffix in config.source_host_suffixes
        )
        if not host_matches or not config.path_matches(normalized_host, path):
            continue
        if name == "youtube" and not _youtube_video_id(parsed):
            return None
        if name == "wechat_channels":
            if normalized_host == "weixin.qq.com":
                value = parsed.path.removeprefix("/sph/").rstrip("/")
                if not _is_single_url_value(value):
                    return None
            else:
                query = parse_qsl(parsed.query, keep_blank_values=True)
                id_values = [value for key, value in query if key == "id"]
                if len(id_values) != 1 or not _is_single_url_value(id_values[0]):
                    return None
        return name
    return None


def _is_supported_source_host(host: str) -> bool:
    return host in _SUPPORTED_SOURCE_HOSTS or any(host.endswith(f".{suffix}") for suffix in _SUPPORTED_SOURCE_HOST_SUFFIXES)


def _is_single_url_value(value: str) -> bool:
    if not value or "/" in value or "\\" in value or _INVALID_PERCENT_ENCODING_RE.search(value):
        return False
    for _ in range(8):
        decoded = unquote(value)
        if decoded == value:
            return True
        value = decoded
        if "/" in value or "\\" in value:
            return False
    return False


def _resolve_source_platform(*, source_url: str | None, base_url: str | None) -> str | None:
    if source_url is not None:
        return detect_source_platform(source_url)
    if base_url is not None:
        return detect_source_platform(base_url)
    return None


def _resolve_allowed_download_hosts(
    *,
    source_url: str | None,
    base_url: str | None,
    allowed_hosts: frozenset[str] | set[str] | None,
) -> frozenset[str] | set[str]:
    if allowed_hosts is not None:
        return allowed_hosts
    if source_url is not None:
        return allowed_download_hosts_for_source_url(source_url)
    if base_url is not None:
        if is_supported_source_url(base_url):
            return allowed_download_hosts_for_source_url(base_url)
        base_host = urlparse(base_url).hostname
        if base_host is not None and base_host.lower() in _ALL_ALLOWED_DOWNLOAD_HOSTS:
            return frozenset({base_host.lower()})
    return frozenset()


def _resolve_allowed_download_host_suffixes(
    *,
    source_url: str | None,
    base_url: str | None,
    allowed_host_suffixes: frozenset[str] | set[str] | None,
) -> frozenset[str] | set[str]:
    if allowed_host_suffixes is not None:
        return allowed_host_suffixes
    if source_url is not None:
        return allowed_download_host_suffixes_for_source_url(source_url)
    if base_url is not None and is_supported_source_url(base_url):
        return allowed_download_host_suffixes_for_source_url(base_url)
    return frozenset()


def _is_allowed_download_host(
    host: str,
    allowed_hosts: frozenset[str] | set[str],
    allowed_host_suffixes: frozenset[str] | set[str],
) -> bool:
    return host in allowed_hosts or any(host.endswith(f".{suffix}") for suffix in allowed_host_suffixes)


def _ensure_no_control_chars(value: str) -> None:
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ProviderAppError("download URL contains control characters")


# Clash/Surge 等代理工具的 fake-ip DNS 模式会把所有域名解析到 198.18.0.0/15（RFC 2544 测试网段，
# 公网不会路由）。主机名已先通过平台下载域名白名单，因此仅额外放行这一段，其余私网/回环/链路本地
# 地址仍然拒绝。
_PROXY_FAKE_IP_NETWORK: IPv4Network = ip_network("198.18.0.0/15")  # type: ignore[assignment]


def is_public_download_address(address: IPv4Address | IPv6Address) -> bool:
    if address.is_multicast:
        return False
    return address.is_global or address in _PROXY_FAKE_IP_NETWORK


def _resolve_addresses(host: str, port: int) -> tuple[IPAddress, ...]:
    try:
        return (ip_address(host),)
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ProviderAppError("download URL host could not be resolved") from exc

    addresses: list[IPAddress] = []
    seen: set[IPAddress] = set()
    for info in infos:
        address = ip_address(info[4][0])
        if address in seen:
            continue
        seen.add(address)
        addresses.append(address)
    if not addresses:
        raise ProviderAppError("download URL host has no addresses")
    return tuple(addresses)
