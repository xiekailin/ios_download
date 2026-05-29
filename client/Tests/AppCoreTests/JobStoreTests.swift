import AppCore
import Testing
import Foundation

private func makeJob(id: String, sourceURL: String = "https://x.com/demo/status/1", now: Date) -> Job {
    Job(
        id: id,
        deviceID: "device-1",
        sourceURL: sourceURL,
        normalizedURL: sourceURL,
        provider: nil,
        status: .queued,
        progress: 0,
        errorCode: nil,
        errorMessage: nil,
        userMessage: nil,
        mediaTitle: nil,
        authorHandle: nil,
        thumbnailURL: nil,
        artifactID: nil,
        selectedQuality: nil,
        createdAt: now,
        updatedAt: now,
        finishedAt: nil
    )
}

@Test func jobStoreTracksBackendHealthStatus() async throws {
    let store = await MainActor.run { JobStore() }
    await MainActor.run {
        #expect(store.backendHealthStatus == .unknown)
        store.setBackendHealthStatus(.healthy)
        #expect(store.backendHealthStatus == .healthy)
        store.setBackendHealthStatus(.unhealthy)
        #expect(store.backendHealthStatus == .unhealthy)
    }
}

@Test func jobStoreClearsSingleAndBatchDraftsIndependently() async throws {
    let store = await MainActor.run { JobStore() }
    await MainActor.run {
        #expect(store.batchDraftText.isEmpty)
        store.draftURL = "https://x.com/demo/status/1"
        store.batchDraftText = "https://x.com/demo/status/2"
        store.clearDraftURL()
        #expect(store.draftURL.isEmpty)
        #expect(store.batchDraftText == "https://x.com/demo/status/2")
        store.draftURL = "https://x.com/demo/status/3"
        store.clearBatchDraftText()
        #expect(store.draftURL == "https://x.com/demo/status/3")
        #expect(store.batchDraftText.isEmpty)
    }
}

@Test func jobStoreTracksYouTubeChannelScanStateIndependently() async throws {
    let store = await MainActor.run { JobStore() }
    let result = YouTubeChannelMemberVideosScanResult(
        sourceURL: "https://www.youtube.com/@NDWTB/videos",
        normalizedURL: "https://www.youtube.com/@NDWTB/videos",
        channelID: "channel-1",
        channelTitle: "脑洞乌托邦",
        scannedCount: 2,
        memberOnlyCount: 1,
        items: [
            YouTubeChannelMemberVideo(
                videoID: "TkORs79p-es",
                url: "https://www.youtube.com/watch?v=TkORs79p-es",
                title: "会员视频",
                thumbnailURL: nil,
                durationSeconds: 734,
                uploadDate: nil,
                availability: "subscriber_only",
                channel: "脑洞乌托邦",
                uploaderID: "@NDWTB",
                activeJobID: nil,
                completedJobID: nil,
                existingArtifactID: nil,
                existingFileName: nil,
                existingLocalPath: nil,
                canReuseExisting: false
            )
        ]
    )
    await MainActor.run {
        #expect(!store.isYouTubeChannelScanning)
        #expect(store.youtubeChannelDraftURL == JobStore.defaultYouTubeMemberPlaylistURL)
        store.youtubeChannelDraftURL = "https://www.youtube.com/@NDWTB/videos"
        store.setYouTubeChannelScanning(true)
        store.setLoading(true)
        store.setYouTubeChannelScanResult(result)
        store.setYouTubeChannelScanError("扫描失败")
        #expect(store.isYouTubeChannelScanning)
        #expect(store.isLoading)
        #expect(store.youtubeChannelScanResult?.memberOnlyCount == 1)
        #expect(store.youtubeChannelScanNextStartIndex == 1)
        store.applyYouTubeChannelScanResult(result, startIndex: 1, maxItems: 20, append: false)
        #expect(store.youtubeChannelScanNextStartIndex == 3)
        #expect(store.youtubeChannelScanReachedEnd)
        #expect(store.youtubeChannelScanErrorMessage == "扫描失败")
        let playlistResult = YouTubeChannelMemberVideosScanResult(
            sourceURL: "https://www.youtube.com/playlist?list=PL92jZA0e50yaGRfDwFOiV1YCbYqvsu6e4",
            normalizedURL: "https://www.youtube.com/playlist?list=PL92jZA0e50yaGRfDwFOiV1YCbYqvsu6e4",
            channelID: "channel-1",
            channelTitle: "脑洞乌托邦",
            scannedCount: 225,
            memberOnlyCount: 220,
            items: []
        )
        store.applyYouTubeChannelScanResult(playlistResult, startIndex: 1, maxItems: 20, append: false)
        #expect(store.youtubeChannelScanNextStartIndex == 226)
        #expect(store.youtubeChannelScanReachedEnd)
        store.setYouTubeChannelScanning(false)
        store.setYouTubeChannelScanError(nil)
        #expect(!store.isYouTubeChannelScanning)
        #expect(store.isLoading)
        #expect(store.youtubeChannelScanErrorMessage == nil)
    }
}

