import AppKit
import CryptoKit
import Darwin
import SwiftUI
import UniformTypeIdentifiers

private var emulatorExecutable: URL {
    Bundle.main.bundleURL.appendingPathComponent("Contents/MacOS/PortQuarry")
}

private enum LaunchMode: String, CaseIterable {
    case settings = "Settings"
    case home = "Home Screen"
    case safari = "Safari (iOS 6)"
    case photos = "Photos (iOS 6)"
    case buzzbee = "BuzzBee"
    case local = "Local App"
}

private enum BatteryPower: String, CaseIterable {
    case unplugged, charging, plugged

    var title: String {
        switch self {
        case .unplugged: "Unplugged"
        case .charging: "Charging"
        case .plugged: "Plugged In (Not Charging)"
        }
    }
}

@MainActor
private final class LauncherModel: ObservableObject {
    @Published var firmware = ""
    @Published var mode = LaunchMode.settings
    @Published var application = ""
    @Published var guestEnvironment = ""
    @Published var webAddress = ""
    @Published var gles = false
    @Published var openAL = false
    @Published var audioQueue = false
    @Published private(set) var status = "Choose iPhone 4 GSM firmware."
    @Published private(set) var log: URL?
    @Published private(set) var busy = false
    private var worker: Process?

    init() {
        if let bundled = Bundle.main.resourceURL?
            .appendingPathComponent("Firmware/iPhone3,1_6.0_10A403-root.dmg"),
           FileManager.default.fileExists(atPath: bundled.path) {
            firmware = bundled.path
            mode = .home
            status = "iOS 6 firmware is ready. Choose an app and launch."
        }
    }

    func chooseFirmware(directory: Bool) {
        let types: [UTType] = directory ? [] : [.diskImage]
        if let url = choose(directory ? "Choose a mounted firmware folder" : "Choose a root disk image",
                            folders: directory, types: types) {
            firmware = url.path
        }
    }

    func chooseApp(bundle: Bool) {
        let types = bundle ? [.application] : [UTType(filenameExtension: "ipa") ?? .data]
        if let url = choose(bundle ? "Choose an iOS app bundle" : "Choose an iOS application archive", types: types) {
            application = url.path
        }
    }

    func prepare() {
        guard let source = choose("Choose an iPhone 4 GSM restore IPSW",
                                  types: [UTType(filenameExtension: "ipsw") ?? .data]) else { return }
        let alert = NSAlert()
        alert.messageText = "Firmware Key"
        alert.informativeText = "Enter the root filesystem key for this IPSW."
        alert.addButton(withTitle: "Continue")
        alert.addButton(withTitle: "Cancel")
        let key = NSSecureTextField(frame: NSRect(x: 0, y: 0, width: 390, height: 24))
        alert.accessoryView = key
        alert.window.initialFirstResponder = key
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let value = key.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard value.utf8.count == 72, value.range(of: "^[0-9a-fA-F]+$", options: .regularExpression) != nil else {
            status = "The key must contain 72 hexadecimal characters."
            return
        }
        let save = NSSavePanel()
        save.title = "Save Prepared Firmware"
        save.allowedContentTypes = [.diskImage]
        save.nameFieldStringValue = source.deletingPathExtension().lastPathComponent + "-root.dmg"
        guard save.runModal() == .OK, let output = save.url else { return }
        start(["--prepare-firmware", "--key-stdin", source.path, output.path],
              status: "Preparing firmware…", input: Data((value + "\n").utf8)) { code in
            if code == 0 {
                self.firmware = output.path
                self.status = "Firmware image ready."
            } else {
                self.status = "Firmware preparation exited with status \(code). See the log."
            }
        }
    }

