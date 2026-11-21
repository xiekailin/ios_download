#if os(macOS)
import AppKit
import Foundation

public enum EpubPDFTypography {
    public static let minimumBodyFontSizePoints = 11
    public static let maximumBodyFontSizePoints = 18
    public static let defaultBodyFontSizePoints = 13
    public static let minimumLineHeightPercent = 120
    public static let maximumLineHeightPercent = 240
    public static let defaultLineHeightPercent = 150

    public struct LineHeightPreset: Equatable, Sendable {
        public let percent: Int
        public let title: String
    }

    public static let lineHeightPresets = [
        LineHeightPreset(percent: 120, title: "紧凑"),
        LineHeightPreset(percent: 150, title: "舒适"),
        LineHeightPreset(percent: 180, title: "宽松"),
        LineHeightPreset(percent: 240, title: "双倍"),
    ]

    public static func lineHeightPreset(for percent: Int) -> LineHeightPreset? {
        lineHeightPresets.first { $0.percent == percent }
    }

    public static func clampedBodyFontSizePoints(_ value: Int) -> Int {
        min(maximumBodyFontSizePoints, max(minimumBodyFontSizePoints, value))
    }

    public static func clampedLineHeightPercent(_ value: Int) -> Int {
        min(maximumLineHeightPercent, max(minimumLineHeightPercent, value))
    }

    public static func lineBoxPoints(fontSizePoints: Int, lineHeightPercent: Int) -> Double {
        Double(clampedBodyFontSizePoints(fontSizePoints)) * Double(clampedLineHeightPercent(lineHeightPercent)) / 100
    }

    public static func lineHeightPoints(fontSizePoints: Int, lineHeightPercent: Int) -> Int {
        max(1, Int(lineBoxPoints(fontSizePoints: fontSizePoints, lineHeightPercent: lineHeightPercent).rounded()))
    }

    public static func swiftUILineSpacing(fontSizePoints: Int, lineHeightPercent: Int) -> CGFloat {
        let fontSize = CGFloat(clampedBodyFontSizePoints(fontSizePoints))
        let lineBox = CGFloat(lineBoxPoints(fontSizePoints: fontSizePoints, lineHeightPercent: lineHeightPercent))
        let intrinsic = NSLayoutManager().defaultLineHeight(for: NSFont.systemFont(ofSize: fontSize))
        return max(0, lineBox - intrinsic)
    }

    public static func estimatedBodyLinesPerPage(options: EpubPDFConversionOptions) -> Int {
        let pageHeight: Double = options.paperSize == .a4 ? 842 : 595
        let contentHeight = max(1, pageHeight - Double(max(0, options.marginPoints)) * 2)
        let lineBox = max(lineBoxPoints(fontSizePoints: options.bodyFontSizePoints, lineHeightPercent: options.lineHeightPercent), 1)
        return max(1, Int(contentHeight / lineBox))
    }

    public static func clampedPageNumber(_ requested: Int, pageCount: Int) -> Int {
        guard pageCount > 0 else { return 1 }
        return min(pageCount, max(1, requested))
    }
}

public struct EpubPDFConversionOptions: Equatable, Sendable {
    public enum PaperSize: String, CaseIterable, Identifiable, Sendable {
        case a4
        case a5

        public var id: String { rawValue }

        public var title: String {
            switch self {
            case .a4: "A4 打印"
            case .a5: "A5 阅读"
            }
        }
    }

    public var paperSize: PaperSize
    public var marginPoints: Int
    public var addPageNumbers: Bool
    public var addPrintableTableOfContents: Bool
    public var preserveCoverAspectRatio: Bool
    public var subsetEmbeddedFonts: Bool
    public var followOriginalTypography: Bool
    public var bodyFontSizePoints: Int
    public var lineHeightPercent: Int

    public init(
        paperSize: PaperSize = .a4,
        marginPoints: Int = 54,
        addPageNumbers: Bool = true,
        addPrintableTableOfContents: Bool = false,
        preserveCoverAspectRatio: Bool = true,
        subsetEmbeddedFonts: Bool = true,
        followOriginalTypography: Bool = true,
        bodyFontSizePoints: Int = EpubPDFTypography.defaultBodyFontSizePoints,
        lineHeightPercent: Int = EpubPDFTypography.defaultLineHeightPercent
    ) {
        self.paperSize = paperSize
        self.marginPoints = marginPoints
        self.addPageNumbers = addPageNumbers
        self.addPrintableTableOfContents = addPrintableTableOfContents
        self.preserveCoverAspectRatio = preserveCoverAspectRatio
        self.subsetEmbeddedFonts = subsetEmbeddedFonts
        self.followOriginalTypography = followOriginalTypography
        self.bodyFontSizePoints = EpubPDFTypography.clampedBodyFontSizePoints(bodyFontSizePoints)
        self.lineHeightPercent = EpubPDFTypography.clampedLineHeightPercent(lineHeightPercent)
    }

