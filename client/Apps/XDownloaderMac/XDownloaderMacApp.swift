import AppCore
import AppKit
import IOKit.pwr_mgt
import IOKit.ps
import Networking
import PDFKit
import PlatformAdapters
import SharedUI
import Storage
import SwiftUI
import UniformTypeIdentifiers
import UserNotifications

private enum MacNativeStyle {
    static let cornerRadius: CGFloat = 8
    static let panelRadius: CGFloat = 10
    static let rowRadius: CGFloat = 8

    static var panelBackground: Color { Color(NSColor.controlBackgroundColor) }
    static var insetBackground: Color { Color(NSColor.textBackgroundColor) }
    static var subtleBackground: Color { Color(NSColor.quaternaryLabelColor).opacity(0.08) }
    static var border: Color { Color(NSColor.separatorColor).opacity(0.55) }

    static func statusColor(_ status: JobStatus) -> Color {
        switch status {
        case .completed:
            .green
        case .failed:
            .red
        case .canceled:
            .secondary
        case .paused:
            .secondary
        case .downloading, .resolving, .resolved, .muxing, .storing:
            .accentColor
        case .created, .queued:
            .orange
        }
    }

    static func statusSymbol(_ status: JobStatus) -> String {
        status.presentationSystemImage
    }

    static func jobTypeSymbol(_ jobType: JobType) -> String {
        jobType.presentationSystemImage
    }
}

@MainActor
private final class MacDownloadActivityAssertion {
    private var assertionID = IOPMAssertionID(0)
    private var isActive = false

    func update(runningJobCount: Int) {
        if runningJobCount > 0 {
            acquire()
        } else {
            release()
        }
    }

    deinit {
        if isActive {
            IOPMAssertionRelease(assertionID)
        }
    }

    private func acquire() {
        guard !isActive else { return }
        var newAssertionID = IOPMAssertionID(0)
        let result = IOPMAssertionCreateWithName(
            kIOPMAssertionTypePreventUserIdleSystemSleep as CFString,
            IOPMAssertionLevel(kIOPMAssertionLevelOn),
            "XDownloader active transfer" as CFString,
            &newAssertionID
        )
        guard result == kIOReturnSuccess else { return }
        assertionID = newAssertionID
        isActive = true
    }

    private func release() {
        guard isActive else { return }
        IOPMAssertionRelease(assertionID)
        assertionID = IOPMAssertionID(0)
        isActive = false
    }
}

private struct TransferSpeedSparkline: View {
    let samples: [TransferSpeedSample]

    var body: some View {
        GeometryReader { geometry in
            let values = samples.map(\.bytesPerSecond)
            let peak = max(values.max() ?? 1, 1)
            let width = max(geometry.size.width, 1)
            let height = max(geometry.size.height, 1)

            ZStack(alignment: .bottomLeading) {
                Rectangle()
                    .fill(MacNativeStyle.subtleBackground)
                Path { path in
                    guard !values.isEmpty else {
                        path.move(to: CGPoint(x: 0, y: height))
                        path.addLine(to: CGPoint(x: width, y: height))
                        return
                    }
                    for (index, value) in values.enumerated() {
                        let x = values.count == 1 ? width : width * CGFloat(index) / CGFloat(values.count - 1)
                        let y = height - (CGFloat(value) / CGFloat(peak)) * height
                        if index == 0 {
                            path.move(to: CGPoint(x: x, y: y))
                        } else {
                            path.addLine(to: CGPoint(x: x, y: y))
                        }
                    }
                }
                .stroke(Color.accentColor, style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
            }
        }
        .frame(height: 64)
        .clipShape(RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))
        .overlay(
            RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius)
                .stroke(MacNativeStyle.border, lineWidth: 1)
        )
    }
}

private enum YouTubeVideoVisibilityFilter: String, CaseIterable, Identifiable, Hashable {
    case all
    case memberOnly
    case regular

    var id: String { rawValue }

    var title: String {
        switch self {
        case .all:
            return "全部"
        case .memberOnly:
            return "会员"
        case .regular:
            return "普通"
        }
    }

    func includes(_ video: YouTubeChannelMemberVideo) -> Bool {
        switch self {
        case .all:
            return true
        case .memberOnly:
            return video.isMemberOnly
        case .regular:
            return !video.isMemberOnly
        }
    }
}

@main
struct XDownloaderMacApp: App {
    @Environment(\.openWindow) private var openWindow
    @State private var store = JobStore(settings: Self.localSettings)
    @State private var selectedJobID: Job.ID?
    @State private var pendingDeleteJob: Job?
    @State private var isClearHistoryConfirmationPresented = false
    @State private var isCreatePanelPresented = false
    @State private var isYouTubeChannelScanPanelPresented = false
    @State private var isWechatChannelsLoginPresented = false
    @State private var isWechatArticlesPresented = false
    @State private var isEpubPDFConverterPresented = false
    @State private var jobSearchText = ""
    @State private var selectedMaterialFilter: MaterialLibraryFilter = .all
    @State private var currentPreview: JobPreview?
    @State private var previewRequestKey: String?
    @State private var selectedPreviewJobType: JobType = .download
    @State private var selectedJobArtifacts: [ArtifactSummary] = []
    @State private var artifactJobID: Job.ID?
    @State private var exportedArtifactURLs: [ArtifactSummary.ID: URL] = [:]
    @State private var artifactLoadErrorMessage: String?
    @State private var activeArtifactActionID: ArtifactSummary.ID?
    /// 主窗口「复制文件」按钮刚复制成功的文件，用于短暂显示「✓ 已复制」。
    @State private var recentlyCopiedArtifactID: ArtifactSummary.ID?
    @State private var recentlyCopiedToken = 0
    /// 最近一次由本 App 放进剪贴板的任务文件。
    @State private var clipboardMark: MenuClipboardMark?
    @State private var retryingJobID: Job.ID?
    @State private var notifiedCompletedJobIDs: Set<Job.ID> = []
    @State private var previousJobStatuses: [Job.ID: JobStatus] = [:]
    @State private var selectedJobLogs: [JobLogEvent] = []
    @State private var logsJobID: Job.ID?
    @State private var logsLoadErrorMessage: String?
    @State private var artifactActionMessage: String?
    @State private var isLogSectionExpanded = false
    @State private var settingsSaveMessage: String?
    @State private var isRestartingBackend = false
    @State private var activeFailureRecoveryJobID: Job.ID?
    @State private var activeQueueActionJobID: Job.ID?
    @State private var isBatchRetryingJobs = false
    @State private var telemetryByJobID: [Job.ID: TransferTelemetry] = [:]
    @State private var submittingYouTubeChannelVideoIDs: Set<YouTubeChannelMemberVideo.ID> = []
    @State private var youtubeVideoVisibilityFilter: YouTubeVideoVisibilityFilter = .all
    @State private var downloadActivityAssertion = MacDownloadActivityAssertion()
    private static let localSettings = makeLocalSettings()
    private static let localSecret = localSettings.localBackendSecret
    private static let localBaseURL = URL(string: "http://127.0.0.1:18767")!
    private let settingsRepository = LocalAppSettingsRepository()
    private let fileExporter = FileExportAdapter()
    private let controller = AppController(
        apiClient: APIClient(baseURL: Self.localSettings.apiBaseURL, localSecret: Self.localSecret),
        registrationStore: LocalRegistrationRepository(tokenStorage: .file),
        jobsStore: LocalMediaRepository(),
        deviceName: "Mac",
        platform: "macos",
        appVersion: "0.1.0"
    )

    private var filteredJobs: [Job] {
        let query = jobSearchText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return store.jobs.filter { job in
            guard selectedMaterialFilter.matches(job) else { return false }
            guard !query.isEmpty else { return true }
            return [
                job.mediaTitle,
                job.authorHandle,
                job.sourceURL,
                jobTypeTitle(job.jobType),
                jobStatusTitle(job.status),
            ]
            .compactMap { $0?.lowercased() }
            .contains { $0.contains(query) }
        }
    }

    private var selectedJob: Job? {
        if let selectedJobID, let selectedJob = store.jobs.first(where: { $0.id == selectedJobID }) {
            return selectedJob
        }
        return store.jobs.first
    }

    private var draftIsWechatChannelsURL: Bool {
        let rawValue = store.draftURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let candidate = AppController.isValidSupportedSourceURL(rawValue)
            ? rawValue
            : (ClipboardURLExtractor.firstSupportedURL(in: rawValue) ?? "")
        guard let host = URL(string: candidate)?.host?.lowercased() else { return false }
        return host == "weixin.qq.com" || host == "channels.weixin.qq.com"
    }

    private var visibleSelectedJob: Job? {
        if let selectedJob, filteredJobs.contains(where: { $0.id == selectedJob.id }) {
            return selectedJob
        }
        return filteredJobs.first
    }

    private var completedJobs: [Job] {
        filteredJobs.filter { $0.status == .completed }
    }

    private var activeJobs: [Job] {
        filteredJobs.filter { !$0.status.isTerminal }
    }

    private var queueOverview: JobQueueOverview {
        JobQueueOverview(jobs: filteredJobs)
    }

    private var systemQueueOverview: JobQueueOverview {
        JobQueueOverview(jobs: store.jobs)
    }

    private var runningJobs: [Job] {
        activeJobs.filter { JobQueueLane.lane(for: $0.status) == .running }
    }

    private var queuedJobs: [Job] {
        activeJobs.filter { JobQueueLane.lane(for: $0.status) == .queued }
    }

    private var pausedJobs: [Job] {
        activeJobs.filter { JobQueueLane.lane(for: $0.status) == .paused }
    }

    private var attentionJobs: [Job] {
        filteredJobs.filter { $0.status == .failed || $0.status == .canceled }
    }

    private var retryableJobs: [Job] {
        store.jobs.filter { $0.status == .failed || $0.status == .canceled }
    }

    private var menuBarTitle: String {
        if systemQueueOverview.runningCount > 0 {
            return "\(systemQueueOverview.runningCount) 下载中"
        }
        if systemQueueOverview.queuedCount > 0 {
            return "\(systemQueueOverview.queuedCount) 排队中"
        }
        if store.backendHealthStatus == .unhealthy {
            return "后端未连接"
        }
        return "XDownloader"
    }

    private var menuBarSystemImage: String {
        if systemQueueOverview.runningCount > 0 {
            return "arrow.down.circle.fill"
        }
        if systemQueueOverview.queuedCount > 0 {
            return "clock.fill"
        }
        if store.backendHealthStatus == .unhealthy {
            return "xmark.circle.fill"
        }
        return "tray.full"
    }

