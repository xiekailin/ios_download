#if os(macOS)
import Foundation
import PlatformAdapters
import Testing

// MARK: - 规划

@Test func epubSplitPlannerMergesSmallFrontAndBackMatterIntoVolumes() {
    let entries = [
        EpubTocEntry(title: "版权信息", spineIndex: 1),
        EpubTocEntry(title: "第一卷", spineIndex: 5),
        EpubTocEntry(title: "第二卷", spineIndex: 60),
        EpubTocEntry(title: "后记", spineIndex: 120),
    ]

    let parts = EpubSplitPlanner.plan(spineCount: 122, entries: entries, mode: .byVolume)

    #expect(parts == [
        EpubSplitPart(number: 1, title: "第一卷", spineRange: 0..<60),
        EpubSplitPart(number: 2, title: "第二卷", spineRange: 60..<122),
    ])
}

@Test func epubSplitPlannerSortsEntriesBySpinePositionAndIgnoresInvalidOnes() {
    let entries = [
        EpubTocEntry(title: "第二卷", spineIndex: 40),
        EpubTocEntry(title: "第一卷", spineIndex: 0),
        EpubTocEntry(title: "重复", spineIndex: 40),
        EpubTocEntry(title: "越界", spineIndex: 999),
    ]

    let parts = EpubSplitPlanner.plan(spineCount: 80, entries: entries, mode: .byVolume)

    #expect(parts.map(\.title) == ["第一卷", "第二卷"])
    #expect(parts.map(\.spineRange) == [0..<40, 40..<80])
}

@Test func epubSplitPlannerSplitsOversizedVolumesEvenly() {
    let entries = [
        EpubTocEntry(title: "上部", spineIndex: 0),
        EpubTocEntry(title: "巨卷", spineIndex: 20),
    ]

    let parts = EpubSplitPlanner.plan(spineCount: 20 + 501, entries: entries, mode: .byVolume)

    #expect(parts.map(\.title) == ["上部", "巨卷（1／3）", "巨卷（2／3）", "巨卷（3／3）"])
    #expect(parts.map(\.spineRange.count) == [20, 167, 167, 167])
    #expect(parts.map(\.number) == [1, 2, 3, 4])
    #expect(parts.last?.spineRange.upperBound == 521)
}

@Test func epubSplitPlannerFallsBackToChunksWithoutUsableVolumes() {
    let parts = EpubSplitPlanner.plan(
        spineCount: 450,
        entries: [EpubTocEntry(title: "唯一", spineIndex: 0)],
        mode: .byVolume
    )

    #expect(parts.map(\.spineRange) == [0..<200, 200..<400, 400..<450])
    #expect(parts.first?.title == "第 1 部分")
}

@Test func epubSplitPlannerSupportsChapterCountAndNone() {
    #expect(EpubSplitPlanner.plan(spineCount: 10, entries: [], mode: .none).isEmpty)
    #expect(EpubSplitPlanner.plan(spineCount: 0, entries: [], mode: .byVolume).isEmpty)
    let parts = EpubSplitPlanner.plan(spineCount: 7, entries: [], mode: .byChapterCount(3))
    #expect(parts.map(\.spineRange) == [0..<3, 3..<6, 6..<7])
}

@Test func epubSplitPartFileStemIsFileSystemSafe() {
    #expect(EpubSplitPart(number: 3, title: "上/下: 篇", spineRange: 0..<1).fileStem == "03 上／下： 篇")
    #expect(EpubSplitPart(number: 12, title: "  ", spineRange: 0..<1).fileStem == "12")
}

// MARK: - 解析与分册打包

@Test func epubVolumeSplitterReadsNCXStructure() throws {
    let root = try makeSplitTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let epub = try makeSyntheticEPUB(in: root, tocKind: .ncx)

    let structure = try EpubVolumeSplitter.inspect(epubURL: epub)

    #expect(structure.opfPath == "OEBPS/content.opf")
    #expect(structure.ncxPath == "OEBPS/toc.ncx")
    #expect(structure.spineCount == 42)
    #expect(structure.topLevelEntries == [
        EpubTocEntry(title: "版权 信息", spineIndex: 0),
        EpubTocEntry(title: "第一卷", spineIndex: 2),
        EpubTocEntry(title: "第二卷", spineIndex: 22),
    ])
}

