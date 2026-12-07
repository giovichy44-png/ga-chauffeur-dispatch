import AppKit
import Security
import WebKit
import UserNotifications

final class DispatchApp: NSObject, NSApplicationDelegate, NSToolbarDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKDownloadDelegate, UNUserNotificationCenterDelegate {
    private let dispatchURL = URL(string: "https://dispatch.gachauffeurs.co.uk/")!
    private let invoicesURL = URL(string: "https://dispatch.gachauffeurs.co.uk/invoices.html")!
    private let keychainService = "uk.co.gachauffeurs.dispatch.login"
    private let gpsLogFolderName = "GA Chauffeur services jobs GPS tracking log"
    private var window: NSWindow?
    private var webView: WKWebView?
    private var pendingDownloadTargets: [ObjectIdentifier: (folder: String?, filename: String?)] = [:]
    private var savedDownloadURLs: [ObjectIdentifier: URL] = [:]

    private let tbBack = NSToolbarItem.Identifier("ga.nav.back")
    private let tbDispatch = NSToolbarItem.Identifier("ga.nav.dispatch")
    private let tbInvoices = NSToolbarItem.Identifier("ga.nav.invoices")
    private let tbReload = NSToolbarItem.Identifier("ga.nav.reload")

    func applicationDidFinishLaunching(_ notification: Notification) {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        configuration.userContentController.add(self, name: "dispatchAlerts")
        configuration.userContentController.add(self, name: "dispatchDownloads")
        configuration.userContentController.add(self, name: "dispatchKeychain")
        UNUserNotificationCenter.current().delegate = self

        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = true
        self.webView = webView

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1240, height: 820),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "GA Dispatch"
        window.minSize = NSSize(width: 520, height: 420)
        window.contentView = webView
        let toolbar = NSToolbar(identifier: "GADispatchToolbar")
        toolbar.delegate = self
        toolbar.displayMode = .iconAndLabel
        window.toolbar = toolbar
        window.center()
        window.makeKeyAndOrderFront(nil)
        self.window = window

