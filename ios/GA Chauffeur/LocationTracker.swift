import CoreLocation
import Foundation
import UIKit

/// Native iOS CoreLocation background GPS engine.
/// Posts coordinates directly to GA Dispatch via URLSession even when the iPhone screen is locked
/// or when Waze / Google Maps is in the foreground.
final class LocationTracker: NSObject, CLLocationManagerDelegate {
    static let shared = LocationTracker()

    struct StatusUpdate {
        let active: Bool
        let armed: Bool
        let message: String
    }

    var onStatusChange: ((StatusUpdate) -> Void)?

    private let endpointURL = URL(string: "https://dispatch.gachauffeurs.co.uk/api/driver/location")!
    private let tokenDefaultsKey = "ga_driver_native_token"
    private let activeDefaultsKey = "ga_driver_native_trip_active"

    private let manager = CLLocationManager()
    private let session: URLSession
    private var driverToken: String = ""
    private var isTracking: Bool = false
    private var lastPostedAt: Date = .distantPast
    private var lastPostedLocation: CLLocation?
    private let minIntervalSeconds: TimeInterval = 15.0
    private let forceDistanceMeters: CLLocationDistance = 60.0

    private override init() {
        let config = URLSessionConfiguration.default
        config.timeoutIntervalForRequest = 12
        config.waitsForConnectivity = true
        self.session = URLSession(configuration: config)
        super.init()

        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyBestForNavigation
        manager.activityType = .automotiveNavigation
        manager.distanceFilter = 20
        manager.pausesLocationUpdatesAutomatically = false
        if Bundle.main.object(forInfoDictionaryKey: "UIBackgroundModes") is [String] {
            manager.allowsBackgroundLocationUpdates = true
        }
        manager.showsBackgroundLocationIndicator = true

        self.driverToken = UserDefaults.standard.string(forKey: tokenDefaultsKey) ?? ""
    }

    func handleBridgeCommand(action: String, token: String, activeTrip: Bool) {
        if !token.isEmpty {
            driverToken = token
            UserDefaults.standard.set(token, forKey: tokenDefaultsKey)
        }
        switch action {
        case "start":
            startTracking()
        case "stop":
            stopTracking(notifyServer: true, armed: false, message: "Background GPS paused.")
        default:
            if activeTrip {
                startTracking()
            } else {
                stopTracking(
                    notifyServer: isTracking,
                    armed: true,
                    message: "Background GPS armed — starts automatically when you swipe En route."
                )
            }
        }
    }

    func resumeIfActiveTripPersisted() {
        let savedToken = UserDefaults.standard.string(forKey: tokenDefaultsKey) ?? ""
        let wasActive = UserDefaults.standard.bool(forKey: activeDefaultsKey)
        if !savedToken.isEmpty && wasActive {
            driverToken = savedToken
            startTracking()
        }
    }

    func startTracking() {
        guard !driverToken.isEmpty else { return }
        UserDefaults.standard.set(true, forKey: activeDefaultsKey)

        let auth = manager.authorizationStatus
        switch auth {
        case .notDetermined:
            manager.requestWhenInUseAuthorization()
            emitStatus(StatusUpdate(active: false, armed: true, message: "Please allow Location access ('Always') for background route tracking."))
            return
        case .authorizedWhenInUse:
            // Upgrade to Always so GPS keeps recording when screen is locked or using Waze/Google Maps
            manager.requestAlwaysAuthorization()
        case .denied, .restricted:
            emitStatus(StatusUpdate(
                active: false,
                armed: false,
                message: "Location permission denied. Open iPhone Settings → GA Chauffeur → Location → Always."
            ))
            return
        case .authorizedAlways:
            break
        @unknown default:
            break
        }

        if !isTracking {
            isTracking = true
            lastPostedAt = .distantPast
            lastPostedLocation = nil
            manager.startUpdatingLocation()
        }
        let hint = (manager.authorizationStatus == .authorizedAlways)
            ? "Native iOS background GPS active — continues with screen locked or in Waze/Maps."
            : "GPS active. Set iPhone Settings → GA Chauffeur → Location → 'Always' for screen-locked tracking."
        emitStatus(StatusUpdate(active: true, armed: true, message: hint))
    }