    private static func makeLocalSettings() -> AppSettings {
        let repository = LocalAppSettingsRepository()
        var settings = (try? repository.loadSettings()) ?? AppSettings()
        let supportDirectory = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appending(path: "XDownloader", directoryHint: .isDirectory)
        let secretURL = supportDirectory.appending(path: "local_backend_secret")
        if let secret = try? String(contentsOf: secretURL, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines), !secret.isEmpty {
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: secretURL.path)
            settings.apiBaseURL = localBaseURL
            settings.localBackendSecret = secret
            try? repository.saveSettings(settings)
            return settings
        }
        let secret = settings.localBackendSecret.isEmpty ? LocalBackendLauncher.makeLocalSecret() : settings.localBackendSecret
        try? FileManager.default.createDirectory(at: supportDirectory, withIntermediateDirectories: true)
        try? secret.write(to: secretURL, atomically: true, encoding: .utf8)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: secretURL.path)
        settings.apiBaseURL = localBaseURL
        settings.localBackendSecret = secret
        try? repository.saveSettings(settings)
        return settings
    }

    private var downloadPerformanceBinding: Binding<DownloadPerformanceSettings> {
        Binding(
            get: { store.settings.downloadPerformance },
            set: { saveDownloadPerformanceSettings($0) }
        )
    }

    private func makeLocalBackendLauncher() -> LocalBackendLauncher {
        let performanceSettings = store.settings.downloadPerformance.resolvedForCurrentDevice(
            isExternalPowerConnected: isExternalPowerConnected()
        )
        return LocalBackendLauncher(
            environment: LocalBackendLauncher.defaultEnvironment(performanceSettings: performanceSettings),
            localSecret: store.settings.localBackendSecret
        )
    }

    private func saveDownloadPerformanceSettings(_ performance: DownloadPerformanceSettings) {
        var settings = store.settings
        settings.apiBaseURL = Self.localBaseURL
        settings.localBackendSecret = Self.localSecret
        settings.downloadPerformance = performance
        do {
            try settingsRepository.saveSettings(settings)
            store.setSettings(settings)
            settingsSaveMessage = "已保存，重启后端后生效。"
        } catch {
            store.setError("保存设置失败：\(error.localizedDescription)")
        }
    }

    private func resetDownloadPerformanceSettings() {
        saveDownloadPerformanceSettings(.balanced)
    }

    private func conservativeRecoveryPerformanceSettings() -> DownloadPerformanceSettings {
        var settings = DownloadPerformanceSettings.defaults(for: .lowPower)
        let current = store.settings.downloadPerformance
        settings.nightDownloadEnabled = current.nightDownloadEnabled
        settings.nightDownloadStartHour = current.nightDownloadStartHour
        settings.nightDownloadEndHour = current.nightDownloadEndHour
        return settings
    }

    private func automaticDownloadPerformanceSettings() -> DownloadPerformanceSettings {
        DownloadPerformanceSettings.automaticDefaultsForCurrentDevice(
            isExternalPowerConnected: isExternalPowerConnected()
        )
    }

    private func isExternalPowerConnected() -> Bool {
        guard let powerSourceInfo = IOPSCopyPowerSourcesInfo()?.takeRetainedValue(),
              let powerSourceType = IOPSGetProvidingPowerSourceType(powerSourceInfo)?.takeUnretainedValue() as String? else {
            return true
        }
        return powerSourceType != (kIOPSBatteryPowerValue as String)
    }

    private func restartBackendForCurrentSettings() {
        Task {
            isRestartingBackend = true
            defer { isRestartingBackend = false }
            do {
                let status = try await makeLocalBackendLauncher().restartAndCheckHealth()
                store.setBackendHealthStatus(status)
                if status == .healthy {
                    settingsSaveMessage = "后端已重启，配置已生效。"
                    store.setError(nil)
                }
            } catch {
                store.setBackendHealthStatus(.unhealthy)
                store.setError(error.localizedDescription)
            }
        }
    }

    private func selectAudioFileForSeparation() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = ["mp3", "wav", "m4a", "aac", "flac"].compactMap { UTType(filenameExtension: $0) }
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        if panel.runModal() == .OK, let url = panel.url {
            Task {
                if let job = await controller.submitAudioSeparation(fileURL: url, store: store) {
                    selectedJobID = job.id
                    isCreatePanelPresented = false
                }
            }
        }
    }

    private func startApp() async {
        await ensureBackendConnection(reportsErrors: true)
        await controller.start(store: store)
        let hadRegistration = store.registration != nil
        _ = await controller.refreshWechatChannelsCookieStatus(store: store)
        // 钥匙串凭证丢失（如 App 重签名）时，start 拿不到注册信息会跳过拉取列表；
        // 上一步会重新注册（后端随之接管旧记录），这里补拉一次，重启后记录立即可见。
        if !hadRegistration, store.registration != nil {
            await controller.refreshJobs(store: store)
        }
    }

    private func startWechatChannelsLogin() async -> Bool {
        let status = await controller.startWechatChannelsBrowserLogin(store: store)
        return status?.isOpen == true
    }

    private func saveWechatChannelsLogin() async -> String? {
        let status = await controller.saveWechatChannelsBrowserLogin(store: store)
        if status?.isConfigured == true {
            return nil
        }
        return store.errorMessage ?? "尚未检测到登录，请在 Chromium 中完成登录后再试。"
    }

    private func cancelWechatChannelsLogin() async {
        _ = await controller.cancelWechatChannelsBrowserLogin(store: store)
    }

    private func clearWechatChannelsLogin() async -> Bool {
        let status = await controller.deleteWechatChannelsCookies(store: store)
        return status?.isConfigured == false
    }

    private func ensureBackendConnection(reportsErrors: Bool) async {
        do {
            let status = try await makeLocalBackendLauncher().startAndCheckHealth()
            store.setBackendHealthStatus(status)
            if status == .healthy {
                store.setError(nil)
            }
        } catch {
            store.setBackendHealthStatus(.unhealthy)
            if reportsErrors {
                store.setError(error.localizedDescription)
            }
        }
    }

    private func refreshBackendHealth(startIfNeeded: Bool = false) async {
        if startIfNeeded {
            await ensureBackendConnection(reportsErrors: true)
            return
        }
        let status = await makeLocalBackendLauncher().checkHealth()
        store.setBackendHealthStatus(status)
        if status == .healthy {
            store.setError(nil)
        }
    }

    private func requestNotificationAuthorization() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    private func updateCompletionNotifications(for jobs: [Job]) {
        if previousJobStatuses.isEmpty {
            previousJobStatuses = Dictionary(uniqueKeysWithValues: jobs.map { ($0.id, $0.status) })
            notifiedCompletedJobIDs.formUnion(jobs.filter { $0.status == .completed }.map(\.id))
            return
        }
        for job in jobs where job.status == .completed && !notifiedCompletedJobIDs.contains(job.id) {
            if previousJobStatuses[job.id] != .completed {
                notifiedCompletedJobIDs.insert(job.id)
                handleNewlyCompletedJob(job)
            }
        }
        previousJobStatuses = Dictionary(uniqueKeysWithValues: jobs.map { ($0.id, $0.status) })
    }

    private func recordTransferTelemetry(for jobs: [Job]) {
        let currentJobIDs = Set(jobs.map(\.id))
        var nextTelemetry = telemetryByJobID.filter { currentJobIDs.contains($0.key) }
        for job in jobs {
            let telemetry = nextTelemetry[job.id] ?? TransferTelemetry()
            nextTelemetry[job.id] = telemetry.recording(job: job)
        }
        telemetryByJobID = nextTelemetry
    }

    private func updateSystemDownloadActivity(for jobs: [Job]) {
        let overview = JobQueueOverview(jobs: jobs)
        downloadActivityAssertion.update(runningJobCount: overview.runningCount)
    }

    /// 菜单栏快捷下载：临时借用 draftURL 走与主窗口一致的提交流程，提交后恢复主窗口原有草稿。
    /// 返回 nil 表示提交成功，否则返回给用户看的错误信息。
    private func submitQuickDownload(rawURL: String, jobType: JobType) async -> String? {
        guard !store.isLoading else {
            return "正在处理其他请求，请稍后再试。"
        }
        let previousDraft = store.draftURL
        store.draftURL = rawURL
        let job: Job?
        switch jobType {
        case .audioDownload:
            job = await controller.submitAudioDownloadURL(store: store)
        default:
            job = await controller.submitCurrentURL(store: store)
        }
        store.draftURL = previousDraft
        guard let job else {
            return store.errorMessage ?? "提交失败，请稍后重试。"
        }
        selectedJobID = job.id
        return nil
    }

    private func showMainWindow() {
        openWindow(id: "main")
        NSApp.activate(ignoringOtherApps: true)
        NSApp.windows.first { $0.canBecomeMain }?.makeKeyAndOrderFront(nil)
    }

    /// 任务刚完成时：下载类任务自动把成品文件放进剪贴板（等同点「复制文件」），再发完成通知。
    private func handleNewlyCompletedJob(_ job: Job) {
        Task {
            let copiedFileName = await autoCopyCompletedArtifact(for: job)
            sendCompletionNotification(for: job, copiedFileName: copiedFileName)
        }
    }

    /// 返回已复制到剪贴板的文件名；无法确定唯一文件或复制失败时返回 nil，不打扰用户、不弹错误。
    private func autoCopyCompletedArtifact(for job: Job) async -> String? {
        guard let fileName = await copyPrimaryArtifactFile(for: job) else { return nil }
        if visibleSelectedJob?.id == job.id {
            artifactActionMessage = "已自动复制：\(fileName)"
        }
        return fileName
    }

    /// 菜单栏「最近完成」里的复制按钮：返回 nil 表示成功，否则返回错误信息。
    private func copyJobFileFromMenu(_ job: Job) async -> String? {
        guard await copyPrimaryArtifactFile(for: job) != nil else {
            return "复制失败，请在主窗口中查看文件。"
        }
        return nil
    }

    /// 把下载/音频任务的主文件（视频优先）复制到剪贴板，成功返回文件名。
    private func copyPrimaryArtifactFile(for job: Job) async -> String? {
        guard job.jobType == .download || job.jobType == .audioDownload else { return nil }
        guard let token = store.registration?.accessToken else { return nil }
        guard let artifacts = try? await controller.listJobArtifacts(jobID: job.id, token: token) else { return nil }
        let mediaArtifacts = artifacts.filter { $0.role == .media }
        let preferred = job.jobType == .download ? mediaArtifacts.first(where: \.isPlayableVideo) : nil
        guard let artifact = preferred ?? mediaArtifacts.first else { return nil }
        let url: URL
        if let localPath = artifact.localPath, FileManager.default.fileExists(atPath: localPath) {
            url = URL(fileURLWithPath: localPath)
        } else {
            let candidates = fileExporter.existingExportCandidates(for: artifact.fileName, mimeType: artifact.mimeType, fileSize: artifact.fileSize)
            guard candidates.count == 1, let candidate = candidates.first else { return nil }
            url = candidate
        }
        guard fileExporter.copyFileToPasteboard(url) else { return nil }
        clipboardMark = MenuClipboardMark(jobID: job.id, changeCount: NSPasteboard.general.changeCount)
        return artifact.fileName
    }

    private func sendCompletionNotification(for job: Job, copiedFileName: String? = nil) {
        let content = UNMutableNotificationContent()
        if let copiedFileName {
            content.title = "下载完成，已复制文件"
            content.body = "\(copiedFileName) 已在剪贴板，可直接粘贴发送。"
        } else {
            content.title = "素材已保存"
            content.body = "打开 XDownloader 查看和操作文件。"
        }
        content.sound = .default
        let request = UNNotificationRequest(identifier: "xdl-completed-\(job.id)", content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request)
    }

    private func refreshBackendHealthPeriodically() async {
        while !Task.isCancelled {
            try? await Task.sleep(for: .seconds(10))
            await refreshBackendHealth(startIfNeeded: store.backendHealthStatus == .unhealthy)
        }
    }

    private func loadJobLogs(for job: Job?) async {
        let loadingJobID = job?.id
        guard let job else {
            selectedJobLogs = []
            logsLoadErrorMessage = nil
            logsJobID = nil
            return
        }
        guard let token = store.registration?.accessToken else {
            guard visibleSelectedJob?.id == loadingJobID else { return }
            selectedJobLogs = []
            logsLoadErrorMessage = "设备初始化失败，请刷新后重试。"
            logsJobID = loadingJobID
            return
        }
        logsJobID = nil
        logsLoadErrorMessage = nil
        do {
            let result = try await controller.listJobLogs(jobID: job.id, token: token)
            guard visibleSelectedJob?.id == job.id else { return }
            selectedJobLogs = result.items
            logsJobID = job.id
        } catch {
            guard visibleSelectedJob?.id == job.id else { return }
            selectedJobLogs = []
            logsLoadErrorMessage = error.localizedDescription
            logsJobID = job.id
        }
    }

    private func loadArtifacts(for job: Job?) async {
        let loadingJobID = job?.id
        artifactActionMessage = nil
        guard let job, job.status == .completed else {
            guard visibleSelectedJob?.id == loadingJobID else { return }
            selectedJobArtifacts = []
            artifactLoadErrorMessage = nil
            artifactJobID = loadingJobID
            return
        }
        guard let token = store.registration?.accessToken else {
            guard visibleSelectedJob?.id == loadingJobID else { return }
            selectedJobArtifacts = []
            artifactLoadErrorMessage = "设备初始化失败，请刷新后重试。"
            artifactJobID = loadingJobID
            return
        }
        artifactJobID = nil
        artifactLoadErrorMessage = nil
        do {
            let artifacts = try await controller.listJobArtifacts(jobID: job.id, token: token)
            guard visibleSelectedJob?.id == job.id else { return }
            selectedJobArtifacts = artifacts
            artifactJobID = job.id
        } catch {
            guard visibleSelectedJob?.id == job.id else { return }
            selectedJobArtifacts = []
            artifactLoadErrorMessage = error.localizedDescription
            artifactJobID = job.id
            store.setError(error.localizedDescription)
        }
    }

    private func localURL(for artifact: ArtifactSummary) -> URL? {
        if let url = exportedArtifactURLs[artifact.id], FileManager.default.fileExists(atPath: url.path) {
            return url
        }
        if let localPath = artifact.localPath, FileManager.default.fileExists(atPath: localPath) {
            let url = URL(fileURLWithPath: localPath)
            exportedArtifactURLs[artifact.id] = url
            return url
        }
        let candidates = fileExporter.existingExportCandidates(for: artifact.fileName, mimeType: artifact.mimeType, fileSize: artifact.fileSize)
        if candidates.count == 1, let url = candidates.first {
            exportedArtifactURLs[artifact.id] = url
            return url
        }
        if candidates.count > 1 {
            store.setError("找到多个同名文件，请先在 Finder 中确认要操作的文件。")
            return nil
        }
        store.setError("找不到本地文件，请刷新任务列表后重试。")
        return nil
    }

    private func copyArtifactFile(_ artifact: ArtifactSummary) {
        Task {
            activeArtifactActionID = artifact.id
            artifactActionMessage = nil
            defer { activeArtifactActionID = nil }
            guard let url = localURL(for: artifact) else { return }
            if fileExporter.copyFileToPasteboard(url) {
                artifactActionMessage = "已复制：\(artifact.fileName)"
                clipboardMark = MenuClipboardMark(jobID: artifact.jobID, changeCount: NSPasteboard.general.changeCount)
                flashCopiedState(for: artifact.id)
            } else {
                store.setError("复制文件失败，请重试。")
            }
        }
    }

    /// 「复制文件」按钮原地变成「✓ 已复制」，1.5 秒后恢复。
    private func flashCopiedState(for artifactID: ArtifactSummary.ID) {
        recentlyCopiedToken += 1
        let token = recentlyCopiedToken
        withAnimation(.snappy(duration: 0.25)) { recentlyCopiedArtifactID = artifactID }
        Task {
            try? await Task.sleep(for: .seconds(1.5))
            guard token == recentlyCopiedToken else { return }
            withAnimation(.snappy(duration: 0.25)) { recentlyCopiedArtifactID = nil }
        }
    }

    private func revealArtifactInFinder(_ artifact: ArtifactSummary) {
        Task {
            activeArtifactActionID = artifact.id
            artifactActionMessage = nil
            defer { activeArtifactActionID = nil }
            guard let url = localURL(for: artifact) else { return }
            fileExporter.revealInFinder(url)
            artifactActionMessage = "已在 Finder 中定位：\(artifact.fileName)"
        }
    }

    private func openArtifactVideo(_ artifact: ArtifactSummary) {
        Task {
            activeArtifactActionID = artifact.id
            artifactActionMessage = nil
            defer { activeArtifactActionID = nil }
            guard let url = localURL(for: artifact) else { return }
            if fileExporter.openInDefaultApp(url) {
                artifactActionMessage = "已打开：\(artifact.fileName)"
            } else {
                store.setError("打开视频失败，请重试。")
            }
        }
    }

    private func copyArtifactPath(_ artifact: ArtifactSummary) {
        guard let url = localURL(for: artifact) else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(url.path, forType: .string)
        artifactActionMessage = "已复制路径：\(artifact.fileName)"
    }

    private func videoThumbnailImage(for artifact: ArtifactSummary) -> NSImage? {
        guard let thumbnailLocalPath = artifact.thumbnailLocalPath else { return nil }
        let url = URL(fileURLWithPath: thumbnailLocalPath)
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        return NSImage(contentsOf: url)
    }

    private func jobTypeTitle(_ jobType: JobType) -> String {
        jobType.presentationTitle
    }

    private func jobStatusTitle(_ status: JobStatus) -> String {
        status.presentationTitle
    }

    private func sidebarRow(_ job: Job) -> some View {
        HStack(alignment: .center, spacing: 9) {
            Image(systemName: MacNativeStyle.statusSymbol(job.status))
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(MacNativeStyle.statusColor(job.status))
                .frame(width: 18, height: 18)

            VStack(alignment: .leading, spacing: 3) {
                Text(job.mediaTitle ?? job.sourceURL)
                    .font(.callout.weight(.medium))
                    .lineLimit(1)
                    .foregroundStyle(.primary)

                HStack(spacing: 6) {
                    Image(systemName: MacNativeStyle.jobTypeSymbol(job.jobType))
                    Text(jobTypeTitle(job.jobType))
                    Text("·")
                    Text(jobStatusTitle(job.status))
                    if job.priority != 0, !job.status.isTerminal {
                        Text("·")
                        Text("优先 \(job.priority)")
                            .monospacedDigit()
                    }
                    if let speed = job.speedText, !job.status.isTerminal {
                        Text("·")
                        Text(speed)
                            .monospacedDigit()
                    }
                }
                .font(.caption2)
                .foregroundStyle(job.status == .failed ? .red : .secondary)

                if !job.status.isTerminal {
                    ProgressView(value: job.progressFraction, total: 1)
                        .controlSize(.small)
                        .tint(MacNativeStyle.statusColor(job.status))
                }
            }
            Spacer(minLength: 6)
            if !job.status.isTerminal {
                Text(job.progressText)
                    .font(.caption2.monospacedDigit().weight(.medium))
                    .foregroundStyle(.secondary)
                    .frame(width: 34, alignment: .trailing)
            }
        }
        .padding(.vertical, 3)
    }

    private func activeSidebarRow(_ job: Job) -> some View {
        sidebarRow(job)
            .tag(job.id)
            .contextMenu {
                activeJobContextMenu(for: job)
            }
    }

    @ViewBuilder
    private func activeJobContextMenu(for job: Job) -> some View {
        if job.status == .queued {
            Button("暂停") {
                pauseQueuedJob(job)
            }
        }
        if job.status == .paused {
            Button("继续") {
                resumeQueuedJob(job)
            }
        }
        Button("取消任务", role: .destructive) {
            cancelActiveJob(job)
        }
    }

    private var sidebarHeader: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("素材库")
                        .font(.headline.weight(.semibold))
                    Text("\(filteredJobs.count) 个项目")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button {
                    isCreatePanelPresented = true
                } label: {
                    Image(systemName: "plus")
                }
                .buttonStyle(.borderless)
                .accessibilityLabel("新建任务")
            }

            Picker("筛选", selection: $selectedMaterialFilter) {
                ForEach(MaterialLibraryFilter.allCases) { filter in
                    Text(filter.title).tag(filter)
                }
            }
            .labelsHidden()
            .pickerStyle(.menu)
            .frame(maxWidth: .infinity, alignment: .leading)

            queueOverviewPanel(queueOverview)
        }
        .padding(.horizontal, 12)
        .padding(.top, 12)
        .padding(.bottom, 8)
    }

    @ViewBuilder
    private func queueOverviewPanel(_ overview: JobQueueOverview) -> some View {
        if overview.totalActiveCount > 0 {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    queueOverviewMetric("处理", count: overview.runningCount, color: .accentColor)
                    queueOverviewMetric("排队", count: overview.queuedCount, color: .orange)
                    queueOverviewMetric("暂停", count: overview.pausedCount, color: .secondary)
                }

                if !overview.platformSummaries.isEmpty {
                    Divider()
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(overview.platformSummaries.prefix(3)) { item in
                            HStack(spacing: 6) {
                                Text(item.title)
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                                Spacer(minLength: 8)
                                Text("\(item.count)")
                                    .monospacedDigit()
                                    .foregroundStyle(.secondary)
                            }
                            .font(.caption2)
                        }
                    }
                }
            }
            .padding(9)
            .background(MacNativeStyle.subtleBackground, in: RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))
            .overlay(
                RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius)
                    .stroke(MacNativeStyle.border.opacity(0.7), lineWidth: 1)
            )
        }
    }

    private func queueOverviewMetric(_ title: String, count: Int, color: Color) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text("\(count)")
                .font(.caption.monospacedDigit().weight(.semibold))
                .foregroundStyle(color)
            Text(title)
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var sidebarFooter: some View {
        VStack(spacing: 8) {
            Divider()
            if !retryableJobs.isEmpty {
                Button {
                    batchRetryFailedJobs()
                } label: {
                    Label(isBatchRetryingJobs ? "正在重试…" : "批量重试失败任务", systemImage: "arrow.clockwise.circle")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderless)
                .controlSize(.regular)
                .disabled(store.isLoading || isBatchRetryingJobs)
                .padding(.horizontal, 12)
            }
            Button(role: .destructive) {
                isClearHistoryConfirmationPresented = true
            } label: {
                Label("清理全部历史", systemImage: "trash")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderless)
            .controlSize(.regular)
            .disabled(store.jobs.isEmpty || store.isLoading)
            .padding(.horizontal, 12)
            .padding(.bottom, 10)
        }
    }

    private func jobHeader(_ job: Job) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: MacNativeStyle.jobTypeSymbol(job.jobType))
                .font(.system(size: 17, weight: .semibold))
                .foregroundStyle(MacNativeStyle.statusColor(job.status))
                .frame(width: 30, height: 30)
                .background(MacNativeStyle.statusColor(job.status).opacity(0.12), in: RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))

            VStack(alignment: .leading, spacing: 6) {
                Text(job.mediaTitle ?? job.sourceURL)
                    .font(.title3.weight(.semibold))
                    .lineLimit(2)

                HStack(spacing: 8) {
                    Text(jobTypeTitle(job.jobType))
                    Text("·")
                    Text(jobStatusTitle(job.status))
                    if let author = job.authorHandle {
                        Text("·")
                        Text(author)
                    }
                    Text("·")
                    Text(job.sourceURL)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                .font(.caption)
                .foregroundStyle(.secondary)
            }
            Spacer()
            TaskStatusBadge(status: job.status)
        }
    }

    private func queueManagementSection(for job: Job) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) {
                    queueStatusActions(for: job)
                }
                VStack(alignment: .leading, spacing: 8) {
                    queueStatusActions(for: job)
                }
            }

            if job.status == .queued || job.status == .paused {
                HStack(spacing: 10) {
                    Label("优先级 \(job.priority)", systemImage: "flag")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .frame(minWidth: 92, alignment: .leading)

                    Button {
                        setPriority(for: job, value: job.priority + 10)
                    } label: {
                        Label("提高", systemImage: "arrow.up.circle")
                    }
                    .controlSize(.small)
                    .disabled(store.isLoading || activeQueueActionJobID != nil || job.priority >= 100)

                    Button {
                        setPriority(for: job, value: job.priority - 10)
                    } label: {
                        Label("降低", systemImage: "arrow.down.circle")
                    }
                    .controlSize(.small)
                    .disabled(store.isLoading || activeQueueActionJobID != nil || job.priority <= -100)

                    Button {
                        setPriority(for: job, value: 0)
                    } label: {
                        Label("重置", systemImage: "arrow.counterclockwise")
                    }
                    .controlSize(.small)
                    .disabled(store.isLoading || activeQueueActionJobID != nil || job.priority == 0)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func speedTelemetrySection(for job: Job) -> some View {
        let telemetry = telemetryByJobID[job.id] ?? TransferTelemetry()
        let bottleneck = telemetry.bottleneck(for: job)
        return VStack(alignment: .leading, spacing: 10) {
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), alignment: .leading)], alignment: .leading, spacing: 8) {
                speedMetric("实时", value: job.speedText ?? "0 KB/s", systemImage: "speedometer")
                speedMetric("平均", value: telemetry.averageSpeedText, systemImage: "chart.line.uptrend.xyaxis")
                speedMetric("峰值", value: telemetry.peakSpeedText, systemImage: "bolt")
            }

            Label(bottleneck.title, systemImage: bottleneck.systemImage)
                .font(.caption.weight(.medium))
                .foregroundStyle(MacNativeStyle.statusColor(job.status))

            TransferSpeedSparkline(samples: telemetry.samples)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func speedMetric(_ title: String, value: String, systemImage: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: systemImage)
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(width: 16)
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
                Text(value)
                    .font(.caption.monospacedDigit().weight(.medium))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
            }
        }
        .padding(8)
        .background(MacNativeStyle.subtleBackground, in: RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))
    }

    @ViewBuilder
    private func queueStatusActions(for job: Job) -> some View {
        if activeQueueActionJobID == job.id {
            ProgressView()
                .controlSize(.small)
        }
        if job.status == .queued {
            Button {
                pauseQueuedJob(job)
            } label: {
                Label("暂停", systemImage: "pause.circle")
            }
            .buttonStyle(.bordered)
            .disabled(store.isLoading || activeQueueActionJobID != nil)
        }
        if job.status == .paused {
            Button {
                resumeQueuedJob(job)
            } label: {
                Label("继续", systemImage: "play.circle")
            }
            .buttonStyle(.borderedProminent)
            .disabled(store.isLoading || activeQueueActionJobID != nil)
        }
        if !job.status.isTerminal {
            Button(role: .destructive) {
                cancelActiveJob(job)
            } label: {
                Label("取消任务", systemImage: "xmark.circle")
            }
            .buttonStyle(.bordered)
            .disabled(store.isLoading || activeQueueActionJobID != nil)
        }
    }

    private func inspectorSection<Content: View>(
        _ title: String,
        systemImage: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Label(title, systemImage: systemImage)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.primary)
            content()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 12)
    }

    private func failureRecoveryAdviceCard(_ advice: FailureRecoveryAdvice, for job: Job) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "wrench.and.screwdriver.fill")
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(.red)
                .frame(width: 22, height: 22)
                .background(Color.red.opacity(0.12), in: RoundedRectangle(cornerRadius: 6))

            VStack(alignment: .leading, spacing: 6) {
                Text(advice.title)
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(.primary)
                    .lineLimit(2)

                Text(advice.detail)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)

                HStack(spacing: 8) {
                    Button {
                        performFailureRecovery(advice.action, for: job)
                    } label: {
                        if activeFailureRecoveryJobID == job.id {
                            Label("处理中…", systemImage: "clock")
                        } else {
                            Label(advice.actionTitle, systemImage: recoveryActionSystemImage(advice.action))
                        }
                    }
                    .controlSize(.small)
                    .buttonStyle(.borderedProminent)
                    .disabled(store.isLoading || retryingJobID != nil || activeFailureRecoveryJobID != nil)

                    if let secondaryAction = advice.secondaryAction,
                       let secondaryActionTitle = advice.secondaryActionTitle {
                        Button {
                            performFailureRecovery(secondaryAction, for: job)
                        } label: {
                            Label(secondaryActionTitle, systemImage: recoveryActionSystemImage(secondaryAction))
                        }
                        .controlSize(.small)
                        .buttonStyle(.bordered)
                        .disabled(store.isLoading || retryingJobID != nil || activeFailureRecoveryJobID != nil)
                    }
                }
                .padding(.top, 2)
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.red.opacity(0.05), in: RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))
        .overlay(
            RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius)
                .stroke(Color.red.opacity(0.18), lineWidth: 1)
        )
    }

    private func jobLogsSection(for job: Job) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Spacer()
                Button("刷新日志") {
                    Task { await loadJobLogs(for: job) }
                }
                .controlSize(.small)
                .disabled(logsJobID == nil)
            }
            if logsJobID != job.id {
                ProgressView("正在加载日志…")
                    .controlSize(.small)
            } else if let logsLoadErrorMessage {
                Text("日志加载失败：\(logsLoadErrorMessage)")
                    .font(.footnote)
                    .foregroundStyle(.red)
            } else if selectedJobLogs.isEmpty {
                Text("暂无日志，任务开始后会显示关键步骤。")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            } else {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(selectedJobLogs) { event in
                        HStack(alignment: .top, spacing: 10) {
                            Text(event.createdAtText)
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.tertiary)
                                .frame(width: 72, alignment: .leading)
                            Text(event.levelTitle)
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(event.level == "error" ? .red : .secondary)
                                .frame(width: 46, alignment: .leading)
                            Text(event.message)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel("时间 \(event.createdAtText)，级别 \(event.levelTitle)，内容 \(event.message)")
                    }
                }
                .padding(10)
                .background(MacNativeStyle.insetBackground, in: RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))
                .overlay(
                    RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius)
                        .stroke(MacNativeStyle.border, lineWidth: 1)
                )
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func artifactActionsSection(for job: Job) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            if artifactJobID != job.id {
                ProgressView("正在加载文件…")
                    .controlSize(.small)
            } else if let artifactLoadErrorMessage {
                VStack(alignment: .leading, spacing: 8) {
                    Text("文件加载失败：\(artifactLoadErrorMessage)")
                        .font(.footnote)
                        .foregroundStyle(.red)
                    Button("重试") {
                        Task { await loadArtifacts(for: job) }
                    }
                }
            } else if selectedJobArtifacts.isEmpty {
                Text("暂无可操作文件。")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            } else {
                ForEach(selectedJobArtifacts) { artifact in
                    artifactActionRow(artifact, for: job)
                }
                if let artifactActionMessage {
                    Text(artifactActionMessage)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private func existingExportMessage(for artifact: ArtifactSummary) -> String? {
        guard artifact.localPath == nil else { return nil }
        let candidates = fileExporter.existingExportCandidates(for: artifact.fileName, mimeType: artifact.mimeType, fileSize: artifact.fileSize)
        guard !candidates.isEmpty else { return nil }
        return candidates.count == 1 ? "下载目录已有同名文件，将复用现有文件。" : "下载目录已有 \(candidates.count) 个同名文件，请在 Finder 中确认后操作。"
    }

    private func artifactActionButtons(_ artifact: ArtifactSummary, for job: Job, axis: Axis) -> some View {
        let layout = axis == .horizontal ? AnyLayout(HStackLayout(spacing: 8)) : AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
        return layout {
            if activeArtifactActionID == artifact.id {
                ProgressView()
                    .controlSize(.small)
                    .accessibilityLabel("正在处理文件")
            }
            if job.jobType == .download, artifact.isPlayableVideo {
                Button {
                    openArtifactVideo(artifact)
                } label: {
                    Label("播放", systemImage: "play.fill")
                }
                .buttonStyle(.borderedProminent)
                .disabled(activeArtifactActionID != nil)
            }
            Button {
                copyArtifactFile(artifact)
            } label: {
                let isCopied = recentlyCopiedArtifactID == artifact.id
                Label(isCopied ? "已复制" : "复制文件", systemImage: isCopied ? "checkmark" : "doc.on.doc")
                    .contentTransition(.symbolEffect(.replace))
                    .id(isCopied)
                    .transition(.menuBlurFade)
            }
            .buttonStyle(.bordered)
            .tint(recentlyCopiedArtifactID == artifact.id ? .green : nil)
            .disabled(activeArtifactActionID != nil)
            Button {
                revealArtifactInFinder(artifact)
            } label: {
                Label("Finder", systemImage: "folder")
            }
            .buttonStyle(.bordered)
            .disabled(activeArtifactActionID != nil)
            Button {
                copyArtifactPath(artifact)
            } label: {
                Label("复制路径", systemImage: "link")
            }
            .buttonStyle(.bordered)
            .disabled(activeArtifactActionID != nil)
        }
    }

    private func artifactActionRow(_ artifact: ArtifactSummary, for job: Job) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            if job.jobType == .download, artifact.isPlayableVideo, let image = videoThumbnailImage(for: artifact) {
                Image(nsImage: image)
                    .resizable()
                    .aspectRatio(contentMode: .fit)
                    .frame(maxWidth: .infinity, maxHeight: 220, alignment: .leading)
                    .clipShape(RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))
            }
            VStack(alignment: .leading, spacing: 4) {
                Text(artifact.fileName)
                    .font(.subheadline.weight(.semibold))
                    .lineLimit(2)
                if let details = artifact.mediaDetailsText {
                    Text(details)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                if let message = existingExportMessage(for: artifact) {
                    Text(message)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), alignment: .leading)], alignment: .leading, spacing: 8) {
                ForEach(Array(artifact.detailItems.enumerated()), id: \.offset) { _, item in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.label)
                            .font(.caption2)
                            .foregroundStyle(.tertiary)
                        Text(item.value)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(item.label == "本地路径" ? 2 : 1)
                            .truncationMode(.middle)
                    }
                }
            }
            .padding(10)
            .background(MacNativeStyle.subtleBackground, in: RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))

            ViewThatFits(in: .horizontal) {
                artifactActionButtons(artifact, for: job, axis: .horizontal)
                artifactActionButtons(artifact, for: job, axis: .vertical)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(MacNativeStyle.insetBackground, in: RoundedRectangle(cornerRadius: MacNativeStyle.panelRadius))
        .overlay(
            RoundedRectangle(cornerRadius: MacNativeStyle.panelRadius)
                .stroke(MacNativeStyle.border, lineWidth: 1)
        )
    }

    private func resetArtifactState() {
        selectedJobArtifacts = []
        artifactJobID = nil
        artifactLoadErrorMessage = nil
        activeArtifactActionID = nil
        artifactActionMessage = nil
    }

    private func resetPreviewState() {
        currentPreview = nil
        previewRequestKey = nil
        selectedPreviewJobType = .download
    }

    private func previewCurrentURL(jobType: JobType? = nil) {
        let requestedJobType = jobType ?? selectedPreviewJobType
        let rawURL = store.draftURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let requestKey = "\(requestedJobType.rawValue):\(rawURL)"
        previewRequestKey = requestKey
        Task {
            if let preview = await controller.previewCurrentURL(store: store, jobType: requestedJobType), previewRequestKey == requestKey {
                currentPreview = preview
                if jobType == nil {
                    selectedPreviewJobType = preview.recommendedJobType
                }
            }
        }
    }

    private func submitPreviewSelection() {
        Task {
            let job: Job?
            switch selectedPreviewJobType {
            case .download:
                job = await controller.submitCurrentURL(store: store)
            case .audioDownload:
                job = await controller.submitAudioDownloadURL(store: store)
            case .audioSeparation:
                job = nil
                store.setError("人声/伴奏拆分请先选择本地音频文件。")
            }
            if let job {
                selectedJobID = job.id
                isCreatePanelPresented = false
                resetPreviewState()
            }
        }
    }

    private func scanYouTubeChannelMemberVideos() {
        youtubeVideoVisibilityFilter = .all
        Task {
            _ = await controller.scanYouTubeChannelMemberVideos(store: store)
        }
    }

    private func presentYouTubeMemberScanPanel() {
        if store.youtubeChannelDraftURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            store.youtubeChannelDraftURL = JobStore.defaultYouTubeMemberPlaylistURL
        }
        isYouTubeChannelScanPanelPresented = true
        scanYouTubeChannelMemberVideos()
    }

    private var youtubeMemberScanButtonTitle: String {
        if store.isYouTubeChannelScanning {
            return "扫描中…"
        }
        if AppController.isValidYouTubePlaylistURL(store.youtubeChannelDraftURL.trimmingCharacters(in: .whitespacesAndNewlines)) {
            return "扫描全部"
        }
        return "扫描首批"
    }

    private func scanNextYouTubeChannelMemberVideos() {
        Task {
            _ = await controller.scanNextYouTubeChannelMemberVideos(store: store)
        }
    }

    private func submitYouTubeChannelMemberVideo(_ video: YouTubeChannelMemberVideo) {
        guard !submittingYouTubeChannelVideoIDs.contains(video.id) else { return }
        submittingYouTubeChannelVideoIDs.insert(video.id)
        Task {
            let job = await controller.submitYouTubeChannelMemberVideo(video, store: store)
            if let job {
                selectedJobID = job.id
            }
            submittingYouTubeChannelVideoIDs.remove(video.id)
        }
    }

    private func existingJob(for video: YouTubeChannelMemberVideo) -> Job? {
        store.jobs.first { job in
            job.sourceURL == video.url || job.normalizedURL == video.url
        }
    }

    private func openExistingPreviewFile() {
        guard let localPath = currentPreview?.existingLocalPath else { return }
        if !fileExporter.openInDefaultApp(URL(fileURLWithPath: localPath)) {
            store.setError("打开已有文件失败，请重试。")
        }
    }

    private func revealExistingPreviewFile() {
        guard let localPath = currentPreview?.existingLocalPath else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: localPath)])
    }

    private func clearAllHistory() {
        Task {
            let result = await controller.deleteHistory(store: store)
            if result != nil {
                selectedJobID = store.jobs.first?.id
                resetArtifactState()
            }
        }
    }

    private func retryFailedJob(_ job: Job, marksRecovery: Bool = false) {
        guard retryingJobID == nil, !store.isLoading else { return }
        retryingJobID = job.id
        if marksRecovery {
            activeFailureRecoveryJobID = job.id
        }
        resetArtifactState()
        Task {
            await controller.retryJob(id: job.id, store: store)
            retryingJobID = nil
            if marksRecovery {
                activeFailureRecoveryJobID = nil
            }
        }
    }

    private func batchRetryFailedJobs() {
        guard !isBatchRetryingJobs, !store.isLoading, !retryableJobs.isEmpty else { return }
        isBatchRetryingJobs = true
        resetArtifactState()
        Task {
            await controller.batchRetryJobs(store: store)
            isBatchRetryingJobs = false
        }
    }

    private func pauseQueuedJob(_ job: Job) {
        guard activeQueueActionJobID == nil, !store.isLoading else { return }
        activeQueueActionJobID = job.id
        Task {
            await controller.pauseJob(id: job.id, store: store)
            activeQueueActionJobID = nil
        }
    }

    private func resumeQueuedJob(_ job: Job) {
        guard activeQueueActionJobID == nil, !store.isLoading else { return }
        activeQueueActionJobID = job.id
        Task {
            await controller.resumeJob(id: job.id, store: store)
            activeQueueActionJobID = nil
        }
    }

    private func cancelActiveJob(_ job: Job) {
        guard activeQueueActionJobID == nil, !store.isLoading else { return }
        activeQueueActionJobID = job.id
        Task {
            await controller.cancelJob(id: job.id, store: store)
            activeQueueActionJobID = nil
        }
    }

    private func setPriority(for job: Job, value: Int) {
        guard activeQueueActionJobID == nil, !store.isLoading else { return }
        activeQueueActionJobID = job.id
        let boundedValue = min(100, max(-100, value))
        Task {
            await controller.setJobPriority(id: job.id, priority: boundedValue, store: store)
            activeQueueActionJobID = nil
        }
    }

    private func performFailureRecovery(_ action: FailureRecoveryAction, for job: Job) {
        switch action {
        case .retry:
            retryFailedJob(job, marksRecovery: true)
        case .uploadCookiesAndRetry:
            selectCookieFileAndRetry(job)
        case .recheckBackendAndRetry:
            recheckBackendAndRetry(job)
        case .applyConservativeModeAndRetry:
            applyConservativeModeAndRetry(job)
        case .openDownloadsFolder:
            openDownloadsFolderForRecovery(job)
        case .openSourceInBrowser:
            openSourceInBrowserForRecovery(job)
        case .inspectLogs:
            isLogSectionExpanded = true
            Task { await loadJobLogs(for: job) }
        }
    }

    private func selectCookieFileAndRetry(_ job: Job) {
        guard activeFailureRecoveryJobID == nil, !store.isLoading else { return }
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [UTType.plainText, UTType(filenameExtension: "txt")].compactMap { $0 }
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.message = "选择平台导出的 cookies.txt"
        if panel.runModal() == .OK, let url = panel.url {
            activeFailureRecoveryJobID = job.id
            resetArtifactState()
            Task {
                let didStartAccessing = url.startAccessingSecurityScopedResource()
                defer {
                    if didStartAccessing {
                        url.stopAccessingSecurityScopedResource()
                    }
                    activeFailureRecoveryJobID = nil
                }
                if let status = await controller.uploadYouTubeCookies(fileURL: url, store: store), status.isConfigured {
                    await controller.retryJob(id: job.id, store: store)
                }
            }
        }
    }

    private func recheckBackendAndRetry(_ job: Job) {
        guard activeFailureRecoveryJobID == nil, !store.isLoading else { return }
        activeFailureRecoveryJobID = job.id
        resetArtifactState()
        Task {
            await refreshBackendHealth(startIfNeeded: true)
            if store.backendHealthStatus == .healthy {
                await controller.retryJob(id: job.id, store: store)
            }
            activeFailureRecoveryJobID = nil
        }
    }

    private func applyConservativeModeAndRetry(_ job: Job) {
        guard activeFailureRecoveryJobID == nil, !store.isLoading else { return }
        activeFailureRecoveryJobID = job.id
        resetArtifactState()
        saveDownloadPerformanceSettings(conservativeRecoveryPerformanceSettings())
        Task {
            isRestartingBackend = true
            defer {
                isRestartingBackend = false
                activeFailureRecoveryJobID = nil
            }
            do {
                let status = try await makeLocalBackendLauncher().restartAndCheckHealth()
                store.setBackendHealthStatus(status)
                if status == .healthy {
                    settingsSaveMessage = "已切到稳妥下载模式并重启后端。"
                    store.setError(nil)
                    await controller.retryJob(id: job.id, store: store)
                } else {
                    store.setError("后端未连接，暂时无法自动重试。")
                }
            } catch {
                store.setBackendHealthStatus(.unhealthy)
                store.setError(error.localizedDescription)
            }
        }
    }

    private func openDownloadsFolderForRecovery(_ job: Job) {
        guard activeFailureRecoveryJobID == nil else { return }
        activeFailureRecoveryJobID = job.id
        defer { activeFailureRecoveryJobID = nil }
        do {
            let directory = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
                .appending(path: "XDownloader", directoryHint: .isDirectory)
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            NSWorkspace.shared.activateFileViewerSelecting([directory])
            store.setError(nil)
        } catch {
            store.setError("打开下载目录失败：\(error.localizedDescription)")
        }
    }

    private func openSourceInBrowserForRecovery(_ job: Job) {
        guard let url = URL(string: job.sourceURL), NSWorkspace.shared.open(url) else {
            store.setError("打开源链接失败，请复制链接后在浏览器中检查。")
            return
        }
        store.setError(nil)
    }

    private func recoveryActionSystemImage(_ action: FailureRecoveryAction) -> String {
        switch action {
        case .retry:
            "arrow.clockwise"
        case .uploadCookiesAndRetry:
            "key.fill"
        case .recheckBackendAndRetry:
            "network"
        case .applyConservativeModeAndRetry:
            "speedometer"
        case .openDownloadsFolder:
            "folder"
        case .openSourceInBrowser:
            "safari"
        case .inspectLogs:
            "list.bullet.rectangle"
        }
    }

    private func terminalJobActions(for job: Job) -> some View {
        HStack(spacing: 8) {
            if job.status == .failed || job.status == .canceled {
                Button {
                    retryFailedJob(job)
                } label: {
                    Label(retryingJobID == job.id ? "正在重试…" : "重试任务", systemImage: "arrow.clockwise")
                }
                .buttonStyle(.borderedProminent)
                .disabled(store.isLoading || retryingJobID != nil || activeFailureRecoveryJobID != nil)
            }

            Button(role: .destructive, action: {
                pendingDeleteJob = job
            }) {
                Label("删除历史记录", systemImage: "trash")
            }
            .disabled(store.isLoading)
        }
    }

    private var submitButtons: some View {
        VStack(alignment: .leading, spacing: 8) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) {
                    previewButton
                    directDownloadButton
                    localAudioButton
                }
                VStack(alignment: .leading, spacing: 8) {
                    previewButton
                    directDownloadButton
                    localAudioButton
                }
            }
        }
    }

    private var previewButton: some View {
        Button(action: { previewCurrentURL(jobType: .download) }) {
            Label(store.isLoading ? "正在预览…" : "预览链接", systemImage: "eye")
                .frame(minWidth: 100)
        }
        .buttonStyle(.borderedProminent)
        .disabled(store.isLoading || store.backendHealthStatus == .unhealthy)
    }

    private var directDownloadButton: some View {
        Button(action: submitPreviewSelection) {
            Label("直接下载", systemImage: "arrow.down.circle")
        }
        .buttonStyle(.bordered)
        .disabled(store.isLoading || store.backendHealthStatus == .unhealthy)
    }

    private var localAudioButton: some View {
        Button(action: selectAudioFileForSeparation) {
            Label("拆分本地音频", systemImage: "waveform")
        }
        .buttonStyle(.bordered)
        .disabled(store.isLoading || store.backendHealthStatus == .unhealthy)
    }

    private func createTaskPanel() -> some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Label("添加素材", systemImage: "plus.circle")
                    .font(.title3.weight(.semibold))
                Spacer()
                if store.backendHealthStatus == .unhealthy {
                    Label("后端未连接", systemImage: "exclamationmark.triangle.fill")
                        .font(.caption)
                        .foregroundStyle(.red)
                }
            }

            VStack(alignment: .leading, spacing: 8) {
                Text("分享链接")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                TextField("粘贴 X、YouTube、Bilibili 等分享链接", text: $store.draftURL)
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.large)
                    .font(.body)
                    .accessibilityLabel("分享链接")
                    .accessibilityHint("粘贴分享链接后先预览内容，再选择保存视频或提取 MP3。")
                    .onChange(of: store.draftURL) { _, _ in
                        resetPreviewState()
                    }
            }

            submitButtons

            if let currentPreview {
                previewConfirmationCard(currentPreview)
            }

            if store.backendHealthStatus == .unhealthy {
                Text("下载服务没有启动，请先启动后端服务。")
                    .font(.footnote)
                    .foregroundStyle(.red)
            }

            if draftIsWechatChannelsURL, store.wechatChannelsCookieStatus?.isConfigured != true {
                HStack(spacing: 10) {
                    Label("首次下载视频号需要先登录一次元宝。", systemImage: "key.fill")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("去登录") {
                        isWechatChannelsLoginPresented = true
                    }
                    .buttonStyle(.borderedProminent)
                }
            }

            HStack {
                Spacer()
                Button("关闭") {
                    isCreatePanelPresented = false
                }
                .keyboardShortcut(.cancelAction)
            }
        }
        .padding(22)
        .frame(width: 580, alignment: .leading)
        .background(MacNativeStyle.panelBackground)
    }

    private func youtubeChannelScanPanel() -> some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Label("扫描视频列表", systemImage: "person.crop.rectangle.stack")
                    .font(.title3.weight(.semibold))
                Spacer()
                if store.backendHealthStatus == .unhealthy {
                    Label("后端未连接", systemImage: "exclamationmark.triangle.fill")
                        .font(.caption)
                        .foregroundStyle(.red)
                }
            }

            VStack(alignment: .leading, spacing: 8) {
                Text("频道主页或播放列表")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                HStack(spacing: 8) {
                    TextField(JobStore.defaultYouTubeMemberPlaylistURL, text: $store.youtubeChannelDraftURL)
                        .textFieldStyle(.roundedBorder)
                        .controlSize(.large)
                    Button(action: scanYouTubeChannelMemberVideos) {
                        Label(youtubeMemberScanButtonTitle, systemImage: "magnifyingglass")
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(store.isYouTubeChannelScanning || store.backendHealthStatus == .unhealthy)
                }
            }

            if let message = store.youtubeChannelScanErrorMessage {
                Label(message, systemImage: "exclamationmark.triangle")
                    .font(.footnote)
                    .foregroundStyle(.red)
            }

            Divider()

            youtubeChannelScanResults

            HStack {
                if let result = store.youtubeChannelScanResult {
                    Text("已扫描 \(result.scannedCount) 个视频，会员 \(result.memberOnlyCount) 个")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button("关闭") {
                    isYouTubeChannelScanPanelPresented = false
                }
                .keyboardShortcut(.cancelAction)
            }
        }
        .padding(22)
        .frame(width: 760, height: 620, alignment: .topLeading)
        .background(MacNativeStyle.panelBackground)
    }

    @ViewBuilder
    private var youtubeChannelScanResults: some View {
        if store.isYouTubeChannelScanning {
            VStack(spacing: 12) {
                ProgressView()
                Text("正在读取视频列表，这一步会使用你的 YouTube 登录状态。")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if let result = store.youtubeChannelScanResult, !result.items.isEmpty {
            let filteredItems = result.items.filter { youtubeVideoVisibilityFilter.includes($0) }
            VStack(alignment: .leading, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(result.channelTitle ?? "YouTube 视频列表")
                        .font(.headline)
                    Text(result.normalizedURL)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }

                HStack(spacing: 8) {
                    Text("筛选")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Picker("筛选", selection: $youtubeVideoVisibilityFilter) {
                        ForEach(YouTubeVideoVisibilityFilter.allCases) { filter in
                            Text(filter.title).tag(filter)
                        }
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .frame(width: 220)

                    Text("\(filteredItems.count)/\(result.items.count)")
                        .font(.caption)
                        .foregroundStyle(.secondary)

                    Spacer()
                    if !store.youtubeChannelScanReachedEnd {
                        Button(action: scanNextYouTubeChannelMemberVideos) {
                            Label("继续扫描下一批", systemImage: "chevron.down.circle")
                        }
                        .disabled(store.isYouTubeChannelScanning || store.backendHealthStatus == .unhealthy)
                    }
                }

                if filteredItems.isEmpty {
                    ContentUnavailableView(
                        youtubeVideoVisibilityEmptyTitle,
                        systemImage: youtubeVideoVisibilityEmptySystemImage,
                        description: Text(youtubeVideoVisibilityEmptyDescription)
                    )
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ScrollView {
                        LazyVStack(spacing: 8) {
                            ForEach(filteredItems) { video in
                                youtubeChannelVideoRow(video)
                            }
                        }
                        .padding(.vertical, 2)
                    }
                }
            }
        } else {
            ContentUnavailableView(
                store.youtubeChannelScanResult == nil ? "还没有扫描视频列表" : "没有找到视频",
                systemImage: store.youtubeChannelScanResult == nil ? "person.crop.rectangle.stack" : "tray",
                description: Text(store.youtubeChannelScanResult == nil ? "输入 YouTube 频道主页或播放列表后开始扫描。" : "这个范围内没有可显示的视频。")
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private var youtubeVideoVisibilityEmptyTitle: String {
        switch youtubeVideoVisibilityFilter {
        case .all:
            return "没有找到视频"
        case .memberOnly:
            return "没有会员视频"
        case .regular:
            return "没有普通视频"
        }
    }

    private var youtubeVideoVisibilityEmptySystemImage: String {
        switch youtubeVideoVisibilityFilter {
        case .all:
            return "tray"
        case .memberOnly:
            return "lock.slash"
        case .regular:
            return "play.slash"
        }
    }

    private var youtubeVideoVisibilityEmptyDescription: String {
        switch youtubeVideoVisibilityFilter {
        case .all:
            return "这个范围内没有可显示的视频。"
        case .memberOnly:
            return "这个范围内没有识别到会员限定视频。"
        case .regular:
            return "这个范围内没有识别到普通视频。"
        }
    }

    private func youtubeChannelVideoRow(_ video: YouTubeChannelMemberVideo) -> some View {
        let job = existingJob(for: video)
        let isSubmitting = submittingYouTubeChannelVideoIDs.contains(video.id)
        let isDownloaded = video.canReuseExisting || video.existingLocalPath != nil || job?.status == .completed
        let isMemberOnly = video.isMemberOnly
        return HStack(alignment: .top, spacing: 12) {
            AsyncImage(url: video.thumbnailURL.flatMap(URL.init(string:))) { image in
                image
                    .resizable()
                    .aspectRatio(contentMode: .fill)
                    .saturation(isDownloaded ? 0.15 : 1)
                    .opacity(isDownloaded ? 0.58 : 1)
            } placeholder: {
                RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius)
                    .fill(Color.secondary.opacity(0.12))
                    .overlay(Image(systemName: "play.rectangle").foregroundStyle(.secondary))
            }
            .frame(width: 112, height: 64)
            .clipShape(RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))

            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 6) {
                    Label(isMemberOnly ? "会员" : "普通", systemImage: isMemberOnly ? "lock.fill" : "play.rectangle")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(isMemberOnly ? Color.orange : Color.secondary)
                    if isDownloaded {
                        Label("已下载", systemImage: "checkmark.circle.fill")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                    }
                    if let durationText = video.durationText {
                        Text(durationText)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    if let uploaderID = video.uploaderID {
                        Text(uploaderID)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                Text(video.displayTitle)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(isDownloaded ? .secondary : .primary)
                    .lineLimit(2)
                Text(video.url)
                    .font(.caption)
                    .foregroundStyle(.tertiary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            VStack(alignment: .trailing, spacing: 8) {
                if let job, !isDownloaded {
                    Label(jobStatusTitle(job.status), systemImage: MacNativeStyle.statusSymbol(job.status))
                        .font(.caption)
                        .foregroundStyle(MacNativeStyle.statusColor(job.status))
                }
                Button {
                    submitYouTubeChannelMemberVideo(video)
                } label: {
                    Label(channelVideoActionTitle(video: video, job: job, isSubmitting: isSubmitting), systemImage: channelVideoActionSymbol(video: video, job: job, isSubmitting: isSubmitting))
                }
                .buttonStyle(.bordered)
                .disabled(isSubmitting || job?.status.isTerminal == false || store.backendHealthStatus == .unhealthy)
            }
        }
        .padding(10)
        .background(isDownloaded ? Color.secondary.opacity(0.07) : MacNativeStyle.insetBackground, in: RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))
        .overlay(
            RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius)
                .stroke(isDownloaded ? MacNativeStyle.border.opacity(0.55) : MacNativeStyle.border, lineWidth: 1)
        )
    }

    private func channelVideoActionTitle(video: YouTubeChannelMemberVideo, job: Job?, isSubmitting: Bool) -> String {
        if isSubmitting { return "添加中" }
        if let job, !job.status.isTerminal { return "处理中" }
        if video.canReuseExisting || job?.status == .completed { return "重新下载" }
        return "下载"
    }

    private func channelVideoActionSymbol(video: YouTubeChannelMemberVideo, job: Job?, isSubmitting: Bool) -> String {
        if isSubmitting { return "clock" }
        if let job, !job.status.isTerminal { return "arrow.down.circle.fill" }
        if video.canReuseExisting || job?.status == .completed { return "arrow.clockwise" }
        return "arrow.down.circle"
    }

    private func previewConfirmationCard(_ preview: JobPreview) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top, spacing: 12) {
                AsyncImage(url: preview.thumbnailURL.flatMap(URL.init(string:))) { image in
                    image
                        .resizable()
                        .aspectRatio(contentMode: .fill)
                } placeholder: {
                    RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius)
                        .fill(Color.secondary.opacity(0.12))
                        .overlay(Image(systemName: "play.rectangle").foregroundStyle(.secondary))
                }
                .frame(width: 124, height: 76)
                .clipShape(RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))

                VStack(alignment: .leading, spacing: 6) {
                    Text(preview.displayTitle)
                        .font(.headline)
                        .lineLimit(2)
                    if let author = preview.authorHandle {
                        Text(author)
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }
                    Text("来源：\(preview.provider) · \(preview.fileExtension.uppercased())")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                Spacer()
            }

            Picker("保存方式", selection: $selectedPreviewJobType) {
                Label("保存视频", systemImage: "film").tag(JobType.download)
                Label("提取 MP3", systemImage: "music.note").tag(JobType.audioDownload)
            }
            .pickerStyle(.segmented)
            .onChange(of: selectedPreviewJobType) { _, newValue in
                previewCurrentURL(jobType: newValue)
            }

            if preview.canReuseExisting {
                VStack(alignment: .leading, spacing: 8) {
                    Label("这个素材已经下载过：\(preview.existingFileName ?? "已有文件")", systemImage: "checkmark.circle")
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        Button(action: openExistingPreviewFile) {
                            Label("打开已有文件", systemImage: "play")
                        }
                        Button(action: revealExistingPreviewFile) {
                            Label("打开 Finder", systemImage: "folder")
                        }
                    }
                    .controlSize(.small)
                }
                .padding(10)
                .background(Color.accentColor.opacity(0.08), in: RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))
            }

            HStack(spacing: 8) {
                Button(action: submitPreviewSelection) {
                    Label(preview.canReuseExisting ? "重新下载为新版本" : "确认添加素材", systemImage: "checkmark.circle.fill")
                }
                .buttonStyle(.borderedProminent)
                .disabled(store.isLoading)

                Button("取消预览", action: resetPreviewState)
                    .buttonStyle(.bordered)
            }
        }
        .padding(12)
        .background(MacNativeStyle.insetBackground, in: RoundedRectangle(cornerRadius: MacNativeStyle.panelRadius))
        .overlay(
            RoundedRectangle(cornerRadius: MacNativeStyle.panelRadius)
                .stroke(MacNativeStyle.border, lineWidth: 1)
        )
    }

    private var emptyHistoryPanel: some View {
        VStack(spacing: 14) {
            ContentUnavailableView(
                store.jobs.isEmpty ? "还没有保存素材" : "没有匹配的素材",
                systemImage: store.jobs.isEmpty ? "tray" : "line.3.horizontal.decrease.circle",
                description: Text(store.jobs.isEmpty ? "添加第一个下载任务后，文件和日志会显示在这里。" : "换一个关键词或筛选条件。")
            )
            if store.jobs.isEmpty {
                Button {
                    isCreatePanelPresented = true
                } label: {
                    Label("新建第一个任务", systemImage: "plus")
                }
                .buttonStyle(.borderedProminent)
            } else {
                Button(jobSearchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "重置筛选" : "清空搜索和筛选") {
                    jobSearchText = ""
                    selectedMaterialFilter = .all
                }
                .buttonStyle(.bordered)
            }
        }
        .frame(maxWidth: .infinity, minHeight: 320)
        .padding(24)
    }

    private func jobDetailPanel(_ job: Job) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            jobHeader(job)
                .padding(.bottom, 14)

            Divider()

            inspectorSection("任务进度", systemImage: "gauge.with.dots.needle.bottom.50percent") {
                DownloadProgressDetails(job: job)
            }

            Divider()
            inspectorSection("速度", systemImage: "waveform.path.ecg") {
                speedTelemetrySection(for: job)
            }

            if !job.status.isTerminal {
                Divider()
                inspectorSection("队列", systemImage: "list.number") {
                    queueManagementSection(for: job)
                }
            }

            if let advice = job.failureRecoveryAdvice {
                Divider()
                inspectorSection("诊断建议", systemImage: "stethoscope") {
                    failureRecoveryAdviceCard(advice, for: job)
                }
            }

            if job.status == .completed {
                Divider()
                inspectorSection("文件", systemImage: "doc") {
                    artifactActionsSection(for: job)
                }
            }

            Divider()
            DisclosureGroup(isExpanded: $isLogSectionExpanded) {
                jobLogsSection(for: job)
                    .padding(.top, 8)
            } label: {
                Label("日志", systemImage: "list.bullet.rectangle")
                    .font(.subheadline.weight(.semibold))
            }
            .padding(.vertical, 12)

            if job.status.isTerminal {
                Divider()
                inspectorSection("操作", systemImage: "slider.horizontal.3") {
                    terminalJobActions(for: job)
                }
            }
        }
        .padding(18)
        .background(MacNativeStyle.panelBackground, in: RoundedRectangle(cornerRadius: MacNativeStyle.panelRadius))
        .overlay(
            RoundedRectangle(cornerRadius: MacNativeStyle.panelRadius)
                .stroke(MacNativeStyle.border, lineWidth: 1)
        )
    }

    private var materialSidebar: some View {
        VStack(spacing: 0) {
            sidebarHeader
            materialList
                .searchable(text: $jobSearchText, prompt: "搜索素材")
            sidebarFooter
        }
        .navigationTitle("素材库")
    }

    private var materialList: some View {
        List(selection: $selectedJobID) {
            activeJobsSection(JobQueueLane.running.title, jobs: runningJobs)
            activeJobsSection(JobQueueLane.queued.title, jobs: queuedJobs)
            activeJobsSection(JobQueueLane.paused.title, jobs: pausedJobs)
            terminalJobsSection("已完成", jobs: completedJobs)
            terminalJobsSection("需要处理", jobs: attentionJobs)
        }
    }

    @ViewBuilder
    private func activeJobsSection(_ title: String, jobs: [Job]) -> some View {
        if !jobs.isEmpty {
            Section(title) {
                ForEach(jobs) { job in
                    activeSidebarRow(job)
                }
            }
        }
    }

    @ViewBuilder
    private func terminalJobsSection(_ title: String, jobs: [Job]) -> some View {
        if !jobs.isEmpty {
            Section(title) {
                ForEach(jobs) { job in
                    sidebarRow(job)
                        .tag(job.id)
                        .contextMenu {
                            Button("删除记录") {
                                pendingDeleteJob = job
                            }
                        }
                }
            }
        }
    }

    private var materialDetail: some View {
        ScrollView {
            selectedJobDetailContent
                .frame(maxWidth: 860, alignment: .leading)
                .padding(20)
                .padding(.bottom, 56)
        }
        .background(Color(NSColor.windowBackgroundColor))
        .navigationTitle(visibleSelectedJob?.mediaTitle ?? "素材库")
    }

    @ViewBuilder
    private var selectedJobDetailContent: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let job = visibleSelectedJob {
                jobDetailPanel(job)
            } else {
                emptyHistoryPanel
            }
        }
    }

    var body: some Scene {
        WindowGroup("XDownloader", id: "main") {
            NavigationSplitView {
                materialSidebar
            } detail: {
                materialDetail
            }
            .frame(minWidth: 900, minHeight: 560)
            .toolbar {
                ToolbarItemGroup(placement: .primaryAction) {
                    Button {
                        isEpubPDFConverterPresented = true
                    } label: {
                        Label("EPUB 转 PDF", systemImage: "books.vertical.fill")
                            .labelStyle(.iconOnly)
                    }
                    .accessibilityLabel("EPUB 转 PDF")

                    Button {
                        isWechatArticlesPresented = true
                    } label: {
                        Label("公众号文章归档", systemImage: "doc.text.magnifyingglass")
                            .labelStyle(.iconOnly)
                    }
                    .accessibilityLabel("公众号文章归档")
                    .disabled(store.backendHealthStatus == .unhealthy)

                    Button {
                        isWechatChannelsLoginPresented = true
                    } label: {
                        Label(
                            store.wechatChannelsCookieStatus?.isConfigured == true ? "视频号已登录" : "视频号登录",
                            systemImage: store.wechatChannelsCookieStatus?.isConfigured == true ? "key.fill" : "key"
                        )
                        .labelStyle(.iconOnly)
                    }
                    .accessibilityLabel(store.wechatChannelsCookieStatus?.isConfigured == true ? "视频号已登录" : "视频号登录")
                    .disabled(store.backendHealthStatus == .unhealthy)

                    SettingsLink {
                        Label("设置", systemImage: "gearshape")
                            .labelStyle(.iconOnly)
                    }
                    .accessibilityLabel("设置")

                    Button {
                        presentYouTubeMemberScanPanel()
                    } label: {
                        Label("扫描视频列表", systemImage: "person.crop.rectangle.stack")
                            .labelStyle(.iconOnly)
                    }
                    .accessibilityLabel("扫描视频列表")
                    .disabled(store.backendHealthStatus == .unhealthy)

                    Button {
                        Task { await controller.refreshJobs(store: store) }
                    } label: {
                        Label("刷新素材库", systemImage: "arrow.clockwise")
                            .labelStyle(.iconOnly)
                    }
                    .accessibilityLabel("刷新素材库")
                    .disabled(store.isLoading)

                    Button {
                        isCreatePanelPresented = true
                    } label: {
                        Label("新建任务", systemImage: "plus")
                            .labelStyle(.iconOnly)
                    }
                    .accessibilityLabel("新建任务")
                }
                ToolbarItem(placement: .status) {
                    HStack(spacing: 10) {
                        if store.backendHealthStatus == .unhealthy {
                            Label("后端未连接", systemImage: "xmark.circle.fill")
                                .foregroundStyle(.red)
                        } else if store.backendHealthStatus == .healthy {
                            Label("后端已连接", systemImage: "checkmark.circle.fill")
                                .foregroundStyle(.green)
                        } else {
                            Label("检测中", systemImage: "clock")
                                .foregroundStyle(.secondary)
                        }
                        Button("重新检测") {
                            Task { await refreshBackendHealth(startIfNeeded: true) }
                        }
                        .buttonStyle(.borderless)
                    }
                    .font(.caption)
                }
            }
            .sheet(isPresented: $isCreatePanelPresented, onDismiss: resetPreviewState) {
                createTaskPanel()
            }
            .sheet(isPresented: $isYouTubeChannelScanPanelPresented) {
                youtubeChannelScanPanel()
            }
            .sheet(isPresented: $isWechatChannelsLoginPresented) {
                WechatChannelsLoginPanel(
                    isConfigured: store.wechatChannelsCookieStatus?.isConfigured == true,
                    startLogin: startWechatChannelsLogin,
                    saveLogin: saveWechatChannelsLogin,
                    clearLogin: clearWechatChannelsLogin,
                    cancelLogin: cancelWechatChannelsLogin
                )
            }
            .sheet(isPresented: $isWechatArticlesPresented) {
                WechatArticlesArchivePanel(store: store, controller: controller)
            }
            .sheet(isPresented: $isEpubPDFConverterPresented) {
                EpubPDFConverterPanel()
            }
            .confirmationDialog(
                "清理全部历史？",
                isPresented: $isClearHistoryConfirmationPresented,
                titleVisibility: .visible
            ) {
                Button("清理全部历史", role: .destructive) {
                    clearAllHistory()
                }
                Button("取消", role: .cancel) {}
            } message: {
                Text("会删除所有已完成、失败或已取消的历史记录及对应本地文件；正在处理的任务会保留。")
            }
            .confirmationDialog(
                "删除这条下载记录？",
                isPresented: Binding(
                    get: { pendingDeleteJob != nil },
                    set: { isPresented in
                        if !isPresented {
                            pendingDeleteJob = nil
                        }
                    }
                ),
                titleVisibility: .visible
            ) {
                Button("删除记录", role: .destructive) {
                    guard let pendingDeleteJob else { return }
                    let deletedJobID = pendingDeleteJob.id
                    Task {
                        await controller.deleteJob(id: deletedJobID, store: store)
                        if selectedJobID == deletedJobID {
                            selectedJobID = store.jobs.first?.id
                        }
                    }
                    self.pendingDeleteJob = nil
                }
                Button("取消", role: .cancel) {
                    pendingDeleteJob = nil
                }
            } message: {
                Text("删除后这条任务记录会从列表移除。")
            }
            .overlay(alignment: .bottom) {
                if let errorMessage = store.errorMessage {
                    Text(errorMessage)
                        .font(.footnote)
                        .foregroundStyle(.white)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 10)
                        .background(.red.opacity(0.9), in: Capsule())
                        .shadow(color: .black.opacity(0.1), radius: 4, y: 2)
                        .padding()
                }
            }
            .task {
                requestNotificationAuthorization()
                await startApp()
                updateSystemDownloadActivity(for: store.jobs)
            }
            .task { await refreshBackendHealthPeriodically() }
            .onChange(of: store.jobs) { _, jobs in
                updateCompletionNotifications(for: jobs)
                recordTransferTelemetry(for: jobs)
                updateSystemDownloadActivity(for: jobs)
                if let selectedJobID, jobs.contains(where: { $0.id == selectedJobID }) {
                    return
                }
                selectedJobID = jobs.first?.id
            }
            .onChange(of: filteredJobs.map(\.id)) { _, visibleIDs in
                if let selectedJobID, visibleIDs.contains(selectedJobID) {
                    return
                }
                selectedJobID = visibleIDs.first
            }
            .task(id: visibleSelectedJob?.id) {
                await loadArtifacts(for: visibleSelectedJob)
                await loadJobLogs(for: visibleSelectedJob)
            }
            .task(id: visibleSelectedJob?.status) {
                await loadArtifacts(for: visibleSelectedJob)
                await loadJobLogs(for: visibleSelectedJob)
            }
            .task(id: store.registration?.accessToken) {
                await loadArtifacts(for: visibleSelectedJob)
                await loadJobLogs(for: visibleSelectedJob)
            }
        }

        MenuBarExtra {
            MenuBarQuickDownloadView(
                title: menuBarTitle,
                runningCount: systemQueueOverview.runningCount,
                queuedCount: systemQueueOverview.queuedCount,
                pausedCount: systemQueueOverview.pausedCount,
                isBackendUnhealthy: store.backendHealthStatus == .unhealthy,
                isRefreshing: store.isLoading,
                jobs: store.jobs,
                clipboardMark: clipboardMark,
                submit: submitQuickDownload,
                copyJobFile: copyJobFileFromMenu,
                showMainWindow: showMainWindow,
                refreshJobs: { Task { await controller.refreshJobs(store: store) } },
                recheckBackend: { Task { await refreshBackendHealth(startIfNeeded: true) } },
                quit: { NSApp.terminate(nil) }
            )
        } label: {
            Label(menuBarTitle, systemImage: menuBarSystemImage)
        }
        .menuBarExtraStyle(.window)

        Settings {
            MacDownloadPerformanceSettingsView(
                performance: downloadPerformanceBinding,
                statusMessage: settingsSaveMessage,
                isRestartingBackend: isRestartingBackend,
                automaticDefaults: automaticDownloadPerformanceSettings,
                resetToBalanced: resetDownloadPerformanceSettings,
                restartBackend: restartBackendForCurrentSettings
            )
        }
    }
}

