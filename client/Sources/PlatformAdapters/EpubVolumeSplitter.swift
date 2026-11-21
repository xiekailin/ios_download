#if os(macOS)
import Foundation

/// 大书拆分方式。整本几千页交给 Calibre 一次渲染会非常慢、阅读器也难打开，
/// 拆成多个分册后既能并行转换，单个 PDF 也更轻。
public enum EpubSplitMode: Equatable, Hashable, Sendable {
    case none
    /// 按目录顶层条目（通常是“卷”）拆分，过小的条目并入相邻分册。
    case byVolume
    /// 每 N 个章节文件（spine 条目）一册。
    case byChapterCount(Int)

    public static let defaultChapterCount = 200
    public static let chapterCountRange = 50...500
}

/// 目录顶层条目，spineIndex 为其起始文件在 spine 中的位置。
public struct EpubTocEntry: Equatable, Sendable {
    public let title: String
    public let spineIndex: Int

    public init(title: String, spineIndex: Int) {
        self.title = title
        self.spineIndex = spineIndex
    }
}

public struct EpubSplitPart: Equatable, Sendable {
    public let number: Int
    public let title: String
    public let spineRange: Range<Int>

    public init(number: Int, title: String, spineRange: Range<Int>) {
        self.number = number
        self.title = title
        self.spineRange = spineRange
    }

    /// 输出文件名：两位序号 + 标题，去掉文件系统不允许的字符。
    public var fileStem: String {
        let cleaned = title
            .replacingOccurrences(of: "/", with: "／")
            .replacingOccurrences(of: ":", with: "：")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let prefix = String(format: "%02d", number)
        return cleaned.isEmpty ? prefix : "\(prefix) \(cleaned)"
    }
}

public enum EpubSplitPlanner {
    /// 少于这个数量的顶层条目（版权页、插图、后记等）并入相邻分册。
    public static let minimumChaptersPerVolume = 15
    /// 单卷过大时再均分，避免某一册拖慢整体（并行时最慢的一册决定总耗时）。
    public static let maximumChaptersPerVolume = 250

    public static func plan(spineCount: Int, entries: [EpubTocEntry], mode: EpubSplitMode) -> [EpubSplitPart] {
        guard spineCount > 0 else { return [] }
        switch mode {
        case .none:
            return []
        case let .byChapterCount(count):
            return chunks(spineCount: spineCount, size: max(1, count))
        case .byVolume:
            let volumes = volumeParts(spineCount: spineCount, entries: entries)
            return volumes.count >= 2 ? volumes : chunks(spineCount: spineCount, size: EpubSplitMode.defaultChapterCount)
        }
    }

    private static func chunks(spineCount: Int, size: Int) -> [EpubSplitPart] {
        stride(from: 0, to: spineCount, by: size).enumerated().map { offset, start in
            EpubSplitPart(
                number: offset + 1,
                title: "第 \(offset + 1) 部分",
                spineRange: start..<min(spineCount, start + size)
            )
        }
    }

