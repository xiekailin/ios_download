from __future__ import annotations

from app.core.errors import ProviderAppError, ProviderUnavailableError
from app.domain.models import ExtractedMedia
from app.extractors.base import ExtractorProvider


class ProviderSelector:
    def __init__(self, providers: list[ExtractorProvider]) -> None:
        self._providers = providers

    def extract(self, url: str) -> ExtractedMedia:
        last_error: Exception | None = None
        for provider in self._providers:
            if not provider.can_handle(url):
                continue
            try:
                return provider.extract(url)
            except ProviderUnavailableError as exc:
                last_error = exc
            except ProviderAppError as exc:
                # Some providers perform authenticated, platform-specific
                # resolution.  Once such a provider recognized the URL, its
                # explicit error must reach the caller instead of being
                # replaced by a generic yt-dlp failure.
                if getattr(provider, "stop_on_error", False):
                    raise
                last_error = exc
        if last_error is not None:
            raise last_error
        raise ProviderUnavailableError("no provider available")