struct MenuClipboardMark: Equatable {
    let jobID: Job.ID
    let changeCount: Int
}

/// 菜单栏弹出的小窗口：粘贴链接即可直接下载，展示进行中/最近完成的任务，并保留原菜单的常用操作。
/// 交互动效参考：按钮原地变形、数字滚动、出错抖动、列表项在分组间滑动、文字模糊淡入淡出。
private struct MenuBarQuickDownloadView: View {
    let title: String
    let runningCount: Int
    let queuedCount: Int
    let pausedCount: Int
    let isBackendUnhealthy: Bool
    let isRefreshing: Bool
    let jobs: [Job]
    /// 最近一次由本 App 放进剪贴板的任务文件；剪贴板之后被改过则不再标记。
    let clipboardMark: MenuClipboardMark?
    let submit: (String, JobType) async -> String?
    /// 复制任务的成品文件；返回 nil 表示成功，否则为错误信息。
    let copyJobFile: (Job) async -> String?
    let showMainWindow: () -> Void
    let refreshJobs: () -> Void
    let recheckBackend: () -> Void
    let quit: () -> Void

    private enum SubmitPhase: Equatable {
        case idle
        case submitting
        case success
    }

    private static let maxActiveRows = 4
    private static let maxRecentRows = 3

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Namespace private var rowNamespace
    @State private var urlText = ""
    @State private var jobType: JobType = .download
    @State private var phase: SubmitPhase = .idle
    @State private var phaseToken = 0
    @State private var resultMessage: String?
    @State private var resultIsError = false
    @State private var shakeTrigger: CGFloat = 0
    @State private var isRecentExpanded = true
    /// 本次运行内已成功提交的链接，用于提示“这是旧链接”。
    @State private var submittedURLs: Set<String> = []
    @State private var hostWindow: NSWindow?
    /// 每次打开小窗口递增，促使视图重新读取剪贴板状态（NSPasteboard 本身不可观察）。
    @State private var presentationTick = 0
    @FocusState private var isURLFieldFocused: Bool

