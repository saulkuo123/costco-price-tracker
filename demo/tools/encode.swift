// encode <frames dir> <fps> <out.mp4> <quality 0-1> [sound.wav]
// Constant quality: still scenes cost almost nothing, so scrolling text gets the room it needs.
import AVFoundation
import CoreGraphics
import ImageIO

func fail(_ message: String) -> Never { FileHandle.standardError.write((message + "\n").data(using: .utf8)!); exit(1) }
let args = CommandLine.arguments
guard args.count >= 5, let fps = Int32(args[2]), let quality = Double(args[4]) else { fail("usage") }
let folder = URL(fileURLWithPath: args[1]), target = URL(fileURLWithPath: args[3])
let files = try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil).filter { $0.pathExtension == "jpg" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
for (i, f) in files.enumerated() where Int(f.deletingPathExtension().lastPathComponent) != i { fail("frame \(i) is missing") }
guard !files.isEmpty else { fail("no frames") }
try? FileManager.default.removeItem(at: target)

let width = 1080, height = 1920
let writer = try AVAssetWriter(outputURL: target, fileType: .mp4)
writer.shouldOptimizeForNetworkUse = true
let video = AVAssetWriterInput(mediaType: .video, outputSettings: [
  AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height,
  AVVideoColorPropertiesKey: [AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2, AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2, AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2],
  AVVideoCompressionPropertiesKey: [AVVideoQualityKey: quality, AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel, AVVideoMaxKeyFrameIntervalKey: Int(fps) * 5, AVVideoExpectedSourceFrameRateKey: Int(fps), AVVideoAllowFrameReorderingKey: true],
])
video.expectsMediaDataInRealTime = false
let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: video, sourcePixelBufferAttributes: [
  kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA, kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height])
writer.add(video)

var audio: AVAssetWriterInput?, reader: AVAssetReader?, source: AVAssetReaderTrackOutput?
if args.count > 5 {
  let asset = AVURLAsset(url: URL(fileURLWithPath: args[5]))
  guard let track = asset.tracks(withMediaType: .audio).first else { fail("no audio track") }
  let r = try AVAssetReader(asset: asset)
  let o = AVAssetReaderTrackOutput(track: track, outputSettings: [AVFormatIDKey: kAudioFormatLinearPCM, AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false, AVLinearPCMIsBigEndianKey: false, AVLinearPCMIsNonInterleaved: false])
  r.add(o)
  let a = AVAssetWriterInput(mediaType: .audio, outputSettings: [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 48000, AVNumberOfChannelsKey: 2, AVEncoderBitRateKey: 160000])
  a.expectsMediaDataInRealTime = false
  writer.add(a); guard r.startReading() else { fail("audio: \(String(describing: r.error))") }
  (audio, reader, source) = (a, r, o)
}
guard writer.startWriting() else { fail("writer: \(String(describing: writer.error))") }
writer.startSession(atSourceTime: .zero)

// The buffers are tagged 709 like the file, so sRGB values pass through unchanged.
let space = CGColorSpace(name: CGColorSpace.sRGB)!
func buffer(_ url: URL) -> CVPixelBuffer {
  guard let src = CGImageSourceCreateWithURL(url as CFURL, nil), let raw = CGImageSourceCreateImageAtIndex(src, 0, [kCGImageSourceShouldCacheImmediately: true] as CFDictionary),
        raw.width == width, raw.height == height, let image = raw.copy(colorSpace: space) ?? Optional(raw) else { fail("bad frame " + url.lastPathComponent) }
  var out: CVPixelBuffer?
  CVPixelBufferPoolCreatePixelBuffer(nil, adaptor.pixelBufferPool!, &out)
  guard let b = out else { fail("no buffer") }
  CVBufferSetAttachment(b, kCVImageBufferColorPrimariesKey, kCVImageBufferColorPrimaries_ITU_R_709_2, .shouldPropagate)
  CVBufferSetAttachment(b, kCVImageBufferTransferFunctionKey, kCVImageBufferTransferFunction_ITU_R_709_2, .shouldPropagate)
  CVPixelBufferLockBaseAddress(b, [])
  let c = CGContext(data: CVPixelBufferGetBaseAddress(b), width: width, height: height, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(b), space: space, bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!
  c.interpolationQuality = .none; c.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
  CVPixelBufferUnlockBaseAddress(b, [])
  return b
}

let done = DispatchGroup()
done.enter()
var i = 0, videoOver = false
video.requestMediaDataWhenReady(on: DispatchQueue(label: "video")) {
  while !videoOver && video.isReadyForMoreMediaData {
    if i == files.count { videoOver = true; video.markAsFinished(); done.leave(); return }
    autoreleasepool { if !adaptor.append(buffer(files[i]), withPresentationTime: CMTime(value: CMTimeValue(i), timescale: fps)) { fail("frame \(i): \(String(describing: writer.error))") } }
    i += 1
  }
}
if let audio, let source, let reader {
  done.enter(); var audioOver = false
  audio.requestMediaDataWhenReady(on: DispatchQueue(label: "audio")) {
    while !audioOver && audio.isReadyForMoreMediaData {
      if let s = source.copyNextSampleBuffer() { if !audio.append(s) { fail("audio: \(String(describing: writer.error))") } }
      else { if reader.status != .completed { fail("audio read: \(String(describing: reader.error))") }; audioOver = true; audio.markAsFinished(); done.leave(); return }
    }
  }
}
done.wait()
writer.endSession(atSourceTime: CMTime(value: CMTimeValue(files.count), timescale: fps))
let finished = DispatchSemaphore(value: 0); writer.finishWriting { finished.signal() }; finished.wait()
guard writer.status == .completed else { fail("finish: \(String(describing: writer.error))") }
print(target.lastPathComponent, files.count, "frames")
