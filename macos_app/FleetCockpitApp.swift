import Cocoa
import WebKit

private final class MiniFanPanel: NSObject, NSWindowDelegate {
    private struct Reading: Decodable {
        let ok: Bool
        let mode: String?
        let rpm: Int?
        let percent: Int?
        let temperature_c: Double?
        let thermal_state: Int?
        let until: Double?
        let message: String?
        let action_error: String?
    }

    private var panel: NSPanel?
    private var timer: Timer?
    private var reading: Reading?
    private var busy = false
    private var writing = false
    private var queuedAction: String?
    private var failedRead = false
    private var lastRead = Date.distantPast
    private var actionMessage: String?
    private let speed = NSTextField(labelWithString: "— RPM")
    private let summary = NSTextField(wrappingLabelWithString: "正在读取 Mac mini…")
    private let feedback = NSTextField(wrappingLabelWithString: "")
    private lazy var auto = NSButton(title: "系统自动", target: self, action: #selector(setAuto))
    private lazy var boost = NSButton(title: "短时最大转速", target: self, action: #selector(startBoost))
    private lazy var refresh = NSButton(title: "刷新", target: self, action: #selector(refreshNow))

    func show() {
        if panel == nil {
            let window = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 398, height: 230),
                                 styleMask: [.titled, .closable], backing: .buffered, defer: false)
            window.title = "Mac mini 风扇"
            window.isReleasedWhenClosed = false
            window.delegate = self
            window.center()
            let canvas = NSView()
            window.contentView = canvas
            speed.font = .monospacedDigitSystemFont(ofSize: 32, weight: .semibold)
            speed.setAccessibilityIdentifier("miniFanSpeed")
            summary.textColor = .secondaryLabelColor
            feedback.textColor = .secondaryLabelColor
            feedback.font = .systemFont(ofSize: 12)
            let buttons = NSStackView(views: [auto, boost, refresh])
            buttons.orientation = .horizontal
            buttons.spacing = 10
            for button in [auto, boost, refresh] { button.bezelStyle = .rounded }
            let column = NSStackView(views: [speed, summary, buttons, feedback])
            column.orientation = .vertical
            column.alignment = .leading
            column.spacing = 14
            column.translatesAutoresizingMaskIntoConstraints = false
            canvas.addSubview(column)
            NSLayoutConstraint.activate([
                column.leadingAnchor.constraint(equalTo: canvas.leadingAnchor, constant: 22),
                column.trailingAnchor.constraint(equalTo: canvas.trailingAnchor, constant: -22),
                column.topAnchor.constraint(equalTo: canvas.topAnchor, constant: 20),
                summary.widthAnchor.constraint(equalTo: column.widthAnchor),
                feedback.widthAnchor.constraint(equalTo: column.widthAnchor),
            ])
            panel = window
        }
        panel?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        run("status")
        if timer == nil {
            timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in self?.tick() }
        }
    }

    func windowWillClose(_ notification: Notification) {
        timer?.invalidate()
        timer = nil
        queuedAction = nil
    }

    @objc private func refreshNow() { run("status") }
    @objc private func setAuto() { run("auto") }
    @objc private func startBoost() { run("boost") }

    private func tick() {
        guard !busy else { return }
        let interval: TimeInterval = reading?.until == nil ? 8 : 2
        if Date().timeIntervalSince(lastRead) >= interval { run("status") }
        else if reading?.until != nil { render() }
    }

