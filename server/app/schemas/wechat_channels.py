from __future__ import annotations

from datetime import datetime

from app.schemas.common import APIModel


class WechatChannelsCookieStatusResponse(APIModel):
    is_configured: bool
    file_size: int | None
    updated_at: datetime | None


class WechatChannelsBrowserLoginStatusResponse(APIModel):
    is_open: bool
