import CoreGraphics
import Foundation
import ImageIO
import UIKit
import UniformTypeIdentifiers

/// Owns the guest session and the display and input it shares with the host app.
final class GuestSession: ObservableObject {
    static let shared = GuestSession()

    enum Phase: Equatable {
        case starting
        case idle
        case importing(Double)
        case installing(String, Double)
        case running(String)
        case failed(String)
    }

    @Published private(set) var phase: Phase = .starting
    @Published private(set) var image: CGImage?
    @Published private(set) var framesPerSecond = 0
    @Published private(set) var firmware: URL?
    @Published var shortcutError: String?

    private var commandPipe = Pipe()
    private var inputPipe = Pipe()
    private var started = false
    private var legacyStarted = false
    private var rustGuest: RustGuest?
    private var nativeRuntime: Bool {
#if PORTQUARRY_NATIVE_ONLY
        true
#else
        ProcessInfo.processInfo.environment["PQ_NATIVE_RUNTIME"] == "1"
#endif
    }
    private let frameLock = NSLock()
    private let displayColorSpace = CGColorSpaceCreateDeviceRGB()
    private var pendingFrame: CGImage?
    private var frameScheduled = false
    private var lastSample: (time: Double, spent: Double)?
    private var frameCount = 0
    private var frameWindow = Date()
    private var totalFrames = 0
    private var peakFramesPerSecond = 0
    private var captureTimer: Timer?
    private var completedScript = false
    private var scriptError: String?
    private var scriptTimings: [String: Int] = [:]
    private var photosAtCaptureStart = Set<URL>()