    private static func volumeParts(spineCount: Int, entries: [EpubTocEntry]) -> [EpubSplitPart] {
        // 目录顺序不一定等于正文顺序，按 spine 位置排序并去重。
        var seen = Set<Int>()
        let sorted = entries
            .filter { (0..<spineCount).contains($0.spineIndex) }
            .enumerated()
            .sorted { ($0.element.spineIndex, $0.offset) < ($1.element.spineIndex, $1.offset) }
            .map(\.element)
            .filter { seen.insert($0.spineIndex).inserted }
        guard sorted.count >= 2 else { return [] }

        var merged: [(title: String, range: Range<Int>)] = []
        var pendingStart: Int?
        for (index, entry) in sorted.enumerated() {
            let start = index == 0 ? 0 : entry.spineIndex
            let end = index + 1 < sorted.count ? sorted[index + 1].spineIndex : spineCount
            if end - start < minimumChaptersPerVolume {
                pendingStart = pendingStart ?? start
                continue
            }
            merged.append((entry.title, (pendingStart ?? start)..<end))
            pendingStart = nil
        }
        if pendingStart != nil, let last = merged.last {
            merged[merged.count - 1] = (last.title, last.range.lowerBound..<spineCount)
        }

        var parts: [EpubSplitPart] = []
        for volume in merged {
            let count = volume.range.count
            let pieces = Int((Double(count) / Double(maximumChaptersPerVolume)).rounded(.up))
            guard pieces > 1 else {
                parts.append(EpubSplitPart(number: parts.count + 1, title: volume.title, spineRange: volume.range))
                continue
            }
            let size = Int((Double(count) / Double(pieces)).rounded(.up))
            for piece in 0..<pieces {
                let lower = volume.range.lowerBound + piece * size
                let upper = min(volume.range.upperBound, lower + size)
                guard lower < upper else { continue }
                parts.append(EpubSplitPart(
                    number: parts.count + 1,
                    title: "\(volume.title)（\(piece + 1)／\(pieces)）",
                    spineRange: lower..<upper
                ))
            }
        }
        return parts
    }
}

public enum EpubSplitError: Error, Equatable, LocalizedError, Sendable {
    case invalidPackage(String)
    case toolFailed(String)

    public var errorDescription: String? {
        switch self {
        case let .invalidPackage(reason): "无法解析 EPUB 结构：\(reason)"
        case let .toolFailed(reason): "拆分 EPUB 失败：\(reason)"
        }
    }
}

/// 已解压 EPUB 的结构信息。所有路径均为相对解压根目录的规范化路径。
public struct EpubPackageStructure: Equatable, Sendable {
    public let opfPath: String
    public let ncxPath: String?
    public let navPath: String?
    public let spinePaths: [String]
    public let topLevelEntries: [EpubTocEntry]

    public var spineCount: Int { spinePaths.count }
}

public enum EpubVolumeSplitter {
    // MARK: - 结构解析

    public static func readStructure(extractedRoot root: URL) throws -> EpubPackageStructure {
        let containerDoc = try xmlDocument(at: root.appending(path: "META-INF/container.xml"))
        guard let opfPath = elements(in: containerDoc.rootElement(), named: "rootfile")
            .compactMap({ $0.attribute(forName: "full-path")?.stringValue })
            .first(where: { !$0.isEmpty })
        else {
            throw EpubSplitError.invalidPackage("container.xml 没有指明 OPF 文件")
        }
        let normalizedOPF = normalize(opfPath, relativeTo: "")
        let opfDoc = try xmlDocument(at: root.appending(path: normalizedOPF))
        let opfDir = directory(of: normalizedOPF)

        var manifest: [String: (path: String, properties: String)] = [:]
        for item in elements(in: opfDoc.rootElement(), named: "item") {
            guard let id = item.attribute(forName: "id")?.stringValue,
                  let href = item.attribute(forName: "href")?.stringValue else { continue }
            manifest[id] = (normalize(href, relativeTo: opfDir), item.attribute(forName: "properties")?.stringValue ?? "")
        }
        guard let spine = elements(in: opfDoc.rootElement(), named: "spine").first else {
            throw EpubSplitError.invalidPackage("OPF 缺少 spine")
        }
        let spinePaths = childElements(of: spine, named: "itemref").compactMap { itemref -> String? in
            itemref.attribute(forName: "idref")?.stringValue.flatMap { manifest[$0]?.path }
        }
        guard !spinePaths.isEmpty else {
            throw EpubSplitError.invalidPackage("spine 为空")
        }
        let ncxPath = spine.attribute(forName: "toc")?.stringValue.flatMap { manifest[$0]?.path }
        let navPath = manifest.values.first { $0.properties.split(separator: " ").contains("nav") }?.path

        let indexByPath = Dictionary(spinePaths.enumerated().map { ($1, $0) }, uniquingKeysWith: { first, _ in first })
        var entries: [EpubTocEntry] = []
        if let ncxPath, let ncxDoc = try? xmlDocument(at: root.appending(path: ncxPath)),
           let navMap = elements(in: ncxDoc.rootElement(), named: "navMap").first {
            let base = directory(of: ncxPath)
            for point in childElements(of: navMap, named: "navPoint") {
                guard let src = ncxSource(of: point),
                      let index = indexByPath[normalize(src, relativeTo: base)] else { continue }
                entries.append(EpubTocEntry(title: ncxTitle(of: point), spineIndex: index))
            }
        }
        if entries.isEmpty, let navPath, let navDoc = try? xmlDocument(at: root.appending(path: navPath)),
           let list = tocList(in: navDoc) {
            let base = directory(of: navPath)
            for item in childElements(of: list, named: "li") {
                guard let anchor = elements(in: item, named: "a").first,
                      let href = anchor.attribute(forName: "href")?.stringValue,
                      let index = indexByPath[normalize(href, relativeTo: base)] else { continue }
                entries.append(EpubTocEntry(title: collapsedText(anchor.stringValue ?? ""), spineIndex: index))
            }
        }
        return EpubPackageStructure(
            opfPath: normalizedOPF,
            ncxPath: ncxPath,
            navPath: navPath,
            spinePaths: spinePaths,
            topLevelEntries: entries
        )
    }

