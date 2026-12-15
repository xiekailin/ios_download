from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from app.api.deps import build_container
from app.domain.models import JobStatus, Platform
from app.services.repositories import DeviceRepository
from app.workers.download_job_worker import DownloadJobWorker


def _ffmpeg_has_encoders(*names: str) -> bool:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        return False
    result = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, check=False)
    return all(name in result.stdout for name in names)


def _probe_codecs(path: Path) -> tuple[str | None, str | None]:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    streams = json.loads(result.stdout).get("streams", [])
    video = next((s.get("codec_name") for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s.get("codec_name") for s in streams if s.get("codec_type") == "audio"), None)
    return video, audio


class DelegateFormatArgsMp4Tests(unittest.TestCase):
    """回归：YouTube 元数据扩展名为 webm 时，下载也必须合并为 H.264 优先的 mp4。"""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        base = Path(self.temp_dir.name)
        os.environ["XDL_ENV"] = "development"
        os.environ["XDL_DATA_DIR"] = str(base / "data")
        os.environ["XDL_DATABASE_PATH"] = str(base / "data" / "app.db")
        os.environ["XDL_ARTIFACTS_DIR"] = str(base / "data" / "artifacts")
        os.environ["XDL_BOOTSTRAP_CODE"] = "test-bootstrap"
        os.environ["XDL_LOCAL_SECRET"] = "test-local-secret"
        os.environ["XDL_WORKER_ENABLED"] = "false"
        self.container = build_container()
        self.worker = DownloadJobWorker(
            settings=self.container.settings,
            jobs=self.container.job_service._repository,
            artifacts=self.container.artifact_service._artifacts,
            selector=self.container.job_service._runner.worker._selector,
        )

    def tearDown(self) -> None:
        self.container.close()
        self.temp_dir.cleanup()

    def _format_selector(self, args: list[str]) -> str | None:
        return args[args.index("-f") + 1] if "-f" in args else None

    def test_youtube_webm_metadata_still_merges_h264_first_mp4(self) -> None:
        for strategy in ("balanced", "adaptive", "quality"):
            with self.subTest(strategy=strategy):
                self.container.settings.ytdlp_format_strategy = strategy
                args = self.worker._delegate_format_args(
                    source_url="https://www.youtube.com/shorts/t-X59xOCgbw?feature=share",
                    ext="webm",
                )
                self.assertEqual(args[args.index("--merge-output-format") + 1], "mp4")
                selector = self._format_selector(args)
                self.assertIsNotNone(selector)
                self.assertTrue(selector.startswith("bestvideo*[vcodec^=avc1]+bestaudio[ext=m4a]"))

    def test_youtube_explicit_speed_keeps_fast_single_file_selector(self) -> None:
        self.container.settings.ytdlp_format_strategy = "adaptive"
        args = self.worker._delegate_format_args(
            source_url="https://www.youtube.com/watch?v=demo",
            ext="webm",
            selected_quality="speed",
        )
        self.assertEqual(self._format_selector(args), "best[ext=mp4]/bestvideo*[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best")
        self.assertEqual(args[args.index("--merge-output-format") + 1], "mp4")

    def test_other_platform_webm_metadata_merges_into_mp4(self) -> None:
        self.container.settings.ytdlp_format_strategy = "balanced"
        args = self.worker._delegate_format_args(source_url="https://vimeo.com/123456", ext="webm")
        self.assertEqual(args[args.index("--merge-output-format") + 1], "mp4")

    def test_image_extension_is_not_forced_to_mp4(self) -> None:
        self.container.settings.ytdlp_format_strategy = "balanced"
        args = self.worker._delegate_format_args(source_url="https://vimeo.com/123456", ext="jpg")
        self.assertEqual(args, ["--merge-output-format", "jpg"])


