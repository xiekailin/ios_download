#if os(macOS)
import Foundation
import PlatformAdapters
import Testing

@Test func epubPDFConversionOptionsBuildProfessionalA4Arguments() {
    let input = URL(fileURLWithPath: "/tmp/书.epub")
    let output = URL(fileURLWithPath: "/tmp/书.pdf")

    let arguments = EpubPDFConverter.arguments(
        inputURL: input,
        outputURL: output,
        options: .professionalA4
    )

    #expect(arguments.prefix(2) == [input.path, output.path])
    #expect(arguments.contains(["--paper-size", "a4"]))
    #expect(arguments.contains(["--pdf-page-margin-left", "54"]))
    #expect(arguments.contains(["--pdf-page-margin-right", "54"]))
    #expect(arguments.contains(["--pdf-page-margin-top", "54"]))
    #expect(arguments.contains(["--pdf-page-margin-bottom", "54"]))
    #expect(arguments.contains("--pdf-page-numbers"))
    #expect(arguments.contains("--preserve-cover-aspect-ratio"))
    #expect(arguments.contains("--subset-embedded-fonts"))
    #expect(!arguments.contains("--pdf-default-font-size"))
    #expect(!arguments.contains("--line-height"))
    #expect(!arguments.contains("--filter-css"))
    #expect(!arguments.contains("--pdf-add-toc"))
    #expect(EpubPDFConversionOptions.professionalA4.followOriginalTypography)
}

@Test func epubPDFConversionOptionsClampTypographyAndPassCalibreFlags() {
    let options = EpubPDFConversionOptions(
        followOriginalTypography: false,
        bodyFontSizePoints: 3,
        lineHeightPercent: 999
    )

    #expect(options.bodyFontSizePoints == 11)
    #expect(options.lineHeightPercent == 240)
    #expect(!options.followOriginalTypography)

    let arguments = EpubPDFConverter.arguments(
        inputURL: URL(fileURLWithPath: "/tmp/input.epub"),
        outputURL: URL(fileURLWithPath: "/tmp/output.pdf"),
        options: options
    )

    #expect(arguments.contains(["--pdf-default-font-size", "11"]))
    #expect(arguments.contains(["--line-height", "26"]))
    #expect(arguments.contains(["--filter-css", "font-size,line-height"]))
    #expect(!arguments.contains("--base-font-size"))
}

@Test func epubPDFTypographyClampsPreviewPageNumber() {
    #expect(EpubPDFTypography.clampedPageNumber(0, pageCount: 12) == 1)
    #expect(EpubPDFTypography.clampedPageNumber(1, pageCount: 12) == 1)
    #expect(EpubPDFTypography.clampedPageNumber(12, pageCount: 12) == 12)
    #expect(EpubPDFTypography.clampedPageNumber(99, pageCount: 12) == 12)
    #expect(EpubPDFTypography.clampedPageNumber(5, pageCount: 0) == 1)
}

@Test func epubPDFTypographyMapsLineHeightForPreviewAndPageEstimate() {
    #expect(EpubPDFTypography.lineBoxPoints(fontSizePoints: 13, lineHeightPercent: 150) == 19.5)
    #expect(EpubPDFTypography.swiftUILineSpacing(fontSizePoints: 13, lineHeightPercent: 150) >= 0)
    #expect(
        EpubPDFTypography.swiftUILineSpacing(fontSizePoints: 13, lineHeightPercent: 240)
            > EpubPDFTypography.swiftUILineSpacing(fontSizePoints: 13, lineHeightPercent: 120)
    )
    #expect(EpubPDFTypography.lineHeightPreset(for: 150)?.title == "舒适")
    #expect(EpubPDFTypography.lineHeightPreset(for: 160) == nil)

    let compact = EpubPDFConversionOptions(paperSize: .a4, bodyFontSizePoints: 13, lineHeightPercent: 120)
    let loose = EpubPDFConversionOptions(paperSize: .a4, bodyFontSizePoints: 13, lineHeightPercent: 240)
    #expect(EpubPDFTypography.estimatedBodyLinesPerPage(options: compact) > EpubPDFTypography.estimatedBodyLinesPerPage(options: loose))
    #expect(EpubPDFTypography.estimatedBodyLinesPerPage(options: compact) > 20)
}

@Test func epubPDFConversionOptionsCanAddPrintableTableOfContents() {
    var options = EpubPDFConversionOptions.professionalA4
    options.addPrintableTableOfContents = true

    let arguments = EpubPDFConverter.arguments(
        inputURL: URL(fileURLWithPath: "/tmp/input.epub"),
        outputURL: URL(fileURLWithPath: "/tmp/output.pdf"),
        options: options
    )

    #expect(arguments.contains("--pdf-add-toc"))
    #expect(arguments.contains(["--toc-title", "目录"]))
}