    func launch(batteryLevel: Int, batteryPower: BatteryPower, batteryPercentage: Bool, network: Bool) {
        let firmwarePath = firmware.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !firmwarePath.isEmpty else {
            status = "Choose a firmware disk image or mounted folder."
            return
        }
        let session = FileManager.default.temporaryDirectory
            .appendingPathComponent("portquarry-session-\(UUID())", isDirectory: true)
        let frame = session.appendingPathComponent("frame.png")
        var arguments = ["--window", "--root", firmwarePath, "--frame", frame.path,
                         "--battery-level", String(batteryLevel), "--battery-state", batteryPower.rawValue]
        let identity = SHA256.hash(data: Data(firmwarePath.utf8))
            .map { String(format: "%02x", $0) }.joined()
        let dataDirectory = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/PortQuarry/Devices/\(identity)", isDirectory: true)
        arguments += ["--data-dir", dataDirectory.path]
        if batteryPercentage { arguments.append("--battery-percentage") }
        switch mode {
        case .settings:
            arguments.append("--settings")
        case .home:
            arguments.append("--configured")
        case .safari:
            let address = webAddress.trimmingCharacters(in: .whitespacesAndNewlines)
            if !address.isEmpty {
                guard network else {
                    status = "Allow the Mac network to open a web address."
                    return
                }
                guard let url = URLComponents(string: address),
                      url.scheme == "http" || url.scheme == "https", url.host != nil else {
                    status = "Enter a complete HTTP or HTTPS web address."
                    return
                }
                arguments += ["--open-url", address]
            }
            arguments += ["--system-app", "com.apple.mobilesafari"]
        case .photos:
            arguments += ["--system-app", "com.apple.mobileslideshow"]
        case .buzzbee:
            // A game that comes with PortQuarry, built from source for iOS 6.
            guard let game = Bundle.main.resourceURL?.appendingPathComponent("Games/BuzzBee.ipa"),
                  FileManager.default.fileExists(atPath: game.path) else {
                status = "BuzzBee is missing from this package."
                return
            }
            arguments += ["--run-app", game.path, "--host-gles"]
        case .local:
            let appPath = application.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !appPath.isEmpty else {
                status = "Choose an IPA or app bundle."
                return
            }
            arguments += ["--run-app", appPath]
            let option = guestEnvironment.trimmingCharacters(in: .whitespacesAndNewlines)
            if !option.isEmpty { arguments.append("--guest-env=\(option)") }
            if gles { arguments.append("--host-gles") }
            if openAL { arguments.append("--host-openal") }
            if audioQueue { arguments.append("--host-audioqueue") }
        }
        if network { arguments.append("--network") }

        if !start(arguments, status: "Session running.", completion: { code in
            try? FileManager.default.removeItem(at: session)
            self.status = code == 0 ? "Session ended." : "Session exited with status \(code). See the log."
        }) {
            try? FileManager.default.removeItem(at: session)
        }
    }

    func showLog() {
        if let log { NSWorkspace.shared.open(log) }
    }

    func canClose() -> Bool {
        guard !busy else {
            status = "Finish the current operation before closing the launcher."
            return false
        }
        return true
    }

    private func choose(_ title: String, folders: Bool = false, types: [UTType]) -> URL? {
        let panel = NSOpenPanel()
        panel.title = title
        panel.canChooseDirectories = folders
        panel.canChooseFiles = !folders
        panel.allowedContentTypes = types
        return panel.runModal() == .OK ? panel.url : nil
    }

    @discardableResult
    private func start(_ arguments: [String], status message: String, input: Data? = nil,
                       completion: @escaping @MainActor (Int32) -> Void) -> Bool {
        guard !busy else { return false }
        do {
            let directory = FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Library/Logs/PortQuarry", isDirectory: true)
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            let file = directory.appendingPathComponent("session-\(UUID()).log")
            try Data().write(to: file)
            let handle = try FileHandle(forWritingTo: file)
            defer { try? handle.close() }

            let process = Process()
            process.executableURL = emulatorExecutable
            process.arguments = arguments
            process.standardOutput = handle
            process.standardError = handle
            let pipe = input.map { _ in Pipe() }
            process.standardInput = pipe ?? FileHandle.nullDevice
            process.terminationHandler = { [weak self] finished in
                let code = finished.terminationStatus
                Task { @MainActor in
                    guard let self else { return }
                    self.worker = nil
                    self.busy = false
                    completion(code)
                }
            }
            try process.run()
            worker = process
            log = file
            busy = true
            status = message
            if let pipe, let input {
                try? pipe.fileHandleForWriting.write(contentsOf: input)
                try? pipe.fileHandleForWriting.close()
            }
            return true
        } catch {
            status = "Could not start PortQuarry. \(error.localizedDescription)"
            return false
        }
    }
}

private struct LauncherView: View {
    @ObservedObject var model: LauncherModel
    @AppStorage("batteryLevel") private var batteryLevel = 100
    @AppStorage("batteryState") private var batteryPower = BatteryPower.unplugged
    @AppStorage("batteryPercentage") private var batteryPercentage = false
    @AppStorage("networkEnabled") private var networkEnabled = true