@unittest.skipUnless(_ffmpeg_has_encoders("libx264", "libvpx-vp9", "libopus"), "需要带 libx264/libvpx-vp9/libopus 的 ffmpeg")
class EnsureShareableMp4Tests(unittest.TestCase):
    """用真实 ffmpeg 验证：非 H.264 视频转码为 H.264 mp4，兼容编码只重封装，已合规文件不动，失败保留原文件。"""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        base = Path(self.temp_dir.name)
        os.environ["XDL_ENV"] = "development"
        os.environ["XDL_DATA_DIR"] = str(base / "data")
        os.environ["XDL_DATABASE_PATH"] = str(base / "data" / "app.db")
        os.environ["XDL_ARTIFACTS_DIR"] = str(base / "data" / "artifacts")
        os.environ["XDL_BOOTSTRAP_CODE"] = "test-bootstrap"
        os.environ["XDL_LOCAL_SECRET"] = "test-local-secret"
        os.environ["XDL_WORKER_ENABLED"] = "false"
        self.container = build_container()
        self.container.settings.ffmpeg_binary = shutil.which("ffmpeg") or "ffmpeg"
        self.repository = self.container.job_service._repository
        self.worker = DownloadJobWorker(
            settings=self.container.settings,
            jobs=self.repository,
            artifacts=self.container.artifact_service._artifacts,
            selector=self.container.job_service._runner.worker._selector,
        )
        self.artifacts_dir = self.container.settings.artifacts_dir
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        device = DeviceRepository(self.container.database).create(
            name="Device",
            platform=Platform.MACOS,
            app_version="1.0",
            token_hash="shareable-mp4",
        )
        self.job = self.repository.create(
            device_id=device.id,
            source_url="https://www.youtube.com/shorts/demo",
            normalized_url="https://www.youtube.com/shorts/demo",
            selected_quality=None,
        )
        self.repository.update_status(self.job.id, status=JobStatus.DOWNLOADING, progress=80)

    def tearDown(self) -> None:
        self.container.close()
        self.temp_dir.cleanup()

    def _make_sample(self, name: str, video_args: list[str], audio_args: list[str]) -> Path:
        path = self.artifacts_dir / name
        subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=size=128x96:rate=10:duration=1",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                *video_args, *audio_args, "-shortest", "-y", str(path),
            ],
            capture_output=True,
            check=True,
        )
        return path

    def _ensure(self, path: Path) -> Path | None:
        return self.worker._ensure_shareable_mp4(
            self.job.id,
            path,
            title="Sample video",
            author_handle=None,
            provider="yt-dlp",
        )

    def test_vp9_opus_webm_is_transcoded_to_h264_aac_mp4(self) -> None:
        source = self._make_sample("sample.webm", ["-c:v", "libvpx-vp9", "-b:v", "200k"], ["-c:a", "libopus"])

        result = self._ensure(source)

        self.assertIsNotNone(result)
        self.assertEqual(result.suffix, ".mp4")
        self.assertEqual(result.stem, "Sample video")
        self.assertEqual(_probe_codecs(result), ("h264", "aac"))
        self.assertFalse(source.exists(), "原 webm 应在转换成功后删除")
        self.assertEqual(self.repository.get(self.job.id).status, JobStatus.MUXING)

    def test_h264_aac_in_mov_is_remuxed_without_transcoding(self) -> None:
        source = self._make_sample("sample.mov", ["-c:v", "libx264", "-preset", "ultrafast"], ["-c:a", "aac"])
        command = self.worker._shareable_mp4_command(source, self.artifacts_dir / "out.mp4", copy_video=True, copy_audio=True)
        self.assertIn("copy", command[command.index("-c:v") + 1])

        result = self._ensure(source)

        self.assertIsNotNone(result)
        self.assertEqual(result.suffix, ".mp4")
        self.assertEqual(_probe_codecs(result), ("h264", "aac"))

    def test_already_shareable_mp4_is_returned_untouched(self) -> None:
        source = self._make_sample("sample.mp4", ["-c:v", "libx264", "-preset", "ultrafast"], ["-c:a", "aac"])
        before = source.stat().st_mtime_ns

        result = self._ensure(source)

        self.assertEqual(result, source)
        self.assertEqual(source.stat().st_mtime_ns, before)
        self.assertEqual(self.repository.get(self.job.id).status, JobStatus.DOWNLOADING)

    def test_conversion_failure_keeps_original_file_and_records_warning(self) -> None:
        source = self._make_sample("sample.webm", ["-c:v", "libvpx-vp9", "-b:v", "200k"], ["-c:a", "libopus"])
        self.container.settings.ffmpeg_binary = str(Path(self.temp_dir.name) / "missing-ffmpeg")

        result = self._ensure(source)

        self.assertEqual(result, source)
        self.assertTrue(source.exists())
        self.assertFalse((self.artifacts_dir / f"{self.job.id}.shareable.mp4").exists())
        messages = [event.message for event in self.container.job_service.list_events(self.job.id, limit=20)]
        self.assertTrue(any("转换 MP4 失败" in message for message in messages), messages)

    def test_canceled_job_returns_none_without_converting(self) -> None:
        source = self._make_sample("sample.webm", ["-c:v", "libvpx-vp9", "-b:v", "200k"], ["-c:a", "libopus"])
        self.repository.update_status(self.job.id, status=JobStatus.CANCELED, progress=80)

        result = self._ensure(source)

        self.assertIsNone(result)
        self.assertFalse((self.artifacts_dir / f"{self.job.id}.shareable.mp4").exists())


if __name__ == "__main__":
    unittest.main()