    private var trimmedURL: String {
        urlText.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var isAlreadySubmitted: Bool {
        !trimmedURL.isEmpty && submittedURLs.contains(trimmedURL)
    }

    private var clipboardJobID: Job.ID? {
        _ = presentationTick
        guard let clipboardMark, clipboardMark.changeCount == NSPasteboard.general.changeCount else { return nil }
        return clipboardMark.jobID
    }

    /// 进行中的任务：正在处理 → 排队 → 暂停，同组内先提交的在前（与实际执行顺序一致）。
    private var activeJobs: [Job] {
        func laneRank(_ job: Job) -> Int {
            switch JobQueueLane.lane(for: job.status) {
            case .running: 0
            case .queued: 1
            case .paused: 2
            case nil: 3
            }
        }
        return jobs.filter { !$0.status.isTerminal }
            .sorted { lhs, rhs in
                let l = laneRank(lhs), r = laneRank(rhs)
                return l != r ? l < r : lhs.createdAt < rhs.createdAt
            }
    }

    private var recentJobs: [Job] {
        jobs.filter { $0.status.isTerminal && $0.jobType != .audioSeparation }
            .sorted { ($0.finishedAt ?? $0.updatedAt) > ($1.finishedAt ?? $1.updatedAt) }
            .prefix(Self.maxRecentRows)
            .map { $0 }
    }

    /// 只在任务增删或状态变化时触发列表布局动画；进度变化由行内单独做动画。
    private var listAnimationKey: [String] {
        activeJobs.prefix(Self.maxActiveRows).map { "a:\($0.id):\($0.status.rawValue)" }
            + recentJobs.map { "r:\($0.id):\($0.status.rawValue)" }
            + ["e:\(isRecentExpanded)"]
    }

    private func motion(_ animation: Animation) -> Animation? {
        reduceMotion ? nil : animation
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            downloadForm
            jobSections
            Divider()
            actionRows
        }
        .padding(12)
        .frame(width: 320)
        .animation(motion(.spring(response: 0.42, dampingFraction: 0.86)), value: listAnimationKey)
        .background(MenuBarWindowAccessor(window: $hostWindow))
        .onAppear(perform: refreshForPresentation)
        // 菜单栏小窗口关闭后视图状态会保留，onAppear 不一定每次触发，所以以窗口成为 key 作为“又打开了一次”的信号。
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didBecomeKeyNotification)) { note in
            guard let hostWindow, (note.object as? NSWindow) === hostWindow else { return }
            refreshForPresentation()
        }
    }

    // MARK: 头部

    private var header: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.headline)
                .contentTransition(.numericText())
                .animation(motion(.snappy), value: title)
            let summary = queueSummary
            if !summary.isEmpty {
                Text(summary)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .contentTransition(.numericText())
                    .animation(motion(.snappy), value: summary)
                    .transition(.menuBlurFade)
            }
        }
    }

    private var queueSummary: String {
        var parts: [String] = []
        if runningCount > 0 { parts.append("正在处理 \(runningCount)") }
        if queuedCount > 0 { parts.append("排队 \(queuedCount)") }
        if pausedCount > 0 { parts.append("暂停 \(pausedCount)") }
        return parts.joined(separator: " · ")
    }

    // MARK: 输入与提交

    private var downloadForm: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                TextField("粘贴分享链接", text: $urlText)
                    .textFieldStyle(.roundedBorder)
                    .focused($isURLFieldFocused)
                    .onSubmit(startDownload)
                    .overlay {
                        RoundedRectangle(cornerRadius: 6)
                            .stroke(Color.red.opacity(resultIsError && resultMessage != nil ? 0.8 : 0), lineWidth: 1.5)
                            .allowsHitTesting(false)
                    }
                    .modifier(MenuShakeEffect(animatableData: shakeTrigger))
                if !urlText.isEmpty {
                    Button {
                        withAnimation(motion(.snappy(duration: 0.2))) {
                            urlText = ""
                            resultMessage = nil
                        }
                        isURLFieldFocused = true
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.borderless)
                    .help("清空")
                    .accessibilityLabel("清空链接")
                    .transition(.scale(scale: 0.6).combined(with: .opacity))
                }
                Button {
                    pasteFromClipboard()
                } label: {
                    Image(systemName: "doc.on.clipboard")
                }
                .help("从剪贴板粘贴")
                .accessibilityLabel("从剪贴板粘贴")
            }
            .animation(motion(.snappy(duration: 0.2)), value: urlText.isEmpty)

            HStack(spacing: 8) {
                Picker("类型", selection: $jobType) {
                    Text("视频").tag(JobType.download)
                    Text("仅音频").tag(JobType.audioDownload)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .frame(width: 140)
                Spacer()
                submitButton
            }

            Group {
                if isBackendUnhealthy {
                    messageText("后端未连接，请先重新检测后端。", color: .red)
                } else if let resultMessage {
                    messageText(resultMessage, color: resultIsError ? .red : .secondary)
                        .id(resultMessage)
                }
                if isAlreadySubmitted, phase == .idle {
                    messageText("这个链接刚才已经提交过，确认要再下载一次再点下载。", color: .orange)
                }
            }
            .animation(motion(.easeOut(duration: 0.22)), value: resultMessage)
            .animation(motion(.easeOut(duration: 0.22)), value: isAlreadySubmitted)
        }
    }

    private func messageText(_ text: String, color: Color) -> some View {
        Text(text)
            .font(.caption)
            .foregroundStyle(color)
            .lineLimit(3)
            .fixedSize(horizontal: false, vertical: true)
            .transition(.menuBlurFade)
    }

    private var submitButton: some View {
        Button(action: startDownload) {
            ZStack {
                switch phase {
                case .idle:
                    Text("下载")
                        .transition(.menuBlurFade)
                case .submitting:
                    HStack(spacing: 5) {
                        ProgressView()
                            .controlSize(.mini)
                        Text("提交中")
                    }
                    .transition(.menuBlurFade)
                case .success:
                    Label("已加入", systemImage: "checkmark")
                        .transition(.menuBlurFade)
                }
            }
            .frame(minWidth: 52)
        }
        .buttonStyle(.borderedProminent)
        .tint(phase == .success ? .green : .accentColor)
        .keyboardShortcut(.defaultAction)
        .disabled(phase == .submitting || (phase == .idle && (trimmedURL.isEmpty || isBackendUnhealthy)))
        .animation(motion(.snappy(duration: 0.28)), value: phase)
    }

    // MARK: 任务列表

    @ViewBuilder
    private var jobSections: some View {
        let visibleActive = Array(activeJobs.prefix(Self.maxActiveRows))
        let recent = recentJobs
        if !visibleActive.isEmpty || !recent.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                if !visibleActive.isEmpty {
                    sectionTitle("进行中", count: activeJobs.count)
                    ForEach(visibleActive) { job in
                        MenuBarActiveJobRow(job: job)
                            .matchedGeometryEffect(id: job.id, in: rowNamespace)
                            .transition(.menuRowInsert)
                    }
                    if activeJobs.count > visibleActive.count {
                        Text("还有 \(activeJobs.count - visibleActive.count) 个任务，在主窗口查看")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .padding(.leading, 8)
                    }
                }
                if !recent.isEmpty {
                    recentHeader
                    if isRecentExpanded {
                        ForEach(recent) { job in
                            MenuBarRecentJobRow(
                                job: job,
                                isOnClipboard: job.id == clipboardJobID,
                                copy: { await copyJobFile(job) }
                            )
                            .matchedGeometryEffect(id: job.id, in: rowNamespace)
                            .transition(.menuRowInsert)
                        }
                    }
                }
            }
            .transition(.menuBlurFade)
        }
    }

    private func sectionTitle(_ text: String, count: Int) -> some View {
        HStack(spacing: 4) {
            Text(text)
            Text("\(count)")
                .contentTransition(.numericText(value: Double(count)))
        }
        .font(.caption.weight(.medium))
        .foregroundStyle(.secondary)
        .padding(.top, 2)
    }

    private var recentHeader: some View {
        Button {
            withAnimation(motion(.spring(response: 0.35, dampingFraction: 0.85))) {
                isRecentExpanded.toggle()
            }
        } label: {
            HStack(spacing: 4) {
                Text("最近完成")
                Image(systemName: "chevron.right")
                    .font(.caption2.weight(.semibold))
                    .rotationEffect(.degrees(isRecentExpanded ? 90 : 0))
                Spacer()
            }
            .font(.caption.weight(.medium))
            .foregroundStyle(.secondary)
            .padding(.top, 2)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(isRecentExpanded ? "收起最近完成" : "展开最近完成")
    }

    // MARK: 常用操作

    private var actionRows: some View {
        VStack(alignment: .leading, spacing: 2) {
            MenuBarActionRow(title: "打开主窗口", systemImage: "macwindow", action: showMainWindow)
            MenuBarActionRow(title: "刷新素材库", systemImage: "arrow.clockwise", action: refreshJobs)
                .disabled(isRefreshing)
            MenuBarActionRow(title: "重新检测后端", systemImage: "stethoscope", action: recheckBackend)
            Divider()
                .padding(.vertical, 2)
            MenuBarActionRow(title: "退出 XDownloader", systemImage: "power", action: quit)
        }
    }

    // MARK: 行为

    private func startDownload() {
        let rawURL = trimmedURL
        guard phase == .idle, !rawURL.isEmpty, !isBackendUnhealthy else { return }
        phaseToken += 1
        let token = phaseToken
        phase = .submitting
        resultMessage = nil
        Task {
            let error = await submit(rawURL, jobType)
            guard token == phaseToken else { return }
            if let error {
                phase = .idle
                resultIsError = true
                resultMessage = error
                shake()
            } else {
                submittedURLs.insert(rawURL)
                resultIsError = false
                resultMessage = "已加入下载队列，下载完成后会自动复制文件。"
                if trimmedURL == rawURL { urlText = "" }
                phase = .success
                // 成功态停留片刻再恢复，形成「下载 → 提交中 → ✓ 已加入 → 下载」的完整反馈。
                try? await Task.sleep(for: .seconds(1.6))
                if token == phaseToken, phase == .success {
                    phase = .idle
                }
            }
        }
    }

    private func shake() {
        guard !reduceMotion else { return }
        withAnimation(.linear(duration: 0.42)) {
            shakeTrigger += 1
        }
    }

    private func clipboardSupportedURL() -> String? {
        guard let text = NSPasteboard.general.string(forType: .string) else { return nil }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if AppController.isValidSupportedSourceURL(trimmed) {
            return trimmed
        }
        return ClipboardURLExtractor.firstSupportedURL(in: text)
    }

    /// 每次打开小窗口时调用：不自动读剪贴板，只清掉已提交过的旧链接和上次的结果提示。
    private func refreshForPresentation() {
        presentationTick += 1
        isURLFieldFocused = true
        guard phase != .submitting else { return }
        if isAlreadySubmitted {
            urlText = ""
        }
        resultMessage = nil
        resultIsError = false
    }

    private func pasteFromClipboard() {
        if let url = clipboardSupportedURL() {
            urlText = url
            resultIsError = false
            resultMessage = nil
        } else {
            resultIsError = true
            resultMessage = "剪贴板中没有受支持的链接。"
            shake()
        }
    }
}

