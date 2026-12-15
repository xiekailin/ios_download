import AppCore
import Foundation
import Storage
import Testing

@Test func localAppSettingsRepositoryReturnsDefaultsWhenMissing() async throws {
    let url = FileManager.default.temporaryDirectory.appending(path: "xdl-settings-\(UUID().uuidString).json")
    let repository = LocalAppSettingsRepository(storageURL: url)

    let settings = try repository.loadSettings()

    #expect(repository.hasSavedSettings == false)
    #expect(settings.apiBaseURL == URL(string: "http://127.0.0.1:8000")!)
}

@Test func localAppSettingsRepositoryPersistsLocalBackendSecret() async throws {
    let url = FileManager.default.temporaryDirectory.appending(path: "xdl-settings-\(UUID().uuidString).json")
    defer { try? FileManager.default.removeItem(at: url) }
    let repository = LocalAppSettingsRepository(storageURL: url)
    let settings = AppSettings(localBackendSecret: "secret-1")

    try repository.saveSettings(settings)
    let loaded = try repository.loadSettings()
    let attributes = try FileManager.default.attributesOfItem(atPath: url.path)

    #expect(repository.hasSavedSettings)
    #expect(loaded == settings)
    #expect(attributes[.posixPermissions] as? Int == 0o600)
}

@Test func localAppSettingsRepositoryPersistsAutoSaveCompletedArtifactsPreference() async throws {
    let url = FileManager.default.temporaryDirectory.appending(path: "xdl-settings-\(UUID().uuidString).json")
    defer { try? FileManager.default.removeItem(at: url) }
    let repository = LocalAppSettingsRepository(storageURL: url)
    let settings = AppSettings(autoSaveCompletedArtifactsToPhotos: true)

    try repository.saveSettings(settings)
    let loaded = try repository.loadSettings()

    #expect(loaded.autoSaveCompletedArtifactsToPhotos)
}

@Test func localAppSettingsRepositoryPersistsDownloadPerformanceSettings() async throws {
    let url = FileManager.default.temporaryDirectory.appending(path: "xdl-settings-\(UUID().uuidString).json")
    defer { try? FileManager.default.removeItem(at: url) }
    let repository = LocalAppSettingsRepository(storageURL: url)
    let settings = AppSettings(
        downloadPerformance: DownloadPerformanceSettings(
            performanceMode: .performance,
            directDownloadAccelerationEnabled: true,
            directDownloadMaxConnections: 8,
            directDownloadSegmentSizeBytes: 8 * 1024 * 1024,
            simultaneousDownloadJobs: 3,
            ytdlpConcurrentFragments: 8,
            ffmpegThreadCount: 4,
            downloadRateLimit: "5M"
        )
    )

    try repository.saveSettings(settings)
    let loaded = try repository.loadSettings()

    #expect(loaded.downloadPerformance == settings.downloadPerformance)
}

@Test func localAppSettingsRepositoryKeepsCustomStorageFilesIsolated() async throws {
    let localURL = FileManager.default.temporaryDirectory.appending(path: "xdl-local-settings-\(UUID().uuidString).json")
    let cloudURL = FileManager.default.temporaryDirectory.appending(path: "xdl-cloud-settings-\(UUID().uuidString).json")
    defer {
        try? FileManager.default.removeItem(at: localURL)
        try? FileManager.default.removeItem(at: cloudURL)
    }
    let localRepository = LocalAppSettingsRepository(storageURL: localURL)
    let cloudRepository = LocalAppSettingsRepository(storageURL: cloudURL)
    let localSettings = AppSettings(apiBaseURL: URL(string: "http://127.0.0.1:18767")!, localBackendSecret: "local-secret")
    let cloudSettings = AppSettings(apiBaseURL: URL(string: "https://cloud.example.com:18767")!, bootstrapCode: "cloud-code")

    try localRepository.saveSettings(localSettings)
    try cloudRepository.saveSettings(cloudSettings)
    let loadedLocal = try localRepository.loadSettings()
    let loadedCloud = try cloudRepository.loadSettings()
    let cloudAttributes = try FileManager.default.attributesOfItem(atPath: cloudURL.path)

    #expect(loadedLocal.apiBaseURL == URL(string: "http://127.0.0.1:18767")!)
    #expect(loadedLocal.localBackendSecret == "local-secret")
    #expect(loadedLocal.bootstrapCode == nil)
    #expect(loadedCloud.apiBaseURL == URL(string: "https://cloud.example.com:18767")!)
    #expect(loadedCloud.bootstrapCode == "cloud-code")
    #expect(loadedCloud.localBackendSecret.isEmpty)
    #expect(cloudAttributes[.posixPermissions] as? Int == 0o600)
}

/// 回归：设置文件位于含空格的 “Application Support” 时也必须能读回，否则每次启动都会被默认值覆盖。
@Test func localAppSettingsRepositoryLoadsFromDirectoryWithSpaces() async throws {
    let directory = FileManager.default.temporaryDirectory.appending(path: "xdl settings \(UUID().uuidString)", directoryHint: .isDirectory)
    defer { try? FileManager.default.removeItem(at: directory) }
    let repository = LocalAppSettingsRepository(storageURL: directory.appending(path: "xdownloader_settings.json"))
    let settings = AppSettings(localBackendSecret: "secret-with-space-dir")

    try repository.saveSettings(settings)

    #expect(repository.hasSavedSettings)
    #expect(try repository.loadSettings() == settings)
}
