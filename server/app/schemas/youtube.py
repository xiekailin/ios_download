from __future__ import annotations

from datetime import datetime

from pydantic import Field, field_validator

from app.schemas.common import APIModel


class YouTubeCookieStatusResponse(APIModel):
    is_configured: bool
    file_size: int | None
    updated_at: datetime | None


class YouTubeChannelMemberVideosScanRequest(APIModel):
    url: str = Field(min_length=1, max_length=1000)
    max_items: int = Field(default=200, ge=1, le=500)
    start_index: int = Field(default=1, ge=1)

    @field_validator("url")
    @classmethod
    def strip_url(cls, value: str) -> str:
        return value.strip()


class YouTubeChannelMemberVideoResponse(APIModel):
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


class YouTubeChannelMemberVideosScanResponse(APIModel):
    source_url: str
    normalized_url: str
    channel_id: str | None
    channel_title: str | None
    scanned_count: int
    member_only_count: int
    items: list[YouTubeChannelMemberVideoResponse]
