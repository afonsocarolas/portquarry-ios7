import Foundation

enum RustFirmwareImport {
    private final class Progress {
        let update: (Double) -> Void

        init(_ update: @escaping (Double) -> Void) {
            self.update = update
        }
    }

    static func install(_ archive: URL, into generation: URL, progress: @escaping (Double) -> Void) -> String? {
        let handler = Unmanaged.passRetained(Progress(progress))
        defer { handler.release() }
        let update: pq_import_progress = { context, fraction in
            guard let context else { return }
            Unmanaged<Progress>.fromOpaque(context).takeUnretainedValue().update(fraction)
        }
        var error = [CChar](repeating: 0, count: 512)
        if pq_install_firmware(archive.path, generation.path, update, handler.toOpaque(), &error, error.count) {
            return nil
        }
        return String(cString: error)
    }
}
