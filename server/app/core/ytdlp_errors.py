from __future__ import annotations


def extract_ytdlp_error_text(stdout: str = "", stderr: str = "") -> str:
    lines = [line.strip() for line in f"{stderr}\n{stdout}".splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("ERROR:"):
            return line.removeprefix("ERROR:").strip()
    return lines[-1] if lines else "yt-dlp failed"


def is_ytdlp_login_required(error_text: str) -> bool:
    lowered = error_text.lower()
    return any(
        marker in lowered
        for marker in (
            "sign in",
            "login",
            "cookies",
            "not a bot",
            "confirm your age",
            "inappropriate for some users",
            "channel's members",
            "join this channel",
            "members-only",
            "members only",
            "subscriber-only",
            "subscriber only",
            "no video could be found in this tweet",
        )
    )


def ytdlp_safe_error_text(error_text: str) -> str:
    if is_ytdlp_login_required(error_text):
        return "yt-dlp login verification required"
    return error_text


_COOKIE_READ_FAILURE_MARKERS = (
    "could not copy",
    "failed to decrypt",
    "operation not permitted",
    "permission denied",
)


def is_ytdlp_cookie_read_failure(error_text: str) -> bool:
    """yt-dlp 无法读取浏览器 Cookie 库（缺少磁盘权限、库不存在或解密失败），此时重试并未带上任何登录态。"""
    lowered = error_text.lower()
    if "cookies database" in lowered and "could not find" in lowered:
        return True
    return "cookie" in lowered and any(marker in lowered for marker in _COOKIE_READ_FAILURE_MARKERS)


def ytdlp_user_message(error_text: str, *, retried_with_cookie: bool = False) -> str:
    lowered = error_text.lower()
    if is_ytdlp_cookie_read_failure(error_text):
        return "未能读取浏览器的登录 Cookie。请在系统设置中给 XDownloaderMac 开启“完全磁盘访问权限”并重启 App，或导入已登录平台的 cookies.txt 后重试。"
    if is_ytdlp_login_required(error_text):
        if retried_with_cookie:
            return "该平台需要登录验证。已自动尝试使用已配置的登录 Cookie，请确认 Cookie 有效后重试。"
        return "该平台需要登录验证。请在 Mac 端上传已登录平台的 Cookie 后重试。"
    if "http error 429" in lowered or "too many requests" in lowered or "rate limit" in lowered:
        return "平台正在限流，已自动降速重试；仍失败时请稍后再试。"
    if "requested format" in lowered or "format is not available" in lowered or "no video formats" in lowered:
        return "当前视频格式不可用，请稍后重试。"
    if "private" in lowered or "unavailable" in lowered or "has been removed" in lowered or "made this video available" in lowered or ("not available" in lowered and "format" not in lowered):
        return "该视频不可访问，可能已被删除、设为私密或需要权限。"
    if "timed out" in lowered or "timeout" in lowered:
        return "网络超时，请稍后重试。"
    return "下载视频失败，请稍后重试。"