/// 进行中任务：进度条平滑增长，百分比数字滚动。
private struct MenuBarActiveJobRow: View {
    let job: Job
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: MacNativeStyle.statusSymbol(job.status))
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(MacNativeStyle.statusColor(job.status))
                .frame(width: 16)
                .contentTransition(.symbolEffect(.replace))
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(job.mediaTitle ?? job.sourceURL)
                        .font(.callout)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Spacer(minLength: 4)
                    Text(job.progressText)
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .contentTransition(.numericText(value: job.progressFraction))
                }
                MenuProgressBar(
                    fraction: job.progressFraction,
                    color: MacNativeStyle.statusColor(job.status)
                )
                HStack(spacing: 4) {
                    Text(job.status.presentationTitle)
                        .contentTransition(.interpolate)
                    if let speed = job.speedText {
                        Text("·")
                        Text(speed)
                            .monospacedDigit()
                            .contentTransition(.numericText())
                    }
                }
                .font(.caption2)
                .foregroundStyle(.secondary)
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.045)))
        .animation(reduceMotion ? nil : .smooth(duration: 0.5), value: job.progressFraction)
        .animation(reduceMotion ? nil : .snappy, value: job.status)
    }
}

/// 最近完成的任务：「复制」按钮原地变成「✓ 已复制」，失败时抖动并提示原因。
private struct MenuBarRecentJobRow: View {
    let job: Job
    let isOnClipboard: Bool
    let copy: () async -> String?

    private enum CopyPhase: Equatable {
        case idle
        case copying
        case copied
        case failed
    }

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var copyPhase: CopyPhase = .idle
    @State private var copyToken = 0
    @State private var shakeTrigger: CGFloat = 0
    @State private var failureMessage: String?
    @State private var isHovering = false

