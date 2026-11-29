import SwiftUI
import UniformTypeIdentifiers

@main
struct PortQuarryApp: App {
    @StateObject private var session = GuestSession.shared
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(session)
                .onAppear { session.start() }
        }
        .onChange(of: scenePhase) { phase in
            // In the background the Home screen is saved, so that a later launch can go on from it.
            switch phase {
            case .background: session.putAway()
            case .active: session.takeUp()
            default: break
            }
        }
    }
}

/// The app opens on the guest's Home screen. Everything else is behind the gear button: other
/// ways to start, imported apps, options, the firmware, and where to send feedback.
struct ContentView: View {
    @EnvironmentObject private var session: GuestSession
    @ObservedObject private var installer = FirmwareInstaller.shared
    @AppStorage("guestNetwork") private var network = false
    @AppStorage("sound") private var sound = true
    @State private var autorunDone = false
    @State private var homeStarted = false
    @State private var showsSettings = false

    var body: some View {
        Group {
            switch session.phase {
            case .running(let title):
                ScreenView(title: title, showsSettings: $showsSettings)
            default:
                if session.firmware == nil {
                    SetupView(showsSettings: $showsSettings)
                } else {
                    StartView(showsSettings: $showsSettings)
                }
            }
        }
        .sheet(isPresented: $showsSettings) {
            NavigationStack {
                SettingsView()
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) { Button("Done") { showsSettings = false } }
                    }
            }
            .environmentObject(session)
        }
        .onAppear { UpdateChecker.shared.check() }
        .onChange(of: session.phase) { phase in
            guard phase == .idle else { return }
            let environment = ProcessInfo.processInfo.environment
            if !autorunDone {
                // Lets automated runs open a guest without touching the screen.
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
                case "buzzbee": if let game = session.includedGames.first { session.runApplication(game, network: network, sound: sound) }
                case let other?:
                    // system:<bundle identifier> opens any app of the firmware, for automated checks.
                    if other.hasPrefix("system:") {
                        let identifier = String(other.dropFirst("system:".count))
                        session.runSystemApp(identifier, title: identifier, network: network)
                    }
                default: break
                }
            }
            // Once per launch, and again right after the firmware has been installed: straight to the
            // Home screen. A guest that stops later leaves the start page, so it cannot loop.
            let automated = environment["PQ_AUTORUN"] != nil || environment["PQ_SCRIPT"] != nil
            if !homeStarted, !automated, session.firmware != nil, !session.hasPendingStart {
                homeStarted = true
                session.runHome(network: network, sound: sound)
            }
        }
    }
}

/// The gear in the top right corner of every page.
struct SettingsButton: View {
    @Binding var showsSettings: Bool

    var body: some View {
        Button {
            showsSettings = true
        } label: {
            Image(systemName: "gearshape").font(.title3).frame(width: 44, height: 44)
        }
        .accessibilityLabel("Settings")
    }
}

/// First launch: there is no iOS 6 yet.
struct SetupView: View {
    @EnvironmentObject private var session: GuestSession
    @Binding var showsSettings: Bool

