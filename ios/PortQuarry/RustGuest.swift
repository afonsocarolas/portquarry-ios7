import Foundation

/// A dedicated worker owns the Rust interpreter and feeds it the host's input events.
final class RustGuest {
    private struct Touch {
        let phase: UInt32
        let x: Float
        let y: Float
    }

    private let lock = NSLock()
    private var touches: [Touch] = []
    private var stopping = false
    private let frame: (UnsafeRawPointer, Int, Int) -> Void

    init(frame: @escaping (UnsafeRawPointer, Int, Int) -> Void) {
        self.frame = frame
    }

    func start(firmware: URL, executable: String, finished: @escaping (String?) -> Void) {
        let thread = Thread { [self] in
            let error = run(firmware: firmware, executable: executable)
            DispatchQueue.main.async { finished(error) }
        }
        thread.name = "PortQuarry Rust guest"
        thread.qualityOfService = .userInteractive
        thread.start()
    }

    func touch(_ phase: String, x: Int, y: Int) {
        let code: UInt32
        switch phase {
        case "down": code = 1
        case "move": code = 2
        case "up": code = 6
        case "cancel": code = 8
        default: return
        }
        let touch = Touch(phase: code, x: Float(x), y: Float(y))
        lock.lock()
        if code == 2, touches.last?.phase == code {
            touches[touches.count - 1] = touch
        } else {
            touches.append(touch)
        }
        lock.unlock()
    }

    func stop() {
        lock.lock()
        stopping = true
        lock.unlock()
    }

    private func run(firmware: URL, executable: String) -> String? {
        var error = [CChar](repeating: 0, count: 512)
        guard pq_guest_open(firmware.path, executable, &error, error.count) else {
            return String(cString: error)
        }
        defer { pq_guest_close() }
        let context = Unmanaged.passUnretained(self).toOpaque()
        let draw: pq_frame_handler = { context, pixels, width, height in
            guard let context, let pixels else { return }
            Unmanaged<RustGuest>.fromOpaque(context).takeUnretainedValue().frame(pixels, Int(width), Int(height))
        }
        var firstFrame = true
        while true {
            lock.lock()
            let stop = stopping
            let input = touches
            touches.removeAll(keepingCapacity: true)
            lock.unlock()
            if stop { return nil }
            for touch in input {
                _ = pq_guest_touch(touch.phase, touch.x, touch.y)
            }
            let result = autoreleasepool { pq_guest_render(firstFrame ? 45_000 : 20, draw, context, &error, error.count) }
            if result < 0 { return String(cString: error) }
            if firstFrame && result == 0 { return "Timed out waiting for the first iOS frame" }
            firstFrame = false
            Thread.sleep(forTimeInterval: 0.016)
        }
    }
}
