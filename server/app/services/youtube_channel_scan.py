from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import os
import re
import subprocess
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.core.config import Settings
from app.core.errors import ProviderAppError, ProviderUnavailableError, ValidationAppError
from app.core.ytdlp_errors import extract_ytdlp_error_text, ytdlp_safe_error_text, ytdlp_user_message
from app.domain.models import Artifact, Device, Job, JobType, Platform
from app.services.repositories import ArtifactRepository, JobRepository
from app.services.url_tools import normalize_source_url

_ARTIFACT_COPY_SUFFIX_RE = re.compile(r" \(\d+\)$")
_ARTIFACT_INVALID_CHARS_RE = re.compile(r"[\x00-\x1f\\/:*?\"<>|]+")
_ARTIFACT_WHITESPACE_RE = re.compile(r"\s+")
_LOCAL_VIDEO_EXTENSIONS = frozenset({"mp4", "mov", "webm", "m4v"})
_MEMBER_ONLY_AVAILABILITY = frozenset({"subscriber_only"})
_YOUTUBE_CHANNEL_PREFIXES = ("/@", "/channel/", "/c/", "/user/")
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
_SECRET_TEXT_RE = re.compile(r"(?i)(authorization|cookie|token|secret|sid)=?\s*[:=]\s*[^\s&]+")


@dataclass(slots=True)
class YouTubeChannelMemberVideo:
    video_id: str
    url: str
    title: str | None
    thumbnail_url: str | None
    duration_seconds: float | None
    upload_date: str | None
    availability: str
    channel: str | None
    uploader_id: str | None
    active_job_id: str | None
    completed_job_id: str | None
    existing_artifact_id: str | None
    existing_file_name: str | None
    existing_local_path: str | None
    can_reuse_existing: bool


@dataclass(slots=True)
class YouTubeChannelMemberVideosScan:
    source_url: str
    normalized_url: str
    channel_id: str | None
    channel_title: str | None
    scanned_count: int
    member_only_count: int
    items: list[YouTubeChannelMemberVideo]


