import AppCore
import Foundation
import Storage
import Testing

private func temporaryRegistrationURL() -> URL {
    FileManager.default.temporaryDirectory.appending(path: "xdl-device-\(UUID().uuidString).json")
}

@Test func fileTokenStorageRoundTripsRegistrationWithOwnerOnlyPermissions() async throws {
    let url = temporaryRegistrationURL()
    defer { try? FileManager.default.removeItem(at: url) }
    let repository = LocalRegistrationRepository(storageURL: url, tokenStorage: .file)
    let registration = DeviceRegistration(deviceID: "device-1", accessToken: "token-1", tokenType: "bearer")

    try await repository.saveRegistration(registration)
    let loaded = try await repository.loadRegistration()
    let attributes = try FileManager.default.attributesOfItem(atPath: url.path)

    #expect(loaded == registration)
    #expect(attributes[.posixPermissions] as? Int == 0o600)
}

@Test func fileTokenStorageSurvivesNewRepositoryInstance() async throws {
    let url = temporaryRegistrationURL()
    defer { try? FileManager.default.removeItem(at: url) }
    let registration = DeviceRegistration(deviceID: "device-2", accessToken: "token-2", tokenType: "bearer")

    try await LocalRegistrationRepository(storageURL: url, tokenStorage: .file).saveRegistration(registration)
    let loaded = try await LocalRegistrationRepository(storageURL: url, tokenStorage: .file).loadRegistration()

    #expect(loaded == registration)
}

@Test func fileTokenStorageTreatsLegacyFileWithoutTokenAsUnregistered() async throws {
    let url = temporaryRegistrationURL()
    defer { try? FileManager.default.removeItem(at: url) }
    try Data(#"{"deviceID":"legacy-device","tokenType":"bearer"}"#.utf8).write(to: url)

    let loaded = try await LocalRegistrationRepository(storageURL: url, tokenStorage: .file).loadRegistration()

    #expect(loaded == nil)
}

@Test func fileTokenStorageReturnsNilWhenFileIsMissing() async throws {
    let loaded = try await LocalRegistrationRepository(storageURL: temporaryRegistrationURL(), tokenStorage: .file).loadRegistration()

    #expect(loaded == nil)
}

/// 回归：真实路径是 “Application Support”（含空格）。曾用 `URL.path()` 判断文件存在，
/// 该方法返回 %20 编码路径，导致永远判定“不存在”，每次启动都重新注册设备。
@Test func fileTokenStorageLoadsFromDirectoryWithSpaces() async throws {
    let directory = FileManager.default.temporaryDirectory.appending(path: "xdl support \(UUID().uuidString)", directoryHint: .isDirectory)
    defer { try? FileManager.default.removeItem(at: directory) }
    let url = directory.appending(path: "xdownloader_device.json")
    let registration = DeviceRegistration(deviceID: "device-3", accessToken: "token-3", tokenType: "bearer")

    try await LocalRegistrationRepository(storageURL: url, tokenStorage: .file).saveRegistration(registration)
    let loaded = try await LocalRegistrationRepository(storageURL: url, tokenStorage: .file).loadRegistration()

    #expect(loaded == registration)
}