    var body: some View {
        NavigationStack {
            List {
                Section {
                    if session.bundledFirmware != nil {
                        Label("Preparing iOS 6.0", systemImage: "shippingbox")
                        Text("The bundled system is unpacked once, on first launch.")
                            .font(.footnote).foregroundStyle(.secondary)
                    } else {
                        Label("iOS 6 is not installed yet", systemImage: "arrow.down.circle")
                        Text("PortQuarry downloads the iPhone 4 firmware from Apple (930 MB) and unpacks it on this device. About 1 GB stays installed. The Home screen opens when it is done.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                    FirmwareControls()
                }
            }
            .navigationTitle("PortQuarry")
            .toolbar { ToolbarItem(placement: .topBarTrailing) { SettingsButton(showsSettings: $showsSettings) } }
        }
    }
}

/// Shown while the runtime starts and after a guest has stopped.
struct StartView: View {
    @EnvironmentObject private var session: GuestSession
    @Binding var showsSettings: Bool
    @AppStorage("guestNetwork") private var network = false
    @AppStorage("sound") private var sound = true

    var body: some View {
        NavigationStack {
            VStack(spacing: 20) {
                Spacer()
                switch session.phase {
                case .starting:
                    ProgressView("Starting")
                case .importing(let progress):
                    ProgressView(value: progress) { Text("Importing firmware") }.padding(.horizontal, 40)
                case .installing(let label, let progress):
                    ProgressView(value: progress) { Text(label) }.padding(.horizontal, 40)
                default:
                    Button {
                        session.runHome(network: network, sound: sound)
                    } label: {
                        Label("Home Screen", systemImage: "square.grid.3x3.fill").font(.headline).padding(.horizontal, 12)
                    }
                    .buttonStyle(.borderedProminent).controlSize(.large)
                    Text("Starts the original lock screen. Slide to unlock, open apps from their icons, and press the Home button below the screen to go back.")
                        .font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.center).padding(.horizontal, 32)
                    if case .failed(let message) = session.phase {
                        Text(message).font(.footnote).foregroundStyle(.red).multilineTextAlignment(.center).padding(.horizontal, 32)
                    }
                }
                Spacer()
                Spacer()
            }
            .navigationTitle("PortQuarry")
            .toolbar { ToolbarItem(placement: .topBarTrailing) { SettingsButton(showsSettings: $showsSettings) } }
        }
    }
}

/// Download, key entry, progress and file choice for the firmware; used on first launch and in Settings.
struct FirmwareControls: View {
    @EnvironmentObject private var session: GuestSession
    @ObservedObject private var installer = FirmwareInstaller.shared
    @State private var showsPicker = false

    private var busy: Bool {
        if installer.isWorking { return true }
        switch session.phase {
        case .idle, .failed, .running: return false
        default: return true
        }
    }

    var body: some View {
        Group {
            if session.bundledFirmware == nil {
                controls
            }
            ForEach(session.firmwareArchives, id: \.self) { archive in
                Button("Import \(archive.lastPathComponent)") { session.switchTo { session.importFirmware(archive) } }
                    .disabled(busy)
            }
            if case .importing(let progress) = session.phase {
                ProgressView(value: progress) { Text("Importing firmware") }
            }
            if case .installing(let label, let progress) = session.phase {
                ProgressView(value: progress) { Text(label) }
            }
        }
        // Archives have no reliable uniform type, so any file can be picked.
        .fileImporter(isPresented: $showsPicker, allowedContentTypes: [.item]) { result in
            guard case .success(let url) = result else { return }
            session.switchTo {
                if url.pathExtension.lowercased() == "ipsw" {
                    installer.install(package: url, removeWhenDone: false)
                } else {
                    session.importPickedFirmware(url)
                }
            }
        }
    }

    @ViewBuilder private var controls: some View {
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
            Button(session.firmware == nil ? "Choose a Firmware File…" : "Replace Firmware…") { showsPicker = true }
                .disabled(busy)
        }
    }
}

struct ScreenView: View {
    @EnvironmentObject private var session: GuestSession
    @AppStorage("guestNetwork") private var network = false
    @AppStorage("sound") private var sound = true
    let title: String
    @Binding var showsSettings: Bool
    private let guestSize = CGSize(width: 320, height: 480)

    var body: some View {
        VStack(spacing: 12) {
            HStack {
                Text(title).font(.headline)
                Text("\(session.framesPerSecond) fps").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                Spacer()
                SettingsButton(showsSettings: $showsSettings)
            }
            .padding(.leading).padding(.trailing, 6)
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
                if session.runsHome {
                    session.button("home", down: true)
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.09) { session.button("home", down: false) }
                } else {
                    // An app opened by itself has no SpringBoard to go back to: the button opens the Home screen.
                    session.switchTo { session.runHome(network: network, sound: sound) }
                }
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