    /// 解压并解析一本 EPUB 的结构（用于选书后展示将拆成几册）。
    public static func inspect(epubURL: URL) throws -> EpubPackageStructure {
        let work = FileManager.default.temporaryDirectory
            .appending(path: "xdl-epub-inspect-\(UUID().uuidString)", directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: work) }
        try extract(epubURL: epubURL, to: work)
        return try readStructure(extractedRoot: work)
    }

    // MARK: - 生成分册 EPUB

    /// 为每个分册生成独立 EPUB：spine 只保留本册文件，目录（NCX / nav）只保留本册条目，
    /// 其余资源原样保留，排版与原书一致（实测 Calibre 直读 OPF 会走 HTML Input，章节标题版式会跑偏）。
    public static func makePartEPUBs(
        epubURL: URL,
        parts: [EpubSplitPart],
        workDirectory: URL
    ) throws -> [URL] {
        let source = workDirectory.appending(path: "source", directoryHint: .isDirectory)
        try extract(epubURL: epubURL, to: source)
        let structure = try readStructure(extractedRoot: source)
        let overridden = [structure.opfPath, structure.ncxPath, structure.navPath].compactMap { $0 }

        // 公共底包：除 OPF / 目录外的全部文件。各分册用 APFS 克隆复制，几乎不占额外空间。
        let base = workDirectory.appending(path: "base.epub")
        try buildBaseArchive(source: source, excluding: overridden, output: base)
        let links = crossDocumentLinks(source: source, structure: structure)

        var outputs: [URL] = []
        for part in parts {
            let stage = workDirectory.appending(path: "part-\(part.number)", directoryHint: .isDirectory)
            let files = Set(structure.spinePaths[part.spineRange])
            // Calibre 会把 spine 文档链接到的 HTML 自动补进书里：书内目录页链接全书章节时，
            // 第一册会变成整本书（实测《凡人修仙传》第一册渲染 2508 个文件、数小时不结束）。
            // 因此去掉指向本册以外章节的链接，只保留文字。
            var rewritten: [String] = []
            for path in structure.spinePaths[part.spineRange] {
                guard let targets = links[path], !targets.isSubset(of: files),
                      let html = try? String(contentsOf: source.appending(path: path), encoding: .utf8) else { continue }
                let stripped = stripLinks(in: html, documentPath: path, keeping: files, candidates: Set(structure.spinePaths))
                let target = stage.appending(path: path)
                try FileManager.default.createDirectory(at: target.deletingLastPathComponent(), withIntermediateDirectories: true)
                try stripped.write(to: target, atomically: true, encoding: .utf8)
                rewritten.append(path)
            }
            try writeTrimmedOPF(source: source, structure: structure, range: part.spineRange, stage: stage)
            if let ncxPath = structure.ncxPath {
                try writeTrimmed(path: ncxPath, source: source, stage: stage) { try trimNCX($0, files: files, base: directory(of: ncxPath)) }
            }
            if let navPath = structure.navPath {
                try writeTrimmed(path: navPath, source: source, stage: stage) { try trimNav($0, files: files, base: directory(of: navPath)) }
            }
            let output = workDirectory.appending(path: "\(String(format: "%03d", part.number)).epub")
            try? FileManager.default.removeItem(at: output)
            try FileManager.default.copyItem(at: base, to: output)
            try runTool("/usr/bin/zip", ["-q", "-X", "-y", "-nw", output.path] + overridden + rewritten, cwd: stage)
            try? FileManager.default.removeItem(at: stage)
            outputs.append(output)
        }
        try? FileManager.default.removeItem(at: source)
        try? FileManager.default.removeItem(at: base)
        return outputs
    }

    // MARK: - 跨文档链接

    private static let anchorTagPattern = try! NSRegularExpression(pattern: "<(?:a|area)\\b[^>]*>", options: [.caseInsensitive])
    private static let hrefAttributePattern = try! NSRegularExpression(
        pattern: "\\s+href\\s*=\\s*(?:\"([^\"]*)\"|'([^']*)')",
        options: [.caseInsensitive]
    )

    /// 每个 spine 文档链接到的其他 spine 文档（只扫描一次，分册时复用）。
    private static func crossDocumentLinks(source: URL, structure: EpubPackageStructure) -> [String: Set<String>] {
        let candidates = Set(structure.spinePaths)
        var result: [String: Set<String>] = [:]
        for path in Set(structure.spinePaths) {
            guard let html = try? String(contentsOf: source.appending(path: path), encoding: .utf8),
                  html.range(of: "href", options: .caseInsensitive) != nil else { continue }
            let targets = linkTargets(in: html, documentPath: path, candidates: candidates)
            if !targets.isEmpty { result[path] = targets }
        }
        return result
    }

    private static func linkTargets(in html: String, documentPath: String, candidates: Set<String>) -> Set<String> {
        var targets = Set<String>()
        forEachLink(in: html, documentPath: documentPath, candidates: candidates) { target, _, _ in
            targets.insert(target)
        }
        return targets
    }

    /// 删除指向“候选文档中、但不在 keeping 里”的 <a>/<area> 的 href 属性；页内锚点、外部网址和本册内链接不动。
    public static func stripLinks(in html: String, documentPath: String, keeping: Set<String>, candidates: Set<String>) -> String {
        var removals: [NSRange] = []
        forEachLink(in: html, documentPath: documentPath, candidates: candidates) { target, attributeRange, _ in
            if !keeping.contains(target) { removals.append(attributeRange) }
        }
        guard !removals.isEmpty else { return html }
        let result = NSMutableString(string: html)
        for range in removals.sorted(by: { $0.location > $1.location }) {
            result.deleteCharacters(in: range)
        }
        return result as String
    }

    private static func forEachLink(
        in html: String,
        documentPath: String,
        candidates: Set<String>,
        _ body: (_ target: String, _ attributeRange: NSRange, _ tagRange: NSRange) -> Void
    ) {
        let text = html as NSString
        let base = directory(of: documentPath)
        for tag in anchorTagPattern.matches(in: html, range: NSRange(location: 0, length: text.length)) {
            guard let attribute = hrefAttributePattern.firstMatch(in: html, range: tag.range) else { continue }
            let valueRange = attribute.range(at: 1).location != NSNotFound ? attribute.range(at: 1) : attribute.range(at: 2)
            let href = text.substring(with: valueRange)
            guard !href.isEmpty, !href.hasPrefix("#"), !href.contains(":") else { continue }
            let target = normalize(href, relativeTo: base)
            guard target != documentPath, candidates.contains(target) else { continue }
            body(target, attribute.range, tag.range)
        }
    }

    // MARK: - 私有实现

    static func extract(epubURL: URL, to directory: URL) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        // unzip 默认拒绝绝对路径并剥离 ../，可防止恶意压缩包写到目录之外。
        // 退出码 1 表示有警告（例如跳过了可疑路径），解压结果仍可用。
        try runTool("/usr/bin/unzip", ["-q", "-o", epubURL.path, "-d", directory.path], cwd: nil, acceptableExitCodes: [0, 1])
    }

    private static func buildBaseArchive(source: URL, excluding: [String], output: URL) throws {
        try? FileManager.default.removeItem(at: output)
        let mimetype = source.appending(path: "mimetype")
        if !FileManager.default.fileExists(atPath: mimetype.path) {
            try Data("application/epub+zip".utf8).write(to: mimetype)
        }
        // EPUB 规范要求 mimetype 为第一个且不压缩的条目。
        try runTool("/usr/bin/zip", ["-q", "-X", "-0", output.path, "mimetype"], cwd: source)
        // -y 保留符号链接本身而不跟随，避免把解压目录外的文件打进包里；-1 优先速度。
        try runTool("/usr/bin/zip", ["-q", "-X", "-y", "-r", "-1", "-nw", output.path, ".", "-x", "mimetype"] + excluding.flatMap { ["-x", $0] }, cwd: source)
    }

    private static func writeTrimmedOPF(source: URL, structure: EpubPackageStructure, range: Range<Int>, stage: URL) throws {
        try writeTrimmed(path: structure.opfPath, source: source, stage: stage) { doc in
            guard let spine = elements(in: doc.rootElement(), named: "spine").first else { return }
            let itemrefs = childElements(of: spine, named: "itemref")
            for (index, itemref) in itemrefs.enumerated() where !range.contains(index) {
                itemref.detach()
            }
        }
    }

    private static func writeTrimmed(path: String, source: URL, stage: URL, transform: (XMLDocument) throws -> Void) throws {
        let doc = try xmlDocument(at: source.appending(path: path))
        try transform(doc)
        let target = stage.appending(path: path)
        try FileManager.default.createDirectory(at: target.deletingLastPathComponent(), withIntermediateDirectories: true)
        try doc.xmlData(options: [.nodePreserveAll]).write(to: target)
    }

    /// 递归保留属于本册的 navPoint；父条目自身不在本册但有子条目在本册时，改指向第一个保留的子条目。
    private static func trimNCX(_ doc: XMLDocument, files: Set<String>, base: String) throws {
        guard let navMap = elements(in: doc.rootElement(), named: "navMap").first else { return }
        func prune(_ parent: XMLElement) -> String? {
            var firstKept: String?
            for point in childElements(of: parent, named: "navPoint") {
                let ownSource = ncxSource(of: point)
                let ownInPart = ownSource.map { files.contains(normalize($0, relativeTo: base)) } ?? false
                let childSource = prune(point)
                if ownInPart {
                    firstKept = firstKept ?? ownSource
                } else if let childSource {
                    contentElement(of: point)?.attribute(forName: "src")?.stringValue = childSource
                    firstKept = firstKept ?? childSource
                } else {
                    point.detach()
                }
            }
            return firstKept
        }
        _ = prune(navMap)
    }

    private static func trimNav(_ doc: XMLDocument, files: Set<String>, base: String) throws {
        guard let list = tocList(in: doc) else { return }
        func prune(_ list: XMLElement) -> String? {
            var firstKept: String?
            for item in childElements(of: list, named: "li") {
                let anchor = childElements(of: item, named: "a").first
                let ownHref = anchor?.attribute(forName: "href")?.stringValue
                let ownInPart = ownHref.map { files.contains(normalize($0, relativeTo: base)) } ?? false
                let childHref = childElements(of: item, named: "ol").first.flatMap(prune)
                if ownInPart {
                    firstKept = firstKept ?? ownHref
                } else if let childHref {
                    anchor?.attribute(forName: "href")?.stringValue = childHref
                    firstKept = firstKept ?? childHref
                } else {
                    item.detach()
                }
            }
            return firstKept
        }
        _ = prune(list)
    }

    private static func tocList(in doc: XMLDocument) -> XMLElement? {
        let navs = elements(in: doc.rootElement(), named: "nav")
        let toc = navs.first { nav in
            nav.attributes?.contains { $0.localName == "type" && $0.stringValue == "toc" } ?? false
        } ?? navs.first
        return toc.flatMap { childElements(of: $0, named: "ol").first }
    }

    private static func ncxSource(of point: XMLElement) -> String? {
        contentElement(of: point)?.attribute(forName: "src")?.stringValue
    }

    private static func contentElement(of point: XMLElement) -> XMLElement? {
        childElements(of: point, named: "content").first
    }

    private static func ncxTitle(of point: XMLElement) -> String {
        let label = childElements(of: point, named: "navLabel").first
        let text = label.flatMap { childElements(of: $0, named: "text").first }?.stringValue ?? label?.stringValue ?? ""
        return collapsedText(text)
    }

    private static func collapsedText(_ text: String) -> String {
        text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    private static func xmlDocument(at url: URL) throws -> XMLDocument {
        guard let data = try? Data(contentsOf: url) else {
            throw EpubSplitError.invalidPackage("缺少 \(url.lastPathComponent)")
        }
        do {
            // 不加载外部实体，防止解析不可信文件时读取本机其他文件。
            return try XMLDocument(data: data, options: [.nodeLoadExternalEntitiesNever, .nodePreserveAll])
        } catch {
            throw EpubSplitError.invalidPackage("\(url.lastPathComponent) 不是有效的 XML")
        }
    }

    private static func childElements(of element: XMLElement, named name: String) -> [XMLElement] {
        (element.children ?? []).compactMap { $0 as? XMLElement }.filter { $0.localName == name }
    }

    /// 深度优先查找所有同名元素（忽略命名空间前缀）。
    private static func elements(in root: XMLElement?, named name: String) -> [XMLElement] {
        guard let root else { return [] }
        var result: [XMLElement] = []
        var stack: [XMLElement] = [root]
        while let element = stack.popLast() {
            if element.localName == name { result.append(element) }
            stack.append(contentsOf: (element.children ?? []).compactMap { $0 as? XMLElement }.reversed())
        }
        return result
    }

    static func directory(of path: String) -> String {
        guard let slash = path.lastIndex(of: "/") else { return "" }
        return String(path[..<slash])
    }

    /// 把相对 href 解析为相对包根目录的规范路径：去掉 #锚点、URL 解码、处理 . 与 ..。
    static func normalize(_ href: String, relativeTo base: String) -> String {
        let withoutFragment = href.split(separator: "#", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? href
        let decoded = withoutFragment.removingPercentEncoding ?? withoutFragment
        let joined = decoded.hasPrefix("/") ? decoded : (base.isEmpty ? decoded : "\(base)/\(decoded)")
        var components: [Substring] = []
        for component in joined.split(separator: "/") {
            switch component {
            case ".", "": continue
            case "..": _ = components.popLast()
            default: components.append(component)
            }
        }
        return components.joined(separator: "/")
    }

    private static func runTool(_ path: String, _ arguments: [String], cwd: URL?, acceptableExitCodes: Set<Int32> = [0]) throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: path)
        process.arguments = arguments
        if let cwd { process.currentDirectoryURL = cwd }
        let pipe = Pipe()
        process.standardOutput = FileHandle.nullDevice
        process.standardError = pipe
        do {
            try process.run()
        } catch {
            throw EpubSplitError.toolFailed("无法启动 \(URL(fileURLWithPath: path).lastPathComponent)：\(error.localizedDescription)")
        }
        let errorData = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard acceptableExitCodes.contains(process.terminationStatus) else {
            let message = String(decoding: errorData, as: UTF8.self)
                .split(whereSeparator: \.isNewline).last.map(String.init) ?? "退出码 \(process.terminationStatus)"
            throw EpubSplitError.toolFailed(message)
        }
    }
}
#endif