    private var canCopy: Bool {
        job.status == .completed
    }

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: MacNativeStyle.statusSymbol(job.status))
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(MacNativeStyle.statusColor(job.status))
                .frame(width: 16)
            VStack(alignment: .leading, spacing: 2) {
                Text(job.mediaTitle ?? job.sourceURL)
                    .font(.callout)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Group {
                    if let failureMessage {
                        Text(failureMessage)
                            .foregroundStyle(.red)
                    } else if job.status == .completed {
                        Text(isOnClipboard ? "在剪贴板，可直接粘贴" : job.jobType.presentationTitle)
                            .foregroundStyle(isOnClipboard ? Color.green : Color.secondary)
                    } else {
                        Text(job.userMessage ?? job.status.presentationTitle)
                            .foregroundStyle(.red)
                    }
                }
                .font(.caption2)
                .lineLimit(1)
                .transition(.menuBlurFade)
                .id("\(failureMessage ?? "")-\(isOnClipboard)")
            }
            Spacer(minLength: 4)
            if canCopy {
                copyButton
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 5)
        .background(
            RoundedRectangle(cornerRadius: 7)
                .fill(Color.primary.opacity(isHovering ? 0.07 : 0.03))
        )
        .modifier(MenuShakeEffect(animatableData: shakeTrigger))
        .onHover { hovering in
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.15)) { isHovering = hovering }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: failureMessage)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: isOnClipboard)
    }

    private var copyButton: some View {
        Button(action: performCopy) {
            ZStack {
                switch copyPhase {
                case .idle, .failed:
                    Label("复制", systemImage: "doc.on.doc")
                        .transition(.menuBlurFade)
                case .copying:
                    ProgressView()
                        .controlSize(.mini)
                        .transition(.menuBlurFade)
                case .copied:
                    Label("已复制", systemImage: "checkmark")
                        .transition(.menuBlurFade)
                }
            }
            .font(.caption)
            .frame(minWidth: 58)
        }
        .buttonStyle(.bordered)
        .controlSize(.small)
        .tint(copyPhase == .copied ? .green : nil)
        .disabled(copyPhase == .copying)
        .animation(reduceMotion ? nil : .snappy(duration: 0.25), value: copyPhase)
        .accessibilityLabel(copyPhase == .copied ? "已复制" : "复制文件")
    }

    private func performCopy() {
        guard copyPhase != .copying else { return }
        copyToken += 1
        let token = copyToken
        copyPhase = .copying
        failureMessage = nil
        Task {
            let error = await copy()
            guard token == copyToken else { return }
            if let error {
                copyPhase = .failed
                failureMessage = error
                if !reduceMotion {
                    withAnimation(.linear(duration: 0.42)) { shakeTrigger += 1 }
                }
            } else {
                copyPhase = .copied
                try? await Task.sleep(for: .seconds(1.5))
                if token == copyToken, copyPhase == .copied {
                    copyPhase = .idle
                }
            }
        }
    }
}

/// 自绘进度条：宽度变化可被动画平滑插值。
private struct MenuProgressBar: View {
    let fraction: Double
    let color: Color

    var body: some View {
        GeometryReader { proxy in
            ZStack(alignment: .leading) {
                Capsule()
                    .fill(Color.primary.opacity(0.08))
                Capsule()
                    .fill(color)
                    .frame(width: max(4, proxy.size.width * min(max(fraction, 0), 1)))
            }
        }
        .frame(height: 4)
        .accessibilityElement()
        .accessibilityLabel("进度")
        .accessibilityValue("\(Int((min(max(fraction, 0), 1) * 100).rounded()))%")
    }
}

/// 左右抖动：animatableData 每增加 1 抖动一轮，用于输入错误等反馈。
private struct MenuShakeEffect: GeometryEffect {
    var travel: CGFloat = 5
    var animatableData: CGFloat

    func effectValue(size: CGSize) -> ProjectionTransform {
        ProjectionTransform(CGAffineTransform(translationX: travel * sin(animatableData * .pi * 4), y: 0))
    }
}

private struct MenuBlurFadeModifier: ViewModifier {
    let isActive: Bool

    func body(content: Content) -> some View {
        content
            .blur(radius: isActive ? 4 : 0)
            .opacity(isActive ? 0 : 1)
    }
}

private extension AnyTransition {
    /// 模糊 + 淡入淡出，用于文字和按钮内容的原地替换。
    static var menuBlurFade: AnyTransition {
        .modifier(active: MenuBlurFadeModifier(isActive: true), identity: MenuBlurFadeModifier(isActive: false))
    }

    /// 列表行出现时从上方轻微滑入，消失时缩小淡出。
    static var menuRowInsert: AnyTransition {
        .asymmetric(
            insertion: .move(edge: .top).combined(with: .opacity).combined(with: menuBlurFade),
            removal: .scale(scale: 0.96).combined(with: .opacity)
        )
    }
}

/// 取得承载 SwiftUI 视图的 NSWindow，用来只响应菜单栏小窗口自身的 key 事件。
private struct MenuBarWindowAccessor: NSViewRepresentable {
    @Binding var window: NSWindow?

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        DispatchQueue.main.async { window = view.window }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        if window !== nsView.window {
            DispatchQueue.main.async { window = nsView.window }
        }
    }
}

private struct MenuBarActionRow: View {
    let title: String
    let systemImage: String
    let action: () -> Void
    @State private var isHovering = false
    @Environment(\.isEnabled) private var isEnabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: systemImage)
                    .frame(width: 18)
                Text(title)
            }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 8)
                .padding(.vertical, 5)
                .contentShape(Rectangle())
                .background(
                    RoundedRectangle(cornerRadius: 5)
                        .fill(isHovering && isEnabled ? Color.accentColor.opacity(0.18) : Color.clear)
                )
        }
        .buttonStyle(.plain)
        .foregroundStyle(isEnabled ? Color.primary : Color.secondary)
        .onHover { hovering in
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.12)) { isHovering = hovering }
        }
    }
}

private struct MacDownloadPerformanceSettingsView: View {
    @Binding var performance: DownloadPerformanceSettings
    let statusMessage: String?
    let isRestartingBackend: Bool
    let automaticDefaults: () -> DownloadPerformanceSettings
    let resetToBalanced: () -> Void
    let restartBackend: () -> Void

    private let jobOptions = [1, 2, 3, 4]
    private let connectionOptions = [1, 4, 8, 16]
    private let fragmentOptions = [1, 4, 8, 16]
    private let segmentSizeOptions = [4 * 1024 * 1024, 8 * 1024 * 1024, 16 * 1024 * 1024]
    private let ffmpegThreadOptions = [0, 1, 2, 4, 8]
    private let hourOptions = Array(0...23)
    private var usesAutomaticPerformance: Bool { performance.performanceMode == .automatic }

    var body: some View {
        Form {
            Section("下载与性能") {
                Picker("性能模式", selection: $performance.performanceMode) {
                    ForEach(DownloadPerformanceMode.allCases) { mode in
                        Text(mode.title).tag(mode)
                    }
                }
                .pickerStyle(.segmented)
                .onChange(of: performance.performanceMode) { _, mode in
                    performance = mode == .automatic ? automaticDefaults() : DownloadPerformanceSettings.defaults(for: mode)
                }

                if usesAutomaticPerformance {
                    Text("自动模式默认使用高速；未插电会降到均衡，低电量或系统发热会降到省电。")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }

                Picker("同时下载任务", selection: $performance.simultaneousDownloadJobs) {
                    ForEach(jobOptions, id: \.self) { value in
                        Text("\(value)").tag(value)
                    }
                }
                .disabled(usesAutomaticPerformance)

                Toggle("直连分片下载", isOn: $performance.directDownloadAccelerationEnabled)
                    .disabled(usesAutomaticPerformance)

                Picker("直连连接数", selection: $performance.directDownloadMaxConnections) {
                    ForEach(connectionOptions, id: \.self) { value in
                        Text("\(value)").tag(value)
                    }
                }
                .disabled(usesAutomaticPerformance || !performance.directDownloadAccelerationEnabled)

                Picker("分片大小", selection: $performance.directDownloadSegmentSizeBytes) {
                    ForEach(segmentSizeOptions, id: \.self) { value in
                        Text(byteSizeTitle(value)).tag(value)
                    }
                }
                .disabled(usesAutomaticPerformance || !performance.directDownloadAccelerationEnabled)

                Picker("yt-dlp 分片", selection: $performance.ytdlpConcurrentFragments) {
                    ForEach(fragmentOptions, id: \.self) { value in
                        Text("\(value)").tag(value)
                    }
                }
                .disabled(usesAutomaticPerformance)

                Picker("合并与转码线程", selection: $performance.ffmpegThreadCount) {
                    ForEach(ffmpegThreadOptions, id: \.self) { value in
                        Text(value == 0 ? "自动" : "\(value)").tag(value)
                    }
                }
                .disabled(usesAutomaticPerformance)

                TextField("速度限制", text: $performance.downloadRateLimit, prompt: Text("不限"))
                    .textFieldStyle(.roundedBorder)
            }

            Section("队列") {
                Toggle("夜间下载", isOn: $performance.nightDownloadEnabled)

                Picker("开始时间", selection: $performance.nightDownloadStartHour) {
                    ForEach(hourOptions, id: \.self) { value in
                        Text(hourTitle(value)).tag(value)
                    }
                }
                .disabled(!performance.nightDownloadEnabled)

                Picker("结束时间", selection: $performance.nightDownloadEndHour) {
                    ForEach(hourOptions, id: \.self) { value in
                        Text(hourTitle(value)).tag(value)
                    }
                }
                .disabled(!performance.nightDownloadEnabled)
            }

            Section {
                HStack {
                    Button("恢复均衡默认值", action: resetToBalanced)
                    Spacer()
                    Button {
                        restartBackend()
                    } label: {
                        if isRestartingBackend {
                            ProgressView()
                                .controlSize(.small)
                        } else {
                            Text("应用并重启后端")
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(isRestartingBackend)
                }
                if let statusMessage {
                    Text(statusMessage)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
        }
        .formStyle(.grouped)
        .padding(22)
        .frame(width: 520)
    }

    private func byteSizeTitle(_ value: Int) -> String {
        "\(value / 1024 / 1024) MB"
    }

    private func hourTitle(_ value: Int) -> String {
        String(format: "%02d:00", value)
    }
}

private struct WechatChannelsLoginPanel: View {
    @Environment(\.dismiss) private var dismiss
    @State private var isWorking = false
    @State private var isBrowserOpen = false
    @State private var statusMessage: String?

    let isConfigured: Bool
    let startLogin: () async -> Bool
    let saveLogin: () async -> String?
    let clearLogin: () async -> Bool
    let cancelLogin: () async -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Label("视频号登录", systemImage: "play.rectangle.on.rectangle")
                    .font(.title3.weight(.semibold))
                Spacer()
                Label(isConfigured ? "已保存" : "未保存", systemImage: isConfigured ? "checkmark.circle.fill" : "circle")
                    .font(.caption)
                    .foregroundStyle(isConfigured ? .green : .secondary)
            }

            Text("点击下方按钮后会打开独立的 Chromium 登录窗口。请在那个窗口完成元宝登录，再回到这里保存。")
                .font(.footnote)
                .foregroundStyle(.secondary)

            VStack(alignment: .leading, spacing: 16) {
                Label(
                    isBrowserOpen ? "Chromium 登录窗口已打开" : "尚未打开登录窗口",
                    systemImage: isBrowserOpen ? "checkmark.circle.fill" : "safari"
                )
                .font(.headline)
                .foregroundStyle(isBrowserOpen ? .green : .secondary)

                Text("1. 打开登录窗口\n2. 使用微信扫码或手机号完成登录\n3. 确认元宝首页已经显示你的账号\n4. 回到这里点击“我已登录，保存”")
                    .font(.body)
                    .foregroundStyle(.secondary)

                Button(isBrowserOpen ? "重新显示登录窗口" : "打开 Chromium 登录窗口", action: openLoginBrowser)
                    .buttonStyle(.borderedProminent)
                    .disabled(isWorking)
            }
            .padding(24)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(MacNativeStyle.insetBackground)
            .clipShape(RoundedRectangle(cornerRadius: 8))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(MacNativeStyle.border, lineWidth: 1))

            HStack(spacing: 10) {
                if let statusMessage {
                    Text(statusMessage)
                        .font(.footnote)
                        .foregroundStyle(statusMessage.contains("成功") ? .green : .secondary)
                }
                Spacer()
                if isConfigured {
                    Button("清除已保存状态", role: .destructive, action: clearSavedLogin)
                        .disabled(isWorking)
                }
                Button("关闭") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                    .disabled(isWorking)
                Button(action: captureAndSaveLogin) {
                    if isWorking {
                        ProgressView()
                            .controlSize(.small)
                    } else {
                        Text("我已登录，保存")
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(isWorking || !isBrowserOpen)
            }
        }
        .padding(20)
        .frame(width: 620)
        .task {
            if !isConfigured {
                openLoginBrowser()
            }
        }
        .onDisappear {
            Task { await cancelLogin() }
        }
    }

    private func openLoginBrowser() {
        guard !isWorking else { return }
        isWorking = true
        statusMessage = "正在打开 Chromium…"
        Task { @MainActor in
            let opened = await startLogin()
            isBrowserOpen = opened
            statusMessage = opened ? "登录窗口已打开，请在那里完成登录。" : "未能打开登录窗口，请稍后重试。"
            isWorking = false
        }
    }

    private func captureAndSaveLogin() {
        guard !isWorking else { return }
        isWorking = true
        statusMessage = "正在确认登录并保存…"
        Task { @MainActor in
            let failureMessage = await saveLogin()
            statusMessage = failureMessage ?? "登录状态保存成功，现在可以粘贴视频号链接。"
            if failureMessage == nil {
                isBrowserOpen = false
            }
            isWorking = false
        }
    }

    private func clearSavedLogin() {
        guard !isWorking else { return }
        isWorking = true
        Task { @MainActor in
            let cleared = await clearLogin()
            statusMessage = cleared ? "已清除保存的视频号登录状态。" : "清除失败，请稍后重试。"
            isWorking = false
        }
    }
}

private struct WechatArticlesArchivePanel: View {
    @Environment(\.dismiss) private var dismiss
    let store: JobStore
    let controller: AppController

    @State private var loginStatus = WechatArticlesLoginStatus(isOpen: false, isConfigured: false)
    @State private var searchText = ""
    @State private var searchResults: [WechatArticleAccount] = []
    @State private var savedAccounts: [WechatArticleAccount] = []
    @State private var selectedAccount: WechatArticleAccount?
    @State private var articles: [WechatArticle] = []
    @State private var selectedArticleIDs: Set<String> = []
    @State private var articleSearch = ""
    @State private var maxPages = 20
    @State private var startPage = 0
    @State private var selectedFormats: Set<String> = ["html", "md", "docx", "pdf", "csv", "json"]
    @State private var isWorking = false
    @State private var collectionTask: Task<Void, Never>?
    @State private var message: String?

    private var visibleArticles: [WechatArticle] {
        let query = articleSearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !query.isEmpty else { return articles }
        return articles.filter { $0.title.lowercased().contains(query) }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Label("公众号文章归档", systemImage: "doc.text.magnifyingglass")
                    .font(.title2.bold())
                Spacer()
                Label(loginStatus.isConfigured ? "后台已登录" : "需要登录", systemImage: loginStatus.isConfigured ? "checkmark.circle.fill" : "person.badge.key")
                    .foregroundStyle(loginStatus.isConfigured ? .green : .orange)
                Button("关闭") { dismiss() }
            }
            .padding(18)

            Divider()

            HSplitView {
                accountColumn
                    .frame(minWidth: 300, idealWidth: 340, maxWidth: 400)
                articleColumn
                    .frame(minWidth: 560)
            }
        }
        .frame(width: 980, height: 700)
        .task { await refreshAll() }
        .onDisappear {
            collectionTask?.cancel()
            if loginStatus.isOpen {
                Task { _ = await controller.cancelWechatArticlesLogin(store: store) }
            }
        }
    }