@Test func epubVolumeSplitterBuildsPartsWithTrimmedSpineAndNCX() throws {
    let root = try makeSplitTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let epub = try makeSyntheticEPUB(in: root, tocKind: .ncx)
    let structure = try EpubVolumeSplitter.inspect(epubURL: epub)
    let parts = EpubSplitPlanner.plan(spineCount: structure.spineCount, entries: structure.topLevelEntries, mode: .byVolume)
    #expect(parts.map(\.spineRange) == [0..<22, 22..<42])

    let outputs = try EpubVolumeSplitter.makePartEPUBs(epubURL: epub, parts: parts, workDirectory: root.appending(path: "work"))

    #expect(outputs.count == 2)
    let second = try EpubVolumeSplitter.inspect(epubURL: outputs[1])
    #expect(second.spineCount == 20)
    #expect(second.spinePaths.first == "OEBPS/Text/c22.xhtml")
    #expect(second.topLevelEntries.map(\.title) == ["第二卷"])
    let first = try EpubVolumeSplitter.inspect(epubURL: outputs[0])
    #expect(first.spineCount == 22)
    #expect(first.topLevelEntries.map(\.title) == ["版权 信息", "第一卷"])
    // EPUB 规范：mimetype 必须是第一个条目，且不压缩。
    #expect(try zipListing(outputs[1]).first == "mimetype")
    #expect(try zipVerbose(outputs[1]).contains { $0.hasSuffix("mimetype") && $0.contains("Stored") })
    // 资源文件仍在分册中，章节里引用的图片不会丢。
    #expect(try zipListing(outputs[1]).contains("OEBPS/Images/pic.png"))
}

@Test func epubVolumeSplitterStripsLinksToChaptersOutsideThePart() throws {
    let root = try makeSplitTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let epub = try makeSyntheticEPUB(in: root, tocKind: .ncx)
    let parts = [
        EpubSplitPart(number: 1, title: "一", spineRange: 0..<22),
        EpubSplitPart(number: 2, title: "二", spineRange: 22..<42),
    ]

    let outputs = try EpubVolumeSplitter.makePartEPUBs(epubURL: epub, parts: parts, workDirectory: root.appending(path: "work"))
    let tocPage = try run("/usr/bin/unzip", ["-p", outputs[0].path, "OEBPS/Text/c1.xhtml"], cwd: nil)

    // 本册章节的链接保留，其他册章节只剩文字，页内锚点和外部网址不动。
    #expect(tocPage.contains("<a href=\"c21.xhtml#t\">第21章</a>"))
    #expect(tocPage.contains("<a>第22章</a>"))
    #expect(!tocPage.contains("c41.xhtml"))
    #expect(tocPage.contains("<a href=\"#top\">"))
    #expect(tocPage.contains("https://example.com/c30.xhtml"))
    #expect(tocPage.contains("第41章"))
    // 原书未改动。
    #expect(try run("/usr/bin/unzip", ["-p", epub.path, "OEBPS/Text/c1.xhtml"], cwd: nil).contains("c41.xhtml"))
}

