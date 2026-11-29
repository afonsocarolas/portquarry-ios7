import SwiftUI
import UniformTypeIdentifiers

@main
struct PortQuarryApp: App {
    @StateObject private var session = GuestSession.shared

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(session)
                .onAppear { session.start() }
        }
    }
}

struct ContentView: View {
    @EnvironmentObject private var session: GuestSession

    var body: some View {
        switch session.phase {
        case .running(let title):
            ScreenView(title: title)
        default:
            LauncherView()
        }
    }
}

struct LauncherView: View {
    @EnvironmentObject private var session: GuestSession
    @ObservedObject private var installer = FirmwareInstaller.shared
    @AppStorage("guestNetwork") private var network = false
    @AppStorage("sound") private var sound = true
    @AppStorage("safariAddress") private var safariAddress = "http://info.cern.ch/"
    @State private var autorunDone = false
    @State private var picking: Picking?
    @State private var showsPicker = false
    @State private var pickerError: String?

    private enum Picking { case firmware, application }

    var body: some View {
        NavigationStack {
            List {
                Section("Firmware") {
                    if let firmware = session.firmware {
                        Label("iOS 6.0 (10A403)", systemImage: "checkmark.circle.fill")
                        Text(firmware.path.hasPrefix(session.support.path) ? "Installed in this app" : firmware.lastPathComponent)
                            .font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                    } else {
                        if session.bundledFirmware != nil {
                            Label("Preparing iOS 6.0", systemImage: "shippingbox")
                            Text("The bundled system is unpacked once, on first launch.")
                                .font(.footnote).foregroundStyle(.secondary)
                        } else {
                            Label("iOS 6 is not installed yet", systemImage: "arrow.down.circle")
                            Text("PortQuarry downloads the iPhone 4 firmware from Apple (930 MB) and unpacks it on this device. About 1 GB stays installed.")
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                    }
                    if session.bundledFirmware == nil {
                        firmwareControls
                    }
                    ForEach(session.firmwareArchives, id: \.self) { archive in
                        Button("Import \(archive.lastPathComponent)") { session.importFirmware(archive) }
                            .disabled(busy)
                    }
                    if case .importing(let progress) = session.phase {
                        ProgressView(value: progress) { Text("Importing firmware") }
                    }
                    if case .installing(let label, let progress) = session.phase {
                        ProgressView(value: progress) { Text(label) }
                    }
                }
                Section {
                    Button {
                        session.runHome(network: network, sound: sound)
                    } label: {
                        Label("Home Screen", systemImage: "square.grid.3x3.fill").font(.headline)
                    }
                    .disabled(session.firmware == nil || busy)
                } footer: {
                    Text("Starts the original lock screen. Slide to unlock, open apps from their icons, and press the Home button below the screen to go back.")
                }
                Section("Open one app directly") {
                    Button("Settings") { session.runSettings(network: network) }
                    Button("Safari") {
                        let address = safariAddress.trimmingCharacters(in: .whitespaces)
                        session.runSystemApp("com.apple.mobilesafari", title: "Safari", network: true,
                                             url: address.isEmpty ? nil : address)
                    }
                    Button("Photos") { session.runSystemApp("com.apple.mobileslideshow", title: "Photos", network: network) }
                }
                .disabled(session.firmware == nil || busy)
                Section("Imported apps") {
                    let applications = session.applications
                    if applications.isEmpty {
                        Text("Add a decrypted .ipa built for iOS 6 or earlier.").font(.footnote).foregroundStyle(.secondary)
                    }
                    ForEach(applications, id: \.self) { application in
                        Button(application.deletingPathExtension().lastPathComponent) {
                            session.runApplication(application, network: network, sound: sound)
                        }
                        .disabled(session.firmware == nil || busy)
                        .swipeActions {
                            Button("Remove", role: .destructive) { session.removeApplication(application) }
                        }
                    }
                    Button("Add App…") {
                        picking = .application
                        showsPicker = true
                    }
                    .disabled(busy)
                    if let pickerError {
                        Text(pickerError).font(.footnote).foregroundStyle(.red)
                    }
                }
                Section("Options") {
                    TextField("Safari address", text: $safariAddress)
                        .keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                    Toggle("Guest network access", isOn: $network)
                    Toggle("Game sound", isOn: $sound)
                }
                if case .failed(let message) = session.phase {
                    Section("Last session") { Text(message).font(.footnote).foregroundStyle(.red) }
                }
                if case .starting = session.phase {
                    Section { ProgressView("Starting the runtime") }
                }
            }
            .navigationTitle("PortQuarry")
            // Archives and .ipa files have no reliable uniform types, so any file can be picked.
            .fileImporter(isPresented: $showsPicker, allowedContentTypes: [.item]) { result in
                pickerError = nil
                guard case .success(let url) = result else { return }
                switch picking {
                case .firmware:
                    if url.pathExtension.lowercased() == "ipsw" {
                        installer.install(package: url, removeWhenDone: false)
                    } else {
                        session.importPickedFirmware(url)
                    }
                case .application:
                    guard ["ipa", "app"].contains(url.pathExtension.lowercased()) else {
                        pickerError = "\(url.lastPathComponent) is not an .ipa file."
                        return
                    }
                    do { try session.addApplication(url) } catch { pickerError = error.localizedDescription }
                case nil:
                    break
                }
            }
        }
        .onChange(of: session.phase) { phase in
            // Lets automated runs open a guest without touching the launcher.
            guard phase == .idle, !autorunDone else { return }
            let environment = ProcessInfo.processInfo.environment
            if session.firmware == nil {
                // A bundled firmware unpacks itself; anything else waits for a button unless automation asks.
                let automatic = environment["PQ_AUTOIMPORT"] != nil ? session.firmwareArchives.first : nil
                if let archive = session.bundledFirmware ?? automatic {
                    session.importFirmware(archive)
                    return
                }
                if environment["PQ_AUTOINSTALL"] != nil, !installer.isWorking {
                    if let package = session.firmwarePackages.first {
                        installer.install(package: package, removeWhenDone: false)
                    } else {
                        installer.download()
                    }
                    return
                }
            }
            autorunDone = true
            if let script = environment["PQ_SCRIPT"] { session.runScript(script) }
            switch environment["PQ_AUTORUN"] {
            case "home": session.runHome(network: network, sound: sound)
            case "settings": session.runSettings(network: network)
            case "safari": session.runSystemApp("com.apple.mobilesafari", title: "Safari", network: true, url: environment["PQ_URL"])
            case "photos": session.runSystemApp("com.apple.mobileslideshow", title: "Photos", network: network)
            case "app": if let application = session.applications.first { session.runApplication(application, network: network, sound: sound) }
            case let other?:
                // system:<bundle identifier> opens any app of the firmware, for automated checks.
                if other.hasPrefix("system:") {
                    let identifier = String(other.dropFirst("system:".count))
                    session.runSystemApp(identifier, title: identifier, network: network)
                }
            default: break
            }
        }
    }

    private var busy: Bool {
        if installer.isWorking { return true }
        switch session.phase {
        case .idle, .failed: return false
        default: return true
        }
    }

    @ViewBuilder private var firmwareControls: some View {
        switch installer.stage {
        case .downloading(let progress):
            ProgressView(value: progress) {
                Text("Downloading from Apple · \(Int(progress * 930)) of 930 MB")
            }
            Button("Pause", role: .cancel) { installer.cancel() }
        case .lookingUpKey:
            ProgressView("Looking up the firmware key")
        case .needsKey(let reason):
            Text("The firmware key could not be looked up: \(reason) Paste the root file system key for iPhone3,1 10A403.")
                .font(.footnote).foregroundStyle(.secondary)
            TextField("72 hexadecimal characters", text: $installer.manualKey)
                .font(.footnote.monospaced()).textInputAutocapitalization(.never).autocorrectionDisabled()
            Button("Continue") { installer.continueWithManualKey() }
        default:
            if case .failed(let message) = installer.stage {
                Text(message).font(.footnote).foregroundStyle(.red)
            }
            if session.firmware == nil {
                Button("Download iOS 6.0 from Apple") { installer.download() }.disabled(busy)
                ForEach(session.firmwarePackages, id: \.self) { package in
                    Button("Install from \(package.lastPathComponent)") { installer.install(package: package, removeWhenDone: false) }
                        .disabled(busy)
                }
            }
            Button(session.firmware == nil ? "Choose a Firmware File…" : "Replace Firmware…") {
                picking = .firmware
                showsPicker = true
            }
            .disabled(busy)
        }
    }
}

struct ScreenView: View {
    @EnvironmentObject private var session: GuestSession
    let title: String
    private let guestSize = CGSize(width: 320, height: 480)

