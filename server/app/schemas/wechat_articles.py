from __future__ import annotations

from app.schemas.common import APIModel


class WechatArticlesLoginStatusResponse(APIModel):
    is_open: bool
    is_configured: bool


class WechatArticleAccountResponse(APIModel):
    id: str
    name: str
    avatar_url: str | None = None
    description: str | None = None
    article_count: int = 0


class WechatArticleAccountListResponse(APIModel):
    items: list[WechatArticleAccountResponse]


class WechatArticleCollectRequest(APIModel):
    account_id: str
    account_name: str
    avatar_url: str | None = None
    max_pages: int = 20
    start_page: int = 0


class WechatArticleCollectResponse(APIModel):
    account_id: str
    account_name: str
    scanned_pages: int
    discovered_count: int
    stored_count: int
    reached_end: bool
    source: str = "official"


class WechatArticleResponse(APIModel):
    id: str
    account_id: str
    account_name: str
    title: str
    url: str
    cover_url: str | None = None
    published_at: int | None = None
    has_content: bool = False


class WechatArticleListResponse(APIModel):
    items: list[WechatArticleResponse]


class WechatArticleExportRequest(APIModel):
    account_id: str | None = None
    article_ids: list[str] = []
    formats: list[str] = ["html", "md", "docx", "csv", "json"]
