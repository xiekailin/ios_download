import Foundation

public struct WechatChannelsCookieRecord: Sendable, Equatable {
    public let domain: String
    public let path: String
    public let name: String
    public let value: String
    public let isSecure: Bool
    public let expiresAt: Int

    public init(cookie: HTTPCookie) {
        domain = cookie.domain
        path = cookie.path
        name = cookie.name
        value = cookie.value
        isSecure = cookie.isSecure
        expiresAt = cookie.expiresDate.map { max(0, Int($0.timeIntervalSince1970)) } ?? 0
    }
}

public enum WechatChannelsCookieFile {
    public enum ValidationError: LocalizedError, Equatable {
        case noSupportedCookies

        public var errorDescription: String? {
            switch self {
            case .noSupportedCookies:
                "未找到元宝登录信息，请先完成登录。"
            }
        }
    }

    public static func netscapeData(cookies: [HTTPCookie]) throws -> Data {
        try netscapeData(records: cookies.map(WechatChannelsCookieRecord.init(cookie:)))
    }

    public static func netscapeData(records: [WechatChannelsCookieRecord]) throws -> Data {
        let supportedCookies = records
            .filter { isSupported(domain: $0.domain) && isSafeField($0.name) && isSafeField($0.value) }
            .sorted { lhs, rhs in
                lhs.domain == rhs.domain ? lhs.name < rhs.name : lhs.domain < rhs.domain
            }
        guard !supportedCookies.isEmpty else {
            throw ValidationError.noSupportedCookies
        }

        let lines = supportedCookies.map { cookie in
            let domain = cookie.domain
            let includesSubdomains = domain.hasPrefix(".") ? "TRUE" : "FALSE"
            let path = isSafeField(cookie.path) ? cookie.path : "/"
            let secure = cookie.isSecure ? "TRUE" : "FALSE"
            return [domain, includesSubdomains, path, secure, String(cookie.expiresAt), cookie.name, cookie.value]
                .joined(separator: "\t")
        }
        let text = (["# Netscape HTTP Cookie File", "# Generated locally by XDownloader", ""] + lines + [""])
            .joined(separator: "\n")
        return Data(text.utf8)
    }

    private static func isSupported(domain: String) -> Bool {
        let normalized = domain.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "."))
        return normalized == "tencent.com"
            || normalized == "yuanbao.tencent.com"
            || normalized.hasSuffix(".yuanbao.tencent.com")
    }

    private static func isSafeField(_ value: String) -> Bool {
        !value.contains("\t") && !value.contains("\r") && !value.contains("\n")
    }
}
