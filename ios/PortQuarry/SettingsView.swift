import SwiftUI
import UIKit

/// Options, where to report a problem, and where to talk to other people who run PortQuarry.
struct SettingsView: View {
    @EnvironmentObject private var session: GuestSession
    @Environment(\.openURL) private var openURL
    @AppStorage("guestNetwork") private var network = false
    @AppStorage("sound") private var sound = true
    @AppStorage("safariAddress") private var safariAddress = "http://info.cern.ch/"

    static let discord = URL(string: "https://discord.gg/eGzEaP6TzR")!
    static let telegram = URL(string: "https://t.me/atomsprout")!
    static let project = URL(string: "https://github.com/atomsprout/portquarry")!

    var body: some View {
        List {
            Section("Options") {
                TextField("Safari address", text: $safariAddress)
                    .keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                Toggle("Guest network access", isOn: $network)
                Toggle("Game sound", isOn: $sound)
            }
            Section {
                Button {
                    openURL(Report.issueURL(session: session))
                } label: {
                    Label("Report a Problem…", systemImage: "ladybug")
                }
            } header: {
                Text("Feedback")
            } footer: {
                Text("Opens a new GitHub issue in the browser with the lines below filled in. Nothing is sent until you submit it there; a GitHub account is needed.\n\n\(Report.details(session: session))")
            }
            Section {
                Link(destination: Self.discord) { Label("Discord", systemImage: "bubble.left.and.bubble.right") }
                Link(destination: Self.telegram) { Label("Telegram", systemImage: "paperplane") }
            } header: {
                Text("Community")
            } footer: {
                Text("Questions, quick feedback, and news about new versions.")
            }
            Section("About") {
                LabeledContent("Version", value: Report.version)
                Link(destination: Self.project) { Label("Source Code on GitHub", systemImage: "chevron.left.forwardslash.chevron.right") }
            }
        }
        .navigationTitle("Settings")
        .navigationBarTitleDisplayMode(.inline)
    }
}

/// What a report says about this device and this copy of the app.
enum Report {
    static var version: String {
        let info = Bundle.main.infoDictionary
        let short = info?["CFBundleShortVersionString"] as? String ?? "?"
        let build = info?["CFBundleVersion"] as? String ?? "?"
        return "\(short) (\(build))"
    }

    /// The hardware identifier, such as iPhone14,7.
    static var model: String {
        var system = utsname()
        uname(&system)
        return withUnsafeBytes(of: &system.machine) { bytes in
            String(decoding: bytes.prefix(while: { $0 != 0 }), as: UTF8.self)
        }
    }

    private static var thermal: String {
        switch ProcessInfo.processInfo.thermalState {
        case .nominal: return "nominal"
        case .fair: return "fair"
        case .serious: return "serious"
        case .critical: return "critical"
        @unknown default: return "unknown"
        }
    }

    static func details(session: GuestSession) -> String {
        let memory = Double(ProcessInfo.processInfo.physicalMemory) / 1_073_741_824
        var lines = [
            "PortQuarry \(version)",
            "\(UIDevice.current.systemName) \(UIDevice.current.systemVersion), \(model)",
            String(format: "Memory %.1f GB, thermal state %@", memory, thermal),
            "Firmware: \(session.firmware == nil ? "not installed" : "iOS 6.0 (10A403) installed")",
        ]
        if case .failed(let message) = session.phase {
            lines.append("Last session: \(message.prefix(300))")
        }
        return lines.joined(separator: "\n")
    }

    static func issueURL(session: GuestSession) -> URL {
        let body = """
        **What happened**


        **What you did before it happened**


        **System**
        \(details(session: session))
        """
        var components = URLComponents(string: "https://github.com/atomsprout/portquarry/issues/new")!
        components.queryItems = [URLQueryItem(name: "body", value: body)]
        return components.url!
    }
}
