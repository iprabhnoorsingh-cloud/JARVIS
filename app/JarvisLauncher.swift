import Cocoa
import Foundation

// =============================================================================
// JARVIS Native macOS Desktop Launcher & Menu Bar Controller
//
// Clicking JARVIS.app from /Applications, Launchpad, Spotlight, or the Dock:
//   1. Ensures local Ollama is running (OLLAMA_MAX_LOADED_MODELS=1 on :11434)
//   2. Ensures JARVIS Python server.py is running on http://127.0.0.1:4700
//   3. Opens JARVIS in a dedicated, frameless Chrome App Mode desktop window
//      with an isolated profile (preserving full Web Speech API Mic + Hands-Free
//      voice + WebGL 3D Galaxy without touching regular browser tabs)
//   4. Lives cleanly in the macOS Menu Bar + Dock; Quit stops JARVIS server.py
//      and closes the frameless JARVIS window cleanly.
// =============================================================================

final class JarvisAppDelegate: NSObject, NSApplicationDelegate {
    private let projectDir: String = {
        if let configured = Bundle.main.object(forInfoDictionaryKey: "JarvisProjectDir") as? String,
           !configured.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return configured
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Desktop/JARVIS").path
    }()
    private let serverURLString = "http://127.0.0.1:4700/"
    private let doctorURLString = "http://127.0.0.1:4700/health/doctor"
    private let ollamaTagsURLString = "http://127.0.0.1:11434/api/tags"

    private let logsDir: URL = {
        let home = FileManager.default.homeDirectoryForCurrentUser
        return home.appendingPathComponent("Library/Logs/JARVIS", isDirectory: true)
    }()

    private let chromeProfileDir: URL = {
        let home = FileManager.default.homeDirectoryForCurrentUser
        return home.appendingPathComponent("Library/Application Support/JARVIS/ChromeProfile", isDirectory: true)
    }()

    private var statusItem: NSStatusItem!
    private var statusLabelItem: NSMenuItem!
    private var openWindowItem: NSMenuItem!

    private var serverProcess: Process?
    private var ollamaProcess: Process?
    private var chromeAppProcess: Process?
    private var sigtermSource: DispatchSourceSignal?

