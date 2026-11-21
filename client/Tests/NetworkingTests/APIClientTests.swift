import AppCore
import Foundation
import Networking
import Testing

private final class URLProtocolStub: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: ((URLRequest) throws -> (HTTPURLResponse, Data))?

    override class func canInit(with request: URLRequest) -> Bool {
        true
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest {
        request
    }

    override func startLoading() {
        guard let handler = Self.handler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (response, data) = try handler(request)
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

private func makeSession() -> URLSession {
    let configuration = URLSessionConfiguration.ephemeral
    configuration.protocolClasses = [URLProtocolStub.self]
    return URLSession(configuration: configuration)
}

private func requestBodyString(_ request: URLRequest) -> String {
    if let httpBody = request.httpBody {
        return String(data: httpBody, encoding: .utf8) ?? ""
    }
    guard let stream = request.httpBodyStream else {
        return ""
    }
    stream.open()
    defer { stream.close() }
    var data = Data()
    var buffer = [UInt8](repeating: 0, count: 4096)
    while stream.hasBytesAvailable {
        let count = stream.read(&buffer, maxLength: buffer.count)
        if count <= 0 {
            break
        }
        data.append(buffer, count: count)
    }
    return String(data: data, encoding: .utf8) ?? ""
}

private let jobResponse = Data(#"""
{
  "data": {
    "id": "job-1",
    "device_id": "device-1",
    "source_url": "upload:song.mp3",
    "normalized_url": "file:/tmp/song.mp3",
    "provider": null,
	    "job_type": "audio_separation",
	    "status": "queued",
	    "progress": 0,
	    "priority": 0,
	    "downloaded_bytes": null,
    "total_bytes": null,
    "speed_bytes_per_sec": null,
    "eta_seconds": null,
    "error_code": null,
    "error_message": null,
    "user_message": null,
    "media_title": "song",
    "author_handle": null,
    "thumbnail_url": null,
    "artifact_id": null,
    "selected_quality": null,
    "created_at": "2026-04-27T00:00:00Z",
    "updated_at": "2026-04-27T00:00:00Z",
    "finished_at": null
  }
}
"""#.utf8)

@Suite(.serialized)
struct APIClientTests {
@Test func apiClientRegistersDeviceWithBootstrapCode() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://124.221.197.94:18767")!, session: makeSession())
    let response = Data(#"{"data":{"device_id":"device-1","access_token":"token-1","token_type":"bearer"}}"#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/devices/register")
        #expect(request.httpMethod == "POST")
        let body = requestBodyString(request)
        #expect(body.contains("\"bootstrap_code\":\"cloud-code\""))
        #expect(body.contains("\"platform\":\"ios\""))
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let registration = try await apiClient.registerDevice(name: "iPhone", platform: "ios", appVersion: "0.1.0", bootstrapCode: "cloud-code")

    #expect(registration.deviceID == "device-1")
    #expect(registration.accessToken == "token-1")
}

@Test func apiClientCancelsJob() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/jobs/job-1/cancel")
        #expect(request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        #expect(requestBodyString(request).isEmpty)
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, jobResponse)
    }

    let job = try await apiClient.cancelJob(id: "job-1", token: "token-1")

    #expect(job.id == "job-1")
}

@Test func apiClientRetriesJob() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/jobs/job-1/retry")
        #expect(request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        #expect(requestBodyString(request).isEmpty)
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, jobResponse)
    }

    let job = try await apiClient.retryJob(id: "job-1", token: "token-1")

	    #expect(job.id == "job-1")
	}

    @Test func apiClientPausesAndResumesJob() async throws {
        let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
        var requestedPaths: [String] = []

        URLProtocolStub.handler = { request in
            requestedPaths.append(request.url?.path ?? "")
            #expect(request.httpMethod == "POST")
            #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
            #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
            #expect(requestBodyString(request).isEmpty)
            return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, jobResponse)
        }

        _ = try await apiClient.pauseJob(id: "job-1", token: "token-1")
        _ = try await apiClient.resumeJob(id: "job-1", token: "token-1")

        #expect(requestedPaths == ["/api/v1/jobs/job-1/pause", "/api/v1/jobs/job-1/resume"])
    }

    @Test func apiClientSetsJobPriority() async throws {
        let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")

        URLProtocolStub.handler = { request in
            #expect(request.url?.path == "/api/v1/jobs/job-1/priority")
            #expect(request.httpMethod == "POST")
            #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
            #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
            #expect(requestBodyString(request).contains("\"priority\":30"))
            return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, jobResponse)
        }

        let job = try await apiClient.setJobPriority(id: "job-1", priority: 30, token: "token-1")

        #expect(job.id == "job-1")
    }

    @Test func apiClientBatchRetriesJobs() async throws {
        let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
        let response = Data(#"""
        {
          "data": {
            "items": [
              {
                "id": "job-1",
                "device_id": "device-1",
                "source_url": "https://x.com/demo/status/1",
                "normalized_url": "https://x.com/demo/status/1",
                "provider": null,
                "job_type": "download",
                "status": "queued",
                "progress": 0,
                "priority": 0,
                "downloaded_bytes": null,
                "total_bytes": null,
                "speed_bytes_per_sec": null,
                "eta_seconds": null,
                "error_code": null,
                "error_message": null,
                "user_message": null,
                "media_title": null,
                "author_handle": null,
                "thumbnail_url": null,
                "artifact_id": null,
                "selected_quality": null,
                "created_at": "2026-04-27T00:00:00Z",
                "updated_at": "2026-04-27T00:00:00Z",
                "finished_at": null
              }
            ]
          }
        }
        """#.utf8)

        URLProtocolStub.handler = { request in
            #expect(request.url?.path == "/api/v1/jobs/batch-retry")
            #expect(request.httpMethod == "POST")
            #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
            #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
            #expect(requestBodyString(request).isEmpty)
            return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
        }

        let jobs = try await apiClient.batchRetryJobs(token: "token-1")

        #expect(jobs.map(\.id) == ["job-1"])
    }

	@Test func apiClientPreviewsJob() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"""
    {
      "data": {
        "source_url": "https://x.com/demo/status/12345?foo=bar",
        "normalized_url": "https://x.com/demo/status/12345",
        "provider": "yt-dlp",
        "title": "Preview title",
        "author_handle": "author",
        "thumbnail_url": "https://example.com/thumb.jpg",
        "file_extension": "mp4",
        "recommended_job_type": "download",
        "existing_job_id": "job-1",
        "existing_artifact_id": "artifact-1",
        "existing_file_name": "existing.mp4",
        "existing_local_path": "/tmp/existing.mp4",
        "can_reuse_existing": true
      }
    }
    """#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/jobs/preview")
        #expect(request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        let body = requestBodyString(request)
        #expect(body.contains("12345"))
        #expect(body.contains("\"job_type\":\"download\""))
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let preview = try await apiClient.previewJob(url: "https://x.com/demo/status/12345?foo=bar", jobType: .download, token: "token-1")

    #expect(preview.sourceURL == "https://x.com/demo/status/12345?foo=bar")
    #expect(preview.normalizedURL == "https://x.com/demo/status/12345")
    #expect(preview.provider == "yt-dlp")
    #expect(preview.title == "Preview title")
    #expect(preview.recommendedJobType == .download)
    #expect(preview.canReuseExisting)
    #expect(preview.existingJobID == "job-1")
    #expect(preview.existingArtifactID == "artifact-1")
    #expect(preview.existingFileName == "existing.mp4")
    #expect(preview.existingLocalPath == "/tmp/existing.mp4")
}

@Test func apiClientScansYouTubeChannelMemberVideos() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"""
    {
      "data": {
        "source_url": "https://www.youtube.com/@NDWTB/videos",
        "normalized_url": "https://www.youtube.com/@NDWTB/videos",
        "channel_id": "channel-1",
        "channel_title": "脑洞乌托邦",
        "scanned_count": 2,
        "member_only_count": 1,
        "items": [
          {
            "video_id": "TkORs79p-es",
            "url": "https://www.youtube.com/watch?v=TkORs79p-es",
            "title": "会员视频",
            "thumbnail_url": "https://example.com/thumb.jpg",
            "duration_seconds": 734,
            "upload_date": "20260501",
            "availability": "subscriber_only",
            "channel": "脑洞乌托邦",
            "uploader_id": "@NDWTB",
            "active_job_id": null,
            "completed_job_id": "job-1",
            "existing_artifact_id": "artifact-1",
            "existing_file_name": "member.webm",
            "existing_local_path": "/tmp/member.webm",
            "can_reuse_existing": true
          },
          {
            "video_id": "public12345",
            "url": "https://www.youtube.com/watch?v=public12345",
            "title": "公开视频",
            "thumbnail_url": null,
            "duration_seconds": null,
            "upload_date": null,
            "availability": "public",
            "channel": "脑洞乌托邦",
            "uploader_id": "@NDWTB",
            "active_job_id": null,
            "completed_job_id": null,
            "existing_artifact_id": null,
            "existing_file_name": null,
            "existing_local_path": null,
            "can_reuse_existing": false
          }
        ]
      }
    }
    """#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/youtube/channel/member-videos/scan")
        #expect(request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        let body = requestBodyString(request)
        #expect(body.contains("\"url\":\"https:\\/\\/www.youtube.com\\/@NDWTB\\/videos\""))
        #expect(body.contains("\"max_items\":50"))
        #expect(body.contains("\"start_index\":21"))
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let result = try await apiClient.scanYouTubeChannelMemberVideos(url: "https://www.youtube.com/@NDWTB/videos", maxItems: 50, startIndex: 21, token: "token-1")

    #expect(result.channelTitle == "脑洞乌托邦")
    #expect(result.scannedCount == 2)
    #expect(result.memberOnlyCount == 1)
    #expect(result.items[0].videoID == "TkORs79p-es")
    #expect(result.items[0].completedJobID == "job-1")
    #expect(result.items[0].canReuseExisting)
    #expect(result.items[1].videoID == "public12345")
    #expect(!result.items[1].isMemberOnly)
    #expect(!result.items[1].canReuseExisting)
}

@Test func apiClientListsJobLogs() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"""
    {
      "data": {
        "job_id": "job-1",
        "items": [
          {
            "id": 1,
            "job_id": "job-1",
            "level": "info",
            "event_type": "resolving",
            "message": "开始解析链接",
            "created_at": "2026-05-08T00:00:00Z"
          }
        ]
      }
    }
    """#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/jobs/job-1/logs")
        #expect(request.url?.query == "limit=50&after_id=10")
        #expect(request.httpMethod == "GET")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let logs = try await apiClient.listJobLogs(jobID: "job-1", token: "token-1", limit: 50, afterID: 10)

    #expect(logs.jobID == "job-1")
    #expect(logs.items.count == 1)
    #expect(logs.items[0].eventType == "resolving")
    #expect(logs.items[0].message == "开始解析链接")
}

@Test func apiClientRejectsAuthenticatedRemoteHTTPRequests() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://example.com")!, session: makeSession())

    await #expect(throws: APIClientError.self) {
        _ = try await apiClient.listJobLogs(jobID: "job-1", token: "token-1", limit: 50, afterID: nil)
    }
}

@Test func apiClientRejectsRemoteHTTPAudioSeparationUpload() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://example.com")!, session: makeSession())
    let fileURL = FileManager.default.temporaryDirectory.appending(path: "audio-\(UUID().uuidString).mp3")
    try Data("audio".utf8).write(to: fileURL)
    defer { try? FileManager.default.removeItem(at: fileURL) }

    await #expect(throws: APIClientError.self) {
        _ = try await apiClient.createAudioSeparationJob(fileURL: fileURL, token: "token-1")
    }
}

@Test func apiClientRejectsRemoteHTTPArtifactDownload() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://example.com")!, session: makeSession())

    await #expect(throws: APIClientError.self) {
        _ = try await apiClient.downloadArtifact(id: "artifact-1", token: "token-1")
    }
}

@Test func apiClientCreatesAudioDownloadJob() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"""
    {
      "data": {
        "id": "job-1",
        "device_id": "device-1",
        "source_url": "https://www.youtube.com/watch?v=GEFehFHg_os",
        "normalized_url": "https://www.youtube.com/watch?v=GEFehFHg_os",
        "provider": null,
        "job_type": "audio_download",
        "status": "queued",
        "progress": 0,
        "downloaded_bytes": null,
        "total_bytes": null,
        "speed_bytes_per_sec": null,
        "eta_seconds": null,
        "error_code": null,
        "error_message": null,
        "user_message": null,
        "media_title": null,
        "author_handle": null,
        "thumbnail_url": null,
        "artifact_id": null,
        "selected_quality": null,
        "created_at": "2026-04-27T00:00:00Z",
        "updated_at": "2026-04-27T00:00:00Z",
        "finished_at": null
      }
    }
    """#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/jobs/audio-download")
        #expect(request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        #expect(requestBodyString(request).contains("GEFehFHg_os"))
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let job = try await apiClient.createAudioDownloadJob(url: "https://www.youtube.com/watch?v=GEFehFHg_os", token: "token-1")

    #expect(job.id == "job-1")
    #expect(job.jobType == .audioDownload)
}

@Test func apiClientFetchesYouTubeCookieStatus() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"{"data":{"is_configured":true,"file_size":128,"updated_at":"2026-05-04T00:00:00Z"}}"#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/youtube/cookies/status")
        #expect(request.httpMethod == "GET")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let status = try await apiClient.youtubeCookieStatus(token: "token-1")

    #expect(status.isConfigured)
    #expect(status.fileSize == 128)
    #expect(status.updatedAt != nil)
}

@Test func apiClientUploadsYouTubeCookieMultipartRequest() async throws {
    let fileURL = FileManager.default.temporaryDirectory.appending(path: "cookies-\(UUID().uuidString).txt")
    try Data(".youtube.com\tTRUE\t/\tTRUE\t2147483647\tSID\tsecret".utf8).write(to: fileURL)
    defer { try? FileManager.default.removeItem(at: fileURL) }
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"{"data":{"is_configured":true,"file_size":64,"updated_at":"2026-05-04T00:00:00Z"}}"#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/youtube/cookies")
        #expect(request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        let contentType = request.value(forHTTPHeaderField: "Content-Type") ?? ""
        #expect(contentType.hasPrefix("multipart/form-data; boundary="))
        let body = requestBodyString(request)
        #expect(body.contains("name=\"file\"; filename=\""))
        #expect(body.contains("cookies-"))
        #expect(body.contains("Content-Type: text/plain"))
        #expect(body.contains(".youtube.com"))
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let status = try await apiClient.uploadYouTubeCookies(fileURL: fileURL, token: "token-1")

    #expect(status.isConfigured)
}

@Test func apiClientRejectsInsecureRemoteYouTubeCookieUploadBeforeRequest() async throws {
    let fileURL = FileManager.default.temporaryDirectory.appending(path: "cookies-\(UUID().uuidString).txt")
    try Data(".youtube.com\tTRUE\t/\tTRUE\t2147483647\tSID\tsecret".utf8).write(to: fileURL)
    defer { try? FileManager.default.removeItem(at: fileURL) }
    let apiClient = APIClient(baseURL: URL(string: "http://124.221.197.94:18767")!, session: makeSession())
    var didSendRequest = false
    URLProtocolStub.handler = { request in
        didSendRequest = true
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data())
    }

    do {
        _ = try await apiClient.uploadYouTubeCookies(fileURL: fileURL, token: "token-1")
        Issue.record("Expected insecure cookie upload to fail")
    } catch let error as APIClientError {
        #expect(error.localizedDescription == "为保护登录 Cookie，云端上传必须使用 HTTPS。")
    }
    #expect(!didSendRequest)
}

@Test func apiClientDeletesYouTubeCookies() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"{"data":{"is_configured":false,"file_size":null,"updated_at":null}}"#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/youtube/cookies")
        #expect(request.httpMethod == "DELETE")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let status = try await apiClient.deleteYouTubeCookies(token: "token-1")

    #expect(!status.isConfigured)
}

@Test func apiClientManagesWechatChannelsCookieCredential() async throws {
    let fileURL = FileManager.default.temporaryDirectory.appending(path: "yuanbao-cookies-\(UUID().uuidString).txt")
    try Data(".yuanbao.tencent.com\tTRUE\t/\tTRUE\t2147483647\tsession\tsecret".utf8).write(to: fileURL)
    defer { try? FileManager.default.removeItem(at: fileURL) }
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let configuredResponse = Data(#"{"data":{"is_configured":true,"file_size":72,"updated_at":"2026-08-13T00:00:00Z"}}"#.utf8)
    let emptyResponse = Data(#"{"data":{"is_configured":false,"file_size":null,"updated_at":null}}"#.utf8)
    var requests: [(path: String, method: String)] = []

    URLProtocolStub.handler = { request in
        requests.append((request.url?.path ?? "", request.httpMethod ?? ""))
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        let response = request.httpMethod == "DELETE" ? emptyResponse : configuredResponse
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let initial = try await apiClient.wechatChannelsCookieStatus(token: "token-1")
    let uploaded = try await apiClient.uploadWechatChannelsCookies(fileURL: fileURL, token: "token-1")
    let deleted = try await apiClient.deleteWechatChannelsCookies(token: "token-1")

    #expect(initial.isConfigured)
    #expect(uploaded.fileSize == 72)
    #expect(!deleted.isConfigured)
    #expect(requests.map(\.path) == [
        "/api/v1/wechat-channels/cookies/status",
        "/api/v1/wechat-channels/cookies",
        "/api/v1/wechat-channels/cookies",
    ])
    #expect(requests.map(\.method) == ["GET", "POST", "DELETE"])
}

@Test func apiClientControlsWechatChannelsChromiumLogin() async throws {
    let apiClient = APIClient(
        baseURL: URL(string: "http://127.0.0.1:18767")!,
        session: makeSession(),
        localSecret: "secret-1"
    )
    let openResponse = Data(#"{"data":{"is_open":true}}"#.utf8)
    let configuredResponse = Data(
        #"{"data":{"is_configured":true,"file_size":96,"updated_at":"2026-08-13T00:00:00Z"}}"#.utf8
    )
    let closedResponse = Data(#"{"data":{"is_open":false}}"#.utf8)
    var requests: [(path: String, method: String)] = []

    URLProtocolStub.handler = { request in
        requests.append((request.url?.path ?? "", request.httpMethod ?? ""))
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        let data: Data
        if request.url?.path.hasSuffix("/save") == true {
            data = configuredResponse
        } else if request.httpMethod == "DELETE" {
            data = closedResponse
        } else {
            data = openResponse
        }
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, data)
    }

    let opened = try await apiClient.startWechatChannelsBrowserLogin(token: "token-1")
    let saved = try await apiClient.saveWechatChannelsBrowserLogin(token: "token-1")
    let canceled = try await apiClient.cancelWechatChannelsBrowserLogin(token: "token-1")

    #expect(opened.isOpen)
    #expect(saved.isConfigured)
    #expect(!canceled.isOpen)
    #expect(requests.map(\.path) == [
        "/api/v1/wechat-channels/browser-login/start",
        "/api/v1/wechat-channels/browser-login/save",
        "/api/v1/wechat-channels/browser-login",
    ])
    #expect(requests.map(\.method) == ["POST", "POST", "DELETE"])
}

@Test func apiClientManagesWechatArticleArchive() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    var requests: [(String, String)] = []
    URLProtocolStub.handler = { request in
        let path = request.url?.path ?? ""
        requests.append((path, request.httpMethod ?? ""))
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        let data: Data
        if path.hasSuffix("/login/status") {
            data = Data(#"{"data":{"is_open":false,"is_configured":true}}"#.utf8)
        } else if path.hasSuffix("/accounts/search") {
            #expect(request.url?.query?.contains("query=%E6%B5%8B%E8%AF%95") == true)
            data = Data(#"{"data":{"items":[{"id":"fake-1","name":"测试公众号","avatar_url":null,"description":null,"article_count":0}]}}"#.utf8)
        } else if path.hasSuffix("/collect") {
            #expect(requestBodyString(request).contains("\"max_pages\":20"))
            data = Data(#"{"data":{"account_id":"fake-1","account_name":"测试公众号","scanned_pages":2,"discovered_count":6,"stored_count":6,"reached_end":true}}"#.utf8)
        } else if path.hasSuffix("/collect-page") {
            #expect(requestBodyString(request).contains("\"start_page\":3"))
            data = Data(#"{"data":{"account_id":"fake-1","account_name":"测试公众号","scanned_pages":1,"discovered_count":4,"stored_count":10,"reached_end":false,"source":"public_index"}}"#.utf8)
        } else {
            data = Data(#"{"data":{"items":[{"id":"a1","account_id":"fake-1","account_name":"测试公众号","title":"文章","url":"https://mp.weixin.qq.com/s/a1","cover_url":null,"published_at":123,"has_content":false}]}}"#.utf8)
        }
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, data)
    }

    let status = try await apiClient.wechatArticlesLoginStatus(token: "token-1")
    let accounts = try await apiClient.searchWechatArticleAccounts(query: "测试", token: "token-1")
    let collected = try await apiClient.collectWechatArticles(account: accounts[0], maxPages: 20, startPage: 0, token: "token-1")
    let collectedPage = try await apiClient.collectWechatArticlePage(account: accounts[0], page: 3, token: "token-1")
    let articles = try await apiClient.listWechatArticles(accountID: "fake-1", query: "", token: "token-1")

    #expect(status.isConfigured)
    #expect(accounts[0].name == "测试公众号")
    #expect(collected.storedCount == 6)
    #expect(collectedPage.discoveredCount == 4)
    #expect(collectedPage.source == "public_index")
    #expect(articles[0].title == "文章")
    #expect(requests.map(\.0) == [
        "/api/v1/wechat-articles/login/status",
        "/api/v1/wechat-articles/accounts/search",
        "/api/v1/wechat-articles/collect",
        "/api/v1/wechat-articles/collect-page",
        "/api/v1/wechat-articles/articles",
    ])
}

@Test func apiClientUploadsAudioSeparationMultipartRequest() async throws {
    let fileURL = FileManager.default.temporaryDirectory.appending(path: "song-\(UUID().uuidString).mp3")
    try Data("audio-bytes".utf8).write(to: fileURL)
    defer { try? FileManager.default.removeItem(at: fileURL) }
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/jobs/audio-separation")
        #expect(request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        let contentType = request.value(forHTTPHeaderField: "Content-Type") ?? ""
        #expect(contentType.hasPrefix("multipart/form-data; boundary="))
        let body = requestBodyString(request)
        #expect(body.contains("name=\"file\"; filename=\"") && body.contains(".mp3\""))
        #expect(body.contains("Content-Type: audio/mpeg"))
        #expect(body.contains("audio-bytes"))
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, jobResponse)
    }

    let job = try await apiClient.createAudioSeparationJob(fileURL: fileURL, token: "token-1")

    #expect(job.id == "job-1")
    #expect(job.jobType == .audioSeparation)
}

@Test func apiClientEscapesMultipartFileName() async throws {
    let directory = FileManager.default.temporaryDirectory.appending(path: "multipart-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: directory) }
    let fileURL = directory.appending(path: "bad\\\"\r\nname.mp3")
    try Data("audio-bytes".utf8).write(to: fileURL)
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")

    URLProtocolStub.handler = { request in
        let body = requestBodyString(request)
        #expect(body.contains("filename=\"bad__  name.mp3\""))
        #expect(!body.contains("filename=\"bad\"\r\nname.mp3\""))
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, jobResponse)
    }

    _ = try await apiClient.createAudioSeparationJob(fileURL: fileURL, token: "token-1")
}

@Test func apiClientDoesNotSendLocalSecretToRemoteHost() async throws {
    let apiClient = APIClient(baseURL: URL(string: "https://example.com")!, session: makeSession(), localSecret: "secret-1")

    URLProtocolStub.handler = { request in
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == nil)
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(#"{"data":{"items":[]}}"#.utf8))
    }

    _ = try await apiClient.listJobs(token: "token-1")
}

@Test func apiClientDecodesJobWithoutJobTypeAsDownload() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"""
    {
      "data": {
        "items": [{
          "id": "job-1",
          "device_id": "device-1",
          "source_url": "https://x.com/demo/status/1",
          "normalized_url": "https://x.com/demo/status/1",
          "provider": null,
          "status": "queued",
          "progress": 0,
          "downloaded_bytes": null,
          "total_bytes": null,
          "speed_bytes_per_sec": null,
          "eta_seconds": null,
          "error_code": null,
          "error_message": null,
          "user_message": null,
          "media_title": null,
          "author_handle": null,
          "thumbnail_url": null,
          "artifact_id": null,
          "selected_quality": null,
          "created_at": "2026-04-27T00:00:00Z",
          "updated_at": "2026-04-27T00:00:00Z",
          "finished_at": null
        }]
      }
    }
    """#.utf8)

    URLProtocolStub.handler = { request in
        (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let jobs = try await apiClient.listJobs(token: "token-1")

    #expect(jobs.first?.jobType == .download)
}

@Test func apiClientListsJobArtifacts() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"""
    {
      "data": {
        "items": [
          {"id":"vocals-1","job_id":"job-1","file_name":"song.vocals.wav","mime_type":"audio/wav","role":"vocals","file_size":10,"local_path":"/Users/test/Downloads/XDownloader/song.vocals.wav","thumbnail_local_path":null,"created_at":"2026-04-27T00:00:00Z"},
          {"id":"video-1","job_id":"job-1","file_name":"video.mp4","mime_type":"video/mp4","role":"media","file_size":20,"local_path":"/Users/test/Downloads/XDownloader/video.mp4","thumbnail_local_path":"/Users/test/Downloads/XDownloader/video.thumbnail.jpg","duration_seconds":12.5,"width":1920,"height":1080,"video_codec":"h264","audio_codec":"aac","bitrate_kbps":4500,"container_format":"mov,mp4,m4a,3gp,3g2,mj2","created_at":"2026-04-27T00:00:00Z"}
        ]
      }
    }
    """#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/jobs/job-1/artifacts")
        #expect(request.httpMethod == "GET")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, response)
    }

    let artifacts = try await apiClient.listJobArtifacts(jobID: "job-1", token: "token-1")

    #expect(artifacts.map(\.role) == [.vocals, .media])
    #expect(artifacts[0].localPath == "/Users/test/Downloads/XDownloader/song.vocals.wav")
    #expect(artifacts[0].thumbnailLocalPath == nil)
    #expect(artifacts[0].durationSeconds == nil)
    #expect(artifacts[1].thumbnailLocalPath == "/Users/test/Downloads/XDownloader/video.thumbnail.jpg")
    #expect(artifacts[1].isPlayableVideo)
    #expect(artifacts[1].durationSeconds == 12.5)
    #expect(artifacts[1].width == 1920)
    #expect(artifacts[1].height == 1080)
    #expect(artifacts[1].videoCodec == "h264")
    #expect(artifacts[1].audioCodec == "aac")
    #expect(artifacts[1].bitrateKbps == 4500)
    #expect(artifacts[1].containerFormat == "mov,mp4,m4a,3gp,3g2,mj2")
}

@Test func apiClientDownloadsArtifact() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/artifacts/artifact-1/download")
        #expect(request.httpMethod == "GET")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        #expect(requestBodyString(request).isEmpty)
        return (
            HTTPURLResponse(
                url: request.url!,
                statusCode: 200,
                httpVersion: nil,
                headerFields: [
                    "Content-Disposition": "attachment; filename*=UTF-8''demo%20video.mp4",
                    "Content-Type": "video/mp4",
                ]
            )!,
            Data("video-bytes".utf8)
        )
    }

    let artifact = try await apiClient.downloadArtifact(id: "artifact-1", token: "token-1")
    defer { try? FileManager.default.removeItem(at: artifact.temporaryURL) }

    #expect(artifact.fileName == "demo video.mp4")
    #expect(artifact.mimeType == "video/mp4")
    #expect(try String(contentsOf: artifact.temporaryURL, encoding: .utf8) == "video-bytes")
}

@Test func apiClientDownloadArtifactThrowsServerMessage() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")
    let response = Data(#"{"error":{"code":"artifact_missing","message":"missing","user_message":"文件不存在。"}}"#.utf8)

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/artifacts/artifact-1/download")
        return (HTTPURLResponse(url: request.url!, statusCode: 404, httpVersion: nil, headerFields: nil)!, response)
    }

    do {
        _ = try await apiClient.downloadArtifact(id: "artifact-1", token: "token-1")
        Issue.record("Expected downloadArtifact to throw")
    } catch {
        #expect(error.localizedDescription == "文件不存在。")
    }
}

@Test func apiClientDeletesArtifact() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/artifacts/artifact-1")
        #expect(request.httpMethod == "DELETE")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        #expect(requestBodyString(request).isEmpty)
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(#"{"data":{"deleted":true}}"#.utf8))
    }

    try await apiClient.deleteArtifact(id: "artifact-1", token: "token-1")
}

@Test func apiClientDeletesHistory() async throws {
    let apiClient = APIClient(baseURL: URL(string: "http://127.0.0.1:18767")!, session: makeSession(), localSecret: "secret-1")

    URLProtocolStub.handler = { request in
        #expect(request.url?.path == "/api/v1/jobs/history")
        #expect(request.httpMethod == "DELETE")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token-1")
        #expect(request.value(forHTTPHeaderField: "X-XDownloader-Local-Secret") == "secret-1")
        #expect(requestBodyString(request).isEmpty)
        return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(#"{"data":{"deleted_count":2,"skipped_active_count":1,"deleted_job_ids":["job-1","job-2"]}}"#.utf8))
    }

    let result = try await apiClient.deleteHistory(token: "token-1")

    #expect(result.deletedCount == 2)
    #expect(result.skippedActiveCount == 1)
    #expect(result.deletedJobIDs == ["job-1", "job-2"])
}
}
