import UIKit
import UserNotifications
import WebKit

final class DriverWebViewController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    private let driverURL = URL(string: "https://dispatch.gachauffeurs.co.uk/driver")!
    private var webView: WKWebView!
    private let refreshControl = UIRefreshControl()
    private let offlineBanner = UIView()
    private let offlineLabel = UILabel()

    override var preferredStatusBarStyle: UIStatusBarStyle {
        .lightContent
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor(red: 18/255, green: 23/255, blue: 21/255, alpha: 1)

        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        config.allowsInlineMediaPlayback = true
        config.userContentController.add(self, name: "gaNativeLocation")
        config.userContentController.add(self, name: "gaNativeNotify")

        webView = WKWebView(frame: .zero, configuration: config)
        webView.translatesAutoresizingMaskIntoConstraints = false
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.isOpaque = false
        webView.backgroundColor = view.backgroundColor
        webView.scrollView.backgroundColor = view.backgroundColor
        webView.scrollView.contentInsetAdjustmentBehavior = .never
        webView.allowsBackForwardNavigationGestures = false

        refreshControl.tintColor = UIColor(red: 201/255, green: 184/255, blue: 148/255, alpha: 1)
        refreshControl.addTarget(self, action: #selector(handlePullToRefresh), for: .valueChanged)
        webView.scrollView.refreshControl = refreshControl

        view.addSubview(webView)
        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: view.topAnchor),
            webView.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            webView.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: view.trailingAnchor)
        ])

        setupOfflineBanner()

        LocationTracker.shared.onStatusChange = { [weak self] status in
            self?.pushNativeStatusToWeb(status)
        }

        webView.load(URLRequest(url: driverURL))
    }

    private func setupOfflineBanner() {
        offlineBanner.translatesAutoresizingMaskIntoConstraints = false
        offlineBanner.backgroundColor = UIColor(red: 127/255, green: 29/255, blue: 29/255, alpha: 0.96)
        offlineBanner.isHidden = true

        offlineLabel.translatesAutoresizingMaskIntoConstraints = false
        offlineLabel.textColor = .white
        offlineLabel.font = .systemFont(ofSize: 13, weight: .semibold)
        offlineLabel.numberOfLines = 0
        offlineLabel.textAlignment = .center
        offlineLabel.text = "No connection to GA Dispatch. Pull down to retry."

        offlineBanner.addSubview(offlineLabel)
        view.addSubview(offlineBanner)

        NSLayoutConstraint.activate([
            offlineBanner.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            offlineBanner.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            offlineBanner.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            offlineLabel.topAnchor.constraint(equalTo: offlineBanner.topAnchor, constant: 10),
            offlineLabel.bottomAnchor.constraint(equalTo: offlineBanner.bottomAnchor, constant: -10),
            offlineLabel.leadingAnchor.constraint(equalTo: offlineBanner.leadingAnchor, constant: 14),
            offlineLabel.trailingAnchor.constraint(equalTo: offlineBanner.trailingAnchor, constant: -14)
        ])
    }

    @objc private func handlePullToRefresh() {
        if webView.url == nil {
            webView.load(URLRequest(url: driverURL))
        } else {
            webView.reload()
        }
    }

    private func pushNativeStatusToWeb(_ status: LocationTracker.StatusUpdate) {
        let payload: [String: Any] = [
            "active": status.active,
            "armed": status.armed,
            "message": status.message
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: payload),
              let json = String(data: data, encoding: .utf8) else { return }
        webView.evaluateJavaScript("window.onNativeLocationStatus && window.onNativeLocationStatus(\(json));", completionHandler: nil)
    }

    // MARK: - WKScriptMessageHandler

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        let origin = message.frameInfo.securityOrigin
        guard origin.protocol == "https", origin.host == driverURL.host else { return }
        guard let body = message.body as? [String: Any] else { return }

        if message.name == "gaNativeLocation" {
            let action = (body["action"] as? String) ?? "idle"
            let token = (body["token"] as? String) ?? ""
            let activeTrip = (body["active_trip"] as? Bool) ?? false
            LocationTracker.shared.handleBridgeCommand(action: action, token: token, activeTrip: activeTrip)
            return
        }

        if message.name == "gaNativeNotify" {
            handleNativeNotify(body)
        }
    }

    private func handleNativeNotify(_ body: [String: Any]) {
        let action = (body["action"] as? String) ?? "status"
        let center = UNUserNotificationCenter.current()

        if action == "status" {
            center.getNotificationSettings { [weak self] settings in
                let enabled = settings.authorizationStatus == .authorized || settings.authorizationStatus == .provisional
                self?.pushNativeNotifyStatusToWeb(enabled: enabled, message: nil)
            }
            return
        }

        if action == "enable" {
            center.requestAuthorization(options: [.alert, .sound, .badge]) { [weak self] granted, _ in
                if granted {
                    let content = UNMutableNotificationContent()
                    content.title = "GA Chauffeur Notifications Active"
                    content.body = "You will receive native alerts for new bookings, journey updates, and Dispatch messages."
                    content.sound = .default
                    let req = UNNotificationRequest(identifier: "ga-notify-enabled", content: content, trigger: nil)
                    center.add(req, withCompletionHandler: nil)
                    self?.pushNativeNotifyStatusToWeb(enabled: true, message: "✅ iPhone notifications enabled.")
                } else {
                    self?.pushNativeNotifyStatusToWeb(
                        enabled: false,
                        message: "Notifications are blocked. Open iPhone Settings → GA Chauffeur → Notifications → Allow."
                    )
                }
            }
            return
        }

        if action == "notify" {
            let title = (body["title"] as? String) ?? "GA Chauffeur Update"
            let text = (body["body"] as? String) ?? "Open GA Chauffeur to review the update."
            let reqId = (body["id"] as? String) ?? "ga-alert-\(Int(Date().timeIntervalSince1970))"
            let content = UNMutableNotificationContent()
            content.title = title
            content.body = text
            content.sound = .default
            let req = UNNotificationRequest(identifier: reqId, content: content, trigger: nil)
            center.add(req, withCompletionHandler: nil)
        }
    }

    private func pushNativeNotifyStatusToWeb(enabled: Bool, message: String?) {
        var payload: [String: Any] = ["enabled": enabled]
        if let msg = message { payload["message"] = msg }
        guard let data = try? JSONSerialization.data(withJSONObject: payload),
              let json = String(data: data, encoding: .utf8) else { return }
        DispatchQueue.main.async { [weak self] in
            self?.webView.evaluateJavaScript("window.onNativeNotifyStatus && window.onNativeNotifyStatus(\(json));", completionHandler: nil)
        }
    }

    // MARK: - WKNavigationDelegate

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        refreshControl.endRefreshing()
        offlineBanner.isHidden = true
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        refreshControl.endRefreshing()
        if (error as NSError).code != NSURLErrorCancelled {
            offlineBanner.isHidden = false
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        refreshControl.endRefreshing()
        if (error as NSError).code != NSURLErrorCancelled {
            offlineBanner.isHidden = false
        }
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.allow)
            return
        }
        let scheme = (url.scheme ?? "").lowercased()
        // Open Phone, SMS, Mail, Waze, Google Maps, Heathrow Flight Status externally in native apps / Safari
        if ["tel", "sms", "mailto", "waze", "comgooglemaps"].contains(scheme) {
            UIApplication.shared.open(url, options: [:], completionHandler: nil)
            decisionHandler(.cancel)
            return
        }
        if scheme == "https" || scheme == "http" {
            let host = (url.host ?? "").lowercased()
            if host != (driverURL.host ?? "").lowercased() {
                UIApplication.shared.open(url, options: [:], completionHandler: nil)
                decisionHandler(.cancel)
                return
            }
        }
        decisionHandler(.allow)
    }

    // MARK: - WKUIDelegate (target="_blank" + JS alert/confirm/prompt)

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let url = navigationAction.request.url {
            UIApplication.shared.open(url, options: [:], completionHandler: nil)
        }
        return nil
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping () -> Void
    ) {
        let alert = UIAlertController(title: "GA Chauffeur", message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler() })
        present(alert, animated: true)
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (Bool) -> Void
    ) {
        let alert = UIAlertController(title: "GA Chauffeur", message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in completionHandler(false) })
        alert.addAction(UIAlertAction(title: "Confirm", style: .default) { _ in completionHandler(true) })
        present(alert, animated: true)
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptTextInputPanelWithPrompt prompt: String,
        defaultText: String?,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (String?) -> Void
    ) {
        let alert = UIAlertController(title: "GA Chauffeur", message: prompt, preferredStyle: .alert)
        alert.addTextField { tf in
            tf.text = defaultText
        }
        alert.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in completionHandler(nil) })
        alert.addAction(UIAlertAction(title: "Send", style: .default) { _ in
            completionHandler(alert.textFields?.first?.text ?? "")
        })
        present(alert, animated: true)
    }
}