    private let workerQueue = DispatchQueue(label: "com.davinder.jarvis.launcher", qos: .userInitiated)
    private var isBooting = false
    private var isQuitting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        installSignalHandlers()
        ensureDirectories()
        setupAppMainMenu()
        setupMenuBar()
        bootServicesAndOpenWindow(openWindowAfterBoot: true)
    }

    private func installSignalHandlers() {
        signal(SIGTERM, SIG_IGN)
        let src = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        src.setEventHandler { [weak self] in
            self?.isQuitting = true
            NSApp.terminate(nil)
        }
        src.resume()
        self.sigtermSource = src
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        // Clicking JARVIS in Dock / Spotlight / Launchpad re-focuses or reopens the HUD immediately
        if isHTTPReachable(serverURLString, timeout: 0.6) {
            focusOrLaunchChromeAppWindow()
        } else {
            bootServicesAndOpenWindow(openWindowAfterBoot: true)
        }
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        isQuitting = true
        stopAllJarvisProcesses()
    }

    // MARK: - Main Application Menu & Menu Bar UI

    private func setupAppMainMenu() {
        let mainMenu = NSMenu()
        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)

        let appMenu = NSMenu(title: "JARVIS")
        let openItem = NSMenuItem(title: "Open JARVIS Window", action: #selector(handleOpenWindow), keyEquivalent: "o")
        openItem.target = self
        appMenu.addItem(openItem)

        let restartItem = NSMenuItem(title: "Restart JARVIS Server", action: #selector(handleRestartServer), keyEquivalent: "r")
        restartItem.target = self
        appMenu.addItem(restartItem)

        appMenu.addItem(NSMenuItem.separator())

        let quitItem = NSMenuItem(title: "Quit JARVIS", action: #selector(handleQuit), keyEquivalent: "q")
        quitItem.target = self
        appMenu.addItem(quitItem)

        appMenuItem.submenu = appMenu
        NSApp.mainMenu = mainMenu
    }

    private func setupMenuBar() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let btn = statusItem.button {
            if let img = NSImage(systemSymbolName: "sparkles", accessibilityDescription: "JARVIS") {
                img.isTemplate = true
                btn.image = img
            } else {
                btn.title = "J"
            }
            btn.toolTip = "J.A.R.V.I.S — Local Knowledge Galaxy & Voice Assistant"
        }

        let menu = NSMenu()

        statusLabelItem = NSMenuItem(title: "J.A.R.V.I.S · Starting…", action: nil, keyEquivalent: "")
        statusLabelItem.isEnabled = false
        menu.addItem(statusLabelItem)
        menu.addItem(NSMenuItem.separator())

        openWindowItem = NSMenuItem(title: "Open JARVIS Window", action: #selector(handleOpenWindow), keyEquivalent: "o")
        openWindowItem.target = self
        menu.addItem(openWindowItem)

        let openBrowserItem = NSMenuItem(title: "Open in Default Browser", action: #selector(handleOpenRegularBrowser), keyEquivalent: "b")
        openBrowserItem.target = self
        menu.addItem(openBrowserItem)

        menu.addItem(NSMenuItem.separator())

        let doctorItem = NSMenuItem(title: "Run Permission Doctor", action: #selector(handlePermissionDoctor), keyEquivalent: "d")
        doctorItem.target = self
        menu.addItem(doctorItem)

        let logsItem = NSMenuItem(title: "Open Server Logs", action: #selector(handleOpenLogs), keyEquivalent: "l")
        logsItem.target = self
        menu.addItem(logsItem)

        let restartItem = NSMenuItem(title: "Restart JARVIS Server", action: #selector(handleRestartServer), keyEquivalent: "r")
        restartItem.target = self
        menu.addItem(restartItem)

        menu.addItem(NSMenuItem.separator())

        let quitItem = NSMenuItem(title: "Quit JARVIS", action: #selector(handleQuit), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        statusItem.menu = menu
    }

    private func updateStatusText(_ text: String) {
        DispatchQueue.main.async {
            self.statusLabelItem?.title = text
        }
    }

    // MARK: - Menu Actions

    @objc private func handleOpenWindow() {
        if isHTTPReachable(serverURLString, timeout: 0.6) {
            focusOrLaunchChromeAppWindow()
        } else {
            bootServicesAndOpenWindow(openWindowAfterBoot: true)
        }
    }

    @objc private func handleOpenRegularBrowser() {
        guard let url = URL(string: serverURLString) else { return }
        if !isHTTPReachable(serverURLString, timeout: 0.6) {
            bootServicesAndOpenWindow(openWindowAfterBoot: false)
        }
        NSWorkspace.shared.open(url)
    }

    @objc private func handlePermissionDoctor() {
        workerQueue.async {
            guard let url = URL(string: self.doctorURLString) else { return }
            var req = URLRequest(url: url, timeoutInterval: 12.0)
            req.httpMethod = "GET"
            let sem = DispatchSemaphore(value: 0)
            var resultText = "Could not reach JARVIS server at 127.0.0.1:4700."
            var titleText = "Permission Doctor"

            URLSession.shared.dataTask(with: req) { data, _, err in
                defer { sem.signal() }
                if let err = err {
                    resultText = "Doctor request failed: \(err.localizedDescription)"
                    return
                }
                guard let data = data,
                      let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                    resultText = "Invalid JSON response from /health/doctor."
                    return
                }
                let counts = obj["counts"] as? [String: Any] ?? [:]
                let passC = counts["pass"] as? Int ?? 0
                let warnC = counts["warn"] as? Int ?? 0
                let failC = counts["fail"] as? Int ?? 0
                titleText = "JARVIS Permission Doctor (\(passC) pass · \(warnC) warn · \(failC) fail)"

                var lines: [String] = []
                if let checks = obj["checks"] as? [[String: Any]] {
                    for chk in checks {
                        let st = (chk["status"] as? String ?? "?").uppercased()
                        let name = chk["name"] as? String ?? "Check"
                        let detail = chk["detail"] as? String ?? ""
                        let icon = st == "PASS" ? "✓" : (st == "WARN" ? "⚠" : "✕")
                        lines.append("\(icon) \(name): \(detail)")
                    }
                }
                resultText = lines.isEmpty ? (obj["summary"] as? String ?? "Complete.") : lines.joined(separator: "\n\n")
            }.resume()
            _ = sem.wait(timeout: .now() + 14.0)

            DispatchQueue.main.async {
                NSApp.activate(ignoringOtherApps: true)
                let alert = NSAlert()
                alert.messageText = titleText
                alert.informativeText = resultText
                alert.alertStyle = .informational
                alert.addButton(withTitle: "OK")
                alert.runModal()
            }
        }
    }

    @objc private func handleOpenLogs() {
        let logFile = logsDir.appendingPathComponent("server.log")
        if !FileManager.default.fileExists(atPath: logFile.path) {
            FileManager.default.createFile(atPath: logFile.path, contents: Data(), attributes: nil)
        }
        NSWorkspace.shared.open(logFile)
    }

    @objc private func handleRestartServer() {
        workerQueue.async {
            self.updateStatusText("J.A.R.V.I.S · Restarting server…")
            self.stopServerOnly()
            Thread.sleep(forTimeInterval: 0.35)
            self.bootServicesAndOpenWindow(openWindowAfterBoot: true)
        }
    }

    @objc private func handleQuit() {
        isQuitting = true
        NSApp.terminate(nil)
    }

    // MARK: - Service Lifecycle

    private func ensureDirectories() {
        let fm = FileManager.default
        try? fm.createDirectory(at: logsDir, withIntermediateDirectories: true)
        try? fm.createDirectory(at: chromeProfileDir, withIntermediateDirectories: true)
        // Standard Chromium sentinel skipping First-Run Welcome/Sign-In dialog
        let firstRunSentinel = chromeProfileDir.appendingPathComponent("First Run")
        if !fm.fileExists(atPath: firstRunSentinel.path) {
            fm.createFile(atPath: firstRunSentinel.path, contents: Data(), attributes: nil)
        }
    }

    private func bootServicesAndOpenWindow(openWindowAfterBoot: Bool) {
        workerQueue.async {
            if self.isBooting || self.isQuitting { return }
            self.isBooting = true
            defer { self.isBooting = false }

            // 1. Ensure Ollama is up with OLLAMA_MAX_LOADED_MODELS=1
            if !self.isHTTPReachable(self.ollamaTagsURLString, timeout: 0.8) {
                self.updateStatusText("J.A.R.V.I.S · Starting Ollama…")
                self.startOllamaDaemon()
                _ = self.waitForHTTP(self.ollamaTagsURLString, maxSeconds: 10.0)
            }

            // 2. Ensure JARVIS Python server.py is up on 127.0.0.1:4700
            if !self.isHTTPReachable(self.serverURLString, timeout: 0.8) {
                // Pre-check Desktop folder access synchronously BEFORE starting the server
                // timeout countdown, so macOS's one-time "access files in your Desktop folder"
                // prompt never causes a false startup timeout.
                self.updateStatusText("J.A.R.V.I.S · Checking folder access…")
                do {
                    _ = try FileManager.default.contentsOfDirectory(atPath: self.projectDir)
                } catch {
                    self.updateStatusText("J.A.R.V.I.S · Desktop Access Needed")
                    self.showDesktopPermissionAlert(errorText: error.localizedDescription)
                    return
                }

                self.updateStatusText("J.A.R.V.I.S · Starting server…")
                let launched = self.startJarvisServer()
                if !launched {
                    self.updateStatusText("J.A.R.V.I.S · Launch Failed")
                    self.showFatalAlert(
                        title: "Could Not Start JARVIS Server",
                        message: "Verify that \(self.projectDir)/.venv/bin/python and \(self.projectDir)/server.py exist."
                    )
                    return
                }
                let ready = self.waitForHTTP(self.serverURLString, maxSeconds: 15.0)
                if !ready {
                    self.updateStatusText("J.A.R.V.I.S · Server Error")
                    let tail = self.readServerLogTail()
                    self.showFatalAlert(
                        title: "JARVIS Server Did Not Respond on Port 4700",
                        message: tail.isEmpty ? "Check ~/Library/Logs/JARVIS/server.log for details." : tail
                    )
                    return
                }
            }

            self.updateStatusText("J.A.R.V.I.S · Online (127.0.0.1:4700)")
            if openWindowAfterBoot {
                self.focusOrLaunchChromeAppWindow()
            }
        }
    }

    private func findOllamaBinary() -> String? {
        let candidates = [
            "/usr/local/bin/ollama",
            "/opt/homebrew/bin/ollama",
            "/Applications/Ollama.app/Contents/Resources/ollama"
        ]
        for path in candidates where FileManager.default.isExecutableFile(atPath: path) {
            return path
        }
        return nil
    }

    private func startOllamaDaemon() {
        guard let bin = findOllamaBinary() else { return }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: bin)
        proc.arguments = ["serve"]
        var env = ProcessInfo.processInfo.environment
        env["OLLAMA_MAX_LOADED_MODELS"] = "1"
        env["PATH"] = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
        proc.environment = env

        let logHandle = openLogFile("ollama.log")
        if let fh = logHandle {
            proc.standardOutput = fh
            proc.standardError = fh
        }
        do {
            try proc.run()
            self.ollamaProcess = proc
        } catch {
            // Non-fatal; JARVIS server can still start and report Ollama status
        }
    }

    private func startJarvisServer() -> Bool {
        let pyPath = "\(projectDir)/.venv/bin/python"
        let serverPath = "\(projectDir)/server.py"
        guard FileManager.default.isExecutableFile(atPath: pyPath),
              FileManager.default.fileExists(atPath: serverPath) else {
            return false
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyPath)
        proc.arguments = [serverPath]
        proc.currentDirectoryURL = URL(fileURLWithPath: projectDir, isDirectory: true)

        var env = ProcessInfo.processInfo.environment
        env["OLLAMA_MAX_LOADED_MODELS"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env["PATH"] = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
        proc.environment = env

        let logHandle = openLogFile("server.log")
        if let fh = logHandle {
            proc.standardOutput = fh
            proc.standardError = fh
        }

        proc.terminationHandler = { [weak self] _ in
            guard let self = self, !self.isQuitting else { return }
            self.updateStatusText("J.A.R.V.I.S · Stopped")
        }

        do {
            try proc.run()
            self.serverProcess = proc
            return true
        } catch {
            return false
        }
    }

    // MARK: - Frameless Chrome App Window

    private func findChromiumBinary() -> String? {
        let candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
        ]
        for path in candidates where FileManager.default.isExecutableFile(atPath: path) {
            return path
        }
        return nil
    }

    private func hasVisibleWindow(forPID pid: pid_t) -> Bool {
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
            return false
        }
        for info in list {
            if let ownerPID = info[kCGWindowOwnerPID as String] as? Int32,
               ownerPID == pid,
               let layer = info[kCGWindowLayer as String] as? Int,
               layer == 0 {
                return true
            }
        }
        return false
    }

    private func focusOrLaunchChromeAppWindow() {
        DispatchQueue.main.async {
            if let existing = self.chromeAppProcess, existing.isRunning,
               self.hasVisibleWindow(forPID: existing.processIdentifier) {
                if let app = NSRunningApplication(processIdentifier: existing.processIdentifier) {
                    app.activate(options: [.activateAllWindows])
                    return
                }
            }

            guard let chromeBin = self.findChromiumBinary() else {
                if let url = URL(string: self.serverURLString) {
                    NSWorkspace.shared.open(url)
                }
                return
            }

            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: chromeBin)
            proc.arguments = [
                "--app=\(self.serverURLString)",
                "--user-data-dir=\(self.chromeProfileDir.path)",
                "--window-size=1320,860",
                "--no-first-run",
                "--no-default-browser-check"
            ]
            let logHandle = self.openLogFile("chrome-app.log")
            if let fh = logHandle {
                proc.standardOutput = fh
                proc.standardError = fh
            }

            do {
                try proc.run()
                self.chromeAppProcess = proc
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
                    if let app = NSRunningApplication(processIdentifier: proc.processIdentifier) {
                        app.activate(options: [.activateAllWindows])
                    }
                }
            } catch {
                if let url = URL(string: self.serverURLString) {
                    NSWorkspace.shared.open(url)
                }
            }
        }
    }

    // MARK: - Clean Shutdown

    private func stopServerOnly() {
        if let proc = serverProcess, proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(2.5)
            while proc.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.1)
            }
            if proc.isRunning {
                kill(proc.processIdentifier, SIGKILL)
            }
        }
        serverProcess = nil

        // Also cleanly stop any pre-existing JARVIS server.py instance so Quit is always reliable
        let killer = Process()
        killer.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
        killer.arguments = ["-f", "\(projectDir)/server.py"]
        try? killer.run()
        killer.waitUntilExit()
    }

    private func stopAllJarvisProcesses() {
        // 1. Close ONLY our isolated JARVIS frameless Chrome window (never regular Chrome!)
        if let cProc = chromeAppProcess, cProc.isRunning {
            // Prefer AppKit terminate so Chrome cleanly saves profile state (e.g. mic permission)
            if let runningApp = NSRunningApplication(processIdentifier: cProc.processIdentifier) {
                runningApp.terminate()
            } else {
                cProc.terminate()
            }
            let deadline = Date().addingTimeInterval(2.0)
            while cProc.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.1)
            }
            if cProc.isRunning {
                cProc.terminate()
            }
        }
        chromeAppProcess = nil

        // 2. Stop JARVIS server.py cleanly
        stopServerOnly()

        // 3. Stop Ollama only if JARVIS.app itself started it
        if let oProc = ollamaProcess, oProc.isRunning {
            oProc.terminate()
        }
        ollamaProcess = nil
    }

    // MARK: - HTTP & Log Helpers

    private func isHTTPReachable(_ urlStr: String, timeout: TimeInterval) -> Bool {
        guard let url = URL(string: urlStr) else { return false }
        var req = URLRequest(url: url, timeoutInterval: timeout)
        req.httpMethod = "GET"
        let sem = DispatchSemaphore(value: 0)
        var ok = false
        URLSession.shared.dataTask(with: req) { _, resp, err in
            if err == nil, let http = resp as? HTTPURLResponse, (200...399).contains(http.statusCode) {
                ok = true
            }
            sem.signal()
        }.resume()
        _ = sem.wait(timeout: .now() + timeout + 0.3)
        return ok
    }

    private func waitForHTTP(_ urlStr: String, maxSeconds: TimeInterval) -> Bool {
        let deadline = Date().addingTimeInterval(maxSeconds)
        while Date() < deadline {
            if isQuitting { return false }
            if isHTTPReachable(urlStr, timeout: 0.6) {
                return true
            }
            Thread.sleep(forTimeInterval: 0.25)
        }
        return false
    }

    private func openLogFile(_ name: String) -> FileHandle? {
        let url = logsDir.appendingPathComponent(name)
        let fm = FileManager.default
        if !fm.fileExists(atPath: url.path) {
            fm.createFile(atPath: url.path, contents: Data(), attributes: nil)
        }
        guard let fh = try? FileHandle(forWritingTo: url) else { return nil }
        _ = try? fh.seekToEnd()
        return fh
    }

    private func readServerLogTail() -> String {
        let url = logsDir.appendingPathComponent("server.log")
        guard let text = try? String(contentsOf: url, encoding: .utf8) else { return "" }
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false)
        return lines.suffix(12).joined(separator: "\n")
    }

    private func showDesktopPermissionAlert(errorText: String) {
        DispatchQueue.main.async {
            NSApp.activate(ignoringOtherApps: true)
            let alert = NSAlert()
            alert.messageText = "JARVIS Needs Desktop Folder Permission"
            alert.informativeText = """
            Your JARVIS project lives in ~/Desktop/JARVIS. Please allow JARVIS to access the Desktop folder in System Settings → Privacy & Security → Files & Folders, then click Retry.

            Detail: \(errorText)
            """
            alert.alertStyle = .warning
            alert.addButton(withTitle: "Open Privacy Settings")
            alert.addButton(withTitle: "Retry")
            alert.addButton(withTitle: "Close")
            let resp = alert.runModal()
            if resp == .alertFirstButtonReturn {
                if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders") {
                    NSWorkspace.shared.open(url)
                }
            } else if resp == .alertSecondButtonReturn {
                self.bootServicesAndOpenWindow(openWindowAfterBoot: true)
            }
        }
    }

    private func showFatalAlert(title: String, message: String) {
        DispatchQueue.main.async {
            NSApp.activate(ignoringOtherApps: true)
            let alert = NSAlert()
            alert.messageText = title
            alert.informativeText = message
            alert.alertStyle = .warning
            alert.addButton(withTitle: "OK")
            alert.runModal()
        }
    }
}

// Entrypoint
if CommandLine.arguments.contains("--version") {
    print("JARVIS.app 1.0.0")
    exit(0)
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = JarvisAppDelegate()
app.delegate = delegate
app.run()