        let mainMenu = NSMenu()
        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        let notificationsItem = appMenu.addItem(withTitle: "Enable Mac Notifications",
            action: #selector(enableNotifications), keyEquivalent: "")
        notificationsItem.target = self
        let openGpsFolderItem = appMenu.addItem(withTitle: "Open GPS Tracking Log Folder",
            action: #selector(openGpsTrackingFolder), keyEquivalent: "g")
        openGpsFolderItem.target = self
        let clearSavedLoginItem = appMenu.addItem(withTitle: "Clear Saved Mac Login",
            action: #selector(clearSavedKeychainLogin), keyEquivalent: "")
        clearSavedLoginItem.target = self
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit GA Dispatch", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        mainMenu.addItem(appItem)

        let navItem = NSMenuItem()
        let navMenu = NSMenu(title: "Navigate")
        let backItem = navMenu.addItem(withTitle: "Back", action: #selector(goBack), keyEquivalent: "[")
        backItem.target = self
        let goDispatchItem = navMenu.addItem(withTitle: "Go to Dispatch", action: #selector(goDispatch), keyEquivalent: "1")
        goDispatchItem.target = self
        let goInvoicesItem = navMenu.addItem(withTitle: "Go to Invoices", action: #selector(goInvoices), keyEquivalent: "2")
        goInvoicesItem.target = self
        let reloadItem = navMenu.addItem(withTitle: "Reload", action: #selector(reloadPage), keyEquivalent: "r")
        reloadItem.target = self
        navItem.submenu = navMenu
        mainMenu.addItem(navItem)

        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: "Edit")
        for (title, action, key) in [
            ("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
            ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")
        ] {
            editMenu.addItem(withTitle: title, action: Selector(action), keyEquivalent: key)
        }
        editItem.submenu = editMenu
        mainMenu.addItem(editItem)
        NSApplication.shared.mainMenu = mainMenu

        UNUserNotificationCenter.current().getNotificationSettings { settings in
            if settings.authorizationStatus == .notDetermined { self.requestNotifications() }
        }
        webView.load(URLRequest(url: dispatchURL))
        NSApplication.shared.activate(ignoringOtherApps: true)
    }

    @objc private func enableNotifications() {
        requestNotifications()
    }

    @objc private func openGpsTrackingFolder() {
        let dir = ensureDownloadDirectory(subfolder: gpsLogFolderName)
        NSWorkspace.shared.open(dir)
    }

    @objc private func goBack() {
        if let wv = webView, wv.canGoBack {
            wv.goBack()
        } else {
            webView?.load(URLRequest(url: dispatchURL))
        }
    }

    @objc private func goDispatch() {
        webView?.load(URLRequest(url: dispatchURL))
    }

    @objc private func goInvoices() {
        webView?.load(URLRequest(url: invoicesURL))
    }

    @objc private func reloadPage() {
        webView?.reload()
    }

    @objc private func clearSavedKeychainLogin() {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService
        ]
        SecItemDelete(query as CFDictionary)
    }

    private func saveKeychainCredentials(username: String, password: String) {
        clearSavedKeychainLogin()
        guard let data = password.data(using: .utf8) else { return }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: username,
            kSecValueData as String: data
        ]
        SecItemAdd(query as CFDictionary, nil)
    }

    private func loadKeychainCredentials() -> (username: String, password: String)? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecReturnAttributes as String: true,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess,
              let dict = item as? [String: Any],
              let account = dict[kSecAttrAccount as String] as? String,
              let data = dict[kSecValueData as String] as? Data,
              let password = String(data: data, encoding: .utf8) else { return nil }
        return (account, password)
    }

    func toolbarAllowedItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        [tbBack, tbDispatch, tbInvoices, .flexibleSpace, tbReload]
    }

    func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] {
        [tbBack, tbDispatch, tbInvoices, .flexibleSpace, tbReload]
    }

    func toolbar(_ toolbar: NSToolbar, itemForItemIdentifier itemIdentifier: NSToolbarItem.Identifier, willBeInsertedIntoToolbar flag: Bool) -> NSToolbarItem? {
        let item = NSToolbarItem(itemIdentifier: itemIdentifier)
        let btn = NSButton(title: "", target: self, action: nil)
        btn.bezelStyle = .texturedRounded
        switch itemIdentifier {
        case tbBack:
            item.label = "Back"
            btn.title = "← Back"
            btn.action = #selector(goBack)
        case tbDispatch:
            item.label = "Dispatch"
            btn.title = "Dispatch"
            btn.action = #selector(goDispatch)
        case tbInvoices:
            item.label = "Invoices"
            btn.title = "Invoices"
            btn.action = #selector(goInvoices)
        case tbReload:
            item.label = "Reload"
            btn.title = "↻ Reload"
            btn.action = #selector(reloadPage)
        default:
            return nil
        }
        item.view = btn
        return item
    }

    private func ensureDownloadDirectory(subfolder: String?) -> URL {
        let fm = FileManager.default
        let downloads = fm.urls(for: .downloadsDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Downloads", isDirectory: true)
        let targetDir: URL
        if let subfolder = subfolder, !subfolder.isEmpty {
            let safeFolder = subfolder.replacingOccurrences(of: "/", with: "-").replacingOccurrences(of: "..", with: "")
            targetDir = downloads.appendingPathComponent(safeFolder, isDirectory: true)
        } else {
            targetDir = downloads
        }
        try? fm.createDirectory(at: targetDir, withIntermediateDirectories: true)
        return targetDir
    }

    private func uniqueDestinationURL(in directory: URL, filename: String) -> URL {
        let fm = FileManager.default
        let cleanName = filename.replacingOccurrences(of: "/", with: "-")
        var candidate = directory.appendingPathComponent(cleanName)
        if !fm.fileExists(atPath: candidate.path) {
            return candidate
        }
        let ext = candidate.pathExtension
        let stem = candidate.deletingPathExtension().lastPathComponent
        var idx = 2
        while fm.fileExists(atPath: candidate.path) {
            let nextName = ext.isEmpty ? "\(stem) (\(idx))" : "\(stem) (\(idx)).\(ext)"
            candidate = directory.appendingPathComponent(nextName)
            idx += 1
        }
        return candidate
    }

    private func requestNotifications(playTest: Bool = false) {
        let center = UNUserNotificationCenter.current()
        center.requestAuthorization(options: [.alert, .sound]) { granted, _ in
            if granted {
                if playTest {
                    let content = UNMutableNotificationContent()
                    content.title = "GA Dispatch test notification"
                    content.body = "New booking alerts use this banner and sound."
                    content.sound = .default
                    center.add(UNNotificationRequest(identifier: "dispatch-test", content: content, trigger: nil))
                }
                return
            }
            DispatchQueue.main.async {
                let alert = NSAlert()
                alert.messageText = "Allow GA Dispatch notifications in System Settings"
                alert.informativeText = "Open Notifications, then choose GA Dispatch."
                if let window = self.window { alert.beginSheetModal(for: window) }
            }
        }
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        let origin = message.frameInfo.securityOrigin
        guard message.frameInfo.isMainFrame,
              origin.protocol == "https", origin.host == dispatchURL.host else { return }

        if message.name == "dispatchKeychain" {
            guard let body = message.body as? [String: Any],
                  let action = body["action"] as? String else { return }
            if action == "save",
               let user = body["username"] as? String, !user.isEmpty,
               let pass = body["password"] as? String, !pass.isEmpty {
                saveKeychainCredentials(username: user, password: pass)
            } else if action == "clear" {
                clearSavedKeychainLogin()
            } else if action == "load", let creds = loadKeychainCredentials() {
                if let payloadData = try? JSONSerialization.data(withJSONObject: ["username": creds.username, "password": creds.password]),
                   let jsonStr = String(data: payloadData, encoding: .utf8) {
                    DispatchQueue.main.async {
                        self.webView?.evaluateJavaScript("window.onMacKeychainCredentials && window.onMacKeychainCredentials(\(jsonStr))", completionHandler: nil)
                    }
                }
            }
            return
        }

        if message.name == "dispatchDownloads" {
            guard let body = message.body as? [String: Any],
                  let urlStr = body["url"] as? String,
                  let targetURL = URL(string: urlStr),
                  targetURL.scheme == "https",
                  targetURL.host == dispatchURL.host,
                  let webView = self.webView else { return }
            let folder = body["folder"] as? String
            let filename = body["filename"] as? String
            webView.startDownload(using: URLRequest(url: targetURL)) { download in
                download.delegate = self
                self.pendingDownloadTargets[ObjectIdentifier(download)] = (folder: folder, filename: filename)
            }
            return
        }

        guard message.name == "dispatchAlerts" else { return }
        if let raw = message.body as? [String: Any], raw["email"] as? Bool == true {
            let content = UNMutableNotificationContent()
            content.title = (raw["title"] as? String) ?? "Email / Invoice Update"
            content.body = (raw["body"] as? String) ?? "An email or invoice was delivered or opened."
            content.sound = .default
            let reqId = "dispatch-email-\(Int(Date().timeIntervalSince1970))"
            UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: reqId, content: content, trigger: nil))
            return
        }
        guard let body = message.body as? [String: Bool] else { return }

        if body["enable"] == true || body["test"] == true {
            requestNotifications(playTest: body["test"] == true)
            return
        }

        let alerts = [
            ("booking", "Booking update", "Open GA Dispatch to review the booking."),
            ("chauffeur", "New chauffeur message", "Open GA Dispatch to read the message."),
            ("customer", "New customer message", "Open GA Dispatch to read the message."),
            ("urgent", "Urgent allocation required", "Open GA Dispatch to allocate a chauffeur.")
        ]
        let center = UNUserNotificationCenter.current()
        for (key, title, detail) in alerts {
            let identifier = "dispatch-" + key
            guard body[key] == true else {
                if body[key] == false { center.removeDeliveredNotifications(withIdentifiers: [identifier]) }
                continue
            }
            let content = UNMutableNotificationContent()
            content.title = title
            content.body = detail
            content.sound = .default
            center.add(UNNotificationRequest(identifier: identifier, content: content, trigger: nil))
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        DispatchQueue.main.async {
            NSApplication.shared.activate(ignoringOtherApps: true)
            self.window?.makeKeyAndOrderFront(nil)
            completionHandler()
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else {
            decisionHandler(.cancel)
            return
        }
        if url.scheme == "https", url.host == dispatchURL.host {
            if action.shouldPerformDownload {
                decisionHandler(.download)
                return
            }
            if action.targetFrame == nil {
                webView.load(action.request)
                decisionHandler(.cancel)
            } else {
                decisionHandler(.allow)
            }
            return
        }
        if action.navigationType == .linkActivated && ["https", "mailto", "tel"].contains(url.scheme ?? "") {
            let workspace = NSWorkspace.shared
            if url.host == "www.google.com", url.path.hasPrefix("/maps"),
               let chrome = workspace.urlForApplication(withBundleIdentifier: "com.google.Chrome") {
                workspace.open([url], withApplicationAt: chrome, configuration: NSWorkspace.OpenConfiguration(), completionHandler: nil)
            } else {
                workspace.open(url)
            }
        }
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if let http = navigationResponse.response as? HTTPURLResponse {
            let disposition = (http.allHeaderFields["Content-Disposition"] as? String)
                ?? (http.allHeaderFields["content-disposition"] as? String) ?? ""
            if disposition.lowercased().contains("attachment") {
                decisionHandler(.download)
                return
            }
        }
        if !navigationResponse.canShowMIMEType {
            decisionHandler(.download)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let key = ObjectIdentifier(download)
        let custom = pendingDownloadTargets.removeValue(forKey: key)
        let isGpsSnapshot = (response.url?.path.contains("job-snapshot-pdf") == true)
            || (suggestedFilename.contains("GPS-Tracking-Log"))
            || (custom?.folder == gpsLogFolderName)
        let folder = custom?.folder ?? (isGpsSnapshot ? gpsLogFolderName : nil)
        let filename = (custom?.filename?.isEmpty == false ? custom!.filename! : suggestedFilename)
        let dir = ensureDownloadDirectory(subfolder: folder)
        let dest = uniqueDestinationURL(in: dir, filename: filename)
        savedDownloadURLs[key] = dest
        completionHandler(dest)
    }

    func downloadDidFinish(_ download: WKDownload) {
        let key = ObjectIdentifier(download)
        guard let dest = savedDownloadURLs.removeValue(forKey: key) else { return }
        let content = UNMutableNotificationContent()
        content.title = "PDF Saved"
        content.body = "Saved to \(dest.deletingLastPathComponent().lastPathComponent)/\(dest.lastPathComponent)"
        content.sound = .default
        UNUserNotificationCenter.current().add(
            UNNotificationRequest(identifier: "dispatch-dl-\(Int(Date().timeIntervalSince1970))", content: content, trigger: nil)
        )
        let escapedPath = dest.path.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "'", with: "\\'")
        DispatchQueue.main.async {
            self.webView?.evaluateJavaScript("window.onMacPdfSaved && window.onMacPdfSaved('\(escapedPath)')", completionHandler: nil)
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        let key = ObjectIdentifier(download)
        pendingDownloadTargets.removeValue(forKey: key)
        savedDownloadURLs.removeValue(forKey: key)
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        guard let window else { completionHandler(); return }
        let alert = NSAlert()
        alert.messageText = message
        alert.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard let window else { completionHandler(false); return }
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "Continue")
        alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn) }
    }
}

let application = NSApplication.shared
let delegate = DispatchApp()
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