    let documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
    let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]

    var firmwareDirectory: URL { support.appendingPathComponent("Firmware/ios6", isDirectory: true) }
    private var firmwareImportBase: URL { firmwareDirectory.deletingLastPathComponent() }
    private var firmwareSelection: URL { firmwareImportBase.appendingPathComponent("current") }

    private func firmwareGeneration(_ identifier: UUID) -> URL {
        firmwareImportBase.appendingPathComponent("ios6-\(identifier.uuidString)", isDirectory: true)
    }

    private var importedFirmware: URL? {
        guard let value = try? String(contentsOf: firmwareSelection, encoding: .utf8),
              let identifier = UUID(uuidString: value) else { return nil }
        return firmwareGeneration(identifier)
    }
    var dataDirectory: URL { support.appendingPathComponent("Devices/ios6", isDirectory: true) }
    private var rustDataDirectory: URL { support.appendingPathComponent("RustDevice-ios6", isDirectory: true) }
    /// Where SpringBoard is saved when the app goes to the background, so that the next launch goes
    /// on from there instead of starting it again. The system may remove it; then it starts as usual.
    var savedHome: URL {
        FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Home/springboard.saved")
    }
    private var homeCanBeSaved = false
    /// Whether the guest that runs or last ran is the Home screen session, rather than one app by itself.
    private(set) var runsHome = false
    private var awayTask = UIBackgroundTaskIdentifier.invalid

    private var awayWork: DispatchWorkItem?

    /// The app has left the screen. If it stays away for `delay` seconds, the Home screen session
    /// closes the guest's apps, saves SpringBoard and stands still; coming back sooner changes nothing.
    func putAway(after delay: TimeInterval = 10) {
        rustGuest?.setActive(false)
        guard homeCanBeSaved, case .running = phase, awayTask == .invalid else { return }
        awayTask = UIApplication.shared.beginBackgroundTask(withName: "Save the Home screen") { [weak self] in
            self?.endAwayTask()
        }
        let work = DispatchWorkItem { [weak self] in
            self?.inputPipe.fileHandleForWriting.write("hibernate\n".data(using: .utf8)!)
        }
        awayWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    /// The app is back: the guest runs on, and what was saved no longer describes it.
    func takeUp() {
        rustGuest?.setActive(true)
        guard homeCanBeSaved else { return }
        awayWork?.cancel()
        awayWork = nil
        inputPipe.fileHandleForWriting.write("thaw\n".data(using: .utf8)!)
        endAwayTask()
    }

    private func endAwayTask() {
        guard awayTask != .invalid else { return }
        UIApplication.shared.endBackgroundTask(awayTask)
        awayTask = .invalid
    }

    func start() {
        guard !started else { return }
        started = true
        try? FileManager.default.createDirectory(at: support, withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: documents.appendingPathComponent("Apps"), withIntermediateDirectories: true)
        refreshFirmware()
        setenv("TMPDIR", NSTemporaryDirectory(), 1)
        // No guest is running yet. Clear bundles left by a terminated session.
        let scratch = FileManager.default.temporaryDirectory
        let abandoned = (try? FileManager.default.contentsOfDirectory(at: scratch, includingPropertiesForKeys: nil)) ?? []
        DispatchQueue.global(qos: .utility).async {
            for item in abandoned where item.lastPathComponent.range(of: #"^portquarry-app-[A-Za-z0-9]{6}$"#, options: .regularExpression) != nil {
                try? FileManager.default.removeItem(at: item)
            }
        }
        if ProcessInfo.processInfo.environment["PQ_CAPTURE"] != nil {
            startCapture()
        }
        phase = .idle
    }

#if !PORTQUARRY_NATIVE_ONLY
    private func startLegacyRuntime() {
        guard !legacyStarted else { return }
        legacyStarted = true

        let resources = Bundle.main.resourcePath!
        let library = Bundle.main.privateFrameworksPath! + "/pqcpu.framework/pqcpu"
        setenv("PQCPU_LIBRARY", library, 1)
        setenv("PQ_COMMAND_FD", String(commandPipe.fileHandleForReading.fileDescriptor), 1)
        setenv("PQ_INPUT_FD", String(inputPipe.fileHandleForReading.fileDescriptor), 1)
        setenv("PQ_INPUT_WRITE_FD", String(inputPipe.fileHandleForWriting.fileDescriptor), 1)
        setenv("PQ_FRAME_CALLBACK", String(UInt(bitPattern: unsafeBitCast(frameCallback, to: Int.self))), 1)
        setenv("PQ_FRAME_GL_CALLBACK", String(UInt(bitPattern: unsafeBitCast(frameCallbackGL, to: Int.self))), 1)
        setenv("PQ_CAMERA_CALLBACK", String(UInt(bitPattern: unsafeBitCast(cameraCallback, to: Int.self))), 1)
        setenv("PQ_STATUS_CALLBACK", String(UInt(bitPattern: unsafeBitCast(statusCallback, to: Int.self))), 1)
        if ProcessInfo.processInfo.environment["PQ_CAPTURE"] != nil {
            setenv("PQ_CAPTURE", diagnosticsDirectory.path, 1)
        }

        let thread = Thread {
            let code = pq_python_run(resources + "/python", resources + "/app", "ios_main")
            DispatchQueue.main.async { GuestSession.shared.phase = .failed("Python exited with status \(code)") }
        }
        thread.name = "PortQuarry guest"
        thread.stackSize = 64 << 20
        thread.qualityOfService = .userInteractive
        thread.start()
    }
#endif

    var diagnosticsDirectory: URL { documents.appendingPathComponent("Diagnostics", isDirectory: true) }

    /// For automated checks on devices: keeps the latest frame and a status file in Documents/Diagnostics.
    private func startCapture() {
        let files = FileManager.default
        try? files.createDirectory(at: diagnosticsDirectory, withIntermediateDirectories: true)
        let items = (try? files.contentsOfDirectory(at: diagnosticsDirectory, includingPropertiesForKeys: nil)) ?? []
        for item in items where item.lastPathComponent.hasPrefix("step-") && item.pathExtension == "png" {
            try? files.removeItem(at: item)
        }
        setenv("PQ_GUEST_LOG", diagnosticsDirectory.appendingPathComponent("guest.log").path, 1)
        let token = ProcessInfo.processInfo.environment["PQ_CAPTURE_TOKEN"] ?? ""
        photosAtCaptureStart = cameraPhotoFiles()
        captureTimer = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in
            guard let self else { return }
            var phase = "idle"
            switch self.phase {
            case .starting: phase = "starting"
            case .idle: phase = "idle"
            case .importing(let progress): phase = "importing \(Int(progress * 100))%"
            case .installing(let label, let progress): phase = "installing \(label) \(Int(progress * 100))%"
            case .running(let title): phase = "running \(title)"
            case .failed(let message): phase = "failed \(message)"
            }
            switch FirmwareInstaller.shared.stage {
            case .idle: break
            case .downloading(let progress): phase = "downloading \(Int(progress * 100))%"
            case .lookingUpKey: phase = "looking up key"
            case .needsKey(let reason): phase = "needs key \(reason)"
            case .failed(let message): phase = "failed \(message)"
            }
            // Processor time of the whole app since the last sample, as a share of one core.
            var usage = rusage()
            getrusage(RUSAGE_SELF, &usage)
            let spent = Double(usage.ru_utime.tv_sec + usage.ru_stime.tv_sec)
                + Double(usage.ru_utime.tv_usec + usage.ru_stime.tv_usec) / 1_000_000
            let now = Date().timeIntervalSince1970
            let load = self.lastSample.map { (spent - $0.spent) / max(now - $0.time, 0.001) } ?? 0
            self.lastSample = (now, spent)
            var memory = task_vm_info_data_t()
            var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<integer_t>.size)
            let result = withUnsafeMutablePointer(to: &memory) {
                $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                    task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
                }
            }
            let footprint = result == KERN_SUCCESS ? Int(memory.phys_footprint >> 20) : 0
            let savedFrame = self.saveCapture("frame.png")
            let photos = self.cameraPhotoFiles().subtracting(self.photosAtCaptureStart)
            let status: [String: Any] = ["phase": phase, "fps": self.framesPerSecond, "frames": self.totalFrames,
                                         "peak_fps": self.peakFramesPerSecond, "cpu": Int((load * 100).rounded()),
                                         "memory_mb": footprint, "firmware": self.firmware?.path ?? "", "time": now,
                                         "token": token, "rust": self.rustGuest != nil, "frame_saved": savedFrame,
                                         "script_done": self.completedScript, "script_error": self.scriptError ?? "",
                                         "script_timings_ms": self.scriptTimings,
                                         "camera_frames": self.rustGuest?.cameraFrames ?? 0,
                                         "new_jpegs": photos.filter(Self.isCompleteJPEG).count]
            if let data = try? JSONSerialization.data(withJSONObject: status) {
                try? data.write(to: self.diagnosticsDirectory.appendingPathComponent("status.json"), options: .atomic)
            }
        }
    }

    private func saveCapture(_ name: String) -> Bool {
        guard let image else { return false }
        let data = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(data, UTType.png.identifier as CFString, 1, nil) else {
            return false
        }
        CGImageDestinationAddImage(destination, image, nil)
        guard CGImageDestinationFinalize(destination) else { return false }
        do {
            try (data as Data).write(to: diagnosticsDirectory.appendingPathComponent(name), options: .atomic)
            return true
        } catch {
            return false
        }
    }

    private func cameraPhotoFiles() -> Set<URL> {
        let files = FileManager.default
        let dcim = rustDataDirectory.appendingPathComponent("mobile/Media/DCIM", isDirectory: true)
        let directories = (try? files.contentsOfDirectory(at: dcim, includingPropertiesForKeys: nil)) ?? []
        return Set(directories.filter { $0.lastPathComponent.hasSuffix("APPLE") }.flatMap {
            (try? files.contentsOfDirectory(at: $0, includingPropertiesForKeys: nil)) ?? []
        }.filter { $0.lastPathComponent.hasPrefix("IMG_") && $0.pathExtension.lowercased() == "jpg" })
    }

    private static func isCompleteJPEG(_ url: URL) -> Bool {
        guard let file = try? FileHandle(forReadingFrom: url) else { return false }
        defer { try? file.close() }
        do {
            guard try file.read(upToCount: 3) == Data([0xff, 0xd8, 0xff]) else { return false }
            let size = try file.seekToEnd()
            guard size >= 4_000 else { return false }
            try file.seek(toOffset: size - 2)
            return try file.read(upToCount: 2) == Data([0xff, 0xd9])
        } catch {
            return false
        }
    }

    /// Plays scripted input such as "wait:8;tap:87,366;home", for automated checks.
    func runScript(_ script: String) {
        DispatchQueue.global(qos: .userInitiated).async {
            var marked = ProcessInfo.processInfo.systemUptime
            let touch = { (phase: String, x: Int, y: Int) in
                DispatchQueue.main.sync { self.touch(phase, x: x, y: y) }
            }
            for step in script.split(separator: ";") {
                let parts = step.split(separator: ":", maxSplits: 1).map(String.init)
                switch parts.first {
                case "wait":
                    Thread.sleep(forTimeInterval: Double(parts.last ?? "1") ?? 1)
                case "mark":
                    marked = ProcessInfo.processInfo.systemUptime
                case "wait-colors":
                    // A label, a timeout in seconds, and a sequence of x,y,RRGGBB,tolerance checks.
                    let values = (parts.last ?? "").split(separator: ",")
                    guard values.count >= 6, (values.count - 2).isMultiple(of: 4),
                          let seconds = Double(values[1]), (0...90).contains(seconds) else { continue }
                    let samples = stride(from: 2, to: values.count, by: 4).compactMap { index -> (Int, Int, UInt32, Int)? in
                        guard let x = Int(values[index]), let y = Int(values[index + 1]),
                              let rgb = UInt32(values[index + 2], radix: 16),
                              let tolerance = Int(values[index + 3]), (0...255).contains(tolerance) else { return nil }
                        return (x, y, rgb, tolerance)
                    }
                    guard samples.count == (values.count - 2) / 4 else { continue }
                    let label = String(values[0])
                    let deadline = ProcessInfo.processInfo.systemUptime + seconds
                    var matched = false
                    var previous: CGImage?
                    while ProcessInfo.processInfo.systemUptime < deadline {
                        if let frame = DispatchQueue.main.sync(execute: { self.image }), previous !== frame {
                            previous = frame
                            if Self.matchesColors(frame, samples) { matched = true; break }
                        }
                        Thread.sleep(forTimeInterval: 0.04)
                    }
                    guard matched else {
                        DispatchQueue.main.async {
                            self.scriptError = "Timed out waiting for \(label)."
                            self.completedScript = true
                        }
                        return
                    }
                    let elapsed = Int((ProcessInfo.processInfo.systemUptime - marked) * 1000)
                    DispatchQueue.main.sync { self.scriptTimings[label] = elapsed }
                case "shortcut":
                    guard parts.count == 2 else { continue }
                    let arguments = parts[1].split(separator: ",", maxSplits: 2).map(String.init)
                    guard let identifier = arguments.first else { continue }
                    let network = arguments.count > 1 && arguments[1] == "network"
                    let url = arguments.count == 3 ? arguments[2] : nil
                    DispatchQueue.main.sync {
                        self.openSystemShortcut(identifier, title: identifier, network: network, url: url)
                    }
                case "wait-frame":
                    let timeout = min(90, max(0, Double(parts.last ?? "") ?? 45))
                    let deadline = ProcessInfo.processInfo.systemUptime + timeout
                    while ProcessInfo.processInfo.systemUptime < deadline {
                        if DispatchQueue.main.sync(execute: { self.image != nil }) { break }
                        Thread.sleep(forTimeInterval: 0.1)
                    }
                    if !DispatchQueue.main.sync(execute: { self.image != nil }) {
                        DispatchQueue.main.async { self.scriptError = "The guest did not draw its first frame." }
                        return
                    }
                case "capture":
                    let label = parts.last ?? ""
                    guard !label.isEmpty, label.utf8.count <= 32, label.utf8.allSatisfy({
                        (97...122).contains($0) || (48...57).contains($0) || $0 == 45
                    }) else { continue }
                    DispatchQueue.main.sync {
                        if self.captureTimer != nil && !self.saveCapture("step-\(label).png") {
                            self.scriptError = "Could not capture \(label)."
                        }
                    }
                case "tap":
                    let point = (parts.last ?? "").split(separator: ",").compactMap { Int($0) }
                    guard point.count == 2 || point.count == 3 else { continue }
                    // A third value holds the test touch for that many milliseconds.
                    let hold = point.count == 3 ? Double(point[2]) / 1000 : 0.15
                    guard (0...10).contains(hold) else { continue }
                    touch("down", point[0], point[1])
                    Thread.sleep(forTimeInterval: hold)
                    touch("up", point[0], point[1])
                case "swipe":
                    // An optional fifth value sets the gesture duration in milliseconds.
                    let values = (parts.last ?? "").split(separator: ",").compactMap { Int($0) }
                    guard values.count == 4 || values.count == 5 else { continue }
                    let timed = values.count == 5
                    let duration = timed ? Double(values[4]) / 1000 : 106.0 / 60
                    guard (0.05...10).contains(duration) else { continue }
                    let steps = max(1, Int((duration * 60).rounded()))
                    touch("down", values[0], values[1])
                    if !timed { Thread.sleep(forTimeInterval: 0.16) }
                    let began = Date()
                    for step in 1...steps {
                        if timed { Thread.sleep(until: began.addingTimeInterval(duration * Double(step) / Double(steps))) }
                        touch("move", values[0] + (values[2] - values[0]) * step / steps,
                              values[1] + (values[3] - values[1]) * step / steps)
                        if !timed { Thread.sleep(until: began.addingTimeInterval(Double(step) / 60)) }
                    }
                    if !timed { Thread.sleep(forTimeInterval: 0.6) }
                    touch("up", values[2], values[3])
                case "away":
                    // As when the app goes to the background and comes back: away, then back.
                    DispatchQueue.main.sync { self.putAway(after: 0) }
                case "back":
                    DispatchQueue.main.sync { self.takeUp() }
                case "home":
                    self.button("home", down: true)
                    Thread.sleep(forTimeInterval: 0.09)
                    self.button("home", down: false)
                default:
                    break
                }
            }
            DispatchQueue.main.async { self.completedScript = true }
        }
    }

    private static func matchesColors(_ frame: CGImage, _ samples: [(Int, Int, UInt32, Int)]) -> Bool {
        guard frame.bitsPerPixel == 32, frame.bitmapInfo.contains(.byteOrder32Little),
              let data = frame.dataProvider?.data, let bytes = CFDataGetBytePtr(data),
              CFDataGetLength(data) >= frame.bytesPerRow * frame.height else { return false }
        return samples.allSatisfy { x, y, rgb, tolerance in
            guard (0..<frame.width).contains(x), (0..<frame.height).contains(y) else { return false }
            let offset = y * frame.bytesPerRow + x * 4
            return (0..<3).allSatisfy { channel in
                abs(Int(bytes[offset + channel]) - Int((rgb >> (channel * 8)) & 255)) <= tolerance
            }
        }
    }

    /// A firmware root is a directory that holds the system version property list.
    func refreshFirmware() {
        let environment = ProcessInfo.processInfo.environment
        var candidates = [firmwareDirectory]
        if let importedFirmware { candidates.insert(importedFirmware, at: 0) }
        if let path = environment["PQ_FIRMWARE_ROOT"] { candidates.insert(URL(fileURLWithPath: path), at: 0) }
        firmware = candidates.first {
            FileManager.default.fileExists(atPath: $0.appendingPathComponent("System/Library/CoreServices/SystemVersion.plist").path)
        }
    }

    /// A firmware archive shipped inside the app; it is unpacked on first launch.
    var bundledFirmware: URL? {
        guard let directory = Bundle.main.resourceURL?.appendingPathComponent("firmware"),
              let items = try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
        else { return nil }
        return items.first { $0.lastPathComponent.contains(".tar") }
    }

    var firmwareArchives: [URL] {
        let items = (try? FileManager.default.contentsOfDirectory(at: documents, includingPropertiesForKeys: nil)) ?? []
        return items.filter { ["tar", "gz", "tgz", "zst", "xz"].contains($0.pathExtension.lowercased()) }.sorted { $0.path < $1.path }
    }

    var applications: [URL] {
        var found: [URL] = []
        // For automated checks: an absolute path, or one relative to Documents, goes first.
        if let path = ProcessInfo.processInfo.environment["PQ_APP"] {
            found.append(path.hasPrefix("/") ? URL(fileURLWithPath: path) : documents.appendingPathComponent(path))
        }
        for directory in [documents, documents.appendingPathComponent("Apps")] {
            let items = (try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)) ?? []
            found += items.filter { ["ipa", "app"].contains($0.pathExtension.lowercased()) }.sorted { $0.path < $1.path }
        }
        return found + includedGames
    }

    /// Games that come with PortQuarry, built from `games/` in the repository; they cannot be removed.
    var includedGames: [URL] {
        (Bundle.main.urls(forResourcesWithExtension: "ipa", subdirectory: "Games") ?? []).sorted { $0.path < $1.path }
    }

    func isIncluded(_ application: URL) -> Bool {
        includedGames.contains(application)
    }

    private func send(_ command: [String: Any]) {
#if PORTQUARRY_NATIVE_ONLY
        phase = .failed("This application requires the legacy guest runtime.")
#else
        guard var data = try? JSONSerialization.data(withJSONObject: command) else { return }
        data.append(0x0a)
        startLegacyRuntime()
        commandPipe.fileHandleForWriting.write(data)
#endif
    }

    /// The original lock screen and Home screen; apps open from their icons.
    func runHome(network: Bool, sound: Bool) {
        guard let firmware else { return }
        image = nil
        runsHome = true
        let environment = ProcessInfo.processInfo.environment
        if nativeRuntime || environment["PQ_NATIVE_HOME"] == "1" {
            homeCanBeSaved = false
            runRustGuest(firmware, source: .home(applications, network: network), title: "iOS 6", sound: sound)
            return
        }
        var command: [String: Any] = ["action": "run", "home": true, "title": "iOS 6", "firmware": firmware.path,
                                      "network": network, "sound": sound, "apps": applications.map(\.path),
                                      "data_dir": dataDirectory.path]
        // Automated runs start SpringBoard from the beginning unless they ask for the saved one.
        let automated = environment["PQ_AUTORUN"] != nil || environment["PQ_SCRIPT"] != nil
        homeCanBeSaved = !automated || environment["PQ_SAVED_HOME"] != nil
        if homeCanBeSaved {
            try? FileManager.default.createDirectory(at: savedHome.deletingLastPathComponent(), withIntermediateDirectories: true)
            command["hibernation"] = savedHome.path
        }
        send(command)
    }

    func runSettings(network: Bool) {
        guard let firmware else { return }
        image = nil
        runsHome = false
        if nativeRuntime || ProcessInfo.processInfo.environment["PQ_NATIVE_SETTINGS"] == "1" {
            runRustGuest(firmware, source: .executable("/Applications/Preferences.app/Preferences", network: network), title: "Settings")
            return
        }
        send(["action": "run", "title": "Settings", "firmware": firmware.path, "network": network,
              "data_dir": dataDirectory.path])
    }

    func runSystemApp(_ identifier: String, title: String, network: Bool, url: String? = nil) {
        guard let firmware else { return }
        image = nil
        runsHome = false
        let nativeSafari = identifier == "com.apple.mobilesafari" && network
            && ProcessInfo.processInfo.environment["PQ_NATIVE_SAFARI"] == "1"
        if nativeRuntime || nativeSafari {
            runRustGuest(firmware, source: .systemApp(identifier, network: network, url: url), title: title)
            return
        }
        var command: [String: Any] = ["action": "run", "title": title, "firmware": firmware.path, "system_app": identifier,
                                      "network": network, "data_dir": dataDirectory.path]
        if let url { command["url"] = url }
        send(command)
    }

    func openSystemShortcut(_ identifier: String, title: String, network: Bool, url: String? = nil) {
        if runsHome, let rustGuest {
            rustGuest.openShortcut(identifier, network: network, url: url) { [weak self] error in
                self?.shortcutError = error
            }
        } else {
            switchTo {
                self.runSystemApp(identifier, title: title, network: network, url: url)
            }
        }
    }

    func runApplication(_ url: URL, network: Bool, sound: Bool) {
        guard let firmware else { return }
        image = nil
        runsHome = false
        let environment = ProcessInfo.processInfo.environment
        let isBuzzBee = url.lastPathComponent == "BuzzBee.ipa" && isIncluded(url)
        let title = url.deletingPathExtension().lastPathComponent
        if nativeRuntime || (isBuzzBee && environment["PQ_NATIVE_BUZZBEE"] == "1") {
            let autoplay = isBuzzBee && environment["PQ_AUTOPLAY"] == "buzzbee"
            runRustGuest(firmware, source: .application(url, network: network, autoplay: autoplay, continuous: isBuzzBee), title: title, sound: sound)
            return
        }
        send(["action": "run", "title": title, "firmware": firmware.path,
              "app": url.path, "network": network, "sound": sound, "data_dir": dataDirectory.path])
    }

    private func runRustGuest(_ firmware: URL, source: RustGuest.Source, title: String, sound: Bool = false) {
        let guest = RustGuest(sound: sound) { [weak self] pixels, width, height, owner in
            guard let self else { pq_guest_release_frame(owner); return }
            self.receiveRustFrame(pixels, width: width, height: height, owner: owner)
        }
        rustGuest = guest
        phase = .running(title)
        guest.start(firmware: firmware, data: rustDataDirectory, legacyData: dataDirectory, source: source) { [weak self] error in
            guard let self else { return }
            self.rustGuest = nil
            let start = self.pendingStart
            self.pendingStart = nil
            self.phase = error.map(Phase.failed) ?? .idle
            start?()
        }
    }

    /// Access to an archive picked from outside the app's container, held while it is unpacked.
    private var scopedArchive: URL?

    /// Unpacks an archive chosen in the system file picker, wherever it lives.
    func importPickedFirmware(_ archive: URL) {
        if archive.startAccessingSecurityScopedResource() { scopedArchive = archive }
        importFirmware(archive)
    }

    /// Copies a picked .ipa into Documents/Apps so it stays available.
    func addApplication(_ source: URL) throws {
        let scoped = source.startAccessingSecurityScopedResource()
        defer { if scoped { source.stopAccessingSecurityScopedResource() } }
        let directory = documents.appendingPathComponent("Apps", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let target = directory.appendingPathComponent(source.lastPathComponent)
        if FileManager.default.fileExists(atPath: target.path) { try FileManager.default.removeItem(at: target) }
        try FileManager.default.copyItem(at: source, to: target)
        objectWillChange.send()
    }

    func removeApplication(_ application: URL) {
        guard application.path.hasPrefix(documents.path) else { return }
        try? FileManager.default.removeItem(at: application)
        objectWillChange.send()
    }

    private func releaseArchive() {
        scopedArchive?.stopAccessingSecurityScopedResource()
        scopedArchive = nil
    }

    /// IPSW files that the user put into Documents.
    var firmwarePackages: [URL] {
        let items = (try? FileManager.default.contentsOfDirectory(at: documents, includingPropertiesForKeys: nil)) ?? []
        return items.filter { $0.pathExtension.lowercased() == "ipsw" }.sorted { $0.path < $1.path }
    }

    /// Verifies, decrypts and unpacks an IPSW into a new firmware generation.
    func installFirmware(package: URL, key: String, removeWhenDone: Bool) {
        if package.startAccessingSecurityScopedResource() { scopedArchive = package }
        phase = .installing("Checking the download", 0)
        installGeneration { [weak self] destination in
            let failure = RustFirmwareImport.installIpsw(package, key: key, into: destination) { [weak self] label, fraction in
                DispatchQueue.main.async { self?.phase = .installing(label, fraction) }
            }
            if removeWhenDone, failure == nil || failure?.damagedDownload == true {
                try? FileManager.default.removeItem(at: package)
            }
            return failure?.message
        }
    }

    func importFirmware(_ archive: URL) {
        phase = .importing(0)
        installGeneration { [weak self] destination in
            RustFirmwareImport.install(archive, into: destination) { [weak self] fraction in
                DispatchQueue.main.async { self?.phase = .importing(fraction) }
            }
        }
    }

    private func installGeneration(_ install: @escaping (URL) -> String?) {
        let previous = importedFirmware
        let identifier = UUID()
        let destination = firmwareGeneration(identifier)
        let base = firmwareImportBase
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let error: String?
            do {
                try FileManager.default.createDirectory(at: base, withIntermediateDirectories: true)
                error = install(destination)
            } catch let failure {
                error = failure.localizedDescription
            }
            DispatchQueue.main.async {
                guard let self else { return }
                self.releaseArchive()
                if let error {
                    self.phase = .failed(error)
                    return
                }
                do {
                    try identifier.uuidString.write(to: self.firmwareSelection, atomically: true, encoding: .utf8)
                } catch {
                    DispatchQueue.global(qos: .utility).async { try? FileManager.default.removeItem(at: destination) }
                    self.phase = .failed(error.localizedDescription)
                    return
                }
                self.refreshFirmware()
                self.phase = .idle
                if let previous {
                    DispatchQueue.global(qos: .utility).async { try? FileManager.default.removeItem(at: previous) }
                }
            }
        }
    }

    func stop() {
        if let rustGuest {
            rustGuest.stop()
            return
        }
#if !PORTQUARRY_NATIVE_ONLY
        if legacyStarted { pq_python_interrupt() }
#endif
    }

    private var pendingStart: (() -> Void)?
    var hasPendingStart: Bool { pendingStart != nil }

    /// Starts something else: a running guest is stopped first, and `start` runs once it has.
    func switchTo(_ start: @escaping () -> Void) {
        if case .running = phase {
            pendingStart = start
            stop()
        } else {
            start()
        }
    }

    func touch(_ phase: String, x: Int, y: Int, at eventTime: TimeInterval = ProcessInfo.processInfo.systemUptime) {
        if let rustGuest {
            rustGuest.touch(phase, x: x, y: y, at: eventTime)
            return
        }
        guard legacyStarted else { return }
        inputPipe.fileHandleForWriting.write("touch \(phase) \(x) \(y)\n".data(using: .utf8)!)
    }

    func button(_ name: String, down: Bool) {
        if let rustGuest {
            if name == "home", down { rustGuest.returnHome() }
            return
        }
        guard legacyStarted else { return }
        inputPipe.fileHandleForWriting.write("\(name) \(down ? "down" : "up")\n".data(using: .utf8)!)
    }

    // Called on a guest thread. `redFirst` is the byte order of an OpenGL readback, which also
    // arrives with its last row first.
    fileprivate func receiveFrame(_ pixels: UnsafeRawPointer, width: Int, height: Int, stride: Int,
                                  redFirst: Bool = false, bottomUp: Bool = false) {
        var data: Data
        if bottomUp {
            data = Data(count: stride * height)
            data.withUnsafeMutableBytes { target in
                for row in 0..<height {
                    memcpy(target.baseAddress! + row * stride, pixels + (height - 1 - row) * stride, stride)
                }
            }
        } else {
            data = Data(bytes: pixels, count: stride * height)
        }
        let layout = redFirst ? CGImageAlphaInfo.noneSkipLast.rawValue
            : CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
        guard let provider = CGDataProvider(data: data as CFData) else { return }
        submitFrame(provider, width: width, height: height, stride: stride, layout: layout)
    }

    private func receiveRustFrame(_ pixels: UnsafeRawPointer, width: Int, height: Int, owner: UnsafeMutableRawPointer) {
        let stride = width * 4
        guard let provider = CGDataProvider(dataInfo: owner, data: pixels, size: stride * height,
                                            releaseData: { owner, _, _ in pq_guest_release_frame(owner) }) else {
            pq_guest_release_frame(owner)
            return
        }
        let layout = CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
        submitFrame(provider, width: width, height: height, stride: stride, layout: layout)
    }

    private func submitFrame(_ provider: CGDataProvider, width: Int, height: Int, stride: Int, layout: UInt32) {
        guard let frame = CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: stride,
                                  space: displayColorSpace, bitmapInfo: CGBitmapInfo(rawValue: layout),
                                  provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
        else { return }
        frameLock.lock()
        pendingFrame = frame
        let schedule = !frameScheduled
        frameScheduled = true
        frameLock.unlock()
        guard schedule else { return }
        DispatchQueue.main.async {
            self.frameLock.lock()
            let latest = self.pendingFrame
            self.frameScheduled = false
            self.frameLock.unlock()
            self.image = latest
            self.frameCount += 1
            self.totalFrames += 1
            let elapsed = Date().timeIntervalSince(self.frameWindow)
            if elapsed >= 1 {
                self.framesPerSecond = Int((Double(self.frameCount) / elapsed).rounded())
                self.peakFramesPerSecond = max(self.peakFramesPerSecond, self.framesPerSecond)
                self.frameCount = 0
                self.frameWindow = Date()
            }
        }
    }

    // Called on the guest thread.
    fileprivate func receiveStatus(_ json: Data) {
        guard let fields = try? JSONSerialization.jsonObject(with: json) as? [String: Any],
              let state = fields["state"] as? String else { return }
        DispatchQueue.main.async {
            switch state {
            case "saved":
                self.endAwayTask()
            case "ready", "stopped":
                self.homeCanBeSaved = false
                self.endAwayTask()
                let start = self.pendingStart
                self.pendingStart = nil
                self.phase = .idle
                start?()
            case "running":
                self.phase = .running(fields["title"] as? String ?? "Guest")
            case "failed":
                self.releaseArchive()
                self.pendingStart = nil
                self.phase = .failed(fields["message"] as? String ?? "The guest stopped.")
            default:
                break
            }
        }
    }
}

