from __future__ import annotations

from datetime import UTC, datetime
import logging
import mimetypes
from pathlib import Path
import threading
import time

from app.core.config import Settings
from app.domain.models import Artifact, Device, JobStatus, JobType, Platform
from app.services.repositories import ArtifactRepository, JobRepository
from app.workers.download_job_worker import DownloadJobWorker

logger = logging.getLogger(__name__)

_VIDEO_EXTENSIONS = frozenset({"mp4", "mov", "webm", "m4v", "mkv"})
_AUDIO_EXTENSIONS = frozenset({"mp3", "m4a", "aac", "flac", "wav"})
_TERMINAL_STATUSES = frozenset({JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELED})
# 刚落盘的文件可能还在被下载/转码流程写入，留出安全窗口再导入。
_MIN_FILE_AGE_SECONDS = 60.0
_DEFAULT_MIN_INTERVAL_SECONDS = 15.0


class LocalLibrarySync:
    """让本机下载目录与任务记录保持一致（仅本机 macOS 模式）。

    1. 已结束任务的文件全部被用户删掉/移走 → 删除这条记录（及残留缩略图）。
    2. Videos / Audio 目录里有文件但没有记录 → 补一条“已完成”记录（读取媒体信息、生成缩略图）。
    同步在列出任务时触发，并做节流；有任务在处理时跳过导入，避免把正在保存的文件重复登记。
    """

    def __init__(
        self,
        settings: Settings,
        jobs: JobRepository,
        artifacts: ArtifactRepository,
        media_worker: DownloadJobWorker,
        *,
        min_interval_seconds: float = _DEFAULT_MIN_INTERVAL_SECONDS,
    ) -> None:
        self._settings = settings
        self._jobs = jobs
        self._artifacts = artifacts
        self._media_worker = media_worker
        self._min_interval_seconds = min_interval_seconds
        self._lock = threading.Lock()
        self._last_sync_at: float | None = None

    def sync(self, device: Device, *, force: bool = False) -> None:
        if self._settings.cloud_mode or device.platform != Platform.MACOS:
            return
        if not self._lock.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if not force and self._last_sync_at is not None and now - self._last_sync_at < self._min_interval_seconds:
                return
            self._last_sync_at = now
            self._prune_records_with_missing_files()
            self._import_untracked_files(device)
        except Exception:
            logger.exception("local library sync failed")
        finally:
            self._lock.release()

    def _prune_records_with_missing_files(self) -> None:
        for job in self._jobs.list_all():
            if job.status not in _TERMINAL_STATUSES:
                continue
            artifacts = self._artifacts.list_for_job(job.id)
            if not artifacts or any(self._file_exists(artifact.storage_path) for artifact in artifacts):
                continue
            for artifact in artifacts:
                self._delete_thumbnail(artifact)
                self._artifacts.delete(artifact.id)
            self._jobs.delete(job.id)
            logger.info("removed job whose files are gone job_id=%s", job.id)

    def _import_untracked_files(self, device: Device) -> None:
        if any(job.status not in _TERMINAL_STATUSES for job in self._jobs.list_all()):
            return
        tracked = {self._resolved_key(artifact.storage_path) for artifact in self._artifacts.list_all()}
        for directory, job_type, extensions in (
            (self._library_dir("Videos"), JobType.DOWNLOAD, _VIDEO_EXTENSIONS),
            (self._library_dir("Audio"), JobType.AUDIO_DOWNLOAD, _AUDIO_EXTENSIONS),
        ):
            if directory is None:
                continue
            for path in sorted(directory.iterdir()):
                if not self._is_importable(path, extensions) or self._resolved_key(str(path)) in tracked:
                    continue
                self._import_file(device, path, job_type)

    def _import_file(self, device: Device, path: Path, job_type: JobType) -> None:
        stat = path.stat()
        job = self._jobs.create_imported(
            device_id=device.id,
            source_url=path.resolve().as_uri(),
            job_type=job_type,
            media_title=path.stem,
            created_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
        )
        media_details = self._media_worker._probe_media_details(path)
        thumbnail_path = None
        if job_type == JobType.DOWNLOAD and media_details.get("video_codec") is not None:
            thumbnail_path = self._media_worker._generate_video_thumbnail(job.id, path, media_details.get("duration_seconds"))
        artifact = self._artifacts.create(
            job_id=job.id,
            file_name=path.name,
            mime_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            storage_path=str(path.resolve()),
            file_size=stat.st_size,
            thumbnail_path=str(thumbnail_path) if thumbnail_path else None,
            **media_details,
        )
        self._jobs.attach_artifact(job.id, artifact.id, file_size=stat.st_size)
        logger.info("imported untracked file job_id=%s path=%s", job.id, path)

    def _library_dir(self, name: str) -> Path | None:
        directory = self._settings.artifacts_dir / name
        if directory.is_symlink() or not directory.is_dir():
            return None
        return directory

    def _is_importable(self, path: Path, extensions: frozenset[str]) -> bool:
        if path.name.startswith(".") or path.is_symlink() or not path.is_file():
            return False
        if path.suffix.lstrip(".").lower() not in extensions:
            return False
        try:
            stat = path.stat()
        except OSError:
            return False
        return stat.st_size > 0 and time.time() - stat.st_mtime >= _MIN_FILE_AGE_SECONDS

    def _file_exists(self, storage_path: str) -> bool:
        try:
            return Path(storage_path).is_file()
        except OSError:
            return False

    def _resolved_key(self, storage_path: str) -> str:
        try:
            return str(Path(storage_path).resolve())
        except OSError:
            return storage_path

    def _delete_thumbnail(self, artifact: Artifact) -> None:
        if not artifact.thumbnail_path:
            return
        thumbnail = Path(artifact.thumbnail_path)
        thumbnails_root = (self._settings.artifacts_dir / "Thumbnails").resolve()
        try:
            resolved = thumbnail.resolve()
            resolved.relative_to(thumbnails_root)
        except (OSError, ValueError):
            return
        if not thumbnail.is_symlink() and resolved.is_file():
            resolved.unlink()
