from __future__ import annotations

from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.services.wechat_channels_browser_login import (
    BrowserLoginStatus,
    WechatChannelsBrowserLoginService,
)


class _FakeProcess:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.terminate_calls = 0
        self.kill_calls = 0

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminate_calls += 1
        self.returncode = 0

    def kill(self) -> None:
        self.kill_calls += 1
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return self.returncode or 0


class _FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status


class _FakeRequest:
    def __init__(self, response: _FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, object]]] = []

    def get(self, url: str, **kwargs: object) -> _FakeResponse:
        self.calls.append((url, kwargs))
        return self.response


class _FakeContext:
    def __init__(self, response: _FakeResponse, cookies: list[dict[str, object]]) -> None:
        self.request = _FakeRequest(response)
        self._cookies = cookies

    def cookies(self) -> list[dict[str, object]]:
        return self._cookies


class _FakeBrowser:
    def __init__(self, context: _FakeContext) -> None:
        self.contexts = [context]
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


class _FakeChromium:
    executable_path = "/Applications/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"

    def __init__(self, browser: _FakeBrowser | None = None) -> None:
        self.browser = browser
        self.connect_calls: list[tuple[str, dict[str, object]]] = []

    def connect_over_cdp(self, endpoint: str, **kwargs: object) -> _FakeBrowser:
        self.connect_calls.append((endpoint, kwargs))
        assert self.browser is not None
        return self.browser


class _FakePlaywright:
    def __init__(self, chromium: _FakeChromium) -> None:
        self.chromium = chromium

    def __enter__(self) -> _FakePlaywright:
        return self

    def __exit__(self, *_: object) -> None:
        return None


class WechatChannelsBrowserLoginServiceTests(unittest.TestCase):
    def _settings(self, directory: str) -> Settings:
        base = Path(directory)
        return Settings(
            wechat_channels_cookies_file=base / "cookies.txt",
            browser_profile_parent=base / "profiles",
            browser_session_parent=base / "sessions",
        )

    def test_start_is_idempotent_and_uses_loopback_cdp(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = self._settings(directory)
            process = _FakeProcess()
            service = WechatChannelsBrowserLoginService(settings)
            executable = _FakeChromium.executable_path
            with patch(
                "app.services.wechat_channels_browser_login.subprocess.Popen",
                return_value=process,
            ) as popen, patch.object(
                service,
                "_playwright_executable",
                return_value=executable,
            ):
                with patch.object(service, "_wait_for_devtools_endpoint", return_value="http://127.0.0.1:43123"):
                    first = service.start()
                    second = service.start()

            self.assertEqual(first, BrowserLoginStatus(is_open=True))
            self.assertEqual(second, BrowserLoginStatus(is_open=True))
            popen.assert_called_once()
            command = popen.call_args.args[0]
            self.assertEqual(command[0], executable)
            self.assertIn("--remote-debugging-port=0", command)
            self.assertIn("--remote-debugging-address=127.0.0.1", command)
            self.assertFalse(any(argument.startswith("--headless") for argument in command))
            self.assertTrue(any(argument.startswith("--user-data-dir=") for argument in command))
            self.assertEqual(service.status(), BrowserLoginStatus(is_open=True))
            service.close()

    def test_save_rejects_anonymous_yuanbao_but_keeps_browser_open_for_retry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = self._settings(directory)
            process = _FakeProcess()
            browser = _FakeBrowser(_FakeContext(_FakeResponse(401), []))
            chromium = _FakeChromium(browser)
            service = WechatChannelsBrowserLoginService(settings)
            service._process = process
            service._cdp_endpoint = "http://127.0.0.1:43123"
            with patch(
                "app.services.wechat_channels_browser_login.sync_playwright",
                return_value=_FakePlaywright(chromium),
            ):
                with self.assertRaisesRegex(ValidationAppError, "登录腾讯元宝"):
                    service.save()

            self.assertEqual(browser.close_calls, 0)
            self.assertEqual(process.terminate_calls, 0)
            self.assertTrue(service.status().is_open)
            service.close()
            self.assertGreaterEqual(process.terminate_calls, 1)
            self.assertFalse(service.status().is_open)

    def test_save_filters_cookies_and_persists_secure_netscape_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = self._settings(directory)
            process = _FakeProcess()
            cookies = [
                {
                    "domain": ".yuanbao.tencent.com",
                    "path": "/",
                    "name": "session",
                    "value": "secret-value",
                    "expires": -1,
                    "secure": True,
                    "httpOnly": True,
                },
                {
                    "domain": ".tencent.com",
                    "path": "/api",
                    "name": "parent",
                    "value": "parent-value",
                    "expires": 4102444800,
                    "secure": False,
                    "httpOnly": False,
                },
                {
                    "domain": "evil.example",
                    "path": "/",
                    "name": "ignore",
                    "value": "must-not-save",
                    "expires": 4102444800,
                },
            ]
            browser = _FakeBrowser(_FakeContext(_FakeResponse(200), cookies))
            chromium = _FakeChromium(browser)
            service = WechatChannelsBrowserLoginService(settings)
            service._process = process
            service._cdp_endpoint = "http://127.0.0.1:43123"
            with patch(
                "app.services.wechat_channels_browser_login.sync_playwright",
                return_value=_FakePlaywright(chromium),
            ):
                status = service.save()

            self.assertTrue(status.is_configured)
            self.assertEqual(settings.wechat_channels_cookies_file.stat().st_mode & 0o777, 0o600)
            text = settings.wechat_channels_cookies_file.read_text(encoding="utf-8")
            self.assertIn("#HttpOnly_.yuanbao.tencent.com", text)
            self.assertIn(".tencent.com\tTRUE\t/api", text)
            self.assertNotIn("evil.example", text)
            self.assertNotIn("must-not-save", text)
            self.assertFalse(service.status().is_open)

    def test_browser_profile_and_session_defaults_follow_data_dir(self) -> None:
        old_data_dir = os.environ.get("XDL_DATA_DIR")
        try:
            with tempfile.TemporaryDirectory() as directory:
                os.environ["XDL_DATA_DIR"] = directory
                settings = Settings.from_env()
                self.assertEqual(settings.browser_profile_parent, Path(directory) / "wechat_channels" / "browser-profiles")
                self.assertEqual(settings.browser_session_parent, Path(directory) / "wechat_channels" / "browser-sessions")
        finally:
            if old_data_dir is None:
                os.environ.pop("XDL_DATA_DIR", None)
            else:
                os.environ["XDL_DATA_DIR"] = old_data_dir


if __name__ == "__main__":
    unittest.main()
