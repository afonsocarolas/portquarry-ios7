import Foundation

/// A dedicated worker owns the Rust interpreter and feeds it the host's input events.
final class RustGuest {
    enum Source {
        case home([URL], network: Bool)
        case executable(String, network: Bool)
        case systemApp(String, network: Bool, url: String?)
        case application(URL, network: Bool, autoplay: Bool, continuous: Bool)
    }

    private struct Touch {
        let phase: UInt32
        let x: Float
        let y: Float
        let time: TimeInterval
    }

    private let lock = NSLock()
    private var touches: [Touch] = []
    private var stopping = false
    private var returningHome = false
    private var active = true
    private let sound: Bool
    private var liveCameraFrames = 0
    private let frame: (UnsafeRawPointer, Int, Int) -> Void

    init(sound: Bool, frame: @escaping (UnsafeRawPointer, Int, Int) -> Void) {
        self.sound = sound
        self.frame = frame
    }

    func start(firmware: URL, data: URL, legacyData: URL, source: Source, finished: @escaping (String?) -> Void) {
        let thread = Thread { [self] in
            let error = run(firmware: firmware, data: data, legacyData: legacyData, source: source)
            DispatchQueue.main.async { finished(error) }
        }
        thread.name = "PortQuarry Rust guest"
        thread.qualityOfService = .userInteractive
        thread.start()
    }

    func touch(_ phase: String, x: Int, y: Int, at time: TimeInterval) {
        let code: UInt32
        switch phase {
        case "down": code = 1
        case "move": code = 2
        case "up": code = 6
        case "cancel": code = 8
        default: return
        }
        let touch = Touch(phase: code, x: Float(x), y: Float(y), time: time)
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

    func returnHome() {
        lock.lock()
        returningHome = true
        lock.unlock()
    }

    func setActive(_ active: Bool) {
        lock.lock()
        self.active = active
        lock.unlock()
    }

    var cameraFrames: Int {
        lock.lock()
        defer { lock.unlock() }
        return liveCameraFrames
    }

    private func run(firmware: URL, data: URL, legacyData: URL, source: Source) -> String? {
        var error = [CChar](repeating: 0, count: 512)
        let files = FileManager.default
        if !files.fileExists(atPath: data.path), files.fileExists(atPath: legacyData.path) {
            guard pq_guest_migrate_data(firmware.path, data.path, legacyData.path, &error, error.count) else {
                return String(cString: error)
            }
        }
        let opened: Bool
        let continuous: Bool
        switch source {
        case .home(let applications, let network):
            guard let list = try? PropertyListSerialization.data(fromPropertyList: applications.map(\.path), format: .binary, options: 0) else {
                return "Could not prepare the list of imported apps."
            }
            opened = list.withUnsafeBytes { bytes in
                pq_guest_open_home(firmware.path, data.path, NSTemporaryDirectory(), bytes.bindMemory(to: UInt8.self).baseAddress, bytes.count, network, &error, error.count)
            }
            continuous = false
        case .executable(let executable, let network):
            opened = pq_guest_open(firmware.path, executable, data.path, network, &error, error.count)
            continuous = false
        case .systemApp(let identifier, let network, let url):
            opened = pq_guest_open_system_app(firmware.path, data.path, identifier, network, url, &error, error.count)
            continuous = false
        case .application(let application, let network, let autoplay, let drawsContinuously):
            opened = pq_guest_open_application(firmware.path, application.path, NSTemporaryDirectory(), data.path, network, autoplay, &error, error.count)
            continuous = drawsContinuously
        }
        guard opened else { return String(cString: error) }
        defer { pq_guest_close() }
        let context = Unmanaged.passUnretained(self).toOpaque()
        let draw: pq_frame_handler = { context, pixels, width, height in
            guard let context, let pixels else { return }
            Unmanaged<RustGuest>.fromOpaque(context).takeUnretainedValue().frame(pixels, Int(width), Int(height))
        }
        var firstFrame = true
        var playingSound: Bool?
        var cameraPixels: [UInt8] = []
        var nextCameraFrame = TimeInterval.zero
        defer {
            if !cameraPixels.isEmpty { CameraFeed.shared.stop() }
        }
        while true {
            lock.lock()
            let stop = stopping
            let home = returningHome
            let active = self.active
            returningHome = false
            let input = touches
            touches.removeAll(keepingCapacity: true)
            lock.unlock()
            if stop { return nil }
            let playSound = sound && active
            if playingSound != playSound {
                pq_guest_set_sound(playSound)
                playingSound = playSound
            }
            if home { _ = pq_guest_return_home() }
            if active && pq_guest_wants_camera() {
                if cameraPixels.isEmpty {
                    cameraPixels = [UInt8](repeating: 0, count: CameraFeed.width * CameraFeed.height * 4)
                    nextCameraFrame = 0
                }
                let now = ProcessInfo.processInfo.systemUptime
                if now >= nextCameraFrame {
                    nextCameraFrame = now + 0.1
                    cameraPixels.withUnsafeMutableBufferPointer { pixels in
                        guard let base = pixels.baseAddress,
                              CameraFeed.shared.copy(into: base, capacity: pixels.count) else { return }
                        if pq_guest_camera_frame(base, pixels.count) {
                            lock.lock()
                            liveCameraFrames += 1
                            lock.unlock()
                        }
                    }
                }
            } else if !cameraPixels.isEmpty {
                CameraFeed.shared.stop()
                _ = pq_guest_camera_frame(nil, 0)
                cameraPixels.removeAll()
            }
            for touch in input {
                let age = max(0, ProcessInfo.processInfo.systemUptime - touch.time)
                _ = pq_guest_touch(touch.phase, touch.x, touch.y, UInt64(age * 1000))
            }
            let started = ProcessInfo.processInfo.systemUptime
            let result = autoreleasepool { pq_guest_render(firstFrame ? 45_000 : 20, draw, context, &error, error.count) }
            if result < 0 { return String(cString: error) }
            if firstFrame && result == 0 { return "Timed out waiting for the first iOS frame" }
            firstFrame = false
            if !continuous && result > 0 {
                let remaining = (1.0 / 60.0) - (ProcessInfo.processInfo.systemUptime - started)
                if remaining > 0 { Thread.sleep(forTimeInterval: remaining) }
            }
        }
    }
}
