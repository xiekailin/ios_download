import AppCore
import Foundation
import Security

private struct StoredRegistration: Codable {
    let deviceID: String
    let tokenType: String
    /// 仅 `.file` 模式写入；旧版本文件没有该字段。
    var accessToken: String?
}

/// 设备令牌的存放位置。
public enum RegistrationTokenStorage: Sendable {
    /// 系统钥匙串（iOS 默认：签名稳定，钥匙串可正常读写）。
    case keychain
    /// 与注册信息同一个 JSON 文件，权限 0600（仅当前用户可读写）。
    /// macOS 本机版使用：App 为 ad-hoc 签名，每次重签名后系统不再允许读取旧钥匙串条目，
    /// 导致每次启动都读不到令牌而重新注册设备。令牌只对 127.0.0.1 上的本机后端有效，
    /// 与同目录下已用 0600 文件保存的本机后端密钥处于同一信任边界。
    case file
}

public actor LocalRegistrationRepository: RegistrationStore {
    private let storageURL: URL
    private let encoder = JSONEncoder()
    private let decoder = JSONDecoder()
    private let service = "xdownloader.device-registration"
    private let account: String
    private let tokenStorage: RegistrationTokenStorage

    public init(storageURL: URL? = nil, account: String = "default", tokenStorage: RegistrationTokenStorage = .keychain) {
        let defaultURL = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appending(path: "xdownloader_device.json")
        self.storageURL = storageURL ?? defaultURL
        self.account = account
        self.tokenStorage = tokenStorage
    }

    public func loadRegistration() throws -> DeviceRegistration? {
        guard FileManager.default.fileExists(atPath: storageURL.path(percentEncoded: false)) else {
            return nil
        }
        let data = try Data(contentsOf: storageURL)
        let stored = try decoder.decode(StoredRegistration.self, from: data)
        let accessToken: String?
        switch tokenStorage {
        case .keychain:
            accessToken = try loadAccessToken()
        case .file:
            // 不回读钥匙串：旧条目本就因签名变化读不到，且读取可能弹出授权框。
            // 旧版本文件里没有令牌时视为未注册，重新注册一次即可（本机后端会接管旧记录）。
            accessToken = stored.accessToken.flatMap { $0.isEmpty ? nil : $0 }
        }
        guard let accessToken else {
            return nil
        }
        return DeviceRegistration(deviceID: stored.deviceID, accessToken: accessToken, tokenType: stored.tokenType)
    }

    public func saveRegistration(_ registration: DeviceRegistration) throws {
        switch tokenStorage {
        case .keychain:
            try writeStoredRegistration(registration, includeToken: false)
            try saveAccessToken(registration.accessToken)
        case .file:
            try writeStoredRegistration(registration, includeToken: true)
        }
    }

    private func writeStoredRegistration(_ registration: DeviceRegistration, includeToken: Bool) throws {
        try FileManager.default.createDirectory(
            at: storageURL.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        let stored = StoredRegistration(
            deviceID: registration.deviceID,
            tokenType: registration.tokenType,
            accessToken: includeToken ? registration.accessToken : nil
        )
        let data = try encoder.encode(stored)
        try data.write(to: storageURL, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: storageURL.path)
    }

    private func loadAccessToken() throws -> String? {
        let query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
            kSecReturnData: true,
            kSecMatchLimit: kSecMatchLimitOne,
        ]
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound {
            return nil
        }
        guard status == errSecSuccess, let data = result as? Data, let token = String(data: data, encoding: .utf8) else {
            throw RegistrationStoreError.keychainReadFailed(status)
        }
        return token
    }

    private func saveAccessToken(_ token: String) throws {
        let data = Data(token.utf8)
        let query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
        ]
        let attributes: [CFString: Any] = [
            kSecValueData: data,
        ]
        let updateStatus = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if updateStatus == errSecItemNotFound {
            var createQuery = query
            createQuery[kSecValueData] = data
            let createStatus = SecItemAdd(createQuery as CFDictionary, nil)
            guard createStatus == errSecSuccess else {
                throw RegistrationStoreError.keychainWriteFailed(createStatus)
            }
            return
        }
        guard updateStatus == errSecSuccess else {
            throw RegistrationStoreError.keychainWriteFailed(updateStatus)
        }
    }
}

public enum RegistrationStoreError: LocalizedError {
    case keychainReadFailed(OSStatus)
    case keychainWriteFailed(OSStatus)

    public var errorDescription: String? {
        switch self {
        case let .keychainReadFailed(status):
            return "读取设备令牌失败（\(status)）。"
        case let .keychainWriteFailed(status):
            return "保存设备令牌失败（\(status)）。"
        }
    }
}