    func stopTracking(notifyServer: Bool, armed: Bool, message: String) {
        let wasTracking = isTracking
        isTracking = false
        UserDefaults.standard.set(false, forKey: activeDefaultsKey)
        manager.stopUpdatingLocation()
        lastPostedLocation = nil
        emitStatus(StatusUpdate(active: false, armed: armed, message: message))

        if notifyServer && wasTracking && !driverToken.isEmpty {
            postJSON([
                "token": driverToken,
                "sharing": false
            ])
        }
    }

    // MARK: - CLLocationManagerDelegate

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let status = manager.authorizationStatus
        if status == .authorizedWhenInUse {
            manager.requestAlwaysAuthorization()
        }
        if UserDefaults.standard.bool(forKey: activeDefaultsKey) {
            if status == .authorizedAlways || status == .authorizedWhenInUse {
                startTracking()
            } else if status == .denied || status == .restricted {
                stopTracking(
                    notifyServer: false,
                    armed: false,
                    message: "Location permission denied. Enable 'Always' in iPhone Settings → GA Chauffeur."
                )
            }
        }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard isTracking, !driverToken.isEmpty else { return }
        guard let latest = locations.last else { return }
        if latest.horizontalAccuracy < 0 || latest.horizontalAccuracy > 120 { return }
        if abs(latest.timestamp.timeIntervalSinceNow) > 30 { return }

        let now = Date()
        let elapsed = now.timeIntervalSince(lastPostedAt)
        let moved = lastPostedLocation.map { latest.distance(from: $0) } ?? Double.greatestFiniteMagnitude

        guard elapsed >= minIntervalSeconds || moved >= forceDistanceMeters else { return }
        lastPostedAt = now
        lastPostedLocation = latest

        var payload: [String: Any] = [
            "token": driverToken,
            "sharing": true,
            "active_trip_only": true,
            "latitude": latest.coordinate.latitude,
            "longitude": latest.coordinate.longitude,
            "accuracy": latest.horizontalAccuracy
        ]
        if latest.speed > 1.0 && latest.course >= 0 && latest.course < 360 {
            payload["heading"] = latest.course
        }

        postJSON(payload) { [weak self] statusCode in
            guard let self = self else { return }
            if statusCode == 409 {
                // Server reports no active trip (e.g. completed from Dispatch) -> stop tracking to save battery
                DispatchQueue.main.async {
                    self.stopTracking(
                        notifyServer: false,
                        armed: true,
                        message: "Trip completed — background GPS standing by for next job."
                    )
                }
            } else if statusCode == 200 {
                let fmt = DateFormatter()
                fmt.dateFormat = "HH:mm:ss"
                let stamp = fmt.string(from: Date())
                self.emitStatus(StatusUpdate(
                    active: true,
                    armed: true,
                    message: "Background GPS active · last fix \(stamp) (works with screen locked / Waze)"
                ))
            }
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        if let clErr = error as? CLError, clErr.code == .denied {
            stopTracking(
                notifyServer: false,
                armed: false,
                message: "Location permission declined. Enable 'Always' in iPhone Settings."
            )
        }
    }

    private func postJSON(_ payload: [String: Any], completion: ((Int) -> Void)? = nil) {
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else { return }
        var request = URLRequest(url: endpointURL)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("GAChauffeur-iOS/1.0", forHTTPHeaderField: "User-Agent")
        request.httpBody = body

        var bgTask: UIBackgroundTaskIdentifier = .invalid
        bgTask = UIApplication.shared.beginBackgroundTask(withName: "GALocationUpload") {
            if bgTask != .invalid {
                UIApplication.shared.endBackgroundTask(bgTask)
                bgTask = .invalid
            }
        }

        let task = session.dataTask(with: request) { _, response, _ in
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            completion?(code)
            if bgTask != .invalid {
                UIApplication.shared.endBackgroundTask(bgTask)
                bgTask = .invalid
            }
        }
        task.resume()
    }

    private func emitStatus(_ status: StatusUpdate) {
        DispatchQueue.main.async { [weak self] in
            self?.onStatusChange?(status)
        }
    }
}
