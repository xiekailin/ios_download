from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from threading import RLock
from typing import Any, Callable

from app.core.config import Settings
from app.core.errors import AppError, ValidationAppError
from app.services.wechat_channels_cookies import WechatChannelsCookieService
from app.services.youtube_cookies import YouTubeCookieStatus


_YUANBAO_USER_INFO_URL = "https://yuanbao.tencent.com/api/getuserinfo"
_SUPPORTED_COOKIE_DOMAINS = frozenset({"yuanbao.tencent.com", "tencent.com"})
_DEVTOOLS_TIMEOUT_SECONDS = 15.0
_CONNECT_TIMEOUT_MILLISECONDS = 10_000


@dataclass(frozen=True, slots=True)
class BrowserLoginStatus:
    is_open: bool


class BrowserLoginError(AppError):
    """An actionable error raised while opening or saving Yuanbao login."""

    def __init__(self, message: str, user_message: str) -> None:
        super().__init__(
            code="browser_login_error",
            message=message,
            user_message=user_message,
            status_code=422,
        )


try:
    from playwright.sync_api import sync_playwright as _sync_playwright
except (ImportError, ModuleNotFoundError):  # pragma: no cover - exercised in packaged installs
    _sync_playwright = None

sync_playwright = _sync_playwright


class WechatChannelsBrowserLoginService:
    """Own a private headed Chromium process used for Yuanbao login.

    The browser is intentionally launched outside Playwright.  This gives the
    user a real, independent Chromium window while Playwright only connects to
    its loopback DevTools endpoint when the user asks us to save the session.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._cookies = WechatChannelsCookieService(settings)
        self._lock = RLock()
        self._process: subprocess.Popen[bytes] | None = None
        self._profile_dir: Path | None = None
        self._session_dir: Path | None = None
        self._cdp_endpoint: str | None = None

    def status(self) -> BrowserLoginStatus:
        with self._lock:
            if self._is_running_locked():
                return BrowserLoginStatus(is_open=True)
            self._cleanup_locked()
            return BrowserLoginStatus(is_open=False)

    def start(self) -> BrowserLoginStatus:
        with self._lock:
            if self._is_running_locked():
                return BrowserLoginStatus(is_open=True)
            self._cleanup_locked()

            profile_dir: Path | None = None
            session_dir: Path | None = None
            process: subprocess.Popen[bytes] | None = None
            try:
                executable = self._playwright_executable()
                profile_dir, session_dir = self._new_private_directories()
                command = [
                    executable,
                    "--remote-debugging-address=127.0.0.1",
                    "--remote-debugging-port=0",
                    f"--user-data-dir={profile_dir}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "https://yuanbao.tencent.com/",
                ]
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                endpoint = self._wait_for_devtools_endpoint(process, profile_dir)
                self._process = process
                self._profile_dir = profile_dir
                self._session_dir = session_dir
                self._cdp_endpoint = endpoint
                return BrowserLoginStatus(is_open=True)
            except AppError:
                self._terminate_process(process)
                self._remove_directory(profile_dir)
                self._remove_directory(session_dir)
                raise
            except OSError as exc:
                self._terminate_process(process)
                self._remove_directory(profile_dir)
                self._remove_directory(session_dir)
                raise BrowserLoginError(
                    "failed to start Chromium",
                    "无法打开元宝登录浏览器，请稍后重试。",
                ) from exc
            except Exception as exc:
                self._terminate_process(process)
                self._remove_directory(profile_dir)
                self._remove_directory(session_dir)
                raise BrowserLoginError(
                    "failed to start Yuanbao browser",
                    "元宝登录浏览器启动失败，请稍后重试。",
                ) from exc

    def save(self) -> YouTubeCookieStatus:
        with self._lock:
            if not self._is_running_locked() or not self._cdp_endpoint:
                self._cleanup_locked()
                raise ValidationAppError(
                    "yuanbao browser login is not open",
                    "请先点击“打开浏览器登录”，完成腾讯元宝登录后再保存。",
                )
            endpoint = self._cdp_endpoint

        saved = False
        try:
            factory = self._playwright_factory()
            with factory() as playwright:
                try:
                    browser = playwright.chromium.connect_over_cdp(
                        endpoint,
                        timeout=_CONNECT_TIMEOUT_MILLISECONDS,
                    )
                except Exception as exc:
                    raise BrowserLoginError(
                        "failed to connect to Yuanbao browser",
                        "无法连接元宝登录浏览器，请重新打开登录窗口。",
                    ) from exc

                contexts = list(browser.contexts)
                if not contexts:
                    raise BrowserLoginError(
                        "Yuanbao browser has no context",
                        "登录浏览器页面已关闭，请重新打开登录窗口。",
                    )
                context = contexts[0]
                try:
                    response = context.request.get(
                        _YUANBAO_USER_INFO_URL,
                        headers={
                            "Accept": "application/json",
                            "Referer": "https://yuanbao.tencent.com/",
                        },
                        timeout=_CONNECT_TIMEOUT_MILLISECONDS,
                    )
                except Exception as exc:
                    raise BrowserLoginError(
                        "failed to verify Yuanbao login",
                        "无法验证腾讯元宝登录状态，请保持登录窗口打开后重试。",
                    ) from exc

                response_status = int(getattr(response, "status", 0) or 0)
                if response_status == 401:
                    raise ValidationAppError(
                        "Yuanbao getuserinfo returned 401",
                        "请先在浏览器窗口登录腾讯元宝，再点击“保存登录状态”。",
                    )
                if response_status != 200:
                    raise BrowserLoginError(
                        f"Yuanbao getuserinfo returned HTTP {response_status}",
                        "腾讯元宝登录状态验证失败，请重新登录后重试。",
                    )

                content = self._netscape_cookie_bytes(context.cookies())
                status = self._cookies.save(content)
                saved = True
                return status
        finally:
            # Keep an anonymous or temporarily unverifiable session open so
            # the user can finish logging in and press Save again.
            if saved:
                self.close()

    def close(self) -> None:
        with self._lock:
            self._cleanup_locked()

    def _is_running_locked(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None and bool(self._cdp_endpoint)

    def _cleanup_locked(self) -> None:
        process = self._process
        profile_dir = self._profile_dir
        session_dir = self._session_dir
        self._process = None
        self._profile_dir = None
        self._session_dir = None
        self._cdp_endpoint = None
        self._terminate_process(process)
        self._remove_directory(profile_dir)
        self._remove_directory(session_dir)

    def _new_private_directories(self) -> tuple[Path, Path]:
        profile_parent = Path(self._settings.browser_profile_parent)
        session_parent = Path(self._settings.browser_session_parent)
        for parent in (profile_parent, session_parent):
            parent.mkdir(parents=True, exist_ok=True)
            os.chmod(parent, 0o700)
        profile_dir = Path(tempfile.mkdtemp(prefix="yuanbao-profile-", dir=profile_parent))
        session_dir = Path(tempfile.mkdtemp(prefix="yuanbao-session-", dir=session_parent))
        os.chmod(profile_dir, 0o700)
        os.chmod(session_dir, 0o700)
        return profile_dir, session_dir

    def _playwright_factory(self) -> Callable[[], Any]:
        self._configure_bundled_browsers()
        factory = sync_playwright
        if factory is None:
            try:
                from playwright.sync_api import sync_playwright as factory
            except (ImportError, ModuleNotFoundError) as exc:
                raise BrowserLoginError(
                    "Playwright is not installed",
                    "浏览器组件不可用，请安装 Playwright 并执行 playwright install chromium。",
                ) from exc
        return factory

    def _playwright_executable(self) -> str:
        factory = self._playwright_factory()
        try:
            with factory() as playwright:
                executable = str(playwright.chromium.executable_path)
        except BrowserLoginError:
            raise
        except Exception as exc:
            raise BrowserLoginError(
                "Playwright Chromium executable is unavailable",
                "浏览器组件不可用，请安装 Playwright 并执行 playwright install chromium。",
            ) from exc
        if not executable:
            raise BrowserLoginError(
                "Playwright Chromium executable path is empty",
                "浏览器组件不可用，请安装 Playwright 并执行 playwright install chromium。",
            )
        return executable

    def _configure_bundled_browsers(self) -> None:
        if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
            return
        bundled_browsers = Path(sys.executable).resolve().parent / "playwright-browsers"
        if bundled_browsers.is_dir():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(bundled_browsers)

    def _wait_for_devtools_endpoint(self, process: subprocess.Popen[bytes], profile_dir: Path) -> str:
        port_file = profile_dir / "DevToolsActivePort"
        deadline = time.monotonic() + _DEVTOOLS_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise BrowserLoginError(
                    "Chromium exited before opening DevTools",
                    "浏览器窗口已退出，无法完成元宝登录，请重试。",
                )
            if port_file.exists():
                try:
                    lines = port_file.read_text(encoding="utf-8").splitlines()
                except OSError as exc:
                    raise BrowserLoginError(
                        "cannot read DevToolsActivePort",
                        "浏览器调试端口文件异常，请重试。",
                    ) from exc
                if not lines or not lines[0].strip():
                    time.sleep(0.05)
                    continue
                try:
                    port = int(lines[0].strip())
                except ValueError as exc:
                    raise BrowserLoginError(
                        "invalid DevToolsActivePort",
                        "浏览器调试端口文件异常，请重试。",
                    ) from exc
                if not 1 <= port <= 65535:
                    raise BrowserLoginError(
                        "DevToolsActivePort is out of range",
                        "浏览器调试端口文件异常，请重试。",
                    )
                return f"http://127.0.0.1:{port}"
            time.sleep(0.05)
        raise BrowserLoginError(
            "DevToolsActivePort was not created",
            "浏览器启动超时或调试端口文件异常，请重试。",
        )

    @staticmethod
    def _netscape_cookie_bytes(cookies: list[dict[str, Any]]) -> bytes:
        lines = ["# Netscape HTTP Cookie File", "# Generated locally by XDownloader", ""]
        for cookie in cookies:
            domain = str(cookie.get("domain") or "").strip().lower()
            if domain.lstrip(".") not in _SUPPORTED_COOKIE_DOMAINS:
                continue
            path = str(cookie.get("path") or "/")
            if not path.startswith("/"):
                path = "/"
            name = str(cookie.get("name") or "")
            value = str(cookie.get("value") or "")
            if not name or any(char in "\t\r\n" for char in (*domain, *path, *name, *value)):
                continue
            try:
                expires_value = float(cookie.get("expires") or 0)
                expires = 0 if not math.isfinite(expires_value) or expires_value < 1 else int(expires_value)
            except (TypeError, ValueError, OverflowError):
                expires = 0
            include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
            secure = "TRUE" if bool(cookie.get("secure")) else "FALSE"
            prefix = "#HttpOnly_" if bool(cookie.get("httpOnly")) else ""
            lines.append(
                f"{prefix}{domain}\t{include_subdomains}\t{path}\t{secure}\t{expires}\t{name}\t{value}"
            )
        if len(lines) == 3:
            raise ValidationAppError(
                "Yuanbao browser returned no supported cookies",
                "未找到腾讯元宝登录 Cookie，请确认已完成登录后重试。",
            )
        lines.append("")
        return "\n".join(lines).encode("utf-8")

    @staticmethod
    def _terminate_process(process: subprocess.Popen[bytes] | None) -> None:
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass

    @staticmethod
    def _remove_directory(path: Path | None) -> None:
        if path is not None:
            shutil.rmtree(path, ignore_errors=True)