class YouTubeChannelScanService:
    def __init__(
        self,
        *,
        settings: Settings,
        jobs: JobRepository,
        artifacts: ArtifactRepository,
        local_artifact_path: Callable[[str, Device], str | None],
    ) -> None:
        self._settings = settings
        self._jobs = jobs
        self._artifacts = artifacts
        self._local_artifact_path = local_artifact_path

    def scan_member_videos(
        self,
        *,
        device: Device,
        channel_url: str,
        max_items: int,
        start_index: int = 1,
    ) -> YouTubeChannelMemberVideosScan:
        normalized_url = normalize_youtube_channel_url(channel_url)
        payloads = self._run_channel_scan(normalized_url, max_items=max_items, start_index=start_index)
        items: list[YouTubeChannelMemberVideo] = []
        channel_id: str | None = None
        channel_title: str | None = None
        scanned_count = 0
        member_only_count = 0
        local_video_files = self._local_video_files() if device.platform == Platform.MACOS and not self._settings.cloud_mode else {}

        for payload in payloads:
            video_id = _string_value(payload.get("id"))
            if not video_id:
                continue
            scanned_count += 1
            channel_id = channel_id or _string_value(payload.get("channel_id"))
            channel_title = channel_title or _string_value(payload.get("channel"))
            availability = _string_value(payload.get("availability")) or ""
            if availability in _MEMBER_ONLY_AVAILABILITY:
                member_only_count += 1
            items.append(
                self._member_video_from_payload(
                    payload,
                    device=device,
                    video_id=video_id,
                    availability=availability,
                    local_video_files=local_video_files,
                )
            )

        return YouTubeChannelMemberVideosScan(
            source_url=channel_url,
            normalized_url=normalized_url,
            channel_id=channel_id,
            channel_title=channel_title,
            scanned_count=scanned_count,
            member_only_count=member_only_count,
            items=items,
        )

    def _run_channel_scan(self, normalized_url: str, *, max_items: int, start_index: int) -> list[dict[str, Any]]:
        if _is_youtube_playlist_url(normalized_url):
            return self._run_playlist_scan(normalized_url)
        return self._run_paginated_channel_scan(normalized_url, max_items=max_items, start_index=start_index)

    def _run_playlist_scan(self, normalized_url: str) -> list[dict[str, Any]]:
        command = [
            *self._settings.yt_dlp_command,
            "--ignore-config",
            "--flat-playlist",
            "--dump-json",
            "--skip-download",
            "--no-warnings",
            *self._settings.ytdlp_proxy_args,
            *self._settings.youtube_runtime_args(normalized_url, allow_channel=True),
            *self._settings.youtube_cookie_retry_args(normalized_url, allow_channel=True),
            "--",
            normalized_url,
        ]
        return self._run_scan_command(command, normalized_url)

    def _run_paginated_channel_scan(self, normalized_url: str, *, max_items: int, start_index: int) -> list[dict[str, Any]]:
        end_index = start_index + max_items - 1
        command = [
            *self._settings.yt_dlp_command,
            "--ignore-config",
            "--dump-json",
            "--skip-download",
            "--no-warnings",
            "--playlist-items",
            f"{start_index}:{end_index}",
            *self._settings.ytdlp_proxy_args,
            *self._settings.youtube_runtime_args(normalized_url, allow_channel=True),
            *self._settings.youtube_cookie_retry_args(normalized_url, allow_channel=True),
            "--",
            normalized_url,
        ]
        return self._run_scan_command(command, normalized_url)

    def _run_scan_command(self, command: list[str], normalized_url: str) -> list[dict[str, Any]]:
        result = self._run(command)
        if result.returncode != 0:
            error_text = _redact_error_text(extract_ytdlp_error_text(result.stdout, result.stderr))
            raise ProviderAppError(ytdlp_safe_error_text(error_text), ytdlp_user_message(error_text, retried_with_cookie=bool(self._settings.youtube_cookie_retry_args(normalized_url, allow_channel=True))))
        return _parse_ytdlp_json_lines(result.stdout)

    def _run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self._settings.provider_timeout_seconds,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ProviderUnavailableError("yt-dlp binary not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise ProviderAppError("yt-dlp timed out", "扫描超时，请稍后重试。") from exc

    def _member_video_from_payload(
        self,
        payload: dict[str, Any],
        *,
        device: Device,
        video_id: str,
        availability: str,
        local_video_files: dict[str, Path],
    ) -> YouTubeChannelMemberVideo:
        url = f"https://www.youtube.com/watch?v={video_id}"
        normalized_url = normalize_source_url(url)
        active_job = self._jobs.get_active_for_device_url(device.id, normalized_url, job_type=JobType.DOWNLOAD)
        completed_job = self._jobs.get_latest_completed_for_device_url(device.id, normalized_url, job_type=JobType.DOWNLOAD)
        artifact = self._completed_artifact(completed_job)
        existing_local_path = self._local_artifact_path(artifact.storage_path, device) if artifact is not None else None
        existing_file_path = self._matching_local_video_file(payload, local_video_files) if existing_local_path is None else None
        existing_artifact_id = artifact.id if artifact is not None and existing_local_path is not None else None
        existing_file_name = (
            artifact.file_name
            if artifact is not None and existing_local_path is not None
            else existing_file_path.name if existing_file_path is not None else None
        )
        resolved_existing_local_path = (
            existing_local_path
            if existing_local_path is not None
            else str(existing_file_path) if existing_file_path is not None else None
        )
        return YouTubeChannelMemberVideo(
            video_id=video_id,
            url=url,
            title=_string_value(payload.get("title")),
            thumbnail_url=_thumbnail_url(payload),
            duration_seconds=_number_value(payload.get("duration")),
            upload_date=_string_value(payload.get("upload_date")),
            availability=availability,
            channel=_string_value(payload.get("channel")),
            uploader_id=_string_value(payload.get("uploader_id")),
            active_job_id=active_job.id if active_job is not None else None,
            completed_job_id=completed_job.id if completed_job is not None else None,
            existing_artifact_id=existing_artifact_id,
            existing_file_name=existing_file_name,
            existing_local_path=resolved_existing_local_path,
            can_reuse_existing=resolved_existing_local_path is not None,
        )

    def _completed_artifact(self, completed_job: Job | None) -> Artifact | None:
        if completed_job is None or completed_job.artifact_id is None:
            return None
        artifact = self._artifacts.get(completed_job.artifact_id)
        if artifact is None or artifact.job_id != completed_job.id:
            return None
        return artifact

    def _local_video_files(self) -> dict[str, Path]:
        videos_dir = (self._settings.artifacts_dir / "Videos").resolve()
        artifacts_root = self._settings.artifacts_dir.resolve()
        try:
            videos_dir.relative_to(artifacts_root)
        except ValueError:
            return {}
        if not videos_dir.exists() or not videos_dir.is_dir():
            return {}

        files: dict[str, Path] = {}
        for root, dirnames, filenames in os.walk(videos_dir, followlinks=False):
            root_path = Path(root)
            dirnames[:] = [dirname for dirname in dirnames if not (root_path / dirname).is_symlink()]
            for file_name in filenames:
                path = root_path / file_name
                self._add_local_video_file(files, path, videos_dir)
        return files

    def _add_local_video_file(self, files: dict[str, Path], path: Path, videos_dir: Path) -> None:
        if path.is_symlink() or not path.is_file():
            return
        resolved_path = path.resolve()
        try:
            resolved_path.relative_to(videos_dir)
        except ValueError:
            return
        ext = path.suffix.lstrip(".").lower()
        if ext not in _LOCAL_VIDEO_EXTENSIONS:
            return
        stem = _ARTIFACT_COPY_SUFFIX_RE.sub("", path.stem)
        title_key = _artifact_stem_key(stem)
        if not title_key:
            return
        if path.parent == videos_dir:
            files.setdefault(title_key, resolved_path)
            return
        creator_key = _creator_stem_key(path.parent.name)
        if creator_key:
            files.setdefault(f"{creator_key}/{title_key}", resolved_path)

    def _matching_local_video_file(self, payload: dict[str, Any], local_video_files: dict[str, Path]) -> Path | None:
        title = _string_value(payload.get("title"))
        if title is None:
            return None
        title_key = _artifact_stem_key(title)
        for creator_key in _payload_creator_keys(payload):
            match = local_video_files.get(f"{creator_key}/{title_key}")
            if match is not None:
                return match
        return local_video_files.get(title_key)


def _is_youtube_playlist_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.path.rstrip("/") == "/playlist" and bool(dict(parse_qsl(parsed.query, keep_blank_values=True)).get("list"))


def normalize_youtube_channel_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValidationAppError("invalid YouTube member scan URL", "请输入 YouTube 频道主页或播放列表链接。")
    if parsed.username or parsed.password:
        raise ValidationAppError("unsupported URL credentials", "链接格式不正确。")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValidationAppError("invalid URL port", "链接格式不正确。") from exc
    if port not in {None, 80, 443}:
        raise ValidationAppError("unsupported URL port", "链接格式不正确。")
    host = (parsed.hostname or "").lower()
    if host not in _YOUTUBE_HOSTS:
        raise ValidationAppError("unsupported YouTube member scan host", "请输入 YouTube 频道主页或播放列表链接。")

    path = parsed.path.rstrip("/")
    if path == "/playlist":
        list_id = dict(parse_qsl(parsed.query, keep_blank_values=True)).get("list", "").strip()
        if not list_id:
            raise ValidationAppError("unsupported YouTube playlist URL", "请输入有效的 YouTube 播放列表链接。")
        return urlunparse(
            parsed._replace(
                scheme="https",
                netloc="www.youtube.com",
                path="/playlist",
                params="",
                query=urlencode({"list": list_id}),
                fragment="",
            )
        )
    if not any(path.startswith(prefix) for prefix in _YOUTUBE_CHANNEL_PREFIXES):
        raise ValidationAppError("unsupported YouTube member scan URL", "请输入 YouTube 频道主页或播放列表链接。")
    parts = [part for part in path.split("/") if part]
    if not parts:
        raise ValidationAppError("unsupported YouTube member scan URL", "请输入 YouTube 频道主页或播放列表链接。")
    if any("\\" in part for part in parts):
        raise ValidationAppError("unsupported YouTube member scan URL", "请输入 YouTube 频道主页或播放列表链接。")
    first = parts[0]
    if first.startswith("@"):
        if len(parts) not in {1, 2} or (len(parts) == 2 and parts[1] != "videos"):
            raise ValidationAppError("unsupported YouTube channel URL", "请输入频道的视频主页链接。")
    elif first in {"channel", "c", "user"}:
        if len(parts) not in {2, 3} or (len(parts) == 3 and parts[2] != "videos"):
            raise ValidationAppError("unsupported YouTube channel URL", "请输入频道的视频主页链接。")
    else:
        raise ValidationAppError("unsupported YouTube member scan URL", "请输入 YouTube 频道主页或播放列表链接。")
    normalized_path = "/" + "/".join(parts)
    if normalized_path.rstrip("/").split("/")[-1] != "videos":
        normalized_path += "/videos"
    return urlunparse(parsed._replace(scheme="https", netloc="www.youtube.com", path=normalized_path, params="", query="", fragment=""))


def _parse_ytdlp_json_lines(stdout: str) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    stripped = stdout.strip()
    if not stripped:
        return payloads
    if "\n" in stripped:
        for line in stripped.splitlines():
            if not line.strip():
                continue
            payloads.append(_json_object(line))
        return payloads
    if stripped.startswith("{"):
        payload = _json_object(stripped)
        entries = payload.get("entries")
        if isinstance(entries, list):
            return [entry for entry in entries if isinstance(entry, dict)]
        return [payload]
    if stripped.startswith("["):
        payload = json.loads(stripped)
        if not isinstance(payload, list):
            raise ProviderAppError("invalid yt-dlp JSON output")
        return [entry for entry in payload if isinstance(entry, dict)]
    for line in stripped.splitlines():
        if not line.strip():
            continue
        payloads.append(_json_object(line))
    return payloads


def _json_object(raw: str) -> dict[str, Any]:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProviderAppError("invalid yt-dlp JSON output") from exc
    if not isinstance(payload, dict):
        raise ProviderAppError("invalid yt-dlp JSON output")
    return payload


def _string_value(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _number_value(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def _thumbnail_url(payload: dict[str, Any]) -> str | None:
    direct = _string_value(payload.get("thumbnail"))
    if direct:
        return direct
    thumbnails = payload.get("thumbnails")
    if not isinstance(thumbnails, list):
        return None
    for thumbnail in reversed(thumbnails):
        if not isinstance(thumbnail, dict):
            continue
        url = _string_value(thumbnail.get("url"))
        if url:
            return url
    return None


def _artifact_stem_key(title: str | None) -> str:
    cleaned = _ARTIFACT_INVALID_CHARS_RE.sub(" ", title or "")
    cleaned = _ARTIFACT_WHITESPACE_RE.sub(" ", cleaned).strip(" .")
    return (cleaned[:120].rstrip(" .") or "").casefold()


def _creator_stem_key(value: str | None) -> str:
    return _artifact_stem_key(value).lstrip("@")


def _payload_creator_keys(payload: dict[str, Any]) -> tuple[str, ...]:
    keys: list[str] = []
    for field in ("channel", "uploader", "uploader_id"):
        key = _creator_stem_key(_string_value(payload.get(field)))
        if key and key not in keys:
            keys.append(key)
    return tuple(keys)


def _redact_error_text(value: str) -> str:
    return _SECRET_TEXT_RE.sub("[已隐藏敏感信息]", value)
