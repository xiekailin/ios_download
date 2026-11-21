from __future__ import annotations

from datetime import UTC, datetime
from typing import Iterable

from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.services.youtube_cookies import PlatformCookieService, YouTubeCookieStatus


_SUPPORTED_DOMAINS = frozenset({"yuanbao.tencent.com", "tencent.com"})


class WechatChannelsCookieService(PlatformCookieService):
    """Validate and persist the Yuanbao Netscape cookie export.

    The file is deliberately kept in Netscape form so it can be passed to
    clients that understand the format.  We only accept the two Tencent
    domains used by Yuanbao and reject a file whose supported cookies have all
    expired.
    """

    def __init__(self, settings: Settings) -> None:
        super().__init__(
            path=settings.wechat_channels_cookies_file,
            max_bytes=settings.wechat_channels_cookies_max_bytes,
            supported_domains=tuple(sorted(_SUPPORTED_DOMAINS)),
            invalid_message="请选择元宝（yuanbao.tencent.com）的 Cookie Netscape cookies.txt 文件。",
        )

    def _status_unlocked(self) -> YouTubeCookieStatus:
        status = super()._status_unlocked()
        if not status.is_configured:
            return status
        try:
            content = self._path.read_bytes()
        except OSError:
            return YouTubeCookieStatus(is_configured=False, file_size=None, updated_at=None)
        if not self._has_live_cookie(content):
            return YouTubeCookieStatus(
                is_configured=False,
                file_size=status.file_size,
                updated_at=status.updated_at,
            )
        return status

    def save(self, content: bytes) -> YouTubeCookieStatus:
        self._validate(content)
        return super().save(content)

    def load_cookies(self) -> list[tuple[str, str, str, str]]:
        """Return ``(domain, path, name, value)`` tuples for HTTP clients."""
        with self._lock:
            try:
                content = self._path.read_bytes()
            except FileNotFoundError as exc:
                raise ValidationAppError(
                    "wechat channels cookies are missing",
                    "请先在 macOS 后端上传有效的元宝 cookies.txt。",
                ) from exc
            self._validate(content)
            return list(self._iter_cookies(content))

    def validation_message(self) -> str:
        with self._lock:
            try:
                content = self._path.read_bytes()
            except FileNotFoundError:
                return "请先在 macOS 后端上传有效的元宝 cookies.txt。"
            if not self._has_live_cookie(content):
                return "元宝 Cookie 已过期，请重新上传 cookies.txt。"
            return ""

    def _validate(self, content: bytes) -> None:
        # Keep the generic size/UTF-8/Netscape checks, then enforce a live
        # supported cookie.  The generic service intentionally permits
        # session/expiry=0 cookies; Yuanbao exports commonly use those.
        super()._validate(content)
        if not self._has_live_cookie(content):
            raise ValidationAppError(
                "wechat channels cookies are expired",
                "元宝 Cookie 已过期，请重新上传 cookies.txt。",
            )

    def _is_supported_cookie_domain(self, domain: str) -> bool:
        normalized = domain.strip().lower().lstrip(".")
        return normalized in _SUPPORTED_DOMAINS

    def _iter_cookies(self, content: bytes) -> Iterable[tuple[str, str, str, str]]:
        text = content.decode("utf-8-sig")
        now = int(datetime.now(tz=UTC).timestamp())
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if line.startswith("#HttpOnly_"):
                line = line.removeprefix("#HttpOnly_")
            elif not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7 or not self._is_supported_cookie_domain(parts[0]):
                continue
            try:
                expires = int(parts[4])
            except ValueError:
                continue
            if expires != 0 and expires <= now:
                continue
            yield parts[0], parts[2] or "/", parts[5], parts[6]

    def _has_live_cookie(self, content: bytes) -> bool:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            return False
        now = int(datetime.now(tz=UTC).timestamp())
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if line.startswith("#HttpOnly_"):
                line = line.removeprefix("#HttpOnly_")
            elif not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7 or not self._is_supported_cookie_domain(parts[0]):
                continue
            try:
                expires = int(parts[4])
            except ValueError:
                continue
            if expires == 0 or expires > now:
                return True
        return False