    var body: some View {
        VStack(spacing: 12) {
            HStack {
                Button("Close") { session.stop() }
                Spacer()
                Text(title).font(.headline)
                Spacer()
                Text("\(session.framesPerSecond) fps").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
            }
            .padding(.horizontal)
            GeometryReader { geometry in
                let scale = min(geometry.size.width / guestSize.width, geometry.size.height / guestSize.height)
                let size = CGSize(width: guestSize.width * scale, height: guestSize.height * scale)
                ZStack {
                    Color.black
                    if let image = session.image {
                        // Game frames arrive at the guest's own 320 × 480; keep their pixels sharp.
                        Image(decorative: image, scale: 1).resizable().interpolation(image.width <= 320 ? .none : .medium)
                    } else {
                        ProgressView().tint(.white)
                    }
                }
                .frame(width: size.width, height: size.height)
                .contentShape(Rectangle())
                .gesture(DragGesture(minimumDistance: 0, coordinateSpace: .local)
                    .onChanged { value in touch(value.location, scale: scale, ended: false) }
                    .onEnded { value in touch(value.location, scale: scale, ended: true) })
                .position(x: geometry.size.width / 2, y: geometry.size.height / 2)
            }
            Button {
                session.button("home", down: true)
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.09) { session.button("home", down: false) }
            } label: {
                Image(systemName: "square").font(.title2).frame(width: 64, height: 64)
                    .overlay(Circle().stroke(.secondary, lineWidth: 2))
            }
            .accessibilityLabel("Home")
            .padding(.bottom, 8)
        }
        .background(Color(white: 0.08).ignoresSafeArea())
        .preferredColorScheme(.dark)
    }

    @State private var touching = false

    private func touch(_ location: CGPoint, scale: CGFloat, ended: Bool) {
        let x = Int(min(319, max(0, location.x / scale)))
        let y = Int(min(479, max(0, location.y / scale)))
        if ended {
            session.touch("up", x: x, y: y)
            touching = false
        } else {
            session.touch(touching ? "move" : "down", x: x, y: y)
            touching = true
        }
    }
}