@Test func epubPDFConversionOptionsCanDisableOptionalProcessingAndUseA5() {
    let options = EpubPDFConversionOptions(
        paperSize: .a5,
        marginPoints: -10,
        addPageNumbers: false,
        addPrintableTableOfContents: false,
        preserveCoverAspectRatio: false,
        subsetEmbeddedFonts: false
    )

    let arguments = EpubPDFConverter.arguments(
        inputURL: URL(fileURLWithPath: "/tmp/input.epub"),
        outputURL: URL(fileURLWithPath: "/tmp/output.pdf"),
        options: options
    )

    #expect(arguments.contains(["--paper-size", "a5"]))
    #expect(arguments.contains(["--pdf-page-margin-left", "0"]))
    #expect(!arguments.contains("--pdf-page-numbers"))
    #expect(!arguments.contains("--preserve-cover-aspect-ratio"))
    #expect(!arguments.contains("--subset-embedded-fonts"))
    #expect(!arguments.contains("--no-images"))
    #expect(EpubPDFConversionOptions.PaperSize.a4.title == "A4 打印")
    #expect(EpubPDFConversionOptions.PaperSize.a5.title == "A5 阅读")
}

@Test func epubPDFConverterBuildsKnownAndPATHCandidates() {
    let candidates = EpubPDFConverter.defaultExecutableCandidates(
        environment: ["PATH": "/custom/bin:/another/bin"]
    )

    #expect(candidates.first?.path == "/Applications/calibre.app/Contents/MacOS/ebook-convert")
    #expect(candidates.contains(URL(fileURLWithPath: "/custom/bin/ebook-convert")))
    #expect(candidates.contains(URL(fileURLWithPath: "/another/bin/ebook-convert")))
}

@Test func epubPDFConverterPrefersExplicitExecutable() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let explicit = root.appending(path: "custom-ebook-convert")
    let fallback = root.appending(path: "ebook-convert")
    try makeExecutable(at: explicit)
    try makeExecutable(at: fallback)

    let converter = EpubPDFConverter(
        executablePath: explicit.path,
        executableCandidates: [fallback]
    )

    #expect(converter.executableURL == explicit)
}

@Test func epubPDFConverterFindsFirstExecutableCandidate() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let missing = root.appending(path: "missing")
    let available = root.appending(path: "ebook-convert")
    try makeExecutable(at: available)

    let converter = EpubPDFConverter(executableCandidates: [missing, available])

    #expect(converter.executableURL == available)
}

@Test func epubPDFConverterSuggestsNonDestructiveOutputName() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let input = root.appending(path: "等一切风平浪静.epub")
    let existing = root.appending(path: "等一切风平浪静.pdf")
    try Data().write(to: input)
    try Data("%PDF-existing".utf8).write(to: existing)
    let converter = EpubPDFConverter(executableCandidates: [])

    let suggested = converter.suggestedOutputURL(for: input, in: root)

    #expect(suggested.lastPathComponent == "等一切风平浪静 (1).pdf")
}

@Test func epubPDFConverterRejectsNonEPUBInputBeforeRunning() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    let input = root.appending(path: "book.txt")
    try makeExecutable(at: executable)
    try Data("not an epub".utf8).write(to: input)
    let converter = EpubPDFConverter(executableCandidates: [executable])

    #expect(throws: EpubPDFConverterError.invalidInputFormat) {
        try converter.convert(inputURL: input, outputURL: root.appending(path: "book.pdf"))
    }
}

@Test func epubPDFConverterReportsMissingEngine() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let input = root.appending(path: "book.epub")
    try Data("epub".utf8).write(to: input)
    let converter = EpubPDFConverter(executableCandidates: [])

    #expect(throws: EpubPDFConverterError.engineNotFound) {
        try converter.convert(inputURL: input, outputURL: root.appending(path: "book.pdf"))
    }
}

@Test func epubPDFConverterReportsMissingInputBeforeEngineLookup() {
    let converter = EpubPDFConverter(executableCandidates: [])

    #expect(!converter.isEngineAvailable)
    #expect(throws: EpubPDFConverterError.inputNotFound) {
        try converter.convert(
            inputURL: URL(fileURLWithPath: "/definitely/missing/book.epub"),
            outputURL: URL(fileURLWithPath: "/tmp/book.pdf")
        )
    }
}

@Test func epubPDFConverterDoesNotOverwriteExistingPDF() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    let input = root.appending(path: "book.epub")
    let output = root.appending(path: "book.pdf")
    try makeExecutable(at: executable)
    try Data("epub".utf8).write(to: input)
    try Data("%PDF-existing".utf8).write(to: output)
    let converter = EpubPDFConverter(executableCandidates: [executable])

    #expect(throws: EpubPDFConverterError.outputAlreadyExists) {
        try converter.convert(inputURL: input, outputURL: output)
    }
    #expect(try Data(contentsOf: output) == Data("%PDF-existing".utf8))
}