#if os(macOS)
/// 分册转换的整体进度。
public struct EpubSplitConversionProgress: Equatable, Sendable {
    public let totalParts: Int
    public let completedParts: Int
    /// 0–100，准备阶段（解压、打包分册）占前 3%，其余按各分册 Calibre 进度平均。
    public let percent: Int
    public let runningTitles: [String]

    public var stageTitle: String {
        if totalParts == 0 { return "正在拆分电子书…" }
        let running = runningTitles.isEmpty ? "" : "，正在转：\(runningTitles.joined(separator: "、"))"
        return "已完成 \(completedParts)/\(totalParts) 册\(running)"
    }
}

public struct EpubSplitConversionResult: Sendable {
    public let outputDirectory: URL
    public let outputs: [EpubPDFConversionResult]
    public let failures: [String]
    public let wasCancelled: Bool
}

extension EpubPDFConverter {
    /// 同时运行的 Calibre 数量：每个约占 1 个核和数百 MB 内存，留出余量保持系统流畅。
    public static var defaultMaximumConcurrentParts: Int {
        min(3, max(1, ProcessInfo.processInfo.activeProcessorCount / 3))
    }

    /// 把一本 EPUB 拆成多个分册并行转换，输出到 `outputDirectory/书名/NN 分册名.pdf`。
    /// 已完成的分册在取消或部分失败时保留。
    public func convertSplit(
        inputURL: URL,
        outputDirectory: URL,
        options: EpubPDFConversionOptions,
        mode: EpubSplitMode,
        maximumConcurrentParts: Int = EpubPDFConverter.defaultMaximumConcurrentParts,
        cancellation: EpubPDFConversionCancellation? = nil,
        progress: (@Sendable (EpubSplitConversionProgress) -> Void)? = nil
    ) throws -> EpubSplitConversionResult {
        guard FileManager.default.fileExists(atPath: inputURL.path) else {
            throw EpubPDFConverterError.inputNotFound
        }
        guard inputURL.pathExtension.lowercased() == "epub" else {
            throw EpubPDFConverterError.invalidInputFormat
        }
        guard isEngineAvailable else {
            throw EpubPDFConverterError.engineNotFound
        }
        progress?(EpubSplitConversionProgress(totalParts: 0, completedParts: 0, percent: 0, runningTitles: []))

        let work = FileManager.default.temporaryDirectory
            .appending(path: "xdl-epub-split-\(UUID().uuidString)", directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: work) }
        let structure = try EpubVolumeSplitter.inspect(epubURL: inputURL)
        let parts = EpubSplitPlanner.plan(spineCount: structure.spineCount, entries: structure.topLevelEntries, mode: mode)
        if cancellation?.isCancelled == true { throw EpubPDFConverterError.cancelled }
        let partEPUBs = try EpubVolumeSplitter.makePartEPUBs(epubURL: inputURL, parts: parts, workDirectory: work)
        if cancellation?.isCancelled == true { throw EpubPDFConverterError.cancelled }