/// Fills `target` with a new camera frame and returns 1, or returns 0. A null target stops the camera.
private let cameraCallback: @convention(c) (UnsafeMutableRawPointer?, Int32) -> Int32 = { target, capacity in
    guard let target else {
        CameraFeed.shared.stop()
        return 0
    }
    return CameraFeed.shared.copy(into: target, capacity: Int(capacity)) ? 1 : 0
}

private let frameCallbackGL: @convention(c) (UnsafeRawPointer?, Int32, Int32, Int32, Int32) -> Void = { pixels, width, height, stride, flags in
    guard let pixels else { return }
    GuestSession.shared.receiveFrame(pixels, width: Int(width), height: Int(height), stride: Int(stride),
                                     redFirst: flags & 1 != 0, bottomUp: flags & 2 != 0)
}

private let frameCallback: @convention(c) (UnsafeRawPointer?, Int32, Int32, Int32) -> Void = { pixels, width, height, stride in
    guard let pixels else { return }
    GuestSession.shared.receiveFrame(pixels, width: Int(width), height: Int(height), stride: Int(stride))
}

private let statusCallback: @convention(c) (UnsafePointer<CChar>?) -> Void = { text in
    guard let text else { return }
    GuestSession.shared.receiveStatus(Data(bytes: text, count: strlen(text)))
}