@Test func epubPDFConverterReportsExecutableLaunchFailure() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    let input = root.appending(path: "book.epub")
    let output = root.appending(path: "book.pdf")
    try makeExecutable(at: executable)
    try Data("epub".utf8).write(to: input)
    let converter = EpubPDFConverter(executableCandidates: [executable])
    try FileManager.default.removeItem(at: executable)

    do {
        _ = try converter.convert(inputURL: input, outputURL: output)
        Issue.record("Expected launch to fail")
    } catch let error as EpubPDFConverterError {
        guard case .launchFailed = error else {
            Issue.record("Unexpected error: \(error)")
            return
        }
        #expect(error.localizedDescription.contains("无法启动 Calibre"))
    }
}

@Test func epubPDFConverterConvertsWithExecutableAndValidatesPDF() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    try makeExecutable(
        at: executable,
        contents: "#!/bin/sh\nprintf '%%PDF-1.7\\nconverted' > \"$2\"\necho 'Conversion complete'\n"
    )
    let input = root.appending(path: "book.epub")
    let output = root.appending(path: "book.pdf")
    try Data("epub".utf8).write(to: input)
    let converter = EpubPDFConverter(executableCandidates: [executable])

    let result = try converter.convert(inputURL: input, outputURL: output)

    #expect(result.outputURL == output)
    #expect(result.fileSize > 8)
    #expect(result.log.contains("Conversion complete"))
}

@Test func epubPDFConverterRemovesPartialOutputAfterFailure() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    try makeExecutable(
        at: executable,
        contents: "#!/bin/sh\nprintf 'partial' > \"$2\"\necho 'bad epub' >&2\nexit 2\n"
    )
    let input = root.appending(path: "book.epub")
    let output = root.appending(path: "book.pdf")
    try Data("epub".utf8).write(to: input)
    let converter = EpubPDFConverter(executableCandidates: [executable])

    do {
        _ = try converter.convert(inputURL: input, outputURL: output)
        Issue.record("Expected conversion to fail")
    } catch let error as EpubPDFConverterError {
        guard case let .conversionFailed(exitCode, log) = error else {
            Issue.record("Unexpected error: \(error)")
            return
        }
        #expect(exitCode == 2)
        #expect(log.contains("bad epub"))
    }
    #expect(!FileManager.default.fileExists(atPath: output.path))
}

@Test func epubPDFConverterRejectsInvalidPDFOutput() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    try makeExecutable(at: executable, contents: "#!/bin/sh\nprintf 'not-pdf' > \"$2\"\n")
    let input = root.appending(path: "book.epub")
    let output = root.appending(path: "book.pdf")
    try Data("epub".utf8).write(to: input)
    let converter = EpubPDFConverter(executableCandidates: [executable])

    #expect(throws: EpubPDFConverterError.invalidPDFOutput) {
        try converter.convert(inputURL: input, outputURL: output)
    }
    #expect(!FileManager.default.fileExists(atPath: output.path))
}

@Test func epubPDFConverterCreatesOutputDirectoryAndBoundsLargeLogs() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    try makeExecutable(
        at: executable,
        contents: "#!/bin/sh\nhead -c 20000 /dev/zero | tr '\\0' 'x'\nprintf '%%PDF-1.7\\nconverted' > \"$2\"\n"
    )
    let input = root.appending(path: "book.epub")
    let output = root.appending(path: "nested/output/book.pdf")
    try Data("epub".utf8).write(to: input)
    let converter = EpubPDFConverter(executableCandidates: [executable])

    let result = try converter.convert(inputURL: input, outputURL: output)

    #expect(result.log.count == 16_000)
    #expect(FileManager.default.fileExists(atPath: output.path))
}

@Test func epubPDFConversionProgressParsesCalibreStageLines() {
    let first = EpubPDFConversionProgress.parse(line: "1% 將輸入轉換為HTML格式...", previous: nil)
    #expect(first == EpubPDFConversionProgress(percent: 1))

    let rendering = EpubPDFConversionProgress.parse(
        line: "Rendering 2577 HTML files",
        previous: EpubPDFConversionProgress(percent: 70)
    )
    #expect(rendering == EpubPDFConversionProgress(percent: 70, renderingFileCount: 2577))
    #expect(rendering?.stageTitle.contains("2577") == true)

    let later = EpubPDFConversionProgress.parse(line: "90% 将所有HTML渲染为PDF", previous: rendering)
    #expect(later?.percent == 90)
    #expect(later?.renderingFileCount == 2577)

    #expect(EpubPDFConversionProgress.parse(line: "Parsing all content...", previous: nil) == nil)
    #expect(EpubPDFConversionProgress.parse(line: "[37472:259:1119/164042.836636:ERROR:service_utils.cc(339)]", previous: nil) == nil)
    #expect(EpubPDFConversionProgress.parse(line: "1234% bogus", previous: nil) == nil)
    #expect(EpubPDFConversionProgress(percent: 150).percent == 100)
}