@Test func jobStoreUpsertReplacesExistingJob() async throws {
    let store = await MainActor.run { JobStore() }
    let now = Date()
    let first = makeJob(id: "job-1", now: now)
    let second = Job(
        id: "job-1",
        deviceID: "device-1",
        sourceURL: "https://x.com/demo/status/1",
        normalizedURL: "https://x.com/demo/status/1",
        provider: "yt-dlp",
        status: .completed,
        progress: 100,
        downloadedBytes: 1024,
        totalBytes: 2048,
        speedBytesPerSec: 512,
        etaSeconds: 2,
        errorCode: nil,
        errorMessage: nil,
        userMessage: nil,
        mediaTitle: "done",
        authorHandle: "demo",
        thumbnailURL: nil,
        artifactID: "artifact-1",
        selectedQuality: nil,
        createdAt: now,
        updatedAt: now,
        finishedAt: now
    )
    await MainActor.run {
        store.upsert(first)
        store.upsert(second)
        #expect(store.jobs.count == 1)
        #expect(store.jobs[0].status == .completed)
        #expect(store.jobs[0].artifactID == "artifact-1")
        #expect(store.jobs[0].downloadedBytes == 1024)
        #expect(store.jobs[0].totalBytes == 2048)
        #expect(store.jobs[0].speedBytesPerSec == 512)
        #expect(store.jobs[0].etaSeconds == 2)
    }
}

@Test func jobStoreReplacePreservesActiveLocalJobsMissingFromRemoteRefresh() async throws {
    let store = await MainActor.run { JobStore() }
    let now = Date()
    await MainActor.run {
        store.upsert(makeJob(id: "local-job", now: now.addingTimeInterval(-60)), now: now)
        store.replaceJobsPreservingActiveLocalJobs([makeJob(id: "remote-job", now: now.addingTimeInterval(1))], now: now.addingTimeInterval(1))
        #expect(store.jobs.map(\.id) == ["remote-job", "local-job"])
    }
}

@Test func jobStoreReplaceDropsStaleActiveLocalJobsMissingFromRemoteRefresh() async throws {
    let store = await MainActor.run { JobStore() }
    let now = Date()
    await MainActor.run {
        store.upsert(makeJob(id: "local-job", now: now), now: now.addingTimeInterval(-11))
        store.replaceJobsPreservingActiveLocalJobs([], now: now)
        #expect(store.jobs.isEmpty)
    }
}

@Test func jobStoreRemoveDeletesMatchingJob() async throws {
    let store = await MainActor.run { JobStore() }
    let now = Date()
    await MainActor.run {
        store.upsert(makeJob(id: "job-1", now: now))
        store.upsert(makeJob(id: "job-2", sourceURL: "https://www.douyin.com/video/123456", now: now.addingTimeInterval(1)))
        store.remove(jobID: "job-1")
        #expect(store.jobs.count == 1)
        #expect(store.jobs[0].id == "job-2")
    }
}