    private var accountColumn: some View {
        VStack(alignment: .leading, spacing: 14) {
            GroupBox("第一步：公众号后台授权") {
                VStack(alignment: .leading, spacing: 10) {
                    Text("用运营者微信扫码登录 mp.weixin.qq.com。状态只保存在本机。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    HStack {
                        Button(loginStatus.isOpen ? "登录窗口已打开" : "打开扫码登录") { openLogin() }
                            .disabled(isWorking)
                        Button("我已登录，保存") { saveLogin() }
                            .buttonStyle(.borderedProminent)
                            .disabled(isWorking || !loginStatus.isOpen)
                        if loginStatus.isConfigured {
                            Button("清除", role: .destructive) { clearLogin() }
                                .disabled(isWorking)
                        }
                    }
                }
                .padding(.vertical, 4)
            }

            GroupBox("第二步：搜索公众号") {
                VStack(spacing: 10) {
                    HStack {
                        TextField("输入公众号名称", text: $searchText)
                            .onSubmit { searchAccounts() }
                        Button("搜索") { searchAccounts() }
                            .disabled(isWorking || !loginStatus.isConfigured || searchText.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                    if searchResults.isEmpty {
                        Text(loginStatus.isConfigured ? "输入名称后搜索并选择公众号。" : "请先完成后台登录。")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    } else {
                        ForEach(searchResults) { account in
                            accountRow(account, actionTitle: "选择") {
                                selectedAccount = account
                                startPage = 0
                            }
                        }
                    }
                }
                .padding(.vertical, 4)
            }

            GroupBox("已归档公众号") {
                ScrollView {
                    LazyVStack(spacing: 8) {
                        ForEach(savedAccounts) { account in
                            accountRow(account, actionTitle: account.id == selectedAccount?.id ? "已选" : "打开") {
                                selectedAccount = account
                                startPage = 0
                                loadArticles(account)
                            }
                        }
                    }
                }
                .frame(maxHeight: .infinity)
            }
        }
        .padding(16)
    }

    private func accountRow(_ account: WechatArticleAccount, actionTitle: String, action: @escaping () -> Void) -> some View {
        HStack {
            VStack(alignment: .leading, spacing: 3) {
                Text(account.name).fontWeight(.medium)
                if account.articleCount > 0 {
                    Text("已归档 \(account.articleCount) 篇").font(.caption).foregroundStyle(.secondary)
                } else if let description = account.description, !description.isEmpty {
                    Text(description).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
            }
            Spacer()
            Button(actionTitle, action: action).disabled(isWorking)
        }
    }

    private var articleColumn: some View {
        VStack(alignment: .leading, spacing: 12) {
            GroupBox("第三步：采集历史文章") {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Text(selectedAccount?.name ?? "尚未选择公众号").font(.headline)
                        Spacer()
                        Stepper("从第 \(startPage + 1) 页", value: $startPage, in: 0...999)
                            .fixedSize()
                        Picker("本次", selection: $maxPages) {
                            Text("20 页").tag(20)
                            Text("50 页").tag(50)
                            Text("100 页").tag(100)
                        }
                        .frame(width: 130)
                        Button(startPage == 0 ? "开始采集" : "继续采集") { collectSelectedAccount() }
                            .buttonStyle(.borderedProminent)
                            .disabled(isWorking || !loginStatus.isConfigured || selectedAccount == nil)
                        if collectionTask != nil {
                            Button("停止") { collectionTask?.cancel() }
                        }
                    }
                    Text("只读取标题列表，每完成一页就立即展示；正文会在导出时按需下载。会自动去重并在没有更多文章时停止。")
                        .font(.caption).foregroundStyle(.secondary)
                }.padding(.vertical, 4)
            }

            HStack {
                HStack(spacing: 7) {
                    Image(systemName: "magnifyingglass")
                        .foregroundStyle(.secondary)
                    TextField("搜索文章标题", text: $articleSearch)
                        .textFieldStyle(.plain)
                    if !articleSearch.isEmpty {
                        Button {
                            articleSearch = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                        .help("清除搜索")
                    }
                }
                .padding(.horizontal, 9)
                .frame(height: 30)
                .background(MacNativeStyle.insetBackground, in: RoundedRectangle(cornerRadius: 7))
                .overlay(RoundedRectangle(cornerRadius: 7).stroke(MacNativeStyle.border, lineWidth: 1))
                Text(articleSearch.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                     ? "\(articles.count) 篇"
                     : "\(visibleArticles.count) / \(articles.count) 篇")
                    .foregroundStyle(.secondary)
                Button("全选") { selectedArticleIDs = Set(visibleArticles.map(\.id)) }
                Button("清空") { selectedArticleIDs.removeAll() }
            }

            List(visibleArticles, selection: $selectedArticleIDs) { article in
                HStack(spacing: 10) {
                    Toggle("", isOn: Binding(
                        get: { selectedArticleIDs.contains(article.id) },
                        set: { checked in
                            if checked { selectedArticleIDs.insert(article.id) } else { selectedArticleIDs.remove(article.id) }
                        }
                    )).labelsHidden()
                    VStack(alignment: .leading, spacing: 3) {
                        Text(article.title).lineLimit(2)
                        HStack {
                            Text(article.accountName)
                            if let time = article.publishedAt {
                                Text(Date(timeIntervalSince1970: TimeInterval(time)), style: .date)
                            }
                            if article.hasContent { Text("正文已缓存") }
                        }.font(.caption).foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button {
                        if let url = URL(string: article.url) { NSWorkspace.shared.open(url) }
                    } label: { Image(systemName: "safari") }
                        .buttonStyle(.borderless)
                        .help("打开原文")
                }
                .tag(article.id)
            }
            .overlay {
                if articles.isEmpty {
                    ContentUnavailableView("还没有文章", systemImage: "doc.text", description: Text("选择公众号后开始采集历史文章。"))
                }
            }

            HStack {
                ForEach([("HTML", "html"), ("Markdown", "md"), ("Word", "docx"), ("PDF", "pdf"), ("CSV", "csv"), ("JSON", "json")], id: \.1) { label, value in
                    Toggle(label, isOn: Binding(
                        get: { selectedFormats.contains(value) },
                        set: { checked in
                            if checked {
                                selectedFormats.insert(value)
                            } else {
                                selectedFormats.remove(value)
                            }
                        }
                    ))
                    .toggleStyle(.checkbox)
                }
                Spacer()
                if isWorking { ProgressView().controlSize(.small) }
                Button(selectedArticleIDs.isEmpty ? "导出该公众号全部文章" : "导出已选 \(selectedArticleIDs.count) 篇") { exportArticles() }
                    .buttonStyle(.borderedProminent)
                    .disabled(isWorking || articles.isEmpty || selectedFormats.isEmpty)
            }

            if let message {
                Text(message).font(.footnote).foregroundStyle(message.contains("失败") ? .red : .secondary)
            }
        }
        .padding(16)
    }

    private func refreshAll() async {
        isWorking = true
        defer { isWorking = false }
        if let status = await controller.wechatArticlesLoginStatus(store: store) { loginStatus = status }
        if let accounts = await controller.listWechatArticleAccounts(store: store) {
            savedAccounts = accounts
            if selectedAccount == nil, let first = accounts.first {
                selectedAccount = first
                if let items = await controller.listWechatArticles(accountID: first.id, store: store) { articles = items }
            }
        }
    }

    private func openLogin() {
        isWorking = true
        message = "正在打开公众号后台登录窗口…"
        Task { @MainActor in
            if let status = await controller.startWechatArticlesLogin(store: store) {
                loginStatus = status
                message = "请在 Chromium 中扫码并确认登录，然后回到这里点击保存。"
            }
            isWorking = false
        }
    }

    private func saveLogin() {
        isWorking = true
        Task { @MainActor in
            if let status = await controller.saveWechatArticlesLogin(store: store) {
                loginStatus = status
                message = "公众号后台登录状态保存成功。"
            }
            isWorking = false
        }
    }

    private func clearLogin() {
        isWorking = true
        Task { @MainActor in
            if let status = await controller.deleteWechatArticlesLogin(store: store) {
                loginStatus = status
                message = "已清除公众号后台登录状态。"
            }
            isWorking = false
        }
    }

    private func searchAccounts() {
        let query = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return }
        isWorking = true
        message = "正在搜索公众号…"
        Task { @MainActor in
            if let results = await controller.searchWechatArticleAccounts(query: query, store: store) {
                searchResults = results
                message = results.isEmpty ? "没有找到公众号，请检查名称后重试。" : "找到 \(results.count) 个公众号，请选择正确的一个。"
            }
            isWorking = false
        }
    }

    private func collectSelectedAccount() {
        guard let account = selectedAccount else { return }
        isWorking = true
        let firstPage = startPage
        let requestedPages = maxPages
        message = "正在读取第 \(firstPage + 1) 页标题…"
        collectionTask = Task { @MainActor in
            var discovered = 0
            var completedPages = 0
            var reachedEnd = false
            var usedPublicIndex = false
            for page in firstPage..<(firstPage + requestedPages) {
                guard !Task.isCancelled else { break }
                message = "正在读取第 \(page + 1) 页标题；已发现 \(discovered) 篇…"
                guard let result = await controller.collectWechatArticlePage(account: account, page: page, store: store) else {
                    message = store.errorMessage ?? "第 \(page + 1) 页读取失败，请稍后从该页继续。"
                    break
                }
                completedPages += 1
                discovered += result.discoveredCount
                usedPublicIndex = usedPublicIndex || result.source == "public_index"
                startPage = page + 1
                if let items = await controller.listWechatArticles(accountID: account.id, store: store) {
                    articles = items
                }
                let sourceNote = usedPublicIndex ? "（微信接口受限，已自动切换公开索引）" : ""
                message = "已读 \(completedPages) 页，发现 \(discovered) 篇标题，本地共有 \(result.storedCount) 篇。\(sourceNote)"
                if result.reachedEnd {
                    reachedEnd = true
                    break
                }
                if page + 1 < firstPage + requestedPages {
                    try? await Task.sleep(for: .seconds(1))
                }
            }
            if Task.isCancelled {
                message = "已停止；进度已保存，可从第 \(startPage + 1) 页继续。"
            } else if reachedEnd {
                let sourceNote = usedPublicIndex ? "；来源为公开索引，原文链接均已验证为微信链接" : ""
                message = "已到历史末尾：本次发现 \(discovered) 篇标题\(sourceNote)。"
            } else if completedPages == requestedPages {
                let sourceNote = usedPublicIndex ? "；微信接口受限，本批已自动使用公开索引" : ""
                message = "本批完成：读取 \(completedPages) 页，发现 \(discovered) 篇标题\(sourceNote)。"
            }
            if let accounts = await controller.listWechatArticleAccounts(store: store) { savedAccounts = accounts }
            collectionTask = nil
            isWorking = false
        }
    }

    private func loadArticles(_ account: WechatArticleAccount) {
        isWorking = true
        Task { @MainActor in
            if let items = await controller.listWechatArticles(accountID: account.id, store: store) {
                articles = items
                selectedArticleIDs.removeAll()
            }
            isWorking = false
        }
    }

    private func exportArticles() {
        isWorking = true
        message = "正在抓取正文并生成文件；文章较多时需要几分钟…"
        let ids = Array(selectedArticleIDs)
        Task { @MainActor in
            if let downloaded = await controller.exportWechatArticles(
                accountID: selectedAccount?.id,
                articleIDs: ids,
                formats: Array(selectedFormats),
                store: store
            ) {
                let panel = NSSavePanel()
                panel.nameFieldStringValue = downloaded.fileName
                let extensionName = (downloaded.fileName as NSString).pathExtension
                panel.allowedContentTypes = [UTType(filenameExtension: extensionName) ?? .data]
                if panel.runModal() == .OK, let destination = panel.url {
                    do {
                        if FileManager.default.fileExists(atPath: destination.path) {
                            try FileManager.default.removeItem(at: destination)
                        }
                        try FileManager.default.copyItem(at: downloaded.temporaryURL, to: destination)
                        message = "导出成功：\(destination.lastPathComponent)"
                    } catch {
                        message = "导出失败：\(error.localizedDescription)"
                    }
                } else {
                    message = "已取消保存。"
                }
                try? FileManager.default.removeItem(at: downloaded.temporaryURL)
            } else {
                message = store.errorMessage ?? "导出失败，请稍后重试。"
            }
            isWorking = false
        }
    }
}

private enum EpubPDFConversionOutcome: Sendable {
    case success(EpubPDFConversionResult)
    case split(EpubSplitConversionResult)
    case failure(fileName: String, message: String)
    case cancelled
}

/// 面板内部的进度消息：单本转换与分册转换统一成百分比 + 阶段说明。
private struct EpubPanelProgress: Sendable {
    let percent: Int
    let stage: String
}

private enum EpubSplitChoice: String, CaseIterable, Identifiable {
    case none
    case volume
    case chapters

    var id: String { rawValue }

    var title: String {
        switch self {
        case .none: "不拆分"
        case .volume: "按卷拆分"
        case .chapters: "按章节数"
        }
    }
}

private struct EpubPDFConverterPanel: View {
    @Environment(\.dismiss) private var dismiss
    @State private var converter = EpubPDFConverter()
    @State private var selectedEPUBs: [URL] = []
    @State private var outputDirectory: URL?
    @State private var options = EpubPDFConversionOptions.professionalA4
    @State private var isConverting = false
    @State private var completedCount = 0
    @State private var convertedResults: [EpubPDFConversionResult] = []
    @State private var failedMessages: [String] = []
    @State private var statusMessage: String?
    @State private var currentPercent = 0
    @State private var currentStage: String?
    @State private var splitChoice: EpubSplitChoice = .none
    @State private var splitChapterCount = EpubSplitMode.defaultChapterCount
    @State private var splitChoiceTouched = false
    @State private var bookStructure: EpubPackageStructure?
    @State private var bookStructureMessage: String?
    @State private var currentBookStartedAt: Date?
    @State private var cancellation: EpubPDFConversionCancellation?
    @State private var isCancelling = false
    @StateObject private var preview = EpubPDFPreviewModel()

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            header
            engineStatus
            HStack(alignment: .top, spacing: 16) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        sourceSection
                        outputSection
                        splitSection
                        optionsSection
                    }
                }
                .frame(width: 400, alignment: .top)
                EpubPDFPagePreviewPane(preview: preview)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            resultSection
            footer
        }
        .padding(20)
        .frame(minWidth: 920, minHeight: 640)
        .frame(width: 960, height: 700)
        .interactiveDismissDisabled(isConverting)
        .onDisappear {
            cancellation?.cancel()
            preview.cancel()
        }
        .onChange(of: selectedEPUBs) { _, _ in
            schedulePreview()
            inspectFirstBook()
        }
        .onChange(of: options) { _, _ in
            schedulePreview()
        }
        .onChange(of: converter.isEngineAvailable) { _, _ in
            schedulePreview()
        }
    }

    private func schedulePreview() {
        // 正式转换期间不跑预览，避免两个 Calibre 进程抢 CPU。
        guard !isConverting else { return }
        preview.schedule(
            epubURL: selectedEPUBs.first,
            converter: converter,
            options: options
        )
    }

    private var header: some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 4) {
                Label("EPUB 转 PDF", systemImage: "books.vertical.fill")
                    .font(.title2.weight(.semibold))
                Text("默认按原书排版。输入页码可看真实书页；调整字号或行距后会重新渲染这一页。")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button("关闭") { dismiss() }
                .keyboardShortcut(.cancelAction)
                .disabled(isConverting)
        }
    }

    private var engineStatus: some View {
        HStack(spacing: 10) {
            Label(
                converter.isEngineAvailable ? "Calibre 转换引擎已就绪" : "需要安装 Calibre 转换引擎",
                systemImage: converter.isEngineAvailable ? "checkmark.seal.fill" : "exclamationmark.triangle.fill"
            )
            .foregroundStyle(converter.isEngineAvailable ? .green : .orange)
            Spacer()
            if !converter.isEngineAvailable {
                Button("安装 Calibre") {
                    guard let url = URL(string: "https://calibre-ebook.com/download_osx") else { return }
                    NSWorkspace.shared.open(url)
                }
                Button("重新检测") { converter = EpubPDFConverter() }
            }
        }
        .font(.footnote)
        .padding(12)
        .background(MacNativeStyle.subtleBackground, in: RoundedRectangle(cornerRadius: MacNativeStyle.cornerRadius))
    }

    private var sourceSection: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text(selectedEPUBs.isEmpty ? "尚未选择电子书" : "已选 \(selectedEPUBs.count) 本")
                        .foregroundStyle(selectedEPUBs.isEmpty ? .secondary : .primary)
                    Spacer()
                    Button("选择 EPUB…", action: chooseEPUBs)
                        .disabled(isConverting)
                }
                if !selectedEPUBs.isEmpty {
                    List(selectedEPUBs, id: \.path) { url in
                        Label(url.lastPathComponent, systemImage: "book.closed")
                            .lineLimit(1)
                    }
                    .frame(height: min(CGFloat(selectedEPUBs.count) * 24 + 12, 88))
                }
            }
            .padding(4)
        } label: {
            Label("电子书", systemImage: "doc.badge.plus")
        }
    }

    private var outputSection: some View {
        GroupBox {
            HStack {
                Image(systemName: "folder")
                    .foregroundStyle(.secondary)
                Text(outputDirectory?.path ?? "选择 EPUB 后自动使用“转换后的PDF”子目录")
                    .font(.footnote)
                    .lineLimit(2)
                    .textSelection(.enabled)
                Spacer()
                Button("更改…", action: chooseOutputDirectory)
                    .disabled(isConverting)
            }
            .padding(4)
        } label: {
            Label("输出目录", systemImage: "folder.badge.gearshape")
        }
    }

    private var splitMode: EpubSplitMode {
        switch splitChoice {
        case .none: .none
        case .volume: .byVolume
        case .chapters: .byChapterCount(splitChapterCount)
        }
    }

    /// 大书（章节文件很多）建议拆分：整本一次渲染可能要几十分钟，阅读器也难以打开。
    private static let largeBookChapterThreshold = 300

    private var splitSection: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 10) {
                Picker("拆分", selection: Binding(
                    get: { splitChoice },
                    set: { newValue in
                        splitChoice = newValue
                        splitChoiceTouched = true
                    }
                )) {
                    ForEach(EpubSplitChoice.allCases) { choice in
                        Text(choice.title).tag(choice)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .disabled(isConverting)

                if splitChoice == .chapters {
                    Stepper(
                        "每 \(splitChapterCount) 个章节文件一册",
                        value: $splitChapterCount,
                        in: EpubSplitMode.chapterCountRange,
                        step: 50
                    )
                    .disabled(isConverting)
                }

                Text(splitPlanDescription)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(4)
        } label: {
            Label("拆分成多个 PDF", systemImage: "square.split.2x1")
        }
    }

    private var splitPlanDescription: String {
        if let bookStructureMessage { return bookStructureMessage }
        guard let bookStructure else {
            return "大书拆成多册后会同时转换多册，速度快很多，单个 PDF 也更容易打开。"
        }
        let parts = EpubSplitPlanner.plan(
            spineCount: bookStructure.spineCount,
            entries: bookStructure.topLevelEntries,
            mode: splitMode
        )
        let batchNote = selectedEPUBs.count > 1 ? "（以第一本为例，每本书分别拆分）" : ""
        guard !parts.isEmpty else {
            return bookStructure.spineCount >= Self.largeBookChapterThreshold
                ? "这本书有 \(bookStructure.spineCount) 个章节文件，整本转换会很慢，建议拆分。\(batchNote)"
                : "这本书有 \(bookStructure.spineCount) 个章节文件，整本转换即可。\(batchNote)"
        }
        let names = parts.prefix(3).map(\.title).joined(separator: "、")
        let more = parts.count > 3 ? " 等" : ""
        return "将拆成 \(parts.count) 个 PDF，同时转 \(EpubPDFConverter.defaultMaximumConcurrentParts) 册：\(names)\(more)。放在以书名命名的子文件夹里。\(batchNote)"
    }

    private func inspectFirstBook() {
        bookStructure = nil
        guard let first = selectedEPUBs.first else {
            bookStructureMessage = nil
            return
        }
        bookStructureMessage = "正在分析目录结构…"
        Task { @MainActor in
            let result = await Task.detached(priority: .userInitiated) { () -> Result<EpubPackageStructure, Error> in
                let didAccess = first.startAccessingSecurityScopedResource()
                defer { if didAccess { first.stopAccessingSecurityScopedResource() } }
                return Result { try EpubVolumeSplitter.inspect(epubURL: first) }
            }.value
            guard selectedEPUBs.first == first else { return }
            switch result {
            case let .success(structure):
                bookStructure = structure
                bookStructureMessage = nil
                if !splitChoiceTouched {
                    splitChoice = structure.spineCount >= Self.largeBookChapterThreshold ? .volume : .none
                }
            case let .failure(error):
                bookStructureMessage = "无法分析目录（\(error.localizedDescription)），仍可整本转换。"
            }
        }
    }

    private var optionsSection: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 12) {
                Picker("页面尺寸", selection: $options.paperSize) {
                    ForEach(EpubPDFConversionOptions.PaperSize.allCases) { size in
                        Text(size.title).tag(size)
                    }
                }
                .pickerStyle(.segmented)
                .disabled(isConverting)

                Toggle("使用原书字号和行距", isOn: $options.followOriginalTypography)
                    .disabled(isConverting)

                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text("正文字号")
                        Spacer()
                        Text(options.followOriginalTypography ? "原书" : "\(options.bodyFontSizePoints) pt")
                            .foregroundStyle(.secondary)
                            .monospacedDigit()
                    }
                    Slider(
                        value: Binding(
                            get: { Double(options.bodyFontSizePoints) },
                            set: { newValue in
                                options.followOriginalTypography = false
                                options.bodyFontSizePoints = EpubPDFTypography.clampedBodyFontSizePoints(Int(newValue.rounded()))
                            }
                        ),
                        in: Double(EpubPDFTypography.minimumBodyFontSizePoints)...Double(EpubPDFTypography.maximumBodyFontSizePoints),
                        step: 1
                    )
                    .disabled(isConverting)
                    .opacity(options.followOriginalTypography ? 0.45 : 1)
                    .accessibilityLabel("正文字号")
                }

                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text("行距")
                        Spacer()
                        Text(options.followOriginalTypography ? "原书" : lineHeightValueText)
                            .foregroundStyle(.secondary)
                            .monospacedDigit()
                    }
                    Slider(
                        value: Binding(
                            get: { Double(options.lineHeightPercent) },
                            set: { newValue in
                                options.followOriginalTypography = false
                                options.lineHeightPercent = EpubPDFTypography.clampedLineHeightPercent(Int(newValue.rounded()))
                            }
                        ),
                        in: Double(EpubPDFTypography.minimumLineHeightPercent)...Double(EpubPDFTypography.maximumLineHeightPercent),
                        step: 5
                    )
                    .disabled(isConverting)
                    .opacity(options.followOriginalTypography ? 0.45 : 1)
                    .accessibilityLabel("行距")
                    .accessibilityValue(lineHeightValueText)
                    HStack(spacing: 6) {
                        ForEach(EpubPDFTypography.lineHeightPresets, id: \.percent) { preset in
                            let selected = !options.followOriginalTypography && options.lineHeightPercent == preset.percent
                            Button(preset.title) {
                                options.followOriginalTypography = false
                                options.lineHeightPercent = preset.percent
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                            .tint(selected ? Color.accentColor : Color.secondary)
                            .disabled(isConverting)
                            .accessibilityAddTraits(selected ? .isSelected : [])
                        }
                    }
                }

                Toggle("每页底部显示页码", isOn: $options.addPageNumbers)
                    .disabled(isConverting)
                Toggle("在 PDF 末尾附加可打印目录", isOn: $options.addPrintableTableOfContents)
                    .disabled(isConverting)
                Text("不勾选原书时，右边会按你设的字号和行距重新画出这一页。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            .padding(4)
        } label: {
            Label("排版选项", systemImage: "textformat.size")
        }
    }

    private var lineHeightValueText: String {
        let points = EpubPDFTypography.lineHeightPoints(
            fontSizePoints: options.bodyFontSizePoints,
            lineHeightPercent: options.lineHeightPercent
        )
        if let preset = EpubPDFTypography.lineHeightPreset(for: options.lineHeightPercent) {
            return "\(preset.title) \(options.lineHeightPercent)% · \(points) pt"
        }
        return "\(options.lineHeightPercent)% · \(points) pt"
    }

    @ViewBuilder
    private var resultSection: some View {
        if isConverting {
            conversionProgressView
        } else if !convertedResults.isEmpty || !failedMessages.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                if !convertedResults.isEmpty {
                    Label("已生成 \(convertedResults.count) 个 PDF", systemImage: "checkmark.circle.fill")
                        .foregroundStyle(.green)
                    HStack {
                        Button("在 Finder 中显示") {
                            NSWorkspace.shared.activateFileViewerSelecting(convertedResults.map(\.outputURL))
                        }
                        if convertedResults.count == 1, let result = convertedResults.first {
                            Button("打开 PDF") { NSWorkspace.shared.open(result.outputURL) }
                            Text(ByteCountFormatter.string(fromByteCount: Int64(result.fileSize), countStyle: .file))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                ForEach(failedMessages, id: \.self) { message in
                    Label(message, systemImage: "xmark.circle.fill")
                        .font(.footnote)
                        .foregroundStyle(.red)
                        .lineLimit(2)
                }
            }
        } else if let statusMessage {
            Text(statusMessage)
                .font(.footnote)
                .foregroundStyle(.secondary)
        }
    }

    /// 总进度 = 已完成本数 + 当前这本的 Calibre 百分比；渲染阶段百分比会长时间停在 70%，
    /// 所以同时显示阶段说明和已用时间，让用户知道仍在工作。
    private var conversionProgressView: some View {
        let total = max(selectedEPUBs.count, 1)
        let bookPercent = currentPercent
        let overall = (Double(completedCount) + Double(bookPercent) / 100) / Double(total)
        let index = min(completedCount + 1, selectedEPUBs.count)
        let bookName = selectedEPUBs.indices.contains(completedCount)
            ? selectedEPUBs[completedCount].deletingPathExtension().lastPathComponent
            : ""
        return VStack(alignment: .leading, spacing: 6) {
            ProgressView(value: overall)
            HStack(spacing: 8) {
                Text(total > 1 ? "第 \(index) / \(total) 本 · \(bookPercent)%" : "\(bookPercent)%")
                    .monospacedDigit()
                    .fontWeight(.medium)
                Text(isCancelling ? "正在取消…（大书渲染中，Calibre 可能需要十几秒才能停下）" : (currentStage ?? "正在启动 Calibre…"))
                    .lineLimit(1)
                Spacer()
                if let currentBookStartedAt {
                    TimelineView(.periodic(from: currentBookStartedAt, by: 1)) { context in
                        Text("已用 \(Self.elapsedText(from: currentBookStartedAt, to: context.date))")
                            .monospacedDigit()
                    }
                }
            }
            .font(.footnote)
            .foregroundStyle(.secondary)
            if !bookName.isEmpty {
                Text(bookName)
                    .font(.caption)
                    .foregroundStyle(.tertiary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
        }
    }

    private static func elapsedText(from start: Date, to now: Date) -> String {
        let seconds = max(0, Int(now.timeIntervalSince(start)))
        let hours = seconds / 3600
        let minutes = (seconds % 3600) / 60
        let secs = seconds % 60
        return hours > 0
            ? String(format: "%d:%02d:%02d", hours, minutes, secs)
            : String(format: "%02d:%02d", minutes, secs)
    }

    private var footer: some View {
        HStack {
            Text("全程本地处理；受 DRM 保护的 EPUB 无法转换。")
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer()
            if isConverting {
                Button("取消转换", role: .cancel) {
                    isCancelling = true
                    cancellation?.cancel()
                }
                .disabled(isCancelling)
            } else {
                Button(action: startConversion) {
                    Label(selectedEPUBs.count > 1 ? "批量转换" : "开始转换", systemImage: "arrow.triangle.2.circlepath")
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(selectedEPUBs.isEmpty || outputDirectory == nil || !converter.isEngineAvailable)
            }
        }
    }

    private func chooseEPUBs() {
        let panel = NSOpenPanel()
        panel.title = "选择 EPUB 电子书"
        panel.allowedContentTypes = [UTType(filenameExtension: "epub") ?? .data]
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        guard panel.runModal() == .OK else { return }
        selectedEPUBs = panel.urls.sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }
        if let first = selectedEPUBs.first {
            outputDirectory = first.deletingLastPathComponent().appending(path: "转换后的PDF", directoryHint: .isDirectory)
        }
        resetResults()
    }

    private func chooseOutputDirectory() {
        let panel = NSOpenPanel()
        panel.title = "选择 PDF 输出目录"
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.canChooseFiles = false
        panel.directoryURL = outputDirectory
        guard panel.runModal() == .OK, let url = panel.url else { return }
        outputDirectory = url
        resetResults()
    }

    private func resetResults() {
        convertedResults = []
        failedMessages = []
        statusMessage = nil
        completedCount = 0
    }

    private func startConversion() {
        guard !isConverting, let outputDirectory else { return }
        let inputs = selectedEPUBs
        let conversionOptions = options
        let activeConverter = converter
        let activeSplitMode = splitMode
        let activeCancellation = EpubPDFConversionCancellation()
        resetResults()
        // 先停掉预览，让正式转换独占 CPU。
        preview.pauseForConversion()
        cancellation = activeCancellation
        isCancelling = false
        isConverting = true
        statusMessage = "正在准备转换…"

        Task { @MainActor in
            var wasCancelled = false
            var firstBookOutput: URL?
            for inputURL in inputs {
                if activeCancellation.isCancelled {
                    wasCancelled = true
                    break
                }
                currentPercent = 0
                currentStage = nil
                currentBookStartedAt = Date()
                // Calibre 进度在后台线程回调，经 AsyncStream 回到主线程更新界面。
                let (progressStream, progressContinuation) = AsyncStream.makeStream(
                    of: EpubPanelProgress.self,
                    bufferingPolicy: .bufferingNewest(1)
                )
                let progressTask = Task { @MainActor in
                    for await value in progressStream {
                        currentPercent = value.percent
                        currentStage = value.stage
                    }
                }
                let outcome = await Task.detached(priority: .userInitiated) {
                    defer { progressContinuation.finish() }
                    do {
                        let didAccess = inputURL.startAccessingSecurityScopedResource()
                        defer {
                            if didAccess { inputURL.stopAccessingSecurityScopedResource() }
                        }
                        if activeSplitMode != .none {
                            return EpubPDFConversionOutcome.split(
                                try activeConverter.convertSplit(
                                    inputURL: inputURL,
                                    outputDirectory: outputDirectory,
                                    options: conversionOptions,
                                    mode: activeSplitMode,
                                    cancellation: activeCancellation,
                                    progress: { progressContinuation.yield(EpubPanelProgress(percent: $0.percent, stage: $0.stageTitle)) }
                                )
                            )
                        }
                        let outputURL = activeConverter.suggestedOutputURL(for: inputURL, in: outputDirectory)
                        return EpubPDFConversionOutcome.success(
                            try activeConverter.convert(
                                inputURL: inputURL,
                                outputURL: outputURL,
                                options: conversionOptions,
                                cancellation: activeCancellation,
                                progress: { progressContinuation.yield(EpubPanelProgress(percent: $0.percent, stage: $0.stageTitle)) }
                            )
                        )
                    } catch EpubPDFConverterError.cancelled {
                        return EpubPDFConversionOutcome.cancelled
                    } catch {
                        return EpubPDFConversionOutcome.failure(
                            fileName: inputURL.lastPathComponent,
                            message: error.localizedDescription
                        )
                    }
                }.value
                await progressTask.value
                switch outcome {
                case let .success(result):
                    convertedResults.append(result)
                    if inputURL == inputs.first { firstBookOutput = result.outputURL }
                case let .split(result):
                    convertedResults.append(contentsOf: result.outputs)
                    failedMessages.append(contentsOf: result.failures.map { "\(inputURL.lastPathComponent) · \($0)" })
                    if inputURL == inputs.first { firstBookOutput = result.outputs.first?.outputURL }
                    wasCancelled = result.wasCancelled
                case let .failure(fileName, message):
                    failedMessages.append("\(fileName)：\(message)")
                case .cancelled:
                    wasCancelled = true
                }
                if wasCancelled { break }
                completedCount += 1
            }
            isConverting = false
            isCancelling = false
            cancellation = nil
            currentPercent = 0
            currentStage = nil
            currentBookStartedAt = nil
            if wasCancelled {
                statusMessage = convertedResults.isEmpty
                    ? "已取消转换，未完成的 PDF 已清理。"
                    : "已取消，已经完成的 \(convertedResults.count) 个 PDF 已保留。"
            } else {
                statusMessage = failedMessages.isEmpty ? "全部转换完成。" : "转换完成，部分文件失败。"
            }
            // 预览的就是第一本：转完直接展示成品 PDF，不必再跑一次转换。
            preview.finishConversion(previewedBookOutput: firstBookOutput)
        }
    }
}

@MainActor
private final class EpubPDFPreviewModel: ObservableObject {
    @Published var pageNumber = 1
    @Published var pageCount = 0
    @Published var isRendering = false
    @Published var message = "选择电子书后，这里显示原书真实页。"
    @Published var document: PDFDocument?
    @Published var scopeNote: String?

    struct PreviewSource: Sendable {
        let book: URL
        let epub: URL
        let totalChapters: Int?
        let isExcerpt: Bool
    }

    private var generation = 0
    private var activeCancellation: EpubPDFConversionCancellation?
    /// 预览只渲染前若干个章节文件：整本大书一次渲染要几十分钟，预览一页不值得。
    /// 截取后的 EPUB 按书缓存，只调字号行距时不必重新截取。
    private var previewSource: PreviewSource?
    nonisolated private let sourceDirectory: URL
    nonisolated static let previewChapterLimit = 30
    /// 每个面板一个临时目录，每次渲染单独一个文件：被取消的旧进程还没退出时，不会和新进程抢写同一个文件。
    nonisolated private let workDirectory: URL

    init() {
        let id = UUID().uuidString
        workDirectory = FileManager.default.temporaryDirectory
            .appending(path: "xdl-epub-preview-\(id)", directoryHint: .isDirectory)
        sourceDirectory = FileManager.default.temporaryDirectory
            .appending(path: "xdl-epub-preview-source-\(id)", directoryHint: .isDirectory)
    }

    deinit {
        try? FileManager.default.removeItem(at: workDirectory)
        try? FileManager.default.removeItem(at: sourceDirectory)
    }

    /// 停止正在进行的预览渲染（终止对应 Calibre 进程）。
    func cancel() {
        generation += 1
        activeCancellation?.cancel()
        activeCancellation = nil
        isRendering = false
    }

    func pauseForConversion() {
        let wasRendering = isRendering
        cancel()
        if wasRendering || document == nil {
            message = "正式转换中，已暂停预览以加快速度。"
        }
    }

    /// 正式转换结束：预览的那本书转成功就直接展示成品，否则提示如何恢复预览。
    func finishConversion(previewedBookOutput: URL?) {
        guard let previewedBookOutput, let finished = PDFDocument(url: previewedBookOutput) else {
            if document == nil {
                message = "预览已暂停；修改设置或重新选择电子书后会重新渲染。"
            }
            return
        }
        document = finished
        scopeNote = nil
        pageCount = finished.pageCount
        pageNumber = EpubPDFTypography.clampedPageNumber(pageNumber, pageCount: pageCount)
        message = "这是转换好的成品 PDF，第 \(pageNumber) 页。"
    }

    func schedule(epubURL: URL?, converter: EpubPDFConverter, options: EpubPDFConversionOptions) {
        cancel()
        let current = generation
        guard let epubURL else {
            document = nil
            pageCount = 0
            pageNumber = 1
            scopeNote = nil
            message = "选择电子书后，这里显示原书真实页。"
            return
        }
        if previewSource?.book != epubURL {
            previewSource = nil
            try? FileManager.default.removeItem(at: sourceDirectory)
        }
        guard converter.isEngineAvailable else {
            message = "需要安装 Calibre 才能预览原书页。"
            return
        }

        isRendering = true
        message = options.followOriginalTypography ? "正在渲染原书页…" : "正在按当前字号和行距渲染这一页…"
        let cancellation = EpubPDFConversionCancellation()
        activeCancellation = cancellation
        let workDirectory = workDirectory
        let outputURL = workDirectory.appending(path: "preview-\(current).pdf")
        let cachedSource = previewSource
        let sourceDirectory = sourceDirectory
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(400))
            guard current == generation else { return }
            let result = await Task.detached(priority: .utility) { () -> Result<(URL, PreviewSource), Error> in
                do {
                    let didAccess = epubURL.startAccessingSecurityScopedResource()
                    defer {
                        if didAccess { epubURL.stopAccessingSecurityScopedResource() }
                    }
                    let source = try cachedSource ?? Self.makePreviewSource(book: epubURL, in: sourceDirectory)
                    if cancellation.isCancelled { throw EpubPDFConverterError.cancelled }
                    var previewOptions = options
                    previewOptions.subsetEmbeddedFonts = false
                    previewOptions.addPrintableTableOfContents = false
                    _ = try converter.convert(
                        inputURL: source.epub,
                        outputURL: outputURL,
                        options: previewOptions,
                        replaceExisting: true,
                        cancellation: cancellation
                    )
                    return .success((outputURL, source))
                } catch {
                    return .failure(error)
                }
            }.value
            guard current == generation else { return }
            activeCancellation = nil
            isRendering = false
            switch result {
            case let .success((url, source)):
                previewSource = source
                scopeNote = source.isExcerpt
                    ? "（预览只渲染前 \(Self.previewChapterLimit) 个章节文件，全书共 \(source.totalChapters ?? 0) 个；正式转换是整本。）"
                    : nil
                let document = PDFDocument(url: url)
                self.document = document
                // 新页面已接管显示后再清理旧预览文件（PDFKit 会按需从文件读页）。
                if let old = try? FileManager.default.contentsOfDirectory(at: workDirectory, includingPropertiesForKeys: nil) {
                    for file in old where file != url { try? FileManager.default.removeItem(at: file) }
                }
                let count = document?.pageCount ?? 0
                pageCount = count
                pageNumber = EpubPDFTypography.clampedPageNumber(pageNumber, pageCount: count)
                message = count == 0 ? "没有可预览的页面。" : "这是转换后的第 \(pageNumber) 页，不是模拟文字。"
            case let .failure(error):
                if case EpubPDFConverterError.cancelled = error { return }
                document = nil
                pageCount = 0
                scopeNote = nil
                message = error.localizedDescription
            }
        }
    }

    /// 生成预览用的 EPUB：大书截取前若干章节文件；结构无法解析时退回整本，保证仍能预览。
    nonisolated private static func makePreviewSource(book: URL, in directory: URL) throws -> PreviewSource {
        guard let structure = try? EpubVolumeSplitter.inspect(epubURL: book),
              structure.spineCount > previewChapterLimit else {
            return PreviewSource(book: book, epub: book, totalChapters: nil, isExcerpt: false)
        }
        let work = directory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        let excerpt = try EpubVolumeSplitter.makePartEPUBs(
            epubURL: book,
            parts: [EpubSplitPart(number: 1, title: "预览", spineRange: 0..<previewChapterLimit)],
            workDirectory: work
        )
        guard let epub = excerpt.first else {
            return PreviewSource(book: book, epub: book, totalChapters: nil, isExcerpt: false)
        }
        return PreviewSource(book: book, epub: epub, totalChapters: structure.spineCount, isExcerpt: true)
    }
}

