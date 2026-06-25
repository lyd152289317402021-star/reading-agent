// macOS 内置 Vision OCR。用法：swift ocr.swift <image_path>
// 中文识别用 zh-Hans + zh-Hant + en 同时启用。
//
// 设计：把识别出来的文字按"段落"输出到 stdout，错误进 stderr。
// 因为 Vision 把每一块文字按"observation"分开，先按 y 坐标排序再拼。

import Foundation
import Vision
import AppKit
import CoreGraphics

let args = CommandLine.arguments
guard args.count >= 2 else {
    FileHandle.standardError.write("用法：swift ocr.swift <image>\n".data(using: .utf8)!)
    exit(2)
}

let path = args[1]
let url = URL(fileURLWithPath: path)
guard let image = NSImage(contentsOf: url),
      let cgImage = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    FileHandle.standardError.write("无法读取图片：\(path)\n".data(using: .utf8)!)
    exit(3)
}

let request = VNRecognizeTextRequest { req, err in
    if let err = err {
        FileHandle.standardError.write("OCR 失败：\(err.localizedDescription)\n".data(using: .utf8)!)
        exit(4)
    }
    guard let observations = req.results as? [VNRecognizedTextObservation] else {
        exit(0)
    }
    // 按从上到下、从左到右排序
    let sorted = observations.sorted { a, b in
        let ay = a.boundingBox.origin.y
        let by = b.boundingBox.origin.y
        if abs(ay - by) > 0.02 {
            return ay > by  // Vision 坐标系 y 是从下到上
        }
        return a.boundingBox.origin.x < b.boundingBox.origin.x
    }
    var lines: [String] = []
    var lastY: CGFloat = -1
    for obs in sorted {
        guard let top = obs.topCandidates(1).first else { continue }
        let y = obs.boundingBox.origin.y
        if lastY >= 0 && abs(lastY - y) > 0.02 {
            lines.append("")  // 段落分隔
        }
        lines.append(top.string)
        lastY = y
    }
    print(lines.joined(separator: "\n"))
}
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true
// 中文 + 英文
if #available(macOS 13.0, *) {
    request.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]
} else {
    request.recognitionLanguages = ["en-US"]
}

let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
do {
    try handler.perform([request])
} catch {
    FileHandle.standardError.write("Vision handler 异常：\(error.localizedDescription)\n".data(using: .utf8)!)
    exit(5)
}
