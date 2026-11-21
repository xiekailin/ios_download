from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse

from app.api.deps import AppContainer, get_container, get_current_device
from app.core.errors import AuthorizationError, ValidationAppError
from app.domain.models import Device, Platform
from app.schemas.responses import DataResponse
from app.schemas.wechat_articles import (
    WechatArticleAccountListResponse,
    WechatArticleAccountResponse,
    WechatArticleCollectRequest,
    WechatArticleCollectResponse,
    WechatArticleExportRequest,
    WechatArticleListResponse,
    WechatArticleResponse,
    WechatArticlesLoginStatusResponse,
)


router = APIRouter(prefix="/wechat-articles", tags=["wechat-articles"])


def _require_local_macos(request: Request, device: Device) -> None:
    if device.platform != Platform.MACOS:
        raise AuthorizationError("wechat article archive requires macos")
    host = request.client.host if request.client else ""
    if host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        raise AuthorizationError("wechat article archive requires loopback")


def _login_response(status) -> WechatArticlesLoginStatusResponse:
    return WechatArticlesLoginStatusResponse(is_open=status.is_open, is_configured=status.is_configured)


@router.get("/login/status", response_model=DataResponse[WechatArticlesLoginStatusResponse])
def login_status(request: Request, device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    return {"data": _login_response(app_container.wechat_articles_browser_login_service.status())}


@router.post("/login/start", response_model=DataResponse[WechatArticlesLoginStatusResponse])
def start_login(request: Request, device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    return {"data": _login_response(app_container.wechat_articles_browser_login_service.start())}


@router.post("/login/save", response_model=DataResponse[WechatArticlesLoginStatusResponse])
def save_login(request: Request, device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    return {"data": _login_response(app_container.wechat_articles_browser_login_service.save())}


@router.delete("/login", response_model=DataResponse[WechatArticlesLoginStatusResponse])
def delete_login(request: Request, device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    return {"data": _login_response(app_container.wechat_articles_browser_login_service.delete_session())}


@router.delete("/login/browser", response_model=DataResponse[WechatArticlesLoginStatusResponse])
def cancel_login_browser(request: Request, device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    app_container.wechat_articles_browser_login_service.close()
    return {"data": _login_response(app_container.wechat_articles_browser_login_service.status())}


@router.get("/accounts/search", response_model=DataResponse[WechatArticleAccountListResponse])
def search_accounts(request: Request, query: str = Query(min_length=1, max_length=100), device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    items = []
    for value in app_container.wechat_article_collector.search(query):
        account_id = str(value.get("fakeid") or value.get("id") or "")
        name = str(value.get("nickname") or value.get("name") or "")
        if account_id and name:
            items.append(WechatArticleAccountResponse(
                id=account_id,
                name=name,
                avatar_url=str(value.get("round_head_img") or value.get("head_img") or "") or None,
                description=str(value.get("signature") or "") or None,
            ))
    return {"data": WechatArticleAccountListResponse(items=items)}


@router.get("/accounts", response_model=DataResponse[WechatArticleAccountListResponse])
def list_accounts(request: Request, device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    items = [WechatArticleAccountResponse(**row) for row in app_container.wechat_article_repository.list_accounts()]
    return {"data": WechatArticleAccountListResponse(items=items)}


@router.post("/collect", response_model=DataResponse[WechatArticleCollectResponse])
def collect_articles(body: WechatArticleCollectRequest, request: Request, device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    if not body.account_id.strip() or not body.account_name.strip():
        raise ValidationAppError("wechat account is empty", "请选择要采集的公众号。")
    max_pages = max(1, min(body.max_pages, 100))
    start_page = max(0, body.start_page)
    all_articles = []
    seen: set[str] = set()
    scanned = 0
    reached_end = False
    for page_index in range(start_page, start_page + max_pages):
        page = app_container.wechat_article_collector.collect_page(body.account_id, body.account_name, page_index * 5)
        scanned += 1
        fresh = [article for article in page if article.url not in seen]
        if not fresh:
            reached_end = True
            break
        all_articles.extend(fresh)
        seen.update(article.url for article in fresh)
        if page_index + 1 < start_page + max_pages and app_container.settings.wechat_articles_page_interval_seconds:
            time.sleep(app_container.settings.wechat_articles_page_interval_seconds)
    app_container.wechat_article_repository.save_articles(body.account_id, body.account_name, body.avatar_url, all_articles)
    total = app_container.wechat_article_repository.count_articles(body.account_id)
    return {"data": WechatArticleCollectResponse(
        account_id=body.account_id, account_name=body.account_name, scanned_pages=scanned,
        discovered_count=len(all_articles), stored_count=total, reached_end=reached_end,
        source="public_index" if any(article.source == "public_index" for article in all_articles) else "official",
    )}


@router.post("/collect-page", response_model=DataResponse[WechatArticleCollectResponse])
def collect_article_page(body: WechatArticleCollectRequest, request: Request, device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    """Read and persist one title page so the desktop UI can update incrementally."""
    _require_local_macos(request, device)
    if not body.account_id.strip() or not body.account_name.strip():
        raise ValidationAppError("wechat account is empty", "请选择要采集的公众号。")
    page_index = max(0, body.start_page)
    articles = app_container.wechat_article_collector.collect_page(
        body.account_id, body.account_name, page_index * 5, frequency_max_retries=0
    )
    app_container.wechat_article_repository.save_articles(
        body.account_id, body.account_name, body.avatar_url, articles
    )
    total = app_container.wechat_article_repository.count_articles(body.account_id)
    return {"data": WechatArticleCollectResponse(
        account_id=body.account_id,
        account_name=body.account_name,
        scanned_pages=1,
        discovered_count=len(articles),
        stored_count=total,
        reached_end=not articles,
        source=articles[0].source if articles else "official",
    )}


@router.get("/articles", response_model=DataResponse[WechatArticleListResponse])
def list_articles(request: Request, account_id: str | None = None, query: str = "", limit: int = Query(default=1000, ge=1, le=5000), device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    items = []
    for row in app_container.wechat_article_repository.list_articles(account_id=account_id, query=query, limit=limit):
        row["has_content"] = bool(row.pop("content_html", None))
        row.pop("collected_at", None)
        items.append(WechatArticleResponse(**row))
    return {"data": WechatArticleListResponse(items=items)}


@router.post("/export")
def export_articles(body: WechatArticleExportRequest, request: Request, device: Device = Depends(get_current_device), app_container: AppContainer = Depends(get_container)):
    _require_local_macos(request, device)
    target = app_container.wechat_article_exporter.export(
        account_id=body.account_id, article_ids=body.article_ids, formats=set(body.formats)
    )
    media_types = {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".html": "text/html; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
        ".csv": "text/csv; charset=utf-8",
        ".json": "application/json",
        ".zip": "application/zip",
    }
    media_type = media_types.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(target, media_type=media_type, filename=target.name)