    public static let professionalA4 = EpubPDFConversionOptions()
}

public struct EpubPDFConversionResult: Equatable, Sendable {
    public let outputURL: URL
    public let fileSize: Int
    public let log: String

    public init(outputURL: URL, fileSize: Int, log: String) {
        self.outputURL = outputURL
        self.fileSize = fileSize
        self.log = log
    }
}

/// Calibre 转换进度。Calibre 在 stdout 输出形如 `67% 執行 PDF Output 外掛` 的阶段行，
/// 原文语言随系统区域混杂（简繁/英文），因此界面用按百分比区间归纳的中文阶段说明。
public struct EpubPDFConversionProgress: Equatable, Sendable {
    public let percent: Int
    /// 渲染阶段 Calibre 会报告待渲染的 HTML 文件数，大书这一段最耗时。
    public let renderingFileCount: Int?

    public init(percent: Int, renderingFileCount: Int? = nil) {
        self.percent = min(100, max(0, percent))
        self.renderingFileCount = renderingFileCount
    }

    public var stageTitle: String {
        switch percent {
        case ..<34: "正在读取电子书"
        case ..<67: "正在整理排版"
        case ..<90:
            if let renderingFileCount {
                "正在把 \(renderingFileCount) 个章节文件渲染成 PDF 页面（大书最耗时）"
            } else {
                "正在排版 PDF 页面"
            }
        case ..<100: "正在写入目录链接和字体"
        default: "即将完成"
        }
    }

    /// 解析一行 Calibre 输出，结合上一次进度得到新进度；与进度无关的行返回 nil。
    public static func parse(line: String, previous: EpubPDFConversionProgress?) -> EpubPDFConversionProgress? {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        let digits = trimmed.prefix(while: \.isASCIIDigit)
        if !digits.isEmpty, digits.count <= 3,
           trimmed.dropFirst(digits.count).first == "%",
           let value = Int(digits) {
            return EpubPDFConversionProgress(percent: value, renderingFileCount: previous?.renderingFileCount)
        }
        // 例：Rendering 2577 HTML files
        let parts = trimmed.split(separator: " ")
        if parts.count == 4, parts[0] == "Rendering", parts[2] == "HTML", parts[3] == "files",
           let count = Int(parts[1]) {
            return EpubPDFConversionProgress(percent: previous?.percent ?? 70, renderingFileCount: count)
        }
        return nil
    }
}

/// 取消正在进行的转换：终止所有登记的 Calibre 进程并清理半成品输出。可跨线程调用，
/// 分册并行转换时多个进程共用同一个取消对象。
public final class EpubPDFConversionCancellation: @unchecked Sendable {
    private let lock = NSLock()
    private var cancelled = false
    private var processes: [ObjectIdentifier: Process] = [:]

    public init() {}

    public var isCancelled: Bool { lock.withLock { cancelled } }

    public func cancel() {
        let running = lock.withLock { () -> [Process] in
            cancelled = true
            return Array(processes.values)
        }
        for process in running where process.isRunning {
            process.terminate()
        }
    }

    /// 进程启动后登记；若此前已取消，返回 false 让调用方立刻终止进程。
    func attach(_ process: Process) -> Bool {
        lock.withLock {
            guard !cancelled else { return false }
            processes[ObjectIdentifier(process)] = process
            return true
        }
    }

    func detach(_ process: Process) {
        _ = lock.withLock { processes.removeValue(forKey: ObjectIdentifier(process)) }
    }
}

private extension Character {
    var isASCIIDigit: Bool { isASCII && isNumber }
}

public enum EpubPDFConverterError: Error, Equatable, LocalizedError, Sendable {
    case cancelled
    case inputNotFound
    case invalidInputFormat
    case outputAlreadyExists
    case engineNotFound
    case launchFailed(String)
    case conversionFailed(exitCode: Int32, log: String)
    case invalidPDFOutput

