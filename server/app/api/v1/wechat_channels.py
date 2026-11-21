from __future__ import annotations

from fastapi import APIRouter, Depends, File, Request, UploadFile

from app.api.deps import AppContainer, get_container, get_current_device
from app.core.errors import AuthorizationError
from app.domain.models import Device, Platform
from app.schemas.responses import DataResponse
from app.schemas.wechat_channels import (
    WechatChannelsBrowserLoginStatusResponse,
    WechatChannelsCookieStatusResponse,
)
from app.services.wechat_channels_cookies import WechatChannelsCookieService
from app.services.youtube_cookies import YouTubeCookieStatus


router = APIRouter(prefix="/wechat-channels", tags=["wechat-channels"])


def _response(status: YouTubeCookieStatus) -> WechatChannelsCookieStatusResponse:
    return WechatChannelsCookieStatusResponse(
        is_configured=status.is_configured,
        file_size=status.file_size,
        updated_at=status.updated_at,
    )


def _require_macos(device: Device) -> None:
    if device.platform != Platform.MACOS:
        raise AuthorizationError("wechat channels cookie management requires macos device")


def _require_local_browser_request(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        raise AuthorizationError("wechat channels browser login requires loopback")


def _browser_response(is_open: bool) -> WechatChannelsBrowserLoginStatusResponse:
    return WechatChannelsBrowserLoginStatusResponse(is_open=is_open)


@router.get("/cookies/status", response_model=DataResponse[WechatChannelsCookieStatusResponse])
def wechat_channels_cookie_status(
    device: Device = Depends(get_current_device),
    app_container: AppContainer = Depends(get_container),
) -> dict[str, WechatChannelsCookieStatusResponse]:
    service = WechatChannelsCookieService(app_container.settings)
    return {"data": _response(service.status())}


# Keep GET /cookies as a convenient alias for clients that treat status as the
# collection resource; the documented /status route remains canonical.
@router.get("/cookies", response_model=DataResponse[WechatChannelsCookieStatusResponse], include_in_schema=False)
def wechat_channels_cookie_status_alias(
    device: Device = Depends(get_current_device),
    app_container: AppContainer = Depends(get_container),
) -> dict[str, WechatChannelsCookieStatusResponse]:
    return wechat_channels_cookie_status(device, app_container)


@router.post("/cookies", response_model=DataResponse[WechatChannelsCookieStatusResponse])
async def upload_wechat_channels_cookies(
    file: UploadFile = File(...),
    device: Device = Depends(get_current_device),
    app_container: AppContainer = Depends(get_container),
) -> dict[str, WechatChannelsCookieStatusResponse]:
    _require_macos(device)
    service = WechatChannelsCookieService(app_container.settings)
    content = await file.read(app_container.settings.wechat_channels_cookies_max_bytes + 1)
    return {"data": _response(service.save(content))}


@router.delete("/cookies", response_model=DataResponse[WechatChannelsCookieStatusResponse])
def delete_wechat_channels_cookies(
    device: Device = Depends(get_current_device),
    app_container: AppContainer = Depends(get_container),
) -> dict[str, WechatChannelsCookieStatusResponse]:
    _require_macos(device)
    service = WechatChannelsCookieService(app_container.settings)
    return {"data": _response(service.delete())}


@router.get(
    "/browser-login/status",
    response_model=DataResponse[WechatChannelsBrowserLoginStatusResponse],
)
def wechat_channels_browser_login_status(
    request: Request,
    device: Device = Depends(get_current_device),
    app_container: AppContainer = Depends(get_container),
) -> dict[str, WechatChannelsBrowserLoginStatusResponse]:
    _require_macos(device)
    _require_local_browser_request(request)
    status = app_container.wechat_channels_browser_login_service.status()
    return {"data": _browser_response(status.is_open)}


@router.post(
    "/browser-login/start",
    response_model=DataResponse[WechatChannelsBrowserLoginStatusResponse],
)
def start_wechat_channels_browser_login(
    request: Request,
    device: Device = Depends(get_current_device),
    app_container: AppContainer = Depends(get_container),
) -> dict[str, WechatChannelsBrowserLoginStatusResponse]:
    _require_macos(device)
    _require_local_browser_request(request)
    status = app_container.wechat_channels_browser_login_service.start()
    return {"data": _browser_response(status.is_open)}


@router.post(
    "/browser-login/save",
    response_model=DataResponse[WechatChannelsCookieStatusResponse],
)
def save_wechat_channels_browser_login(
    request: Request,
    device: Device = Depends(get_current_device),
    app_container: AppContainer = Depends(get_container),
) -> dict[str, WechatChannelsCookieStatusResponse]:
    _require_macos(device)
    _require_local_browser_request(request)
    status = app_container.wechat_channels_browser_login_service.save()
    return {"data": _response(status)}


@router.delete(
    "/browser-login",
    response_model=DataResponse[WechatChannelsBrowserLoginStatusResponse],
)
def cancel_wechat_channels_browser_login(
    request: Request,
    device: Device = Depends(get_current_device),
    app_container: AppContainer = Depends(get_container),
) -> dict[str, WechatChannelsBrowserLoginStatusResponse]:
    _require_macos(device)
    _require_local_browser_request(request)
    app_container.wechat_channels_browser_login_service.close()
    return {"data": _browser_response(False)}
