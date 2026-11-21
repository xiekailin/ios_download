import AppCore
import Foundation
import Testing

@Test func wechatChannelsCookieFileExportsOnlyTencentCookiesInNetscapeFormat() throws {
    let yuanbao = try #require(HTTPCookie(properties: [
        .domain: ".yuanbao.tencent.com",
        .path: "/",
        .name: "session",
        .value: "secret",
        .secure: "TRUE",
        .expires: Date(timeIntervalSince1970: 2_000_000_000),
    ]))
    let parent = try #require(HTTPCookie(properties: [
        .domain: ".tencent.com",
        .path: "/",
        .name: "device",
        .value: "abc",
    ]))
    let unrelated = try #require(HTTPCookie(properties: [
        .domain: ".example.com",
        .path: "/",
        .name: "private",
        .value: "do-not-export",
    ]))

    let data = try WechatChannelsCookieFile.netscapeData(cookies: [yuanbao, parent, unrelated])
    let text = try #require(String(data: data, encoding: .utf8))
    let exportedExpiration = Int(try #require(yuanbao.expiresDate).timeIntervalSince1970)

    #expect(text.hasPrefix("# Netscape HTTP Cookie File\n"))
    #expect(text.contains(".yuanbao.tencent.com\tTRUE\t/\tTRUE\t\(exportedExpiration)\tsession\tsecret"))
    #expect(text.contains(".tencent.com\tTRUE\t/\tFALSE\t0\tdevice\tabc"))
    #expect(!text.contains("example.com"))
    #expect(!text.contains("do-not-export"))
}

@Test func wechatChannelsCookieFileRejectsMissingYuanbaoSessionCookies() {
    #expect(throws: WechatChannelsCookieFile.ValidationError.self) {
        try WechatChannelsCookieFile.netscapeData(cookies: [])
    }
}