private struct EpubPDFPagePreviewPane: View {
    @ObservedObject var preview: EpubPDFPreviewModel

    var body: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 10) {
                pageControls
                ZStack {
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Color.white)
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .stroke(Color(white: 0.82), lineWidth: 1)
                    if preview.document != nil {
                        PDFPagePreview(document: preview.document, pageNumber: preview.pageNumber)
                            .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                    } else {
                        Text(preview.message)
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                            .padding()
                    }
                    if preview.isRendering {
                        ProgressView(preview.message)
                            .padding(10)
                            .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                Text([preview.message, preview.scopeNote].compactMap { $0 }.joined(separator: " "))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(4)
        } label: {
            Label("正文预览", systemImage: "doc.richtext")
        }
    }

    private var pageControls: some View {
        HStack(spacing: 8) {
            Text("第")
            TextField("页码", value: $preview.pageNumber, format: .number)
                .textFieldStyle(.roundedBorder)
                .frame(width: 56)
                .onSubmit(clampPage)
            Text("页 / 共 \(max(preview.pageCount, 1)) 页")
                .foregroundStyle(.secondary)
            Stepper("", value: $preview.pageNumber, in: 1...max(preview.pageCount, 1))
                .labelsHidden()
                .disabled(preview.pageCount < 1)
            Spacer()
        }
        .font(.callout)
        .onChange(of: preview.pageNumber) { _, _ in
            clampPage()
        }
    }

    private func clampPage() {
        preview.pageNumber = EpubPDFTypography.clampedPageNumber(preview.pageNumber, pageCount: preview.pageCount)
        if preview.pageCount > 0 {
            preview.message = "这是转换后的第 \(preview.pageNumber) 页，不是模拟文字。"
        }
    }
}

private struct PDFPagePreview: NSViewRepresentable {
    let document: PDFDocument?
    let pageNumber: Int

    func makeNSView(context: Context) -> PDFView {
        let view = PDFView()
        view.autoScales = true
        view.displayMode = .singlePage
        view.displayBox = .mediaBox
        view.backgroundColor = .clear
        return view
    }

    func updateNSView(_ view: PDFView, context: Context) {
        if view.document !== document {
            view.document = document
        }
        guard let document, document.pageCount > 0 else { return }
        let index = EpubPDFTypography.clampedPageNumber(pageNumber, pageCount: document.pageCount) - 1
        if let page = document.page(at: index) {
            view.go(to: page)
        }
    }
}
