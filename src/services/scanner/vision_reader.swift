import Foundation
import Vision
import ImageIO

// One base64 JPEG per line on stdin, one response per line. No image files.
func readCard(_ line: String) throws -> [[String]] {
    guard let bytes = Data(base64Encoded: line),
          let source = CGImageSourceCreateWithData(bytes as CFData, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
    else { return [] }
    let w = CGFloat(image.width), h = CGFloat(image.height)
    let span = min(w, h * 0.96)
    let x = (w - span) / 2
    let zones = [
        CGRect(x: x, y: 0, width: span, height: h),
        CGRect(x: x + span * 0.36, y: h * 0.59, width: span * 0.64, height: h * 0.25)
    ]
    return try zones.map { zone in
        guard let patch = image.cropping(to: zone.integral) else { return [] }
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = CommandLine.arguments.contains("--accurate") ? .accurate : .fast
        request.usesLanguageCorrection = false
        request.recognitionLanguages = ["en-US", "de-DE"]
        request.minimumTextHeight = 0.005
        try VNImageRequestHandler(cgImage: patch, options: [:]).perform([request])
        return (request.results ?? []).prefix(48).compactMap { observation in
            observation.topCandidates(1).first?.string
        }
    }
}

while let line = readLine() {
    autoreleasepool {
        let result = (try? readCard(line)) ?? []
        let data = (try? JSONSerialization.data(withJSONObject: result)) ?? Data("[]".utf8)
        FileHandle.standardOutput.write(data + Data([10]))
    }
}
