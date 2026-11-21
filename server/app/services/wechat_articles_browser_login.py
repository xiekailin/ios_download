from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import tempfile
from threading import RLock
from urllib.parse import parse_qs, urlparse

from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.services.wechat_articles import WechatOfficialSession
from app.services.wechat_channels_browser_login import (
    BrowserLoginError,
    WechatChannelsBrowserLoginService,
)


@dataclass(frozen=True, slots=True)
class OfficialAccountLoginStatus:
    is_open: bool
    is_configured: bool


class WechatArticlesBrowserLoginService:
    """Headed Chromium login for mp.weixin.qq.com, scoped to this Mac."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._session = WechatOfficialSession(settings)
        self._runtime = WechatChannelsBrowserLoginService(settings)
        self._lock = RLock()
        self._process: subprocess.Popen[bytes] | None = None
        self._profile_dir: Path | None = None
        self._cdp_endpoint: str | None = None

    def status(self) -> OfficialAccountLoginStatus:
        with self._lock:
            if self._process is not None and self._process.poll() is None and self._cdp_endpoint:
                return OfficialAccountLoginStatus(True, self._session.configured())
            self._cleanup_locked()
            return OfficialAccountLoginStatus(False, self._session.configured())

    def start(self) -> OfficialAccountLoginStatus:
        with self._lock:
            if self._process is not None and self._process.poll() is None and self._cdp_endpoint:
                return self.status()
            self._cleanup_locked()
            parent = self._settings.browser_profile_parent
            parent.mkdir(parents=True, exist_ok=True)
            os.chmod(parent, 0o700)
            profile = Path(tempfile.mkdtemp(prefix="wechat-official-profile-", dir=parent))
            os.chmod(profile, 0o700)
            process: subprocess.Popen[bytes] | None = None
            try:
                process = subprocess.Popen(
                    [
                        self._runtime._playwright_executable(),
                        "--remote-debugging-address=127.0.0.1",
                        "--remote-debugging-port=0",
                        f"--user-data-dir={profile}",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "https://mp.weixin.qq.com/",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                endpoint = self._runtime._wait_for_devtools_endpoint(process, profile)
                self._process = process
                self._profile_dir = profile
                self._cdp_endpoint = endpoint
                return OfficialAccountLoginStatus(True, self._session.configured())
            except Exception:
                self._runtime._terminate_process(process)
                self._runtime._remove_directory(profile)
                raise

    def save(self) -> OfficialAccountLoginStatus:
        with self._lock:
            if self._process is None or self._process.poll() is not None or not self._cdp_endpoint:
                self._cleanup_locked()
                raise ValidationAppError("wechat official browser is not open", "请先打开浏览器并扫码登录公众号后台。")
            endpoint = self._cdp_endpoint
        saved = False
        factory = self._runtime._playwright_factory()
        try:
            with factory() as playwright:
                try:
                    browser = playwright.chromium.connect_over_cdp(endpoint, timeout=10_000)
                except Exception as exc:
                    raise BrowserLoginError("failed to connect to official account browser", "无法连接公众号登录窗口，请重新打开后再试。") from exc
                contexts = list(browser.contexts)
                if not contexts:
                    raise ValidationAppError("official account browser has no context", "公众号登录窗口已关闭，请重新打开。")
                context = contexts[0]
                token = ""
                for page in context.pages:
                    values = parse_qs(urlparse(page.url).query).get("token") or []
                    if values and values[0].strip():
                        token = values[0].strip()
                        break
                if not token:
                    raise ValidationAppError("wechat official token missing", "尚未完成公众号后台登录，请扫码并确认登录后再保存。")
                cookies = {
                    str(item.get("name")): str(item.get("value"))
                    for item in context.cookies()
                    if str(item.get("domain") or "").lstrip(".").endswith("weixin.qq.com")
                    and item.get("name") and item.get("value")
                }
                self._session.save(token=token, cookies=cookies)
                saved = True
                return OfficialAccountLoginStatus(False, True)
        finally:
            if saved:
                self.close()

    def close(self) -> None:
        with self._lock:
            self._cleanup_locked()

    def delete_session(self) -> OfficialAccountLoginStatus:
        self.close()
        try:
            self._settings.wechat_articles_session_file.unlink()
        except FileNotFoundError:
            pass
        return OfficialAccountLoginStatus(False, False)

    def _cleanup_locked(self) -> None:
        process = self._process
        profile = self._profile_dir
        self._process = None
        self._profile_dir = None
        self._cdp_endpoint = None
        self._runtime._terminate_process(process)
        self._runtime._remove_directory(profile)
