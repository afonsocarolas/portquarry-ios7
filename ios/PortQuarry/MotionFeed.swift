import CoreMotion
import UIKit

/// Feeds the guest the device's motion: the orientation whenever it changes, and the accelerometer
/// gyroscope and magnetometer while the app in front asks for readings. Both are relative to the guest screen, which turns with
/// the host's interface on iPad and stays upright on iPhone. It also passes on the battery, which
/// the guest's status bar shows.
@MainActor
final class MotionFeed {
    static let shared = MotionFeed()

    private let motion = CMMotionManager()
    private let readings = OperationQueue()
    private var poll: Timer?
    private var observers: [NSObjectProtocol] = []
    /// The interface's turn from portrait, in quarter turns counterclockwise, read on the main thread.
    private var interfaceTurns = 0

    private init() {
        readings.name = "PortQuarry accelerometer"
        readings.maxConcurrentOperationCount = 1
    }

    func start() {
        guard poll == nil else { return }
        UIDevice.current.beginGeneratingDeviceOrientationNotifications()
        UIDevice.current.isBatteryMonitoringEnabled = true
        observers = [UIDevice.orientationDidChangeNotification, UIDevice.batteryLevelDidChangeNotification,
                     UIDevice.batteryStateDidChangeNotification].map { name in
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { _ in
                MainActor.assumeIsolated { MotionFeed.shared.update() }
            }
        }
        // The guest asks for readings from inside its own thread, so check a few times a second.
        poll = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { _ in
            MainActor.assumeIsolated { MotionFeed.shared.update() }
        }
        update()
    }

    func stop() {
        poll?.invalidate()
        poll = nil
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        UIDevice.current.endGeneratingDeviceOrientationNotifications()
        UIDevice.current.isBatteryMonitoringEnabled = false
        motion.stopAccelerometerUpdates()
        motion.stopGyroUpdates()
        motion.stopMagnetometerUpdates()
    }

    private func update() {
        interfaceTurns = Self.turns(of: Self.interfaceOrientation)
        if let orientation = Self.guestOrientation(UIDevice.current.orientation, interfaceTurns: interfaceTurns) {
            pq_guest_orientation(orientation)
        }
        postBattery()
        updateGyro()
        updateMagnetometer()
        let interval = pq_guest_accelerometer_interval()
        guard interval > 0, motion.isAccelerometerAvailable else {
            if motion.isAccelerometerActive { motion.stopAccelerometerUpdates() }
            return
        }
        if motion.isAccelerometerActive && abs(motion.accelerometerUpdateInterval - interval) < 0.0005 { return }
        motion.stopAccelerometerUpdates()
        motion.accelerometerUpdateInterval = interval
        let turns = interfaceTurns
        motion.startAccelerometerUpdates(to: readings) { data, _ in
            guard let acceleration = data?.acceleration else { return }
            // CoreMotion and iOS 6's UIAccelerometer use the same axes and units (g).
            let (x, y) = Self.rotate(x: acceleration.x, y: acceleration.y, turns: turns)
            pq_guest_acceleration(Float(x), Float(y), Float(acceleration.z))
        }
    }

    /// Runs the gyroscope while the app in front reads it through Core Motion.
    private func updateGyro() {
        let interval = pq_guest_gyro_interval()
        guard interval > 0, motion.isGyroAvailable else {
            if motion.isGyroActive { motion.stopGyroUpdates() }
            return
        }
        if motion.isGyroActive && abs(motion.gyroUpdateInterval - interval) < 0.0005 { return }
        motion.stopGyroUpdates()
        motion.gyroUpdateInterval = interval
        let turns = interfaceTurns
        motion.startGyroUpdates(to: readings) { data, _ in
            guard let rate = data?.rotationRate else { return }
            // Radians a second about the device's axes, as iOS 6 reports them; the rotation turns
            // with the interface as the acceleration does.
            let (x, y) = Self.rotate(x: rate.x, y: rate.y, turns: turns)
            pq_guest_rotation(Float(x), Float(y), Float(rate.z))
        }
    }

    /// Runs the magnetometer while the app in front reads it through Core Motion.
    private func updateMagnetometer() {
        let interval = pq_guest_magnetometer_interval()
        guard interval > 0, motion.isMagnetometerAvailable else {
            if motion.isMagnetometerActive { motion.stopMagnetometerUpdates() }
            return
        }
        if motion.isMagnetometerActive && abs(motion.magnetometerUpdateInterval - interval) < 0.0005 { return }
        motion.stopMagnetometerUpdates()
        motion.magnetometerUpdateInterval = interval
        let turns = interfaceTurns
        motion.startMagnetometerUpdates(to: readings) { data, _ in
            guard let field = data?.magneticField else { return }
            // Microtesla along the device's axes, as iOS 6 reports them.
            let (x, y) = Self.rotate(x: field.x, y: field.y, turns: turns)
            pq_guest_magnetic_field(Float(x), Float(y), Float(field.z))
        }
    }

    /// The bridge keeps the last report, so posting the same values again costs nothing.
    private func postBattery() {
        let device = UIDevice.current
        // The simulator, and a device that can't tell, reports an unknown state and level -1.
        guard device.batteryState != .unknown, device.batteryLevel >= 0 else { return }
        let state: UInt32 = switch device.batteryState {
        case .charging: 1
        case .full: 2
        default: 0
        }
        pq_guest_battery(UInt32((device.batteryLevel * 100).rounded()), state)
    }

    private static var interfaceOrientation: UIInterfaceOrientation {
        UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.interfaceOrientation }.first ?? .portrait
    }

    /// How far the interface is turned from portrait, counterclockwise, in quarter turns. An
    /// interface in landscape right sits on a device turned to landscape left, and the other way round.
    nonisolated static func turns(of orientation: UIInterfaceOrientation) -> Int {
        switch orientation {
        case .landscapeRight: return 1
        case .portraitUpsideDown: return 2
        case .landscapeLeft: return 3
        default: return 0
        }
    }

    /// The device's orientation as the guest screen sees it, as a UIDeviceOrientation (1 to 6).
    nonisolated static func guestOrientation(_ device: UIDeviceOrientation, interfaceTurns: Int) -> UInt32? {
        let upright: [UIDeviceOrientation] = [.portrait, .landscapeLeft, .portraitUpsideDown, .landscapeRight]
        switch device {
        case .faceUp, .faceDown: return UInt32(device.rawValue)
        case _ where upright.contains(device):
            let turned = upright[(upright.firstIndex(of: device)! - interfaceTurns + 4) % 4]
            return UInt32(turned.rawValue)
        default: return nil
        }
    }

    /// Turns a reading from the device's axes to the guest screen's.
    nonisolated static func rotate(x: Double, y: Double, turns: Int) -> (Double, Double) {
        switch turns {
        case 1: return (-y, x)
        case 2: return (-x, -y)
        case 3: return (y, -x)
        default: return (x, y)
        }
    }
}