    private func render() {
        let writePending = writing || queuedAction != nil
        auto.isEnabled = !writePending && !failedRead && reading?.ok == true && reading?.mode != "auto"
        boost.isEnabled = !writePending && !failedRead && reading?.ok == true && reading?.mode == "auto"
            && reading?.temperature_c != nil && (reading?.thermal_state ?? 3) < 3
            && (reading?.percent ?? 100) < 98
        refresh.isEnabled = !busy
        guard let info = reading, info.ok else {
            speed.stringValue = "— RPM"
            summary.stringValue = busy ? "正在读取 Mac mini…" : "风扇状态暂不可用"
            feedback.stringValue = actionMessage ?? reading?.message ?? ""
            return
        }
        speed.stringValue = info.rpm.map { "\($0) RPM" } ?? "— RPM"
        let modes = ["auto": "系统自动", "manual": "iFan 手动", "max": "最大转速", "custom": "iFan 自定义"]
        var details = [modes[info.mode ?? ""] ?? "模式未知"]
        if let temperature = info.temperature_c { details.append(String(format: "CPU 最高 %.1f °C", temperature)) }
        if let percent = info.percent { details.append("iFan \(percent)%") }
        if failedRead { details.append("上次读数") }
        summary.stringValue = details.joined(separator: " · ")
        if queuedAction != nil {
            feedback.stringValue = "等待本次刷新结束后下发。"
        } else if let message = actionMessage, !writing {
            feedback.stringValue = message
        } else if let until = info.until {
            let left = max(0, Int(ceil(until - Date().timeIntervalSince1970)))
            feedback.stringValue = left > 0 ? "Mini 将在约 \(left) 秒后恢复系统自动。" : "正在核对是否已恢复系统自动。"
        } else if writing {
            feedback.stringValue = "正在等待 Mini 回读…"
        } else if info.mode == "auto" && (info.thermal_state ?? 3) >= 3 {
            feedback.stringValue = "Mini 热压力严重或读数缺失，保留系统自动。"
        } else if info.mode == "auto" && (info.percent ?? 100) >= 98 {
            feedback.stringValue = "风扇已接近最大转速。"
        } else if info.mode == "auto" {
            feedback.stringValue = "短时提速最多 20 秒，随后由 Mini 恢复系统自动。"
        } else {
            feedback.stringValue = "可直接切回系统自动，原来的 iFan 模式会被切换。"
        }
    }

    private func run(_ action: String) {
        if busy {
            if action != "status" && !writing && queuedAction == nil {
                queuedAction = action
                render()
            }
            return
        }
        guard let client = Bundle.main.url(forResource: "mini_fan_client", withExtension: "py") else {
            feedback.stringValue = "风扇组件未安装。"
            return
        }
        busy = true
        writing = action != "status"
        if action != "status" { actionMessage = nil }
        render()
        let process = Process()
        let output = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = ["-IB", client.path, action]
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        process.terminationHandler = { [weak self] _ in
            let data = output.fileHandleForReading.readDataToEndOfFile()
            let result = try? JSONDecoder().decode(Reading.self, from: data)
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.busy = false
                self.writing = false
                self.lastRead = Date()
                if let result = result, result.ok {
                    let recovered = self.failedRead
                    self.reading = result
                    self.failedRead = false
                    if action != "status" { self.actionMessage = result.action_error }
                    else if recovered { self.actionMessage = nil }
                } else {
                    self.failedRead = true
                    self.actionMessage = result?.message ?? "无法刷新 Mini 状态。"
                }
                let queued = self.queuedAction
                self.queuedAction = nil
                self.render()
                if let queued = queued, !self.failedRead { self.run(queued) }
            }
        }
        do { try process.run() }
        catch {
            busy = false
            writing = false
            queuedAction = nil
            failedRead = true
            actionMessage = "无法运行本机风扇组件。"
            render()
        }
    }
}

private let kReopenNotification = Notification.Name("local.dualmac.fleet-cockpit.reopen")

struct MainWindowCloseState {
    enum Action { case none, exitFullScreen, hide }
    enum Transition { case entering, exiting }

    private var transition: Transition?
    private var closeRequested = false

    mutating func requestClose(isFullScreen: Bool) -> Action {
        closeRequested = true
        return nextAction(isFullScreen: isFullScreen)
    }

    mutating func beginTransition(_ transition: Transition) {
        self.transition = transition
    }

    mutating func finishTransition(_ completed: Transition, isFullScreen: Bool) -> Action {
        guard transition == completed else { return .none }
        transition = nil
        return nextAction(isFullScreen: isFullScreen)
    }

    mutating func failExit() {
        guard transition == .exiting else { return }
        transition = nil
        closeRequested = false
    }

    mutating func reopen() {
        closeRequested = false
    }

    private mutating func nextAction(isFullScreen: Bool) -> Action {
        guard closeRequested && transition == nil else { return .none }
        if isFullScreen {
            transition = .exiting
            return .exitFullScreen
        }
        closeRequested = false
        return .hide
    }
}

struct CockpitStartGate {
    private var inFlight = false
    private var nextAttempt: TimeInterval = 0

    mutating func begin(at now: TimeInterval) -> Bool {
        guard !inFlight, now >= nextAttempt else { return false }
        inFlight = true
        nextAttempt = now + 20
        return true
    }

    mutating func finish() {
        inFlight = false
    }

    static func arguments(uid: uid_t) -> [String] {
        ["kickstart", "gui/\(uid)/local.dual-mac-fleet-cockpit"]
    }
}