        let bookDirectory = Self.uniqueDirectory(
            outputDirectory.appending(path: inputURL.deletingPathExtension().lastPathComponent, directoryHint: .isDirectory)
        )
        try FileManager.default.createDirectory(at: bookDirectory, withIntermediateDirectories: true)

        let tracker = SplitProgressTracker(parts: parts, report: progress)
        tracker.publish()
        let queue = DispatchQueue(label: "xdl.epub.split", qos: .userInitiated, attributes: .concurrent)
        let slots = DispatchSemaphore(value: max(1, maximumConcurrentParts))
        let group = DispatchGroup()
        for (index, part) in parts.enumerated() {
            slots.wait()
            if cancellation?.isCancelled == true {
                slots.signal()
                break
            }
            let partInput = partEPUBs[index]
            let output = bookDirectory.appending(path: "\(part.fileStem).pdf")
            tracker.start(index)
            group.enter()
            queue.async {
                defer {
                    try? FileManager.default.removeItem(at: partInput)
                    slots.signal()
                    group.leave()
                }
                do {
                    let result = try self.convert(
                        inputURL: partInput,
                        outputURL: output,
                        options: options,
                        replaceExisting: true,
                        cancellation: cancellation,
                        progress: { tracker.update(index, percent: $0.percent) }
                    )
                    tracker.finish(index, result: result)
                } catch EpubPDFConverterError.cancelled {
                    tracker.abandon(index)
                } catch {
                    tracker.fail(index, message: "\(part.title)：\(error.localizedDescription)")
                }
            }
        }
        group.wait()
        let snapshot = tracker.results()
        let wasCancelled = cancellation?.isCancelled == true
        if snapshot.outputs.isEmpty {
            try? FileManager.default.removeItem(at: bookDirectory)
            if wasCancelled { throw EpubPDFConverterError.cancelled }
        }
        return EpubSplitConversionResult(
            outputDirectory: bookDirectory,
            outputs: snapshot.outputs,
            failures: snapshot.failures,
            wasCancelled: wasCancelled
        )
    }

    private static func uniqueDirectory(_ url: URL) -> URL {
        guard FileManager.default.fileExists(atPath: url.path) else { return url }
        let parent = url.deletingLastPathComponent()
        let name = url.lastPathComponent
        for index in 1..<10_000 {
            let candidate = parent.appending(path: "\(name) (\(index))", directoryHint: .isDirectory)
            if !FileManager.default.fileExists(atPath: candidate.path) { return candidate }
        }
        return parent.appending(path: "\(name)-\(UUID().uuidString)", directoryHint: .isDirectory)
    }
}

