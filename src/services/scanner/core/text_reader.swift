import Foundation
import ImageIO
import Vision

// One base64 JPEG per line on stdin, one JSON array of lines per line on stdout. No image files.
// A picture that could not be read gives null, never an empty list: that means "nothing printed there".
// Each entry: [text, confidence, [8 corner coordinates in pixels, from top left clockwise], [other readings]]
// With the argument "fast" it uses the simpler recognition, which needs no preparation by macOS.
let simple = CommandLine.arguments.contains("fast")

func readLines(_ line: String) -> [[Any]]? {
    guard let bytes = Data(base64Encoded: line),
          let source = CGImageSourceCreateWithData(bytes as CFData, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
    else { return nil }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = simple ? .fast : .accurate
    request.usesLanguageCorrection = false
    request.recognitionLanguages = ["en-US", "de-DE", "fr-FR", "it-IT", "es-ES", "pt-BR"]
    request.minimumTextHeight = 0.004
    do {
        try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
    } catch {
        FileHandle.standardError.write(Data("text recognition: \(error)\n".utf8))
        return nil
    }
    let w = Double(image.width), h = Double(image.height)
    return (request.results ?? []).prefix(80).compactMap { found in
        let readings = found.topCandidates(3)
        guard let first = readings.first else { return nil }
        let corners = [found.topLeft, found.topRight, found.bottomRight, found.bottomLeft]
            .flatMap { [Double($0.x) * w, (1 - Double($0.y)) * h] }
        return [first.string, Double(first.confidence), corners, readings.dropFirst().map { $0.string }]
    }
}

while let line = readLine() {
    autoreleasepool {
        let data = readLines(line).flatMap { try? JSONSerialization.data(withJSONObject: $0) } ?? Data("null".utf8)
        FileHandle.standardOutput.write(data + Data([10]))
    }
}
