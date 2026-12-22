import Foundation
import ImageIO
import Vision

// One base64 JPEG per line on stdin, one JSON array of lines per line on stdout. No image files.
// Each entry: [text, confidence, [8 corner coordinates in pixels, from top left clockwise], [other readings]]
func readLines(_ line: String) -> [[Any]] {
    guard let bytes = Data(base64Encoded: line),
          let source = CGImageSourceCreateWithData(bytes as CFData, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
    else { return [] }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    request.recognitionLanguages = ["en-US", "de-DE", "fr-FR", "it-IT", "es-ES", "pt-BR"]
    request.minimumTextHeight = 0.004
    guard (try? VNImageRequestHandler(cgImage: image, options: [:]).perform([request])) != nil else { return [] }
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
        let data = (try? JSONSerialization.data(withJSONObject: readLines(line))) ?? Data("[]".utf8)
        FileHandle.standardOutput.write(data + Data([10]))
    }
}
