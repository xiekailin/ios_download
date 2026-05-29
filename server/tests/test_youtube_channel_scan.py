from __future__ import annotations

import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.api.deps import build_container
from app.domain.models import JobStatus, JobType
from app.main import app


class YouTubeChannelScanTests(unittest.TestCase):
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
        os.environ["XDL_REGISTER_RATE_LIMIT"] = "5"
        os.environ["XDL_REGISTER_WINDOW_SECONDS"] = "300"

        self.container = build_container()
        app.state.container = self.container
        self.client = TestClient(app)
        self.local_headers = {"X-XDownloader-Local-Secret": "test-local-secret"}

    def tearDown(self) -> None:
        self.container.close()
        self.temp_dir.cleanup()

    def register_device(self, platform: str = "macos") -> str:
        response = self.client.post(
            "/api/v1/devices/register",
            headers=self.local_headers,
            json={
                "device_name": "Test Mac",
                "platform": platform,
                "app_version": "0.1.0",
            },
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["data"]["access_token"]

    def auth_headers(self, platform: str = "macos") -> dict[str, str]:
        return {**self.local_headers, "Authorization": f"Bearer {self.register_device(platform)}"}

    def test_scan_youtube_member_videos_requires_authentication(self) -> None:
        response = self.client.post(
            "/api/v1/youtube/channel/member-videos/scan",
            headers=self.local_headers,
            json={"url": "https://www.youtube.com/@NDWTB/videos"},
        )

        self.assertEqual(response.status_code, 401)

    def test_scan_member_videos_uses_ytdlp_metadata_and_returns_regular_entries(self) -> None:
        self.container.settings.ytdlp_proxy = "http://127.0.0.1:7897"
        self.container.settings.youtube_cookies_from_browser = "chrome"
        stdout = "\n".join(
            [
                json.dumps(
                    {
                        "id": "TkORs79p-es",
                        "title": "会员视频",
                        "availability": "subscriber_only",
                        "duration": 734,
                        "channel": "脑洞乌托邦",
                        "uploader_id": "@NDWTB",
                        "webpage_url": "https://www.youtube.com/watch?v=TkORs79p-es",
                        "thumbnail": "https://example.com/member.jpg",
                    }
                ),
                json.dumps(
                    {
                        "id": "public12345",
                        "title": "公开视频",
                        "availability": "public",
                        "webpage_url": "https://www.youtube.com/watch?v=public12345",
                    }
                ),
            ]
        )

        with patch(
            "app.services.youtube_channel_scan.subprocess.run",
            return_value=subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout=stdout, stderr=""),
        ) as run_mock:
            response = self.client.post(
                "/api/v1/youtube/channel/member-videos/scan",
                headers=self.auth_headers(),
                json={"url": "https://www.youtube.com/@NDWTB/videos", "max_items": 3},
            )

        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["normalized_url"], "https://www.youtube.com/@NDWTB/videos")
        self.assertEqual(data["scanned_count"], 2)
        self.assertEqual(data["member_only_count"], 1)
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(data["items"][0]["video_id"], "TkORs79p-es")
        self.assertEqual(data["items"][0]["url"], "https://www.youtube.com/watch?v=TkORs79p-es")
        self.assertEqual(data["items"][0]["availability"], "subscriber_only")
        self.assertEqual(data["items"][1]["video_id"], "public12345")
        self.assertEqual(data["items"][1]["title"], "公开视频")
        self.assertEqual(data["items"][1]["availability"], "public")
        self.assertFalse(data["items"][1]["can_reuse_existing"])
        command = run_mock.call_args.args[0]
        self.assertIn("--dump-json", command)
        self.assertIn("--skip-download", command)
        self.assertNotIn("--flat-playlist", command)
        self.assertEqual(command[command.index("--playlist-items") + 1], "1:3")
        self.assertEqual(command[command.index("--proxy") + 1], "http://127.0.0.1:7897")
        self.assertIn("--cookies-from-browser", command)
        self.assertLess(command.index("--cookies-from-browser"), command.index("--"))

    def test_scan_member_videos_maps_existing_active_and_completed_jobs(self) -> None:
        headers = self.auth_headers()
        token = headers["Authorization"].split(" ", maxsplit=1)[1]
        device = self.container.device_service.authenticate(token)
        active_job = self.container.job_service._repository.create(
            device_id=device.id,
            source_url="https://www.youtube.com/watch?v=TkORs79p-es",
            normalized_url="https://www.youtube.com/watch?v=TkORs79p-es",
            selected_quality=None,
            job_type=JobType.DOWNLOAD,
        )
        completed_job = self.container.job_service._repository.create(
            device_id=device.id,
            source_url="https://www.youtube.com/watch?v=v5jvDD-zNcc",
            normalized_url="https://www.youtube.com/watch?v=v5jvDD-zNcc",
            selected_quality=None,
            job_type=JobType.DOWNLOAD,
        )
        artifact_path = self.container.settings.artifacts_dir / "member.webm"
        artifact_path.write_bytes(b"video")
        artifact = self.container.artifact_service._artifacts.create(
            job_id=completed_job.id,
            file_name="member.webm",
            mime_type="video/webm",
            storage_path=str(artifact_path),
            file_size=artifact_path.stat().st_size,
        )
        self.container.job_service._repository.update_status(
            completed_job.id,
            status=JobStatus.COMPLETED,
            progress=100,
            artifact_id=artifact.id,
        )
        stdout = "\n".join(
            [
                json.dumps(
                    {
                        "id": "TkORs79p-es",
                        "title": "下载中会员视频",
                        "availability": "subscriber_only",
                        "webpage_url": "https://www.youtube.com/watch?v=TkORs79p-es",
                    }
                ),
                json.dumps(
                    {
                        "id": "v5jvDD-zNcc",
                        "title": "已完成会员视频",
                        "availability": "subscriber_only",
                        "webpage_url": "https://www.youtube.com/watch?v=v5jvDD-zNcc",
                    }
                ),
            ]
        )

        with patch(
            "app.services.youtube_channel_scan.subprocess.run",
            return_value=subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout=stdout, stderr=""),
        ):
            response = self.client.post(
                "/api/v1/youtube/channel/member-videos/scan",
                headers=headers,
                json={"url": "https://www.youtube.com/@NDWTB/videos", "max_items": 2},
            )

        self.assertEqual(response.status_code, 200)
        items = {item["video_id"]: item for item in response.json()["data"]["items"]}
        self.assertEqual(items["TkORs79p-es"]["active_job_id"], active_job.id)
        self.assertIsNone(items["TkORs79p-es"]["completed_job_id"])
        self.assertEqual(items["v5jvDD-zNcc"]["completed_job_id"], completed_job.id)
        self.assertEqual(items["v5jvDD-zNcc"]["existing_artifact_id"], artifact.id)
        self.assertEqual(items["v5jvDD-zNcc"]["existing_file_name"], "member.webm")
        self.assertEqual(items["v5jvDD-zNcc"]["existing_local_path"], str(artifact_path.resolve()))
        self.assertTrue(items["v5jvDD-zNcc"]["can_reuse_existing"])

    def test_scan_member_videos_rejects_non_channel_url(self) -> None:
        response = self.client.post(
            "/api/v1/youtube/channel/member-videos/scan",
            headers=self.auth_headers(),
            json={"url": "https://www.youtube.com/watch?v=TkORs79p-es"},
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_scan_member_videos_accepts_channel_id_home_url(self) -> None:
        with patch(
            "app.services.youtube_channel_scan.subprocess.run",
            return_value=subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout="", stderr=""),
        ) as run_mock:
            response = self.client.post(
                "/api/v1/youtube/channel/member-videos/scan",
                headers=self.auth_headers(),
                json={"url": "https://www.youtube.com/channel/UC12345678901/videos", "max_items": 1},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["normalized_url"], "https://www.youtube.com/channel/UC12345678901/videos")
        command = run_mock.call_args.args[0]
        self.assertEqual(command[-1], "https://www.youtube.com/channel/UC12345678901/videos")

    def test_scan_member_videos_accepts_playlist_url(self) -> None:
        self.container.settings.youtube_cookies_from_browser = "chrome"
        videos_dir = self.container.settings.artifacts_dir / "Videos"
        videos_dir.mkdir(parents=True)
        existing_path = videos_dir / "会员 视频.mp4"
        existing_path.write_bytes(b"video")
        stdout = "\n".join(
            [
                json.dumps(
                    {
                        "id": "TkORs79p-es",
                        "title": "会员? 视频",
                        "availability": "subscriber_only",
                        "duration": 734,
                        "channel": "脑洞乌托邦",
                        "uploader_id": "@NDWTB",
                        "thumbnails": [
                            {"url": "https://example.com/small.jpg", "width": 120},
                            {"url": "https://example.com/large.jpg", "width": 320},
                        ],
                    }
                ),
                json.dumps(
                    {
                        "id": "public12345",
                        "title": "公开视频",
                        "availability": "public",
                    }
                ),
            ]
        )
        with patch(
            "app.services.youtube_channel_scan.subprocess.run",
            return_value=subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout=stdout, stderr=""),
        ) as run_mock:
            response = self.client.post(
                "/api/v1/youtube/channel/member-videos/scan",
                headers=self.auth_headers(),
                json={
                    "url": "https://www.youtube.com/playlist?list=PL92jZA0e50yaGRfDwFOiV1YCbYqvsu6e4&si=ignored",
                    "max_items": 30,
                    "start_index": 21,
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["data"]["normalized_url"],
            "https://www.youtube.com/playlist?list=PL92jZA0e50yaGRfDwFOiV1YCbYqvsu6e4",
        )
        self.assertEqual(response.json()["data"]["scanned_count"], 2)
        self.assertEqual(response.json()["data"]["member_only_count"], 1)
        self.assertEqual(response.json()["data"]["items"][0]["thumbnail_url"], "https://example.com/large.jpg")
        self.assertTrue(response.json()["data"]["items"][0]["can_reuse_existing"])
        self.assertEqual(response.json()["data"]["items"][0]["existing_file_name"], "会员 视频.mp4")
        self.assertEqual(response.json()["data"]["items"][0]["existing_local_path"], str(existing_path.resolve()))
        command = run_mock.call_args.args[0]
        self.assertIn("--flat-playlist", command)
        self.assertNotIn("--playlist-items", command)
        self.assertEqual(command[-1], "https://www.youtube.com/playlist?list=PL92jZA0e50yaGRfDwFOiV1YCbYqvsu6e4")
        self.assertIn("--cookies-from-browser", command)

    def test_scan_member_videos_marks_local_files_across_video_extensions(self) -> None:
        videos_dir = self.container.settings.artifacts_dir / "Videos"
        videos_dir.mkdir(parents=True)
        expected_files = [
            videos_dir / "会员 A.mp4",
            videos_dir / "会员 B.MOV",
            videos_dir / "会员 C.webm",
            videos_dir / "会员 D (1).m4v",
        ]
        for path in expected_files:
            path.write_bytes(b"video")
        creator_dir = videos_dir / "脑洞乌托邦"
        creator_dir.mkdir()
        creator_path = creator_dir / "会员 G.mp4"
        creator_path.write_bytes(b"video")
        other_creator_dir = videos_dir / "其他博主"
        other_creator_dir.mkdir()
        (other_creator_dir / "会员 H.mp4").write_bytes(b"video")
        (videos_dir / "会员 E.mp3").write_bytes(b"audio")
        outside_path = self.container.settings.artifacts_dir / "outside.mp4"
        outside_path.write_bytes(b"video")
        (videos_dir / "会员 F.mp4").symlink_to(outside_path)
        payloads = [{"title": title} for title in ["会员 A", "会员 B", "会员 C", "会员 D", "会员 E", "会员 F"]]
        payloads.append({"title": "会员 G", "channel": "脑洞乌托邦"})
        payloads.append({"title": "会员 H", "channel": "脑洞乌托邦"})
        stdout = "\n".join(
            json.dumps({"id": f"member{index:05d}", "availability": "subscriber_only", **payload})
            for index, payload in enumerate(payloads, start=1)
        )
        with patch(
            "app.services.youtube_channel_scan.subprocess.run",
            return_value=subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout=stdout, stderr=""),
        ):
            response = self.client.post(
                "/api/v1/youtube/channel/member-videos/scan",
                headers=self.auth_headers(),
                json={"url": "https://www.youtube.com/playlist?list=PL92jZA0e50yaGRfDwFOiV1YCbYqvsu6e4", "max_items": 30},
            )

        self.assertEqual(response.status_code, 200)
        items = {item["title"]: item for item in response.json()["data"]["items"]}
        for path in expected_files:
            title = path.stem.removesuffix(" (1)")
            self.assertTrue(items[title]["can_reuse_existing"])
            self.assertEqual(items[title]["existing_file_name"], path.name)
            self.assertEqual(items[title]["existing_local_path"], str(path.resolve()))
        self.assertTrue(items["会员 G"]["can_reuse_existing"])
        self.assertEqual(items["会员 G"]["existing_local_path"], str(creator_path.resolve()))
        self.assertFalse(items["会员 H"]["can_reuse_existing"])
        self.assertFalse(items["会员 E"]["can_reuse_existing"])
        self.assertFalse(items["会员 F"]["can_reuse_existing"])

    def test_scan_member_videos_maps_ytdlp_error_without_leaking_cookie(self) -> None:
        with patch(
            "app.services.youtube_channel_scan.subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=["yt-dlp"],
                returncode=1,
                stdout="",
                stderr="ERROR: HTTP Error 429: Too Many Requests\nCookie: SID=super-secret",
            ),
        ):
            response = self.client.post(
                "/api/v1/youtube/channel/member-videos/scan",
                headers=self.auth_headers(),
                json={"url": "https://www.youtube.com/@NDWTB/videos"},
            )

        self.assertEqual(response.status_code, 502)
        body = response.json()["error"]
        self.assertEqual(body["code"], "provider_error")
        self.assertNotIn("super-secret", json.dumps(body))


if __name__ == "__main__":
    unittest.main()