    public var errorDescription: String? {
        switch self {
        case .cancelled:
            "已取消转换。"
        case .inputNotFound:
            "找不到所选 EPUB 文件。"
        case .invalidInputFormat:
            "请选择 .epub 格式的电子书。"
        case .outputAlreadyExists:
            "目标 PDF 已存在，请更换文件名或目录。"
        case .engineNotFound:
            "未找到 Calibre 转换引擎。请先安装 Calibre，再重新打开此工具。"
        case let .launchFailed(message):
            "无法启动 Calibre：\(message)"
        case let .conversionFailed(_, log):
            log.isEmpty ? "EPUB 转换失败。" : "EPUB 转换失败：\(Self.lastUsefulLine(in: log))"
        case .invalidPDFOutput:
            "转换程序未生成有效的 PDF 文件。"
        }
    }

    private static func lastUsefulLine(in log: String) -> String {
        log.split(whereSeparator: \.isNewline).last.map(String.init) ?? log
    }
}

public struct EpubPDFConverter: Sendable {
    public let executableURL: URL?

    public init(
        executablePath: String? = ProcessInfo.processInfo.environment["XDL_EBOOK_CONVERT"],
        executableCandidates: [URL] = EpubPDFConverter.defaultExecutableCandidates()
    ) {
        let candidates = executablePath.map { [URL(fileURLWithPath: $0)] + executableCandidates } ?? executableCandidates
        executableURL = candidates.first(where: Self.isExecutable)
    }

    public var isEngineAvailable: Bool { executableURL != nil }

    public func suggestedOutputURL(for inputURL: URL, in outputDirectory: URL) -> URL {
        let stem = inputURL.deletingPathExtension().lastPathComponent
        for index in 0..<10_000 {
            let suffix = index == 0 ? "" : " (\(index))"
            let candidate = outputDirectory.appending(path: "\(stem)\(suffix).pdf")
            if !FileManager.default.fileExists(atPath: candidate.path) {
                return candidate
            }
        }
        return outputDirectory.appending(path: "\(stem)-\(UUID().uuidString).pdf")
    }

