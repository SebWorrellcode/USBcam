import SwiftUI
import AVFoundation
import VideoToolbox
import Network

// Streams 4K H.264 (Annex B) over TCP port 5000. The PC reaches it through USB (usbmuxd).

final class Streamer: NSObject, ObservableObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    @Published var status = "Starting..."
    let session = AVCaptureSession()

    private let queue = DispatchQueue(label: "usbcam.queue")
    private var comp: VTCompressionSession?
    private var listener: NWListener?
    private var conn: NWConnection?
    private let bitrate = 60_000_000
    private let lock = NSLock()
    private var inflight = 0
    private var needKey = true

    func start() {
        AVCaptureDevice.requestAccess(for: .video) { ok in
            guard ok else { self.set("Camera access denied (Settings > UsbCam)"); return }
            self.queue.async { self.setupCamera(); self.startListener() }
        }
    }

    private func set(_ s: String) { DispatchQueue.main.async { self.status = s } }

    // MARK: Camera
    private func setupCamera() {
        session.beginConfiguration()
        session.sessionPreset = .hd4K3840x2160
        guard let dev = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back),
              let input = try? AVCaptureDeviceInput(device: dev), session.canAddInput(input) else {
            set("No camera"); session.commitConfiguration(); return
        }
        session.addInput(input)
        try? dev.lockForConfiguration()
        dev.activeVideoMinFrameDuration = CMTime(value: 1, timescale: 30)
        dev.activeVideoMaxFrameDuration = CMTime(value: 1, timescale: 30)
        dev.unlockForConfiguration()

        let out = AVCaptureVideoDataOutput()
        out.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String:
                                kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange]
        out.alwaysDiscardsLateVideoFrames = true
        out.setSampleBufferDelegate(self, queue: queue)
        if session.canAddOutput(out) { session.addOutput(out) }
        session.commitConfiguration()
        session.startRunning()
    }

    // MARK: Network
    private func startListener() {
        do {
            let l = try NWListener(using: .tcp, on: 5000)
            l.newConnectionHandler = { [weak self] c in
                guard let self = self else { return }
                self.conn?.cancel()
                self.conn = c
                self.lock.lock(); self.inflight = 0; self.lock.unlock()
                self.needKey = true
                c.stateUpdateHandler = { st in
                    switch st {
                    case .ready: self.set("PC connected - streaming")
                    case .failed, .cancelled: self.set("PC disconnected - waiting")
                    default: break
                    }
                }
                c.start(queue: self.queue)
            }
            l.stateUpdateHandler = { [weak self] st in
                if case .ready = st { self?.set("Waiting for PC (plug in USB, run receiver.py)") }
            }
            l.start(queue: queue)
            listener = l
        } catch { set("Listener error: \(error.localizedDescription)") }
    }

    // MARK: Encoding
    private func makeEncoder(w: Int32, h: Int32) {
        var s: VTCompressionSession?
        VTCompressionSessionCreate(allocator: nil, width: w, height: h,
                                   codecType: kCMVideoCodecType_H264,
                                   encoderSpecification: nil, imageBufferAttributes: nil,
                                   compressedDataAllocator: nil, outputCallback: nil,
                                   refcon: nil, compressionSessionOut: &s)
        guard let s = s else { return }
        func p(_ k: CFString, _ v: CFTypeRef) { VTSessionSetProperty(s, key: k, value: v) }
        p(kVTCompressionPropertyKey_RealTime, kCFBooleanTrue)
        p(kVTCompressionPropertyKey_ProfileLevel, kVTProfileLevel_H264_High_AutoLevel)
        p(kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse)
        p(kVTCompressionPropertyKey_AverageBitRate, NSNumber(value: bitrate))
        p(kVTCompressionPropertyKey_DataRateLimits,
          [NSNumber(value: Double(bitrate) * 1.5 / 8), NSNumber(value: 1)] as CFArray)
        p(kVTCompressionPropertyKey_ExpectedFrameRate, NSNumber(value: 30))
        p(kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration, NSNumber(value: 1))
        VTCompressionSessionPrepareToEncodeFrames(s)
        comp = s
        set("Encoding \(w)x\(h) H.264")
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer,
                       from connection: AVCaptureConnection) {
        guard conn != nil, let pix = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        lock.lock(); let busy = inflight > 6; lock.unlock()
        if busy { return }  // drop before encoding so the stream stays decodable
        if comp == nil {
            makeEncoder(w: Int32(CVPixelBufferGetWidth(pix)), h: Int32(CVPixelBufferGetHeight(pix)))
        }
        guard let comp = comp else { return }
        var props: CFDictionary? = nil
        if needKey { props = [kVTEncodeFrameOptionKey_ForceKeyFrame: true] as CFDictionary; needKey = false }
        VTCompressionSessionEncodeFrame(
            comp, imageBuffer: pix,
            presentationTimeStamp: CMSampleBufferGetPresentationTimeStamp(sampleBuffer),
            duration: CMSampleBufferGetDuration(sampleBuffer),
            frameProperties: props, infoFlagsOut: nil
        ) { [weak self] status, _, sbuf in
            if status == noErr, let sbuf = sbuf { self?.send(sbuf) }
        }
    }

    private func send(_ sbuf: CMSampleBuffer) {
        guard let conn = conn else { return }
        let start = Data([0, 0, 0, 1])
        var out = Data()

        let atts = CMSampleBufferGetSampleAttachmentsArray(sbuf, createIfNecessary: false) as? [[CFString: Any]]
        let notSync = atts?.first?[kCMSampleAttachmentKey_NotSync] as? Bool ?? false
        if !notSync, let fmt = CMSampleBufferGetFormatDescription(sbuf) {
            var count = 0
            CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
                fmt, parameterSetIndex: 0, parameterSetPointerOut: nil, parameterSetSizeOut: nil,
                parameterSetCountOut: &count, nalUnitHeaderLengthOut: nil)
            for i in 0..<count {
                var ptr: UnsafePointer<UInt8>?
                var size = 0
                CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
                    fmt, parameterSetIndex: i, parameterSetPointerOut: &ptr, parameterSetSizeOut: &size,
                    parameterSetCountOut: nil, nalUnitHeaderLengthOut: nil)
                if let ptr = ptr { out.append(start); out.append(ptr, count: size) }
            }
        }
        guard let block = CMSampleBufferGetDataBuffer(sbuf) else { return }
        var length = 0
        var base: UnsafeMutablePointer<Int8>?
        CMBlockBufferGetDataPointer(block, atOffset: 0, lengthAtOffsetOut: nil,
                                    totalLengthOut: &length, dataPointerOut: &base)
        guard let base = base else { return }
        var off = 0
        while off + 4 <= length {
            var n: UInt32 = 0
            memcpy(&n, base + off, 4)
            n = CFSwapInt32BigToHost(n)
            out.append(start)
            out.append(Data(bytes: base + off + 4, count: Int(n)))
            off += 4 + Int(n)
        }
        lock.lock(); inflight += 1; lock.unlock()
        conn.send(content: out, completion: .contentProcessed { [weak self] _ in
            self?.lock.lock(); self?.inflight -= 1; self?.lock.unlock()
        })
    }
}

// MARK: UI
final class PreviewView: UIView {
    override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
    var pl: AVCaptureVideoPreviewLayer { layer as! AVCaptureVideoPreviewLayer }
}

struct Preview: UIViewRepresentable {
    let session: AVCaptureSession
    func makeUIView(context: Context) -> PreviewView {
        let v = PreviewView()
        v.pl.session = session
        v.pl.videoGravity = .resizeAspect
        return v
    }
    func updateUIView(_ uiView: PreviewView, context: Context) {}
}

struct StreamView: View {
    @StateObject private var s = Streamer()
    var body: some View {
        ZStack(alignment: .bottom) {
            Color.black.ignoresSafeArea()
            Preview(session: s.session).ignoresSafeArea()
            Text(s.status)
                .font(.footnote).padding(8)
                .background(.black.opacity(0.6)).foregroundColor(.white)
                .cornerRadius(8).padding(.bottom, 20)
        }
        .onAppear {
            UIApplication.shared.isIdleTimerDisabled = true
            s.start()
        }
    }
}

@main
struct UsbCamApp: App {
    var body: some Scene { WindowGroup { StreamView() } }
}
