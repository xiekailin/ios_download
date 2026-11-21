from __future__ import annotations

import base64
from collections.abc import Callable
from contextlib import AbstractContextManager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from app.core.errors import DownloadAppError

CaptureProgressCallback = Callable[[int, str], None]
CancelCallback = Callable[[], bool]
PlaywrightFactory = Callable[[], AbstractContextManager[Any]]
SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]

_CAPTURE_URL = "https://tv.cctv.com/__local_video_capture__.html"
_SITE_NAMES = {
    "cctv": "tvcctv",
    "tvcctv": "tvcctv",
    "cntv": "dslm",
    "dslm": "dslm",
}

_MSE_CAPTURE_SCRIPT = r"""
(() => {
  const originalAddSourceBuffer = MediaSource.prototype.addSourceBuffer;
  MediaSource.prototype.addSourceBuffer = function addSourceBuffer(mimeType) {
    const sourceBuffer = originalAddSourceBuffer.call(this, mimeType);
    const originalAppendBuffer = sourceBuffer.appendBuffer;
    const kind = String(mimeType).toLowerCase().includes("video") ? "video" : "audio";

    sourceBuffer.appendBuffer = function appendBuffer(data) {
      try {
        const view = data instanceof ArrayBuffer
          ? new Uint8Array(data)
          : new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
        let binary = "";
        const blockSize = 0x8000;
        for (let offset = 0; offset < view.length; offset += blockSize) {
          binary += String.fromCharCode(...view.subarray(offset, offset + blockSize));
        }
        void window.__captureMseChunk(kind, btoa(binary));
      } catch (error) {
        console.error("CNTV MSE capture failed", error);
      }
      return originalAppendBuffer.call(this, data);
    };
    return sourceBuffer;
  };
})();
"""


def _javascript_string(value: str) -> str:
    # JSON gives us a valid JavaScript string; escaping closing tags prevents an
    # identifier from terminating the inline player script.
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def _resolve_media_id(*, media_id: str | None, guid: str | None) -> str:
    identifier = (guid or media_id or "").strip()
    if not identifier:
        raise DownloadAppError("CNTV media identifier missing", "缺少央视视频标识。")
    return identifier


def _resolve_site_name(site_name: str) -> str:
    normalized = site_name.strip().lower()
    try:
        return _SITE_NAMES[normalized]
    except KeyError as exc:
        raise DownloadAppError(
            "unsupported CNTV site name", "不支持的央视视频站点。"
        ) from exc


def build_player_html(
    *,
    site_name: str,
    media_id: str | None = None,
    guid: str | None = None,
) -> str:
    identifier = _resolve_media_id(media_id=media_id, guid=guid)
    player_site_name = _resolve_site_name(site_name)
    return f"""<!doctype html>
<html><head><meta charset="utf-8"></head>
<body style="margin:0;background:#000">
  <div id="capture_player" style="width:1280px;height:720px"></div>
  <script src="https://js.player.cntv.cn/creator/vodplayer.js"></script>
  <script>
    createVodPlayer({{
      divId: "capture_player", w: 1280, h: 720,
      t: {_javascript_string(player_site_name)},
      videoCenterId: {_javascript_string(identifier)},
      id: "null", videoId: "", url: location.href, articleId: "",
      filePath: "", sysSource: "", channelId: "", scheduleId: "",
      isLogin: "", userId: "", isDefaultPreImage: "true",
      isAutoPlay: "true", posterImg: "", isLeftBottom: "true",
      isAudio: "false", isVod4k: "false", isHttps: "true",
      wmode: "opaque", wideMode: "normal", listMode: "false",
      setupOn: "false", speedOn: "true", hasBarrage: "false",
      playerType: "vod_h5", webFullScreenOn: "false", drm: "true",
      language: "", h5: {{ p2p: false, bandwidth: 16777216 }}
    }});
  </script>
</body></html>"""