@Test func epubVolumeSplitterStripLinksHandlesQuotesCaseAndRelativePaths() {
    let candidates: Set<String> = ["OEBPS/Text/a.xhtml", "OEBPS/Text/b.xhtml", "OEBPS/Other/c.xhtml"]
    let html = """
    <A class="x" HREF='b.xhtml'>B</A><a href="../Other/c.xhtml#p">C</a><a href="a.xhtml">self</a>\
    <a href="b.xhtml" id="k">B2</a><area href="b.xhtml"/><link href="b.xhtml"/><a name="n">N</a>
    """

    let result = EpubVolumeSplitter.stripLinks(
        in: html,
        documentPath: "OEBPS/Text/a.xhtml",
        keeping: ["OEBPS/Text/a.xhtml", "OEBPS/Other/c.xhtml"],
        candidates: candidates
    )

    #expect(result == """
    <A class="x">B</A><a href="../Other/c.xhtml#p">C</a><a href="a.xhtml">self</a>\
    <a id="k">B2</a><area/><link href="b.xhtml"/><a name="n">N</a>
    """)
}

@Test func epubVolumeSplitterRetargetsParentEntriesWhenSplittingInsideAVolume() throws {
    let root = try makeSplitTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let epub = try makeSyntheticEPUB(in: root, tocKind: .ncx)
    // 第一卷（2..<22）被切在中间：第二册只含第一卷后半部分章节。
    let parts = [
        EpubSplitPart(number: 1, title: "前", spineRange: 0..<10),
        EpubSplitPart(number: 2, title: "后", spineRange: 10..<42),
    ]

    let outputs = try EpubVolumeSplitter.makePartEPUBs(epubURL: epub, parts: parts, workDirectory: root.appending(path: "work"))
    let second = try EpubVolumeSplitter.inspect(epubURL: outputs[1])

    // “第一卷”父条目被改指向本册中第一个保留的子章节，而不是指向不存在的文件。
    #expect(second.topLevelEntries == [
        EpubTocEntry(title: "第一卷", spineIndex: 0),
        EpubTocEntry(title: "第二卷", spineIndex: 12),
    ])
}

@Test func epubVolumeSplitterSupportsEPUB3NavOnlyBooks() throws {
    let root = try makeSplitTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let epub = try makeSyntheticEPUB(in: root, tocKind: .nav)

    let structure = try EpubVolumeSplitter.inspect(epubURL: epub)
    #expect(structure.ncxPath == nil)
    #expect(structure.navPath == "OEBPS/nav.xhtml")
    #expect(structure.topLevelEntries.map(\.title) == ["版权 信息", "第一卷", "第二卷"])

    let parts = EpubSplitPlanner.plan(spineCount: structure.spineCount, entries: structure.topLevelEntries, mode: .byVolume)
    let outputs = try EpubVolumeSplitter.makePartEPUBs(epubURL: epub, parts: parts, workDirectory: root.appending(path: "work"))
    let second = try EpubVolumeSplitter.inspect(epubURL: outputs[1])
    #expect(second.topLevelEntries.map(\.title) == ["第二卷"])
}

@Test func epubVolumeSplitterRejectsBrokenPackages() throws {
    let root = try makeSplitTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let source = root.appending(path: "src", directoryHint: .isDirectory)
    try write("application/epub+zip", to: source.appending(path: "mimetype"))
    let epub = root.appending(path: "broken.epub")
    try zip(source, into: epub)

    #expect(throws: EpubSplitError.self) {
        try EpubVolumeSplitter.inspect(epubURL: epub)
    }
}

// MARK: - 分册并行转换

@Test func epubPDFConverterConvertsSplitPartsInParallelWithAggregatedProgress() throws {
    let root = try makeSplitTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let epub = try makeSyntheticEPUB(in: root, tocKind: .ncx)
    let executable = root.appending(path: "ebook-convert")
    try write(
        """
        #!/bin/sh
        echo '34% working'
        sleep 0.2
        printf '%%PDF-1.7\\npart' > "$2"
        echo '100% done'
        """,
        to: executable
    )
    try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: executable.path)
    let converter = EpubPDFConverter(executableCandidates: [executable])
    let output = root.appending(path: "pdf", directoryHint: .isDirectory)
    let recorder = SplitProgressRecorder()

    let result = try converter.convertSplit(
        inputURL: epub,
        outputDirectory: output,
        options: .professionalA4,
        mode: .byVolume,
        maximumConcurrentParts: 2,
        progress: { recorder.append($0) }
    )

    #expect(result.outputDirectory == output.appending(path: "book", directoryHint: .isDirectory))
    #expect(result.outputs.map(\.outputURL.lastPathComponent) == ["01 第一卷.pdf", "02 第二卷.pdf"])
    #expect(result.failures.isEmpty)
    #expect(!result.wasCancelled)
    #expect(recorder.values.last?.percent == 100)
    #expect(recorder.values.last?.completedParts == 2)
    #expect(recorder.values.map(\.percent) == recorder.values.map(\.percent).sorted())

    // 再转一次不会覆盖上一次的分册目录。
    let again = try converter.convertSplit(inputURL: epub, outputDirectory: output, options: .professionalA4, mode: .byVolume)
    #expect(again.outputDirectory.lastPathComponent == "book (1)")
}

@Test func epubPDFConverterSplitCancellationKeepsNothingWhenNoPartFinished() throws {
    let root = try makeSplitTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let epub = try makeSyntheticEPUB(in: root, tocKind: .ncx)
    let executable = root.appending(path: "ebook-convert")
    try write("#!/bin/sh\necho '1% start'\nexec sleep 30\n", to: executable)
    try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: executable.path)
    let cancellation = EpubPDFConversionCancellation()
    let output = root.appending(path: "pdf", directoryHint: .isDirectory)
    let started = Date()

    #expect(throws: EpubPDFConverterError.cancelled) {
        try EpubPDFConverter(executableCandidates: [executable]).convertSplit(
            inputURL: epub,
            outputDirectory: output,
            options: .professionalA4,
            mode: .byVolume,
            cancellation: cancellation,
            progress: { if $0.runningTitles.count > 0 { cancellation.cancel() } }
        )
    }
    #expect(Date().timeIntervalSince(started) < 10)
    #expect(!FileManager.default.fileExists(atPath: output.appending(path: "book").path))
}

// MARK: - 测试辅助

private final class SplitProgressRecorder: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: [EpubSplitConversionProgress] = []
    func append(_ value: EpubSplitConversionProgress) { lock.withLock { storage.append(value) } }
    var values: [EpubSplitConversionProgress] { lock.withLock { storage } }
}

private enum SyntheticTOC { case ncx, nav }

/// 合成 EPUB：42 个章节文件；c0–c1 为版权信息，c2–c21 为第一卷，c22–c41 为第二卷。
private func makeSyntheticEPUB(in root: URL, tocKind: SyntheticTOC) throws -> URL {
    let source = root.appending(path: "src-\(UUID().uuidString)", directoryHint: .isDirectory)
    try write("application/epub+zip", to: source.appending(path: "mimetype"))
    try write(
        """
        <?xml version="1.0"?>
        <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
          <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
        </container>
        """,
        to: source.appending(path: "META-INF/container.xml")
    )
    let count = 42
    var manifest = ""
    var spine = ""
    for index in 0..<count {
        manifest += "<item id=\"c\(index)\" href=\"Text/c\(index).xhtml\" media-type=\"application/xhtml+xml\"/>\n"
        spine += "<itemref idref=\"c\(index)\"/>\n"
        // c1 模拟书内目录页：链接全书所有章节（真实书里会把整本书拉进第一册）。
        let body = index == 1
            ? (0..<count).map { "<p><a href=\"c\($0).xhtml#t\">第\($0)章</a></p>" }.joined()
                + "<p><a href=\"#top\">回顶部</a><a href=\"https://example.com/c30.xhtml\">官网</a></p>"
            : "<p>章节 \(index)</p><img src=\"../Images/pic.png\"/>"
        try write(
            "<html xmlns=\"http://www.w3.org/1999/xhtml\"><body>\(body)</body></html>",
            to: source.appending(path: "OEBPS/Text/c\(index).xhtml")
        )
    }
    try Data([0x89, 0x50, 0x4E, 0x47]).write(to: {
        let url = source.appending(path: "OEBPS/Images/pic.png")
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        return url
    }())
    manifest += "<item id=\"pic\" href=\"Images/pic.png\" media-type=\"image/png\"/>\n"

    func chapters(_ range: Range<Int>) -> [(String, String)] { range.map { ("第\($0)章", "Text/c\($0).xhtml") } }
    let volumes: [(String, String, [(String, String)])] = [
        ("版权\n  信息", "Text/c0.xhtml", []),
        ("第一卷", "Text/c2.xhtml#top", chapters(3..<22)),
        ("第二卷", "Text/c22.xhtml", chapters(23..<42)),
    ]

    switch tocKind {
    case .ncx:
        manifest += "<item id=\"ncx\" href=\"toc.ncx\" media-type=\"application/x-dtbncx+xml\"/>\n"
        var play = 0
        func point(_ title: String, _ src: String, _ children: String = "") -> String {
            play += 1
            return "<navPoint id=\"p\(play)\" playOrder=\"\(play)\"><navLabel><text>\(title)</text></navLabel><content src=\"\(src)\"/>\(children)</navPoint>\n"
        }
        let navMap = volumes.map { title, src, kids in point(title, src, kids.map { point($0.0, $0.1) }.joined()) }.joined()
        try write(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?><ncx xmlns=\"http://www.daisy.org/z3986/2005/ncx/\" version=\"2005-1\"><head/><docTitle><text>书</text></docTitle><navMap>\(navMap)</navMap></ncx>",
            to: source.appending(path: "OEBPS/toc.ncx")
        )
        try write(opf(manifest: manifest, spine: spine, spineAttributes: " toc=\"ncx\""), to: source.appending(path: "OEBPS/content.opf"))
    case .nav:
        manifest += "<item id=\"nav\" href=\"nav.xhtml\" properties=\"nav\" media-type=\"application/xhtml+xml\"/>\n"
        func item(_ title: String, _ href: String, _ children: String = "") -> String {
            "<li><a href=\"\(href)\">\(title)</a>\(children.isEmpty ? "" : "<ol>\(children)</ol>")</li>"
        }
        let list = volumes.map { title, src, kids in item(title, src, kids.map { item($0.0, $0.1) }.joined()) }.joined()
        try write(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?><html xmlns=\"http://www.w3.org/1999/xhtml\" xmlns:epub=\"http://www.idpf.org/2007/ops\"><body><nav epub:type=\"landmarks\"><ol><li><a href=\"Text/c0.xhtml\">封面</a></li></ol></nav><nav epub:type=\"toc\"><ol>\(list)</ol></nav></body></html>",
            to: source.appending(path: "OEBPS/nav.xhtml")
        )
        try write(opf(manifest: manifest, spine: spine, spineAttributes: ""), to: source.appending(path: "OEBPS/content.opf"))
    }

    let epub = root.appending(path: "book.epub")
    try? FileManager.default.removeItem(at: epub)
    try zip(source, into: epub)
    return epub
}

private func opf(manifest: String, spine: String, spineAttributes: String) -> String {
    """
    <?xml version="1.0" encoding="UTF-8"?>
    <package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
      <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>书</dc:title><dc:identifier id="id">x</dc:identifier></metadata>
      <manifest>\(manifest)</manifest>
      <spine\(spineAttributes)>\(spine)</spine>
    </package>
    """
}

private func makeSplitTemporaryDirectory() throws -> URL {
    let url = FileManager.default.temporaryDirectory
        .appending(path: "xdl-epub-split-test-\(UUID().uuidString)", directoryHint: .isDirectory)
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

private func write(_ text: String, to url: URL) throws {
    try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
    try text.write(to: url, atomically: true, encoding: .utf8)
}

private func zip(_ directory: URL, into archive: URL) throws {
    try run("/usr/bin/zip", ["-q", "-X", "-0", archive.path, "mimetype"], cwd: directory)
    try run("/usr/bin/zip", ["-q", "-X", "-r", archive.path, ".", "-x", "mimetype"], cwd: directory)
}

private func zipListing(_ archive: URL) throws -> [String] {
    try run("/usr/bin/unzip", ["-Z1", archive.path], cwd: nil).split(separator: "\n").map(String.init)
}

private func zipVerbose(_ archive: URL) throws -> [String] {
    try run("/usr/bin/unzip", ["-v", archive.path], cwd: nil).split(separator: "\n").map(String.init)
}

@discardableResult
private func run(_ path: String, _ arguments: [String], cwd: URL?) throws -> String {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: path)
    process.arguments = arguments
    if let cwd { process.currentDirectoryURL = cwd }
    let pipe = Pipe()
    process.standardOutput = pipe
    process.standardError = FileHandle.nullDevice
    try process.run()
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    return String(decoding: data, as: UTF8.self)
}
#endif
