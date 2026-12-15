from __future__ import annotations

from dataclasses import dataclass
from fastapi import Depends, Header, Request

from app.core.config import Settings
from app.core.errors import AuthenticationError
from app.domain.models import Device
from app.extractors.douyin_browser_provider import DouyinBrowserProvider
from app.extractors.selector import ProviderSelector
from app.extractors.x_provider import XProvider
from app.extractors.ytdlp_provider import YtDlpProvider
from app.extractors.specialized_page_provider import SpecializedPageProvider
from app.extractors.wechat_channels_provider import WechatChannelsProvider
from app.services.artifacts import ArtifactService
from app.services.database import Database
from app.services.devices import DeviceService, RegisterRateLimiter
from app.services.jobs import BackgroundJobRunner, JobService
from app.services.library_sync import LocalLibrarySync
from app.services.repositories import ArtifactRepository, DeviceRepository, JobEventRepository, JobRepository, RegisterAttemptRepository
from app.services.youtube_channel_scan import YouTubeChannelScanService
from app.services.wechat_channels_browser_login import WechatChannelsBrowserLoginService
from app.services.wechat_articles import WechatArticleCollector, WechatArticleExporter, WechatArticleRepository
from app.services.wechat_articles_browser_login import WechatArticlesBrowserLoginService
from app.domain.models import JobType
from app.workers.audio_separation_job_worker import AudioSeparationJobWorker
from app.workers.download_job_worker import DownloadJobWorker


class JobWorkerDispatcher:
    def __init__(self, jobs: JobRepository, download_worker: DownloadJobWorker, audio_worker: AudioSeparationJobWorker) -> None:
        self._jobs = jobs
        self._download_worker = download_worker
        self._audio_worker = audio_worker
        self._selector = download_worker._selector
        self._downloader = download_worker._downloader

    def run(self, job_id: str) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            return
        if job.job_type == JobType.AUDIO_SEPARATION:
            self._audio_worker.run(job_id)
            return
        self._download_worker.run(job_id)


@dataclass(slots=True)
class AppContainer:
    settings: Settings
    database: Database
    device_service: DeviceService
    job_service: JobService
    artifact_service: ArtifactService
    youtube_channel_scan_service: YouTubeChannelScanService
    wechat_channels_browser_login_service: WechatChannelsBrowserLoginService
    wechat_articles_browser_login_service: WechatArticlesBrowserLoginService
    wechat_article_collector: WechatArticleCollector
    wechat_article_repository: WechatArticleRepository
    wechat_article_exporter: WechatArticleExporter

    def close(self) -> None:
        self.wechat_channels_browser_login_service.close()
        self.wechat_articles_browser_login_service.close()
        self.job_service.close()


def build_container() -> AppContainer:
    settings = Settings.from_env()
    settings.ensure_directories()
    database = Database(settings)
    database.initialize()
    device_repository = DeviceRepository(database)
    register_attempt_repository = RegisterAttemptRepository(database)
    job_repository = JobRepository(database)
    artifact_repository = ArtifactRepository(database)
    job_event_repository = JobEventRepository(database)
    selector = ProviderSelector(
        [
            XProvider(),
            WechatChannelsProvider(settings),
            SpecializedPageProvider(settings),
            YtDlpProvider(settings),
            # yt-dlp 被抖音风控拦截时的回退：selector 会在 yt-dlp 失败后继续尝试下一个 provider。
            DouyinBrowserProvider(settings),
        ]
    )
    download_worker = DownloadJobWorker(
        settings=settings,
        jobs=job_repository,
        artifacts=artifact_repository,
        selector=selector,
    )
    audio_worker = AudioSeparationJobWorker(
        settings=settings,
        jobs=job_repository,
        artifacts=artifact_repository,
    )
    worker = JobWorkerDispatcher(job_repository, download_worker, audio_worker)
    runner = BackgroundJobRunner(
        worker,
        max_jobs=settings.worker_max_jobs,
        enabled=settings.worker_enabled,
        download_max_jobs=settings.download_worker_max_jobs,
        audio_separation_max_jobs=settings.audio_separation_worker_max_jobs,
    )
    job_service = JobService(
        job_repository,
        runner,
        artifact_repository,
        job_event_repository,
        settings,
        selector,
        library_sync=LocalLibrarySync(settings, job_repository, artifact_repository, download_worker),
    )
    wechat_article_repository = WechatArticleRepository(database)
    wechat_article_collector = WechatArticleCollector(settings)
    container = AppContainer(
        settings=settings,
        database=database,
        device_service=DeviceService(
            settings,
            device_repository,
            RegisterRateLimiter(settings, register_attempt_repository),
            job_repository=job_repository,
        ),
        job_service=job_service,
        artifact_service=ArtifactService(settings, artifact_repository, job_repository),
        youtube_channel_scan_service=YouTubeChannelScanService(
            settings=settings,
            jobs=job_repository,
            artifacts=artifact_repository,
            local_artifact_path=job_service.safe_local_artifact_path,
        ),
        wechat_channels_browser_login_service=WechatChannelsBrowserLoginService(settings),
        wechat_articles_browser_login_service=WechatArticlesBrowserLoginService(settings),
        wechat_article_collector=wechat_article_collector,
        wechat_article_repository=wechat_article_repository,
        wechat_article_exporter=WechatArticleExporter(settings, wechat_article_repository, wechat_article_collector),
    )
    job_service.recover_interrupted_jobs()
    return container


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def get_current_device(
    authorization: str | None = Header(default=None),
    app_container: AppContainer = Depends(get_container),
) -> Device:
    if authorization is None or not authorization.lower().startswith("bearer "):
        raise AuthenticationError()
    token = authorization.split(" ", maxsplit=1)[1].strip()
    if not token:
        raise AuthenticationError()
    return app_container.device_service.authenticate(token)
