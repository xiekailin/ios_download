from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.deps import build_container
from app.domain.models import JobStatus, JobType
from app.main import app

_OLD_ENOUGH = time.time() - 3600


def _has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


class LibraryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        base = Path(self.temp_dir.name)
        os.environ["XDL_ENV"] = "development"
        os.environ["XDL_DATA_DIR"] = str(base / "data")
        os.environ["XDL_DATABASE_PATH"] = str(base / "data" / "app.db")
        os.environ["XDL_ARTIFACTS_DIR"] = str(base / "artifacts")
        os.environ["XDL_BOOTSTRAP_CODE"] = "test-bootstrap"
        os.environ["XDL_LOCAL_SECRET"] = "test-local-secret"
        os.environ["XDL_WORKER_ENABLED"] = "false"
        self.container = build_container()
        if shutil.which("ffmpeg"):
            self.container.settings.ffmpeg_binary = shutil.which("ffmpeg")
        app.state.container = self.container
        self.client = TestClient(app)
        self.local_headers = {"X-XDownloader-Local-Secret": "test-local-secret"}
        self.jobs = self.container.job_service._repository
        self.artifacts = self.container.artifact_service._artifacts
        self.videos_dir = self.container.settings.artifacts_dir / "Videos"
        self.videos_dir.mkdir(parents=True, exist_ok=True)
        self.sync = self.container.job_service._library_sync
        self.assertIsNotNone(self.sync)

    def tearDown(self) -> None:
        self.container.close()
        self.temp_dir.cleanup()

    def register(self, platform: str = "macos") -> tuple[str, dict[str, str]]:
        response = self.client.post(
            "/api/v1/devices/register",
            headers=self.local_headers,
            json={"device_name": "Mac", "platform": platform, "app_version": "0.1.0"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        return data["device_id"], {**self.local_headers, "Authorization": f"Bearer {data['access_token']}"}

    def list_jobs(self, headers: dict[str, str]) -> list[dict]:
        response = self.client.get("/api/v1/jobs", headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.json()["data"]["items"]

    def make_completed_job(self, device_id: str, file_path: Path, *, create_file: bool = True) -> str:
        job = self.jobs.create(
            device_id=device_id,
            source_url=f"https://x.com/demo/status/{file_path.stem}",
            normalized_url=f"https://x.com/demo/status/{file_path.stem}",
            selected_quality=None,
        )
        if create_file:
            file_path.write_bytes(b"video")
        artifact = self.artifacts.create(
            job_id=job.id,
            file_name=file_path.name,
            mime_type="video/mp4",
            storage_path=str(file_path),
            file_size=5,
        )
        self.jobs.update_status(job.id, status=JobStatus.COMPLETED, progress=100, artifact_id=artifact.id)
        return job.id


class DeviceReRegistrationTests(LibraryTestCase):
    def test_new_mac_registration_adopts_previous_mac_records(self) -> None:
        old_device_id, old_headers = self.register()
        job_id = self.make_completed_job(old_device_id, self.videos_dir / "kept.mp4")
        self.assertEqual([job["id"] for job in self.list_jobs(old_headers)], [job_id])

        _, new_headers = self.register()

        self.assertEqual([job["id"] for job in self.list_jobs(new_headers)], [job_id])
        self.assertEqual(self.list_jobs(old_headers), [])

    def test_ios_registration_does_not_take_mac_records(self) -> None:
        mac_device_id, mac_headers = self.register()
        job_id = self.make_completed_job(mac_device_id, self.videos_dir / "mac.mp4")

        _, ios_headers = self.register(platform="ios")

        self.assertEqual(self.list_jobs(ios_headers), [])
        self.assertEqual([job["id"] for job in self.list_jobs(mac_headers)], [job_id])

    def test_cloud_mode_registration_does_not_adopt_records(self) -> None:
        old_device_id, old_headers = self.register()
        job_id = self.make_completed_job(old_device_id, self.videos_dir / "cloud.mp4")
        self.container.settings.cloud_mode = True
        try:
            response = self.client.post(
                "/api/v1/devices/register",
                headers=self.local_headers,
                json={"device_name": "Mac", "platform": "macos", "app_version": "0.1.0", "bootstrap_code": "test-bootstrap"},
            )
            self.assertEqual(response.status_code, 200)
        finally:
            self.container.settings.cloud_mode = False
        self.assertEqual(self.jobs.get(job_id).device_id, old_device_id)


class LibrarySyncTests(LibraryTestCase):
    def test_completed_record_whose_file_was_deleted_is_removed(self) -> None:
        device_id, headers = self.register()
        kept_id = self.make_completed_job(device_id, self.videos_dir / "kept.mp4")
        gone_id = self.make_completed_job(device_id, self.videos_dir / "gone.mp4", create_file=False)
        thumbnails = self.container.settings.artifacts_dir / "Thumbnails"
        thumbnails.mkdir(parents=True, exist_ok=True)
        stale_thumbnail = thumbnails / f"{gone_id}.thumbnail.jpg"
        stale_thumbnail.write_bytes(b"jpg")
        gone_artifact = self.artifacts.list_for_job(gone_id)[0]
        self.artifacts.delete(gone_artifact.id)
        self.artifacts.create(
            job_id=gone_id,
            file_name=gone_artifact.file_name,
            mime_type=gone_artifact.mime_type,
            storage_path=gone_artifact.storage_path,
            file_size=gone_artifact.file_size,
            thumbnail_path=str(stale_thumbnail),
        )

        ids = [job["id"] for job in self.list_jobs(headers)]

        self.assertEqual(ids, [kept_id])
        self.assertIsNone(self.jobs.get(gone_id))
        self.assertEqual(self.artifacts.list_for_job(gone_id), [])
        self.assertFalse(stale_thumbnail.exists())

    def test_records_without_files_and_active_jobs_are_kept(self) -> None:
        device_id, headers = self.register()
        failed = self.jobs.create(device_id=device_id, source_url="https://x.com/a/status/1", normalized_url="https://x.com/a/status/1", selected_quality=None)
        self.jobs.update_status(failed.id, status=JobStatus.FAILED, progress=0)
        active = self.jobs.create(device_id=device_id, source_url="https://x.com/a/status/2", normalized_url="https://x.com/a/status/2", selected_quality=None)
        self.jobs.update_status(active.id, status=JobStatus.DOWNLOADING, progress=50)

        ids = {job["id"] for job in self.list_jobs(headers)}

        self.assertEqual(ids, {failed.id, active.id})

    @unittest.skipUnless(_has_ffmpeg(), "需要 ffmpeg/ffprobe")
    def test_untracked_video_file_is_imported_once_with_metadata_and_thumbnail(self) -> None:
        _, headers = self.register()
        video = self.videos_dir / "手动放进来的视频.mp4"
        subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-y", str(video),
            ],
            check=True,
        )
        os.utime(video, (_OLD_ENOUGH, _OLD_ENOUGH))

        items = self.list_jobs(headers)

        self.assertEqual(len(items), 1)
        job = items[0]
        self.assertEqual(job["status"], JobStatus.COMPLETED.value)
        self.assertEqual(job["job_type"], JobType.DOWNLOAD.value)
        self.assertEqual(job["media_title"], "手动放进来的视频")
        self.assertIsNotNone(job["artifact_id"])
        artifact = self.artifacts.get(job["artifact_id"])
        self.assertEqual(Path(artifact.storage_path), video.resolve())
        self.assertEqual(artifact.video_codec, "h264")
        self.assertEqual((artifact.width, artifact.height), (160, 90))
        self.assertIsNotNone(artifact.thumbnail_path)
        self.assertTrue(Path(artifact.thumbnail_path).is_file())

        self.sync._last_sync_at = None
        self.assertEqual(len(self.list_jobs(headers)), 1, "再次同步不应重复导入")

    def test_untracked_audio_file_is_imported_as_audio_download(self) -> None:
        _, headers = self.register()
        audio_dir = self.container.settings.artifacts_dir / "Audio"
        audio_dir.mkdir(parents=True, exist_ok=True)
        audio = audio_dir / "播客.mp3"
        audio.write_bytes(b"ID3 not really audio")
        os.utime(audio, (_OLD_ENOUGH, _OLD_ENOUGH))

        items = self.list_jobs(headers)

        self.assertEqual([(job["job_type"], job["media_title"]) for job in items], [(JobType.AUDIO_DOWNLOAD.value, "播客")])

    def test_skips_recent_hidden_and_unsupported_files(self) -> None:
        _, headers = self.register()
        (self.videos_dir / "just-saved.mp4").write_bytes(b"fresh")
        hidden = self.videos_dir / ".DS_Store"
        hidden.write_bytes(b"x")
        note = self.videos_dir / "notes.txt"
        note.write_bytes(b"x")
        partial = self.videos_dir / "clip.mp4.part"
        partial.write_bytes(b"x")
        for path in (hidden, note, partial):
            os.utime(path, (_OLD_ENOUGH, _OLD_ENOUGH))

        self.assertEqual(self.list_jobs(headers), [])

    def test_does_not_import_while_a_job_is_in_progress(self) -> None:
        device_id, headers = self.register()
        active = self.jobs.create(device_id=device_id, source_url="https://x.com/a/status/3", normalized_url="https://x.com/a/status/3", selected_quality=None)
        self.jobs.update_status(active.id, status=JobStatus.STORING, progress=90)
        saving = self.videos_dir / "being-saved.mp4"
        saving.write_bytes(b"video")
        os.utime(saving, (_OLD_ENOUGH, _OLD_ENOUGH))

        ids = [job["id"] for job in self.list_jobs(headers)]

        self.assertEqual(ids, [active.id])

    def test_sync_is_throttled_between_list_calls(self) -> None:
        _, headers = self.register()
        self.assertEqual(self.list_jobs(headers), [])
        late = self.videos_dir / "late.mp3"
        late.write_bytes(b"x")
        os.utime(late, (_OLD_ENOUGH, _OLD_ENOUGH))
        late.rename(self.videos_dir / "late.mp4")

        self.assertEqual(self.list_jobs(headers), [], "节流窗口内不应重复扫描")
        self.sync._last_sync_at = None
        self.assertEqual(len(self.list_jobs(headers)), 1)


if __name__ == "__main__":
    unittest.main()