    public func convert(
        inputURL: URL,
        outputURL: URL,
        options: EpubPDFConversionOptions = .professionalA4,
        replaceExisting: Bool = false,
        cancellation: EpubPDFConversionCancellation? = nil,
        progress: (@Sendable (EpubPDFConversionProgress) -> Void)? = nil
    ) throws -> EpubPDFConversionResult {
        if cancellation?.isCancelled == true {
            throw EpubPDFConverterError.cancelled
        }
        guard FileManager.default.fileExists(atPath: inputURL.path) else {
            throw EpubPDFConverterError.inputNotFound
        }
        guard inputURL.pathExtension.lowercased() == "epub" else {
            throw EpubPDFConverterError.invalidInputFormat
        }
        if FileManager.default.fileExists(atPath: outputURL.path) {
            if replaceExisting {
                try FileManager.default.removeItem(at: outputURL)
            } else {
                throw EpubPDFConverterError.outputAlreadyExists
            }
        }
        guard let executableURL else {
            throw EpubPDFConverterError.engineNotFound
        }

        try FileManager.default.createDirectory(
            at: outputURL.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        let pipe = Pipe()
        let process = Process()
        process.executableURL = executableURL
        process.arguments = Self.arguments(inputURL: inputURL, outputURL: outputURL, options: options)
        process.standardOutput = pipe
        process.standardError = pipe

        do {
            try process.run()
        } catch {
            throw EpubPDFConverterError.launchFailed(error.localizedDescription)
        }

        if let cancellation, !cancellation.attach(process) {
            process.terminate()
        }
        defer { cancellation?.detach(process) }

        // 逐块读取输出：既能实时上报进度，也避免管道写满导致子进程阻塞。
        let logData = Self.readOutput(from: pipe.fileHandleForReading, progress: progress)
        process.waitUntilExit()
        let log = Self.boundedLog(String(decoding: logData, as: UTF8.self))
        if cancellation?.isCancelled == true {
            try? FileManager.default.removeItem(at: outputURL)
            throw EpubPDFConverterError.cancelled
        }
        guard process.terminationStatus == 0 else {
            try? FileManager.default.removeItem(at: outputURL)
            throw EpubPDFConverterError.conversionFailed(exitCode: process.terminationStatus, log: log)
        }
        guard Self.isValidPDF(at: outputURL) else {
            try? FileManager.default.removeItem(at: outputURL)
            throw EpubPDFConverterError.invalidPDFOutput
        }
        let fileSize = (try? outputURL.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        return EpubPDFConversionResult(outputURL: outputURL, fileSize: fileSize, log: log)
    }

    public static func arguments(
        inputURL: URL,
        outputURL: URL,
        options: EpubPDFConversionOptions
    ) -> [String] {
        let margin = String(max(0, options.marginPoints))
        var arguments = [
            inputURL.path,
            outputURL.path,
            "--paper-size", options.paperSize.rawValue,
            "--pdf-page-margin-left", margin,
            "--pdf-page-margin-right", margin,
            "--pdf-page-margin-top", margin,
            "--pdf-page-margin-bottom", margin,
        ]
        if options.addPageNumbers {
            arguments.append("--pdf-page-numbers")
        }
        if options.addPrintableTableOfContents {
            arguments.append(contentsOf: ["--pdf-add-toc", "--toc-title", "目录"])
        }
        if options.preserveCoverAspectRatio {
            arguments.append("--preserve-cover-aspect-ratio")
        }
        if options.subsetEmbeddedFonts {
            arguments.append("--subset-embedded-fonts")
        }
        if !options.followOriginalTypography {
            arguments.append(contentsOf: [
                "--pdf-default-font-size", String(options.bodyFontSizePoints),
                "--line-height", String(
                    EpubPDFTypography.lineHeightPoints(
                        fontSizePoints: options.bodyFontSizePoints,
                        lineHeightPercent: options.lineHeightPercent
                    )
                ),
                "--filter-css", "font-size,line-height",
            ])
        }
        return arguments
    }

    public static func defaultExecutableCandidates(
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> [URL] {
        var candidates = [
            URL(fileURLWithPath: "/Applications/calibre.app/Contents/MacOS/ebook-convert"),
            FileManager.default.homeDirectoryForCurrentUser
                .appending(path: "Applications/calibre.app/Contents/MacOS/ebook-convert"),
            URL(fileURLWithPath: "/opt/homebrew/bin/ebook-convert"),
            URL(fileURLWithPath: "/usr/local/bin/ebook-convert"),
        ]
        let pathCandidates = (environment["PATH"] ?? "")
            .split(separator: ":")
            .map { URL(fileURLWithPath: String($0)).appending(path: "ebook-convert") }
        candidates.append(contentsOf: pathCandidates)
        return candidates
    }

    private static func isExecutable(_ url: URL) -> Bool {
        FileManager.default.isExecutableFile(atPath: url.path)
    }

    private static func isValidPDF(at url: URL) -> Bool {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return false }
        defer { try? handle.close() }
        return (try? handle.read(upToCount: 5)) == Data("%PDF-".utf8)
    }

    private static func readOutput(
        from handle: FileHandle,
        progress: (@Sendable (EpubPDFConversionProgress) -> Void)?
    ) -> Data {
        var log = Data()
        var pending = Data()
        var current: EpubPDFConversionProgress?
        // 日志只保留尾部，防止超大输出占满内存；最终仍由 boundedLog 按字符截断。
        let retainedBytes = 256_000
        while true {
            let chunk = handle.availableData
            if chunk.isEmpty { break }
            log.append(chunk)
            if log.count > retainedBytes * 2 {
                log = log.suffix(retainedBytes)
            }
            guard let progress else { continue }
            pending.append(chunk)
            while let index = pending.firstIndex(where: { $0 == UInt8(ascii: "\n") || $0 == UInt8(ascii: "\r") }) {
                let line = String(decoding: pending[pending.startIndex..<index], as: UTF8.self)
                pending = Data(pending[pending.index(after: index)...])
                if let next = EpubPDFConversionProgress.parse(line: line, previous: current), next != current {
                    current = next
                    progress(next)
                }
            }
        }
        if let progress, !pending.isEmpty,
           let next = EpubPDFConversionProgress.parse(line: String(decoding: pending, as: UTF8.self), previous: current),
           next != current {
            progress(next)
        }
        return log
    }

    private static func boundedLog(_ log: String) -> String {
        let limit = 16_000
        guard log.count > limit else { return log }
        return String(log.suffix(limit))
    }
}
#endif
