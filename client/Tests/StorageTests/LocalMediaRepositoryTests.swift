import AppCore
import Foundation
import Storage
import Testing

/// 回归：任务缓存位于含空格的 “Application Support” 时也必须能读回。
@Test func localMediaRepositoryLoadsJobsFromDirectoryWithSpaces() async throws {
    let directory = FileManager.default.temporaryDirectory.appending(path: "xdl jobs \(UUID().uuidString)", directoryHint: .isDirectory)
    defer { try? FileManager.default.removeItem(at: directory) }
    let repository = LocalMediaRepository(storageURL: directory.appending(path: "xdownloader_jobs.json"))
    let now = Date(timeIntervalSince1970: 1_800_000_000)
    let job = Job(
        id: "job-1", deviceID: "device-1", sourceURL: "https://x.com/a/status/1", normalizedURL: "https://x.com/a/status/1",
        provider: "x", status: .completed, progress: 100, errorCode: nil, errorMessage: nil, userMessage: nil,
        mediaTitle: "标题", authorHandle: nil, thumbnailURL: nil, artifactID: nil, selectedQuality: nil,
        createdAt: now, updatedAt: now, finishedAt: now
    )

    try await repository.saveJobs([job])

    #expect(try await repository.loadJobs().map(\.id) == ["job-1"])
}