/// 汇总各分册进度，线程安全。
private final class SplitProgressTracker: @unchecked Sendable {
    private let lock = NSLock()
    private let parts: [EpubSplitPart]
    private let report: (@Sendable (EpubSplitConversionProgress) -> Void)?
    private var percents: [Int]
    private var running = Set<Int>()
    private var done = Set<Int>()
    private var outputs: [Int: EpubPDFConversionResult] = [:]
    private var failures: [Int: String] = [:]

    init(parts: [EpubSplitPart], report: (@Sendable (EpubSplitConversionProgress) -> Void)?) {
        self.parts = parts
        self.report = report
        percents = Array(repeating: 0, count: parts.count)
    }

    func start(_ index: Int) { mutate { running.insert(index) } }
    func update(_ index: Int, percent: Int) { mutate { percents[index] = percent } }
    func finish(_ index: Int, result: EpubPDFConversionResult) {
        mutate { percents[index] = 100; running.remove(index); done.insert(index); outputs[index] = result }
    }
    func fail(_ index: Int, message: String) {
        mutate { percents[index] = 100; running.remove(index); done.insert(index); failures[index] = message }
    }
    func abandon(_ index: Int) { mutate { running.remove(index) } }

    func publish() { mutate {} }

    func results() -> (outputs: [EpubPDFConversionResult], failures: [String]) {
        lock.withLock {
            (outputs.sorted { $0.key < $1.key }.map(\.value), failures.sorted { $0.key < $1.key }.map(\.value))
        }
    }

    private func mutate(_ change: () -> Void) {
        let snapshot = lock.withLock { () -> EpubSplitConversionProgress in
            change()
            let total = max(parts.count, 1)
            let average = Double(percents.reduce(0, +)) / Double(total)
            return EpubSplitConversionProgress(
                totalParts: parts.count,
                completedParts: done.count,
                percent: min(100, 3 + Int(average * 0.97)),
                runningTitles: running.sorted().map { parts[$0].title }
            )
        }
        report?(snapshot)
    }
}
#endif
