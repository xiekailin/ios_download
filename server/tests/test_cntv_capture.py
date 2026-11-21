from __future__ import annotations

import base64
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.core.errors import DownloadAppError
from app.services import cntv_capture
from app.services.cntv_capture import CntvCaptureDownloader, build_player_html


class _FakeRoute:
    def __init__(self) -> None:
        self.fulfilled: dict[str, object] | None = None

    def fulfill(self, **kwargs: object) -> None:
        self.fulfilled = kwargs


class _FakeLocator:
    def __init__(self, page: "_FakePage") -> None:
        self._page = page

    def evaluate(self, script: str) -> object:
        if "playbackRate" in script:
            self._page.playback_started = True
            self._page.playback_script = script
            return None
        if "currentTime" in script:
            if self._page.states:
                return self._page.states.pop(0)
            return {"currentTime": 0.0, "duration": self._page.duration, "ended": False}
        return self._page.duration


class _FakePage:
    def __init__(
        self,
        *,
        chunks: tuple[tuple[str, bytes], ...] = (
            ("video", b"video-track"),
            ("audio", b"audio-track"),
        ),
        states: list[dict[str, object]] | None = None,
        duration: float = 32.0,
    ) -> None:
        self.chunks = chunks
        self.states = states or [
            {"currentTime": duration, "duration": duration, "ended": True}
        ]
        self.duration = duration
        self.exposed: dict[str, object] = {}
        self.init_script = ""
        self.capture_url = ""
        self.route_record = _FakeRoute()
        self.goto_options: dict[str, object] = {}
        self.wait_options: dict[str, object] = {}
        self.playback_started = False
        self.playback_script = ""
        self.waited_ms: list[int] = []

    def expose_function(self, name: str, callback: object) -> None:
        self.exposed[name] = callback

    def add_init_script(self, script: str) -> None:
        self.init_script = script

    def route(self, url: str, handler: object) -> None:
        self.capture_url = url
        handler(self.route_record)

    def goto(self, _: str, **kwargs: object) -> None:
        self.goto_options = kwargs

    def wait_for_function(self, _: str, **kwargs: object) -> None:
        self.wait_options = kwargs
        callback = self.exposed["__captureMseChunk"]
        for kind, payload in self.chunks:
            callback(kind, base64.b64encode(payload).decode("ascii"))

    def locator(self, selector: str) -> _FakeLocator:
        if selector != "video":
            raise AssertionError(selector)
        return _FakeLocator(self)

    def wait_for_timeout(self, milliseconds: int) -> None:
        self.waited_ms.append(milliseconds)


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
        self.context_options: dict[str, object] = {}
        self.closed = False

    def new_context(self, **kwargs: object) -> _FakeContext:
        self.context_options = kwargs
        return self.context

    def close(self) -> None:
        self.closed = True


class _FakeChromium:
    def __init__(
        self, browser: _FakeBrowser, launch_error: Exception | None = None
    ) -> None:
        self._browser = browser
        self._launch_error = launch_error
        self.launch_options: dict[str, object] = {}

    def launch(self, **kwargs: object) -> _FakeBrowser:
        self.launch_options = kwargs
        if self._launch_error is not None:
            raise self._launch_error
        return self._browser


class _FakePlaywright:
    def __init__(self, chromium: _FakeChromium) -> None:
        self.chromium = chromium


class _FakePlaywrightManager:
    def __init__(self, playwright: _FakePlaywright) -> None:
        self._playwright = playwright
        self.exited = False

    def __enter__(self) -> _FakePlaywright:
        return self._playwright

    def __exit__(self, *_: object) -> None:
        self.exited = True


class CntvCaptureDownloaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _downloader(
        self,
        *,
        page: _FakePage | None = None,
        launch_error: Exception | None = None,
        subprocess_runner: object | None = None,
        monotonic: object | None = None,
    ) -> tuple[
        CntvCaptureDownloader, _FakeBrowser, _FakeChromium, _FakePlaywrightManager
    ]:
        fake_page = page or _FakePage()
        browser = _FakeBrowser(fake_page)
        chromium = _FakeChromium(browser, launch_error=launch_error)
        manager = _FakePlaywrightManager(_FakePlaywright(chromium))

        def successful_runner(
            command: list[str], **_: object
        ) -> subprocess.CompletedProcess[str]:
            Path(command[-1]).write_bytes(b"muxed-mp4")
            return subprocess.CompletedProcess(command, 0, "", "")

        downloader = CntvCaptureDownloader(
            ffmpeg_binary="/tools/ffmpeg",
            playwright_factory=lambda: manager,
            subprocess_runner=subprocess_runner or successful_runner,
            monotonic=monotonic,
            poll_interval_ms=1,
        )
        return downloader, browser, chromium, manager

    def assert_no_capture_temp_dirs(self) -> None:
        self.assertEqual(list(self.base.glob(".cntv-capture-*")), [])

    def test_build_player_html_maps_supported_sites_and_escapes_media_id(self) -> None:
        cctv_html = build_player_html(media_id='id"</script>', site_name="cctv")
        cntv_html = build_player_html(guid="guid-123", site_name="cntv")

        self.assertIn('t: "tvcctv"', cctv_html)
        self.assertIn('videoCenterId: "id\\"<\\/script>"', cctv_html)
        self.assertIn('t: "dslm"', cntv_html)
        self.assertIn('videoCenterId: "guid-123"', cntv_html)

    def test_download_captures_both_tracks_and_remuxes_with_ffmpeg(self) -> None:
        page = _FakePage(
            states=[
                {"currentTime": 8.0, "duration": 32.0, "ended": False},
                {"currentTime": 32.0, "duration": 32.0, "ended": True},
            ]
        )
        commands: list[list[str]] = []

        def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            commands.append(command)
            self.assertEqual(
                Path(command[command.index("-i") + 1]).read_bytes(), b"video-track"
            )
            second_input = command.index("-i", command.index("-i") + 1)
            self.assertEqual(
                Path(command[second_input + 1]).read_bytes(), b"audio-track"
            )
            Path(command[-1]).write_bytes(b"muxed-mp4")
            return subprocess.CompletedProcess(command, 0, "", "")

        downloader, browser, chromium, manager = self._downloader(
            page=page, subprocess_runner=runner
        )
        updates: list[tuple[int, str]] = []
        output_path = self.base / "result.mp4"

        result = downloader.download(
            guid="guid-123",
            site_name="cctv",
            output_path=output_path,
            duration_seconds=32,
            timeout_seconds=10,
            proxy="http://127.0.0.1:7897",
            progress_callback=lambda progress, message: updates.append(
                (progress, message)
            ),
        )

        self.assertEqual(result, output_path)
        self.assertEqual(output_path.read_bytes(), b"muxed-mp4")
        self.assertIn("MediaSource.prototype.addSourceBuffer", page.init_script)
        self.assertIn("sourceBuffer.appendBuffer", page.init_script)
        self.assertIn("__captureMseChunk", page.init_script)
        self.assertEqual(page.route_record.fulfilled["status"], 200)
        self.assertIn(
            'videoCenterId: "guid-123"', str(page.route_record.fulfilled["body"])
        )
        self.assertTrue(page.playback_started)
        self.assertIn("video.playbackRate = 16", page.playback_script)
        self.assertEqual(
            chromium.launch_options["proxy"], {"server": "http://127.0.0.1:7897"}
        )
        self.assertEqual(
            browser.context_options["viewport"], {"width": 1280, "height": 720}
        )
        self.assertTrue(browser.closed)
        self.assertTrue(manager.exited)
        self.assertTrue(any(progress == 32 for progress, _ in updates))
        self.assertTrue(any(progress == 86 for progress, _ in updates))
        self.assertEqual(
            commands[0][:-1],
            [
                "/tools/ffmpeg",
                "-y",
                "-i",
                commands[0][3],
                "-i",
                commands[0][5],
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
            ],
        )
        self.assert_no_capture_temp_dirs()

    def test_browser_launch_failure_returns_install_hint_and_cleans_up(self) -> None:
        downloader, browser, _, manager = self._downloader(
            launch_error=RuntimeError("missing executable")
        )
        output_path = self.base / "failed.mp4"

        with self.assertRaises(DownloadAppError) as raised:
            downloader.download(
                media_id="id-1", site_name="cntv", output_path=output_path
            )

        self.assertIn("浏览器组件不可用", raised.exception.user_message)
        self.assertIn("playwright install chromium", raised.exception.user_message)
        self.assertFalse(output_path.exists())
        self.assertFalse(browser.closed)
        self.assertTrue(manager.exited)
        self.assert_no_capture_temp_dirs()

    def test_lazy_import_uses_bundled_playwright_browser_directory(self) -> None:
        executable_dir = self.base / "bundled-runtime"
        browser_dir = executable_dir / "playwright-browsers"
        browser_dir.mkdir(parents=True)
        sync_api_module = types.ModuleType("playwright.sync_api")

        def expected_factory() -> None:
            return None

        sync_api_module.sync_playwright = expected_factory
        playwright_module = types.ModuleType("playwright")
        playwright_module.__path__ = []

        with (
            patch.object(
                cntv_capture.sys, "executable", str(executable_dir / "backend")
            ),
            patch.dict(
                sys.modules,
                {
                    "playwright": playwright_module,
                    "playwright.sync_api": sync_api_module,
                },
            ),
            patch.dict(os.environ),
        ):
            os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
            factory = CntvCaptureDownloader()._load_playwright_factory()

            self.assertIs(factory, expected_factory)
            self.assertEqual(
                os.environ["PLAYWRIGHT_BROWSERS_PATH"], str(browser_dir.resolve())
            )

    def test_missing_audio_track_fails_before_ffmpeg_and_cleans_up(self) -> None:
        page = _FakePage(chunks=(("video", b"video-only"),))

        def unexpected_runner(*_: object, **__: object) -> object:
            self.fail("ffmpeg should not run without both tracks")

        downloader, browser, _, _ = self._downloader(
            page=page, subprocess_runner=unexpected_runner
        )
        output_path = self.base / "missing-audio.mp4"

        with self.assertRaises(DownloadAppError) as raised:
            downloader.download(
                guid="guid-1", site_name="cctv", output_path=output_path
            )

        self.assertIn("音视频数据", raised.exception.user_message)
        self.assertTrue(browser.closed)
        self.assertFalse(output_path.exists())
        self.assert_no_capture_temp_dirs()

    def test_capture_stops_before_ffmpeg_when_track_bytes_exceed_limit(self) -> None:
        page = _FakePage(chunks=(("video", b"12345"), ("audio", b"67890")))

        def unexpected_runner(*_: object, **__: object) -> object:
            self.fail("ffmpeg should not run after the capture size limit is exceeded")

        downloader, browser, _, _ = self._downloader(
            page=page, subprocess_runner=unexpected_runner
        )
        output_path = self.base / "too-large.mp4"

        with self.assertRaises(DownloadAppError) as raised:
            downloader.download(
                guid="guid-1",
                site_name="cctv",
                output_path=output_path,
                max_bytes=8,
            )

        self.assertIn("大小限制", raised.exception.user_message)
        self.assertTrue(browser.closed)
        self.assertFalse(output_path.exists())
        self.assert_no_capture_temp_dirs()

    def test_cancel_callback_stops_before_browser_launch(self) -> None:
        downloader, browser, chromium, _ = self._downloader()

        with self.assertRaises(DownloadAppError) as raised:
            downloader.download(
                guid="guid-1",
                site_name="cctv",
                output_path=self.base / "canceled.mp4",
                cancel_callback=lambda: True,
            )

        self.assertIn("已取消", raised.exception.user_message)
        self.assertEqual(chromium.launch_options, {})
        self.assertFalse(browser.closed)
        self.assert_no_capture_temp_dirs()

    def test_capture_timeout_closes_browser_and_removes_partial_files(self) -> None:
        page = _FakePage(
            states=[{"currentTime": 1.0, "duration": 32.0, "ended": False}]
        )
        clock = iter((10.0, 12.0))
        downloader, browser, _, _ = self._downloader(
            page=page, monotonic=lambda: next(clock)
        )
        output_path = self.base / "timeout.mp4"

        with self.assertRaises(DownloadAppError) as raised:
            downloader.download(
                guid="guid-1",
                site_name="cctv",
                output_path=output_path,
                timeout_seconds=1,
            )

        self.assertIn("超时", raised.exception.user_message)
        self.assertTrue(browser.closed)
        self.assertFalse(output_path.exists())
        self.assert_no_capture_temp_dirs()

    def test_ffmpeg_failure_does_not_replace_existing_output(self) -> None:
        output_path = self.base / "existing.mp4"
        output_path.write_bytes(b"existing")

        def failing_runner(command: list[str], **_: object) -> object:
            Path(command[-1]).write_bytes(b"partial")
            raise subprocess.CalledProcessError(1, command, stderr="mux failed")

        downloader, browser, _, _ = self._downloader(subprocess_runner=failing_runner)

        with self.assertRaises(DownloadAppError) as raised:
            downloader.download(
                guid="guid-1", site_name="cntv", output_path=output_path
            )

        self.assertIn("封装音视频失败", raised.exception.user_message)
        self.assertEqual(output_path.read_bytes(), b"existing")
        self.assertTrue(browser.closed)
        self.assert_no_capture_temp_dirs()


if __name__ == "__main__":
    unittest.main()