final class FleetCockpitApp: NSObject, NSApplicationDelegate, NSWindowDelegate, NSPopoverDelegate, WKNavigationDelegate, WKScriptMessageHandler {
    private let baseURL = URL(string: "http://127.0.0.1:20002")!
    private var statusItem: NSStatusItem!
    private var popover = NSPopover()
    private var popoverWebView: WKWebView?
    private var window: NSWindow?
    private var mainWindowClose = MainWindowCloseState()
    private var mainNavigationRevision = 0
    private var mainLoadNavigation: WKNavigation?
    private var mainPageNeedsLoad = true
    private var popoverPageNeedsLoad = true
    private var startGate = CockpitStartGate()
    private var webView: WKWebView?
    private var pollTimer: Timer?
    private var consecutivePollFails = 0
    private var menuMetrics = ""
    private var sleeplessMenuStatus = "合盖防休眠状态未知"
    private var sleeplessMenuRead = 0
    private var forceQuitRequested = false
    private var globalClickMonitor: Any?
    private lazy var fanController = MiniFanPanel()

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Single-instance guard: bring existing window forward instead of spawning duplicate menu bar icons
        if let bundleId = Bundle.main.bundleIdentifier {
            let myPid = ProcessInfo.processInfo.processIdentifier
            let others = NSRunningApplication.runningApplications(withBundleIdentifier: bundleId)
                .filter { $0.processIdentifier != myPid }
            if let existing = others.first {
                if !CommandLine.arguments.contains("--menubar-only") {
                    DistributedNotificationCenter.default().postNotificationName(
                        kReopenNotification,
                        object: nil,
                        userInfo: nil,
                        deliverImmediately: true
                    )
                    existing.activate(options: [.activateAllWindows])
                }
                forceQuitRequested = true
                NSApp.terminate(nil)
                return
            }
        }

        // ALWAYS stay a real .regular macOS app so Dock icon & Cmd+Tab are always visible.
        // --menubar-only only skips auto-showing the main window on boot, never hides the Dock icon.
        let menubarOnly = CommandLine.arguments.contains("--menubar-only")
        NSApp.setActivationPolicy(.regular)
        if let icon = NSImage(named: "AppIcon") ?? NSImage(contentsOfFile: Bundle.main.path(forResource: "AppIcon", ofType: "icns") ?? "") {
            NSApp.applicationIconImage = icon
        }
        NSApp.dockTile.display()

        DistributedNotificationCenter.default().addObserver(
            self,
            selector: #selector(handleExternalReopen),
            name: kReopenNotification,
            object: nil
        )
        NSWorkspace.shared.notificationCenter.addObserver(
            self,
            selector: #selector(handleSystemWake),
            name: NSWorkspace.didWakeNotification,
            object: nil
        )

