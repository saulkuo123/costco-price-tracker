// check <file.mp4> <frames dir>: decode every frame, compare it with its source image and with its neighbours
import AVFoundation
import ImageIO
let W = 216, H = 384, a = CommandLine.arguments
let space = CGColorSpace(name: CGColorSpace.sRGB)!, tv = CGColorSpace(name: CGColorSpace.itur_709)!
func small(_ image: CGImage) -> [UInt8] {
  var d = [UInt8](repeating: 0, count: W * H * 4)
  d.withUnsafeMutableBytes { let c = CGContext(data: $0.baseAddress, width: W, height: H, bitsPerComponent: 8, bytesPerRow: W * 4, space: image.colorSpace ?? space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!; c.interpolationQuality = .medium; c.draw(image, in: CGRect(x: 0, y: 0, width: W, height: H)) }
  return d
}
func gap(_ x: [UInt8], _ y: [UInt8]) -> (Double, Int) { var s = 0, bad = 0; for i in stride(from: 0, to: x.count, by: 4) { var m = 0; for k in 0..<3 { let e = abs(Int(x[i + k]) - Int(y[i + k])); s += e; m = max(m, e) }; if m > 24 { bad += 1 } }; return (Double(s) / Double(W * H * 3), bad) }
let asset = AVURLAsset(url: URL(fileURLWithPath: a[1])), track = asset.tracks(withMediaType: .video)[0]
let reader = try AVAssetReader(asset: asset), out = AVAssetReaderTrackOutput(track: track, outputSettings: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]); reader.add(out); reader.startReading()
var decoded: [[UInt8]] = [], times: [Double] = [], worst = (0.0, 0), worstBad = (0, 0), sum = 0.0
while let s = out.copyNextSampleBuffer() { autoreleasepool {
  guard let b = CMSampleBufferGetImageBuffer(s) else { return }
  CVPixelBufferLockBaseAddress(b, .readOnly)
  let c = CGContext(data: CVPixelBufferGetBaseAddress(b), width: CVPixelBufferGetWidth(b), height: CVPixelBufferGetHeight(b), bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(b), space: space, bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!
  let mine = small(c.makeImage()!); CVPixelBufferUnlockBaseAddress(b, .readOnly)
  let i = decoded.count, src = CGImageSourceCreateWithURL(URL(fileURLWithPath: a[2] + String(format: "/%05d.jpg", i)) as CFURL, nil)!, ref = small(CGImageSourceCreateImageAtIndex(src, 0, nil)!)
  let (g, bad) = gap(mine, ref); sum += g; if g > worst.0 { worst = (g, i) }; if bad > worstBad.0 { worstBad = (bad, i) }
  decoded.append(mine); times.append(CMSampleBufferGetPresentationTimeStamp(s).seconds)
} }
let n = decoded.count, steady = zip(times, times.dropFirst()).allSatisfy { abs($1 - $0 - 1 / 30) < 0.001 }
// A stale frame looks like A B A: it differs from both neighbours while they agree with each other.
var glitches: [String] = [], still = 0, longest = (0, 0), run = 0
for i in 1..<n { let d = gap(decoded[i - 1], decoded[i]).0; if d < 0.02 { run += 1; still += 1; if run > longest.0 { longest = (run, i) } } else { run = 0 }
  if i + 1 < n { let next = gap(decoded[i], decoded[i + 1]).0, skip = gap(decoded[i - 1], decoded[i + 1]).0; if d > 0.6 && next > 0.6 && skip < 0.45 * min(d, next) { glitches.append(String(format: "%.2fs(%.1f/%.1f/%.1f)", Double(i) / 30, d, next, skip)) } } }
print(String(format: "%@ frames=%d evenly spaced=%@ | colour error vs source: mean %.2f worst %.2f at %.2fs (of 255) | pixels off by >24 when scaled down: worst %.2f%% at %.2fs | stale frames: %d %@ | longest hold %.1fs ending %.1fs", (a[1] as NSString).lastPathComponent, n, steady ? "yes" : "NO", sum / Double(n), worst.0, Double(worst.1) / 30, Double(worstBad.0) * 100 / Double(W * H), Double(worstBad.1) / 30, glitches.count, glitches.prefix(8).joined(separator: " "), Double(longest.0) / 30, Double(longest.1) / 30))
if !steady || !glitches.isEmpty { exit(1) }