@Test func epubPDFConverterReportsProgressWhileConverting() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    try makeExecutable(
        at: executable,
        contents: """
        #!/bin/sh
        echo '1% reading'
        echo 'Parsing all content...'
        echo '67% pdf output'
        echo 'Rendering 12 HTML files'
        echo '90% rendered'
        printf '%%PDF-1.7\\nconverted' > "$2"
        printf '%s' '100% done'
        """
    )
    let input = root.appending(path: "book.epub")
    let output = root.appending(path: "book.pdf")
    try Data("epub".utf8).write(to: input)
    let converter = EpubPDFConverter(executableCandidates: [executable])
    let recorder = ProgressRecorder()

    _ = try converter.convert(inputURL: input, outputURL: output, progress: { recorder.append($0) })

    #expect(recorder.values.map(\.percent) == [1, 67, 67, 90, 100])
    #expect(recorder.values.last?.renderingFileCount == 12)
}

@Test func epubPDFConverterCancellationStopsProcessAndRemovesPartialOutput() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    try makeExecutable(
        at: executable,
        contents: "#!/bin/sh\nprintf 'partial' > \"$2\"\necho '1% reading'\nexec sleep 30\n"
    )
    let input = root.appending(path: "book.epub")
    let output = root.appending(path: "book.pdf")
    try Data("epub".utf8).write(to: input)
    let converter = EpubPDFConverter(executableCandidates: [executable])
    let cancellation = EpubPDFConversionCancellation()
    let started = Date()

    #expect(throws: EpubPDFConverterError.cancelled) {
        try converter.convert(
            inputURL: input,
            outputURL: output,
            cancellation: cancellation,
            progress: { _ in cancellation.cancel() }
        )
    }
    #expect(Date().timeIntervalSince(started) < 10)
    #expect(!FileManager.default.fileExists(atPath: output.path))
}

@Test func epubPDFConverterSkipsLaunchWhenAlreadyCancelled() throws {
    let root = try makeTemporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let executable = root.appending(path: "ebook-convert")
    let marker = root.appending(path: "launched")
    try makeExecutable(at: executable, contents: "#!/bin/sh\ntouch \"\(marker.path)\"\n")
    let input = root.appending(path: "book.epub")
    try Data("epub".utf8).write(to: input)
    let cancellation = EpubPDFConversionCancellation()
    cancellation.cancel()

    #expect(throws: EpubPDFConverterError.cancelled) {
        try EpubPDFConverter(executableCandidates: [executable]).convert(
            inputURL: input,
            outputURL: root.appending(path: "book.pdf"),
            cancellation: cancellation
        )
    }
    #expect(!FileManager.default.fileExists(atPath: marker.path))
}

private final class ProgressRecorder: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: [EpubPDFConversionProgress] = []

    func append(_ value: EpubPDFConversionProgress) {
        lock.withLock { storage.append(value) }
    }

    var values: [EpubPDFConversionProgress] { lock.withLock { storage } }
}

@Test func epubPDFConverterErrorsProvideActionableChineseMessages() {
    let errors: [EpubPDFConverterError] = [
        .inputNotFound,
        .invalidInputFormat,
        .outputAlreadyExists,
        .engineNotFound,
        .launchFailed("boom"),
        .conversionFailed(exitCode: 1, log: "first line\nlast line"),
        .conversionFailed(exitCode: 1, log: ""),
        .invalidPDFOutput,
    ]

    for error in errors {
        #expect(!error.localizedDescription.isEmpty)
    }
    #expect(errors[5].localizedDescription.contains("last line"))
}

private func makeTemporaryDirectory() throws -> URL {
    let url = FileManager.default.temporaryDirectory
        .appending(path: "xdl-epub-pdf-\(UUID().uuidString)", directoryHint: .isDirectory)
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

private func makeExecutable(at url: URL, contents: String = "#!/bin/sh\nexit 0\n") throws {
    try contents.write(to: url, atomically: true, encoding: .utf8)
    try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
}

private extension Array where Element == String {
    func contains(_ pair: [String]) -> Bool {
        guard pair.count == 2, count >= 2 else { return false }
        return indices.dropLast().contains { self[$0] == pair[0] && self[index(after: $0)] == pair[1] }
    }
}
#endif