        ensureBackendAlive()
        setupMainMenuShortcuts()
        clearStaleWebCache { [weak self] in
            guard let self = self else { return }
            self.setupStatusBarAndPopover()
            self.startPolling()
            if !menubarOnly {
                self.openMainWindow(tab: nil)
            }
        }
    }

    @objc private func handleExternalReopen() {
        DispatchQueue.main.async {
            self.openMainWindow(tab: nil)
        }
    }

    @objc private func handleSystemWake() {
        DispatchQueue.main.async {
            self.ensureBackendAlive()
            self.fetchOverviewOnce()
            self.refreshSleeplessTooltip()
            if self.popover.isShown {
                self.notifyPopoverWake()
            }
            if self.window?.isVisible == true {
                if self.mainPageNeedsLoad {
                    self.openMainWindow(tab: nil)
                } else {
                    self.webView?.evaluateJavaScript(
                        "window.dispatchEvent(new CustomEvent('fleet-sleepless-changed', {detail: 'wake'}));",
                        completionHandler: nil
                    )
                }
            }
        }
    }

    private func notifyPopoverVisibility(_ visible: Bool) {
        let flag = visible ? "true" : "false"
        popoverWebView?.evaluateJavaScript(
            "if (typeof window.setPopoverVisible === 'function') window.setPopoverVisible(\(flag));",
            completionHandler: nil
        )
    }

    private func notifyPopoverWake() {
        popoverWebView?.evaluateJavaScript(
            "if (typeof window.handlePopoverWake === 'function') window.handlePopoverWake(); else if (typeof window.setPopoverVisible === 'function') window.setPopoverVisible(true, {force: true});",
            completionHandler: nil
        )
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openMainWindow(tab: nil)
        return true
    }

    func applicationDockMenu(_ sender: NSApplication) -> NSMenu? {
        let menu = NSMenu()
        menu.addItem(NSMenuItem(title: "打开全设备中控台", action: #selector(openFromDock), keyEquivalent: ""))
        menu.addItem(NSMenuItem(title: "双机设备与风扇", action: #selector(openDevices), keyEquivalent: ""))
        menu.addItem(NSMenuItem(title: "控制 Mac mini 风扇…", action: #selector(openMiniFan), keyEquivalent: ""))
        menu.addItem(NSMenuItem(title: "用量监控", action: #selector(openMonitor), keyEquivalent: ""))
        menu.addItem(NSMenuItem(title: "刷新实时数据", action: #selector(reloadWeb), keyEquivalent: ""))
        menu.addItem(NSMenuItem.separator())
        menu.addItem(NSMenuItem(title: "彻底退出（含菜单栏）", action: #selector(forceQuitApp), keyEquivalent: ""))
        return menu
    }

    @objc private func openFromDock() {
        openMainWindow(tab: nil)
    }

    @objc private func openDevices() { openMainWindow(tab: "fleet") }
    @objc private func openMonitor() { openMainWindow(tab: "monitor") }
    @objc private func openMiniFan() {
        if popover.isShown { popover.performClose(nil); removeOutsideMonitor(); notifyPopoverVisibility(false) }
        fanController.show()
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        // Pressing Cmd+Q hides the main window to Menu Bar so Sleepless & CC Switch stay alive!
        // Only explicit "彻底退出" inside Popover terminates the process.
        if !forceQuitRequested {
            hideWindow()
            return .terminateCancel
        }
        return .terminateNow
    }

    private func setupMainMenuShortcuts() {
        let mainMenu = NSMenu()
        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(NSMenuItem(title: "打开全设备中控台", action: #selector(openFromDock), keyEquivalent: "0"))
        appMenu.addItem(NSMenuItem(title: "控制 Mac mini 风扇…", action: #selector(openMiniFan), keyEquivalent: ""))
        appMenu.addItem(NSMenuItem(title: "刷新界面", action: #selector(reloadWeb), keyEquivalent: "r"))
        appMenu.addItem(NSMenuItem(title: "关闭主窗口（保留菜单栏与程序坞）", action: #selector(hideWindow), keyEquivalent: "w"))
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(NSMenuItem(title: "隐藏全设备中控台", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h"))
        appMenu.addItem(NSMenuItem(title: "关闭主窗口（保留菜单栏）", action: #selector(hideWindow), keyEquivalent: "q"))
        appMenu.addItem(NSMenuItem(title: "彻底退出（含菜单栏）", action: #selector(forceQuitApp), keyEquivalent: ""))
        appMenuItem.submenu = appMenu

        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(NSMenuItem(title: "撤销", action: Selector(("undo:")), keyEquivalent: "z"))
        editMenu.addItem(NSMenuItem(title: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x"))
        editMenu.addItem(NSMenuItem(title: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c"))
        editMenu.addItem(NSMenuItem(title: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v"))
        editMenu.addItem(NSMenuItem(title: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a"))
        editMenuItem.submenu = editMenu

        let viewMenuItem = NSMenuItem()
        mainMenu.addItem(viewMenuItem)
        let viewMenu = NSMenu(title: "显示")
        viewMenu.addItem(NSMenuItem(title: "刷新当前页面", action: #selector(reloadWeb), keyEquivalent: "r"))
        viewMenu.addItem(NSMenuItem(title: "进入/退出全屏", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f"))
        viewMenuItem.submenu = viewMenu

        let winMenuItem = NSMenuItem()
        mainMenu.addItem(winMenuItem)
        let winMenu = NSMenu(title: "窗口")
        winMenu.addItem(NSMenuItem(title: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m"))
        winMenu.addItem(NSMenuItem(title: "缩放", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: ""))
        winMenu.addItem(NSMenuItem.separator())
        winMenu.addItem(NSMenuItem(title: "前置全部窗口", action: #selector(NSApplication.arrangeInFront(_:)), keyEquivalent: ""))
        winMenuItem.submenu = winMenu
        NSApp.windowsMenu = winMenu
        NSApp.mainMenu = mainMenu
    }

    private func setupStatusBarAndPopover() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let btn = statusItem.button {
            let sym = NSImage(systemSymbolName: "square.grid.2x2.fill", accessibilityDescription: "全设备中控台")
                ?? NSImage(systemSymbolName: "cpu.fill", accessibilityDescription: "全设备中控台")
            sym?.isTemplate = true
            btn.image = sym
            btn.imagePosition = .imageOnly
            btn.toolTip = "全设备中控台"
            btn.target = self
            btn.action = #selector(togglePopover(_:))
        }

        let popCfg = WKWebViewConfiguration()
        popCfg.userContentController.add(self, name: "cockpit")
        popCfg.userContentController.addUserScript(
            WKUserScript(
                source: "window.__FLEET_POPOVER_INITIAL_HIDDEN__ = true;",
                injectionTime: .atDocumentStart,
                forMainFrameOnly: true
            )
        )
        let popWV = WKWebView(frame: NSRect(x: 0, y: 0, width: 404, height: 640), configuration: popCfg)
        popWV.setValue(false, forKey: "drawsBackground")
        popWV.navigationDelegate = self
        popoverPageNeedsLoad = true
        popWV.load(URLRequest(url: baseURL.appendingPathComponent("popover"), cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 10))
        self.popoverWebView = popWV

        let vc = NSViewController()
        vc.view = popWV
        popover.contentViewController = vc
        popover.contentSize = NSSize(width: 404, height: 640)
        popover.behavior = .transient
        popover.animates = true
        popover.delegate = self
    }

    @objc private func togglePopover(_ sender: AnyObject?) {
        guard let btn = statusItem.button else { return }
        if popover.isShown {
            popover.performClose(sender)
            removeOutsideMonitor()
            notifyPopoverVisibility(false)
        } else {
            removeOutsideMonitor()
            popover.show(relativeTo: btn.bounds, of: btn, preferredEdge: .minY)
            if popoverPageNeedsLoad || popoverWebView?.url?.path != "/popover" {
                ensureBackendAlive()
                popoverWebView?.load(URLRequest(url: baseURL.appendingPathComponent("popover"), cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 10))
            } else {
                notifyPopoverVisibility(true)
            }
            NSApp.activate(ignoringOtherApps: true)
            globalClickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
                if self?.popover.isShown == true {
                    self?.popover.performClose(nil)
                    self?.removeOutsideMonitor()
                    self?.notifyPopoverVisibility(false)
                }
            }
        }
    }

    func popoverDidClose(_ notification: Notification) {
        if !popover.isShown {
            removeOutsideMonitor()
            notifyPopoverVisibility(false)
        }
    }

    private func removeOutsideMonitor() {
        if let m = globalClickMonitor {
            NSEvent.removeMonitor(m)
            globalClickMonitor = nil
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url, let scheme = url.scheme {
            if scheme == "vnc" {
                decisionHandler(.cancel)
                guard action.navigationType == .linkActivated, action.sourceFrame.securityOrigin.host == "127.0.0.1",
                      action.sourceFrame.securityOrigin.port == 20002,
                      ["192.0.2.14", "192.0.2.11"].contains(url.host ?? ""),
                      url.user == nil, url.password == nil, url.port == nil else { return }
                NSWorkspace.shared.open(url)
                return
            }
            if scheme == "obsidian" {
                decisionHandler(.cancel)
                guard action.navigationType == .linkActivated, action.sourceFrame.securityOrigin.host == "127.0.0.1",
                      action.sourceFrame.securityOrigin.port == 20002 else { return }
                NSWorkspace.shared.open(url)
                return
            }
        }
        decisionHandler(.allow)
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let dict = message.body as? [String: Any], let action = dict["action"] as? String else { return }
        DispatchQueue.main.async {
            switch action {
            case "drag":
                if let win = self.window, let ev = NSApp.currentEvent {
                    win.performDrag(with: ev)
                }
            case "open":
                let tab = dict["tab"] as? String
                if self.popover.isShown {
                    self.popover.performClose(nil)
                    self.removeOutsideMonitor()
                    self.notifyPopoverVisibility(false)
                }
                self.openMainWindow(tab: (tab?.isEmpty == false) ? tab : nil)
            case "quit":
                self.forceQuitApp()
            case "mini-fan":
                let sender = message.frameInfo.securityOrigin
                guard sender.protocol == "http",
                      sender.host == "127.0.0.1", sender.port == 20002 else { return }
                self.openMiniFan()
            case "fleet-sleepless-changed":
                let sender = message.frameInfo.securityOrigin
                guard sender.protocol == "http", sender.host == "127.0.0.1",
                      sender.port == 20002,
                      let id = dict["id"] as? String,
                      id.range(of: #"^[a-z0-9-]{3,64}$"#, options: .regularExpression) != nil
                else { return }
                self.syncSleeplessViews(id: id, sendingView: message.webView)
            case "export-monitor":
                let sender = message.frameInfo.securityOrigin
                guard sender.protocol == "http", sender.host == "127.0.0.1", sender.port == 20002,
                      let name = dict["filename"] as? String,
                      name.range(of: #"^模型用量-\d{4}-\d{2}-\d{2}\.(csv|json)$"#, options: .regularExpression) != nil,
                      let content = dict["content"] as? String, content.utf8.count <= 12 * 1024 * 1024 else { return }
                let panel = NSSavePanel()
                panel.nameFieldStringValue = name
                guard panel.runModal() == .OK, let url = panel.url else { return }
                do { try content.write(to: url, atomically: true, encoding: .utf8) }
                catch { NSAlert(error: error).runModal() }
            default:
                break
            }
        }
    }

    private func ensureBackendAlive() {
        waitForBackend(until: 0) { _ in }
    }

    private func requestBackendStart() {
        guard startGate.begin(at: ProcessInfo.processInfo.systemUptime) else { return }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        process.arguments = CockpitStartGate.arguments(uid: getuid())
        process.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { self?.startGate.finish() }
        }
        do {
            try process.run()
        } catch {
            startGate.finish()
            return
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 12) {
            if process.isRunning { process.terminate() }
        }
    }

    private func waitForBackend(until deadline: TimeInterval, revision: Int? = nil, completion: @escaping (Bool) -> Void) {
        var req = URLRequest(url: baseURL.appendingPathComponent("api/health"))
        req.timeoutInterval = 1.5
        URLSession.shared.dataTask(with: req) { [weak self] _, response, error in
            let ready = error == nil && (response as? HTTPURLResponse)?.statusCode == 200
            DispatchQueue.main.async {
                guard let self, revision == nil || self.mainNavigationRevision == revision else { return }
                if ready {
                    completion(true)
                    return
                }
                self.mainPageNeedsLoad = true
                self.requestBackendStart()
                guard ProcessInfo.processInfo.systemUptime < deadline else {
                    completion(false)
                    return
                }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                    self.waitForBackend(until: deadline, revision: revision, completion: completion)
                }
            }
        }.resume()
    }

    private func clearStaleWebCache(completion: (() -> Void)? = nil) {
        let types: Set<String> = [WKWebsiteDataTypeDiskCache, WKWebsiteDataTypeMemoryCache]
        WKWebsiteDataStore.default().removeData(ofTypes: types, modifiedSince: Date(timeIntervalSince1970: 0)) {
            DispatchQueue.main.async {
                completion?()
            }
        }
    }

    private func startPolling() {
        fetchOverviewOnce()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 4.0, repeats: true) { [weak self] _ in
            self?.fetchOverviewOnce()
        }
    }

    private func syncSleeplessViews(id: String, sendingView: WKWebView?) {
        let script = """
        (() => {
          const event = {type: 'fleet-sleepless-changed', id: '\(id)'};
          window.dispatchEvent(new CustomEvent(event.type, {detail: event.id}));
          for (let i = 0; i < window.frames.length; i++) {
            window.frames[i].postMessage(event, 'http://127.0.0.1:20002');
          }
        })()
        """
        for view in [webView, popoverWebView].compactMap({ $0 }) where view !== sendingView {
            if view === popoverWebView && !popover.isShown {
                continue
            }
            view.evaluateJavaScript(script, completionHandler: nil)
        }
        refreshSleeplessTooltip()
    }

    private func renderMenuTooltip() {
        let metrics = menuMetrics.isEmpty ? "" : " · \(menuMetrics)"
        statusItem.button?.toolTip = "全设备中控台\(metrics)\n\(sleeplessMenuStatus)"
    }

    private func refreshSleeplessTooltip() {
        sleeplessMenuRead += 1
        let read = sleeplessMenuRead
        let request = URLRequest(url: baseURL.appendingPathComponent("api/sleepless"),
                                 cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 2.0)
        URLSession.shared.dataTask(with: request) { [weak self] data, response, _ in
            let label: String?
            if (response as? HTTPURLResponse)?.statusCode == 200, let data,
               let state = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
               state["ok"] as? Bool == true {
                label = state["mode_label"] as? String
            } else {
                label = nil
            }
            DispatchQueue.main.async {
                guard let self, self.sleeplessMenuRead == read else { return }
                self.sleeplessMenuRead += 1
                self.sleeplessMenuStatus = label ?? "合盖防休眠状态未知"
                self.renderMenuTooltip()
            }
        }.resume()
    }

    private func fetchOverviewOnce() {
        let sleeplessRead = sleeplessMenuRead
        var req = URLRequest(url: baseURL.appendingPathComponent("api/menubar-summary"))
        req.timeoutInterval = 6.0
        URLSession.shared.dataTask(with: req) { [weak self] data, _, err in
            guard let self = self, err == nil, let data = data,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    self.consecutivePollFails += 1
                    if self.consecutivePollFails >= 3 {
                        self.statusItem.button?.toolTip = "正在自动拉起本机中控台服务…"
                        self.ensureBackendAlive()
                    }
                }
                return
            }
            let miniOnline = (obj["mini_online"] as? Bool) ?? false
            let slObj = (obj["sleepless"] as? [String: Any]) ?? [:]

            let bCpu = obj["book_cpu"] as? Double
            let mCpu = obj["mini_cpu"] as? Double
            let observedCost = obj["observed_cost_usd"] as? Double
            let costText = (observedCost != nil && observedCost!.isFinite) ? String(format: "$%.0f", observedCost!) : "费用未知"
            let bStr = bCpu != nil ? "\(Int(round(bCpu!)))%" : "--"
            let mStr = miniOnline ? (mCpu != nil ? "\(Int(round(mCpu!)))%" : "--") : "离线"
            let metrics = "主\(bStr) · 中\(mStr) · \(costText)"
            let sleepStatus = slObj["mode_label"] as? String ?? "合盖防休眠状态未知"

            DispatchQueue.main.async {
                self.consecutivePollFails = 0
                self.menuMetrics = metrics
                if sleeplessRead == self.sleeplessMenuRead {
                    self.sleeplessMenuStatus = sleepStatus
                }
                self.renderMenuTooltip()
            }
        }.resume()
    }

    private func loadMainRequest(_ url: URL, in view: WKWebView) {
        mainPageNeedsLoad = true
        mainLoadNavigation = view.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15))
    }

    private func showStartupStatus(_ title: String, detail: String, in view: WKWebView) {
        mainLoadNavigation = view.loadHTMLString("""
        <!doctype html><html lang="zh-CN"><meta charset="utf-8">
        <style>body{color-scheme:light dark;font:15px -apple-system;margin:72px}h1{font-size:22px}p{opacity:.75}</style>
        <h1>\(title)</h1><p>\(detail)</p></html>
        """, baseURL: nil)
    }

    func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
        if view === popoverWebView {
            if view.url?.host == "127.0.0.1", view.url?.path == "/popover" {
                popoverPageNeedsLoad = false
                notifyPopoverVisibility(popover.isShown)
            }
            return
        }
        guard view === webView, let navigation, navigation === mainLoadNavigation,
              view.url?.host == "127.0.0.1", view.url?.port == 20002 else { return }
        mainPageNeedsLoad = false
    }

    func webView(_ view: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if view === popoverWebView {
            if (error as NSError).code != NSURLErrorCancelled {
                popoverPageNeedsLoad = true
            }
            return
        }
        guard view === webView, let navigation, navigation === mainLoadNavigation,
              (error as NSError).code != NSURLErrorCancelled else { return }
        mainPageNeedsLoad = true
        showStartupStatus("页面连接暂不可用", detail: "点按 Dock 上的中控台图标重试。", in: view)
    }

    func webView(_ view: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        webView(view, didFailProvisionalNavigation: navigation, withError: error)
    }

    func webViewWebContentProcessDidTerminate(_ view: WKWebView) {
        if view === webView { mainPageNeedsLoad = true }
        if view === popoverWebView { popoverPageNeedsLoad = true }
    }

    private func openMainWindow(tab: String?) {
        mainWindowClose.reopen()
        mainNavigationRevision += 1
        let revision = mainNavigationRevision
        NSApp.setActivationPolicy(.regular)
        if let icon = NSImage(named: "AppIcon") ?? NSImage(contentsOfFile: Bundle.main.path(forResource: "AppIcon", ofType: "icns") ?? "") {
            NSApp.applicationIconImage = icon
        }
        NSApp.dockTile.display()
        if window == nil {
            let rect = NSRect(x: 0, y: 0, width: 1420, height: 880)
            // Use a genuine macOS native titlebar (NOT fullSizeContentView) so the top border
            // is 100% natively draggable, double-click zoomable, and supports macOS window tiling.
            let win = NSWindow(
                contentRect: rect,
                styleMask: [.titled, .closable, .miniaturizable, .resizable],
                backing: .buffered,
                defer: false
            )
            win.titleVisibility = .visible
            win.titlebarAppearsTransparent = false
            win.isMovable = true
            win.isMovableByWindowBackground = true
            win.isOpaque = true
            win.backgroundColor = NSColor.windowBackgroundColor
            win.collectionBehavior = [.fullScreenPrimary]
            win.minSize = NSSize(width: 980, height: 640)
            win.center()
            win.setFrameAutosaveName("FleetCockpitMainWindow")
            win.delegate = self
            win.isReleasedWhenClosed = false

            let cfg = WKWebViewConfiguration()
            cfg.userContentController.add(self, name: "cockpit")
            cfg.preferences.setValue(true, forKey: "developerExtrasEnabled")
            let wv = WKWebView(frame: rect, configuration: cfg)
            wv.autoresizingMask = [.width, .height]
            wv.navigationDelegate = self

            win.contentView = wv
            self.window = win
            self.webView = wv
        }
        guard let window, let webView else { return }
        window.title = "全设备中控台"
        if !mainPageNeedsLoad, webView.url?.port == 20002 {
            if let tab {
                if let data = try? JSONSerialization.data(withJSONObject: [tab]),
                   let arr = String(data: data, encoding: .utf8) {
                    webView.evaluateJavaScript(
                        "(() => { const t = \(arr)[0]; if (typeof window.fleetNavigateTab === 'function') { window.fleetNavigateTab(t); } else { location.hash = '#' + encodeURIComponent(t); } })();",
                        completionHandler: nil
                    )
                }
            }
        } else {
            waitForBackend(until: ProcessInfo.processInfo.systemUptime + 14, revision: revision) { [weak self, weak webView] ready in
                guard let self, let webView, self.mainNavigationRevision == revision else { return }
                guard ready else {
                    self.showStartupStatus("中控台暂未上线", detail: "点按 Dock 上的中控台图标重试。", in: webView)
                    return
                }
                var target = URLComponents(url: self.baseURL, resolvingAgainstBaseURL: false)!
                target.fragment = tab
                self.loadMainRequest(target.url ?? self.baseURL, in: webView)
            }
        }
        window.deminiaturize(nil)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        guard sender === window else { return true }
        hideWindow()
        return false
    }

    @objc private func hideWindow() {
        guard let window else { return }
        applyCloseAction(mainWindowClose.requestClose(isFullScreen: window.styleMask.contains(.fullScreen)), to: window)
    }

    func windowWillEnterFullScreen(_ notification: Notification) {
        if (notification.object as? NSWindow) === window { mainWindowClose.beginTransition(.entering) }
    }

    func windowWillExitFullScreen(_ notification: Notification) {
        if (notification.object as? NSWindow) === window { mainWindowClose.beginTransition(.exiting) }
    }

    func windowDidEnterFullScreen(_ notification: Notification) {
        guard let sender = notification.object as? NSWindow else { return }
        // AppKit can reject another toggle while it is dispatching the enter-complete callback.
        DispatchQueue.main.async { [weak self, weak sender] in
            self?.finishFullScreenTransition(.entering, for: sender)
        }
    }

    func windowDidExitFullScreen(_ notification: Notification) {
        finishFullScreenTransition(.exiting, for: notification.object as? NSWindow)
    }

    func windowDidFailToEnterFullScreen(_ sender: NSWindow) {
        finishFullScreenTransition(.entering, for: sender)
    }

    func windowDidFailToExitFullScreen(_ sender: NSWindow) {
        if sender === window { mainWindowClose.failExit() }
    }

    private func finishFullScreenTransition(_ completed: MainWindowCloseState.Transition, for sender: NSWindow?) {
        guard let sender, sender === window else { return }
        let action = mainWindowClose.finishTransition(completed, isFullScreen: sender.styleMask.contains(.fullScreen))
        applyCloseAction(action, to: sender)
    }

    private func applyCloseAction(_ action: MainWindowCloseState.Action, to sender: NSWindow) {
        switch action {
        case .none: break
        case .exitFullScreen: sender.toggleFullScreen(nil)
        case .hide: sender.orderOut(nil)
        }
    }

    @objc private func reloadWeb() {
        clearStaleWebCache { [weak self] in
            self?.webView?.reloadFromOrigin()
            self?.popoverWebView?.reloadFromOrigin()
        }
    }
    @objc private func forceQuitApp() {
        forceQuitRequested = true
        NSApp.terminate(nil)
    }
}

#if !FLEET_WINDOW_CLOSE_TEST
let app = NSApplication.shared
let delegate = FleetCockpitApp()
let runApplication: Void = {
    app.delegate = delegate
    app.run()
}()
#endif