    private var batterySlider: Binding<Double> {
        Binding(get: { Double(batteryLevel) }, set: { batteryLevel = Int($0) })
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Firmware").font(.headline)
                TextField("Root disk image or mounted folder", text: $model.firmware)
                    .accessibilityLabel("Firmware path")
                HStack {
                    Button("Disk Image…") { model.chooseFirmware(directory: false) }
                    Button("Mounted Folder…") { model.chooseFirmware(directory: true) }
                    Spacer()
                    Button("Prepare IPSW…") { model.prepare() }.disabled(model.busy)
                }
            }
            Picker("Open", selection: $model.mode) {
                ForEach(LaunchMode.allCases, id: \.self) { Text($0.rawValue).tag($0) }
            }
            if model.mode == .home {
                Text("The iOS 6 Home Screen is experimental; its data resets on exit.")
                    .foregroundStyle(.secondary)
            } else {
                Text("Photos, settings, and app saves stay on this Mac between launches.")
                    .foregroundStyle(.secondary)
            }
            if model.mode == .safari {
                TextField("Initial web address (optional)", text: $model.webAddress)
            }
            if model.mode == .local {
                VStack(alignment: .leading, spacing: 6) {
                    TextField("IPA or app bundle", text: $model.application)
                        .accessibilityLabel("Local app path")
                    HStack {
                        Button("Choose IPA…") { model.chooseApp(bundle: false) }
                        Button("Choose App Bundle…") { model.chooseApp(bundle: true) }
                    }
                    TextField("Guest environment (NAME=VALUE)", text: $model.guestEnvironment)
                    Toggle("Experimental iOS 6 OpenGL ES", isOn: $model.gles)
                    Toggle("Experimental iOS 6 OpenAL sound effects", isOn: $model.openAL)
                    Toggle("Experimental iOS 6 AudioQueue music", isOn: $model.audioQueue)
                }
            }
            HStack(spacing: 8) {
                Slider(value: batterySlider, in: 0...100, step: 1) { Text("Battery level") }
                    .accessibilityValue("\(batteryLevel) percent")
                Stepper(value: $batteryLevel, in: 0...100) {
                    Text("\(batteryLevel)%").monospacedDigit().frame(minWidth: 42, alignment: .trailing)
                }
                .fixedSize()
                .accessibilityLabel("Adjust battery by one percent")
                .accessibilityValue("\(batteryLevel) percent")
            }
            Picker("Battery state", selection: $batteryPower) {
                ForEach(BatteryPower.allCases, id: \.self) { Text($0.title).tag($0) }
            }
            Toggle("Show battery percentage", isOn: $batteryPercentage)
            Toggle("Allow guest network access", isOn: $networkEnabled)
            Divider()
            HStack(spacing: 12) {
                Text(model.status).foregroundStyle(.secondary)
                Spacer(minLength: 8)
                Button("Show Log") { model.showLog() }.disabled(model.log == nil)
                Button("Launch") {
                    model.launch(batteryLevel: batteryLevel, batteryPower: batteryPower,
                                 batteryPercentage: batteryPercentage, network: networkEnabled)
                }
                .keyboardShortcut(.defaultAction).disabled(model.busy)
            }
        }
        .padding(20)
        .frame(width: 535)
    }
}

@main
private struct PortQuarryLauncher: App {
    @NSApplicationDelegateAdaptor private var lifecycle: Lifecycle

    init() {
        let arguments = CommandLine.arguments.dropFirst().filter { !$0.hasPrefix("-psn_") }
        guard !arguments.isEmpty else { return }
        let path = emulatorExecutable.path
        var argv = ([path] + arguments).map { strdup($0) }
        if argv.allSatisfy({ $0 != nil }) {
            argv.append(nil)
            path.withCString { _ = execv($0, &argv) }
        }
        perror("PortQuarry")
        exit(1)
    }

    var body: some Scene {
        Window("PortQuarry", id: "launcher") {
            LauncherView(model: lifecycle.model)
        }
        .windowResizability(.contentSize)
    }
}

@MainActor
private final class Lifecycle: NSObject, NSApplicationDelegate {
    let model = LauncherModel()

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        model.canClose() ? .terminateNow : .terminateCancel
    }
}