class CntvCaptureDownloader:
    def __init__(
        self,
        *,
        ffmpeg_binary: str = "ffmpeg",
        playwright_factory: PlaywrightFactory | None = None,
        subprocess_runner: SubprocessRunner | None = None,
        monotonic: Callable[[], float] | None = None,
        poll_interval_ms: int = 500,
    ) -> None:
        self._ffmpeg_binary = ffmpeg_binary
        self._playwright_factory = playwright_factory
        self._subprocess_runner = subprocess_runner or subprocess.run
        self._monotonic = monotonic or time.monotonic
        self._poll_interval_ms = max(1, poll_interval_ms)

    def download(
        self,
        *,
        site_name: str,
        output_path: Path,
        media_id: str | None = None,
        guid: str | None = None,
        duration_seconds: float | None = None,
        timeout_seconds: int = 180,
        max_bytes: int | None = None,
        proxy: str = "",
        progress_callback: CaptureProgressCallback | None = None,
        cancel_callback: CancelCallback | None = None,
    ) -> Path:
        identifier = _resolve_media_id(media_id=media_id, guid=guid)
        player_html = build_player_html(media_id=identifier, site_name=site_name)
        normalized_output = Path(output_path)
        normalized_output.parent.mkdir(parents=True, exist_ok=True)
        capture_timeout = max(1, timeout_seconds)
        self._raise_if_canceled(cancel_callback)

        with tempfile.TemporaryDirectory(
            prefix=".cntv-capture-", dir=normalized_output.parent
        ) as temp_name:
            temp_dir = Path(temp_name)
            video_path = temp_dir / "video.mp4"
            audio_path = temp_dir / "audio.mp4"
            staged_output = temp_dir / "output.mp4"
            self._capture_tracks(
                player_html=player_html,
                video_path=video_path,
                audio_path=audio_path,
                duration_seconds=duration_seconds,
                timeout_seconds=capture_timeout,
                max_bytes=max_bytes,
                proxy=proxy,
                progress_callback=progress_callback,
                cancel_callback=cancel_callback,
            )
            self._raise_if_canceled(cancel_callback)
            self._ensure_complete_tracks(video_path, audio_path)
            self._emit_progress(progress_callback, 86, "正在无损封装音视频")
            self._remux_tracks(
                video_path=video_path,
                audio_path=audio_path,
                output_path=staged_output,
                timeout_seconds=capture_timeout,
            )
            self._raise_if_canceled(cancel_callback)
            staged_output.replace(normalized_output)

        self._emit_progress(progress_callback, 100, "央视视频下载完成")
        return normalized_output

    def _capture_tracks(
        self,
        *,
        player_html: str,
        video_path: Path,
        audio_path: Path,
        duration_seconds: float | None,
        timeout_seconds: int,
        max_bytes: int | None,
        proxy: str,
        progress_callback: CaptureProgressCallback | None,
        cancel_callback: CancelCallback | None,
    ) -> None:
        factory = self._playwright_factory or self._load_playwright_factory()
        launch_options: dict[str, object] = {
            "headless": True,
            "args": [
                "--autoplay-policy=no-user-gesture-required",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
            ],
        }
        if proxy.strip():
            launch_options["proxy"] = {"server": proxy.strip()}

        write_lock = threading.Lock()
        callback_error: list[Exception] = []
        captured_bytes = 0

        def capture_chunk(kind: str, encoded: str) -> None:
            nonlocal captured_bytes
            if kind not in {"video", "audio"}:
                return
            try:
                chunk = base64.b64decode(encoded, validate=True)
                target_path = video_path if kind == "video" else audio_path
                with write_lock:
                    if (
                        max_bytes is not None
                        and captured_bytes + len(chunk) > max_bytes
                    ):
                        raise DownloadAppError(
                            "CNTV capture exceeds size limit",
                            "视频文件超过下载大小限制。",
                        )
                    captured_bytes += len(chunk)
                    with target_path.open("ab") as stream:
                        stream.write(chunk)
            except Exception as exc:
                callback_error.append(exc)

        browser: Any | None = None
        context: Any | None = None
        try:
            with factory() as playwright:
                try:
                    browser = playwright.chromium.launch(**launch_options)
                except Exception as exc:
                    raise self._browser_unavailable_error(exc) from exc

                try:
                    context = browser.new_context(
                        viewport={"width": 1280, "height": 720}
                    )
                    page = context.new_page()
                    page.expose_function("__captureMseChunk", capture_chunk)
                    page.add_init_script(_MSE_CAPTURE_SCRIPT)
                    page.route(
                        _CAPTURE_URL,
                        lambda route: route.fulfill(
                            status=200,
                            content_type="text/html; charset=utf-8",
                            body=player_html,
                        ),
                    )
                    self._emit_progress(progress_callback, 12, "正在启动官方高清播放器")
                    page.goto(
                        _CAPTURE_URL,
                        wait_until="domcontentloaded",
                        timeout=min(timeout_seconds, 60) * 1000,
                    )
                    page.wait_for_function(
                        """({ expected }) => {
                          const video = document.querySelector("video");
                          if (!video || !Number.isFinite(video.duration)) return false;
                          return !expected || Math.abs(video.duration - expected) < 5;
                        }""",
                        arg={"expected": float(duration_seconds or 0)},
                        timeout=min(timeout_seconds, 90) * 1000,
                    )
                    self._raise_callback_error(callback_error)
                    locator = page.locator("video")
                    locator.evaluate("""async video => {
                          video.muted = true;
                          video.playbackRate = 16;
                          await video.play();
                        }""")
                    deadline = self._monotonic() + timeout_seconds
                    while self._monotonic() < deadline:
                        self._raise_if_canceled(cancel_callback)
                        self._raise_callback_error(callback_error)
                        state = locator.evaluate("""video => ({
                              currentTime: video.currentTime,
                              duration: video.duration,
                              ended: video.ended
                            })""")
                        current_time = float(state.get("currentTime") or 0)
                        actual_duration = float(state.get("duration") or 0)
                        ratio = (
                            min(1.0, current_time / actual_duration)
                            if actual_duration > 0
                            else 0.0
                        )
                        self._emit_progress(
                            progress_callback,
                            15 + round(ratio * 68),
                            f"正在捕获播放器高清数据 {round(ratio * 100)}%",
                        )
                        if bool(state.get("ended")) or (
                            actual_duration > 0
                            and current_time >= actual_duration - 0.25
                        ):
                            page.wait_for_timeout(2000)
                            self._raise_callback_error(callback_error)
                            return
                        page.wait_for_timeout(self._poll_interval_ms)
                    raise DownloadAppError(
                        "CNTV player capture timed out",
                        "央视播放器捕获超时，请稍后重试。",
                    )
                finally:
                    try:
                        if context is not None:
                            context.close()
                    finally:
                        if browser is not None:
                            browser.close()
        except DownloadAppError:
            raise
        except Exception as exc:
            raise DownloadAppError(
                "CNTV player capture failed",
                "央视播放器捕获失败，请稍后重试。",
            ) from exc

    def _load_playwright_factory(self) -> PlaywrightFactory:
        if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
            bundled_browsers = (
                Path(sys.executable).resolve().parent / "playwright-browsers"
            )
            if bundled_browsers.is_dir():
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(bundled_browsers)
        try:
            from playwright.sync_api import sync_playwright
        except (ImportError, ModuleNotFoundError) as exc:
            raise self._browser_unavailable_error(exc) from exc
        return sync_playwright

    def _browser_unavailable_error(self, exc: Exception) -> DownloadAppError:
        message = str(exc).strip()
        internal_message = "Playwright Chromium is unavailable"
        if message:
            internal_message = f"{internal_message}: {message}"
        return DownloadAppError(
            internal_message,
            "浏览器组件不可用，请安装 Playwright 并执行 playwright install chromium。",
        )

    def _ensure_complete_tracks(self, video_path: Path, audio_path: Path) -> None:
        if not self._is_nonempty_file(video_path) or not self._is_nonempty_file(
            audio_path
        ):
            raise DownloadAppError(
                "CNTV capture returned incomplete tracks",
                "播放器没有返回完整的音视频数据。",
            )

    def _remux_tracks(
        self,
        *,
        video_path: Path,
        audio_path: Path,
        output_path: Path,
        timeout_seconds: int,
    ) -> None:
        command = [
            self._ffmpeg_binary,
            "-y",
            "-i",
            str(video_path),
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
        try:
            self._subprocess_runner(
                command,
                capture_output=True,
                text=True,
                check=True,
                timeout=timeout_seconds,
            )
        except FileNotFoundError as exc:
            raise DownloadAppError(
                "ffmpeg binary not found", "当前音视频封装器不可用。"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise DownloadAppError(
                "CNTV ffmpeg remux timed out", "封装音视频超时，请稍后重试。"
            ) from exc
        except subprocess.CalledProcessError as exc:
            raise DownloadAppError(
                "CNTV ffmpeg remux failed", "封装音视频失败，请稍后重试。"
            ) from exc
        if not self._is_nonempty_file(output_path):
            raise DownloadAppError(
                "CNTV ffmpeg produced no output", "封装音视频失败，请稍后重试。"
            )

    def _raise_if_canceled(self, cancel_callback: CancelCallback | None) -> None:
        if cancel_callback is not None and cancel_callback():
            raise DownloadAppError("CNTV capture canceled", "任务已取消。")

    def _raise_callback_error(self, errors: list[Exception]) -> None:
        if not errors:
            return
        error = errors[0]
        if isinstance(error, DownloadAppError):
            raise error
        raise DownloadAppError(
            "CNTV MSE chunk write failed", "保存央视音视频数据失败。"
        ) from error

    def _emit_progress(
        self,
        callback: CaptureProgressCallback | None,
        progress: int,
        message: str,
    ) -> None:
        if callback is not None:
            callback(max(0, min(progress, 100)), message)

    @staticmethod
    def _is_nonempty_file(path: Path) -> bool:
        try:
            return path.is_file() and path.stat().st_size > 0
        except OSError:
            return False
