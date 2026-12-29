import AppKit
import ApplicationServices
import Darwin

private func read(_ item: AXUIElement, _ key: String) -> CFTypeRef? {
    var result: CFTypeRef?
    return AXUIElementCopyAttributeValue(item, key as CFString, &result) == .success ? result : nil
}

private func text(_ item: AXUIElement, _ key: String) -> String? {
    let value = read(item, key)
    return value as? String ?? (value as? NSNumber)?.stringValue
}

private func descendants(_ root: AXUIElement, depth: Int = 8) -> [AXUIElement] {
    guard depth > 0 else { return [root] }
    let children = read(root, "AXChildren") as? [AXUIElement] ?? []
    return [root] + children.prefix(90).flatMap { descendants($0, depth: depth - 1) }
}

private struct FanView {
    let modes: [String: AXUIElement]
    let selected: String
    let rpm: Int
    let percent: Int
    let temperature: Double?

    var payload: [String: Any] {
        var result: [String: Any] = ["ok": true, "mode": selected, "rpm": rpm, "percent": percent,
                                     "thermal_state": ProcessInfo.processInfo.thermalState.rawValue]
        result["temperature_c"] = temperature.map { $0 as Any } ?? NSNull()
        return result
    }
}

private func view(_ app: AXUIElement) -> FanView? {
    let titles = ["系统": "auto", "手动": "manual", "最大": "max", "自定义": "custom"]
    let windows = read(app, "AXWindows") as? [AXUIElement] ?? []
    for window in windows {
        let all = descendants(window)
        var modes: [String: AXUIElement] = [:]
        for radio in all where text(radio, "AXRole") == "AXRadioButton" {
            let label = text(radio, "AXTitle") ?? text(radio, "AXDescription") ?? ""
            if let name = titles[label] { modes[name] = radio }
        }
        let selected = modes.filter { text($0.value, "AXValue") == "1" }.map(\.key)
        guard modes.count == 4, selected.count == 1,
              let slider = all.first(where: { text($0, "AXRole") == "AXSlider" }),
              let value = text(slider, "AXValue").flatMap(Double.init), value.isFinite, (0...1).contains(value)
        else { continue }
        let standalone = all.filter { text($0, "AXRole") == "AXStaticText" }
        let values = standalone.compactMap { text($0, "AXValue") ?? text($0, "AXTitle") }
        var rpm = standalone.first(where: { text($0, "AXIdentifier") == "_NS:67" })
            .flatMap { text($0, "AXValue") ?? text($0, "AXTitle") }.flatMap(Int.init)
        if rpm == nil, let i = values.firstIndex(where: { $0.trimmingCharacters(in: .whitespaces) == "RPM" }), i > 0 {
            rpm = Int(values[i - 1])
        }
        guard let actual = rpm, (0...20000).contains(actual) else { continue }
        var temperature: Double?
        if let index = values.firstIndex(of: "Hottest CPU"), index + 1 < values.count {
            temperature = Double(values[index + 1].replacingOccurrences(of: "°C", with: ""))
        }
        return FanView(modes: modes, selected: selected[0], rpm: actual, percent: Int((100 * value).rounded()), temperature: temperature)
    }
    return nil
}

private func operate(_ action: String) -> [String: Any] {
    func unavailable(_ message: String) -> [String: Any] { ["ok": false, "message": message] }
    guard ["status", "auto", "max"].contains(action) else { return unavailable("无效的风扇操作") }
    guard AXIsProcessTrusted() else { return unavailable("Mini 风扇助手需要在 Mac mini 上打开辅助功能权限") }
    guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: "com.better365.iFanOffline").first
    else { return unavailable("请在 Mac mini 上打开原生 iFan") }
    let root = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(root, 0.7)
    if view(root) == nil, let raw = read(root, "AXExtrasMenuBar"), CFGetTypeID(raw) == AXUIElementGetTypeID() {
        let menu = raw as! AXUIElement
        let entries = descendants(menu, depth: 4).filter { text($0, "AXRole") == "AXMenuBarItem" || text($0, "AXRole") == "AXMenuItem" }
        if entries.count == 1 {
            AXUIElementPerformAction(entries[0], kAXPressAction as CFString)
            for _ in 0..<4 {
                if view(root) != nil { break }
                Thread.sleep(forTimeInterval: 0.13)
            }
        }
    }
    guard var sample = view(root) else { return unavailable("iFan 未返回可核对的转速和控制模式") }
    if action == "status" || action == sample.selected { return sample.payload }
    if action == "max" && (sample.selected != "auto" || sample.temperature == nil ||
        ProcessInfo.processInfo.thermalState == .critical || sample.percent >= 98) {
        return unavailable("系统自动或温度条件已变化，暂不提速")
    }
    guard let button = sample.modes[action], AXUIElementPerformAction(button, kAXPressAction as CFString) == .success
    else { return unavailable("iFan 调速请求没有送达") }
    for _ in 0..<8 {
        if let updated = view(root) {
            sample = updated
            if sample.selected == action { return sample.payload }
        }
        Thread.sleep(forTimeInterval: 0.15)
    }
    return unavailable("iFan 操作回执未知")
}

private final class FanHelper: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        if CommandLine.arguments.contains("--request-access") && !AXIsProcessTrusted() {
            let option = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
            _ = AXIsProcessTrustedWithOptions([option: true] as CFDictionary)
        }
        DispatchQueue.global(qos: .userInitiated).async { self.serve() }
    }

    private func serve() {
        let path = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/DualMacAgents/mini-fan-control/ax.sock").path
        let fd = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return }
        defer { Darwin.close(fd) }
        signal(SIGPIPE, SIG_IGN)
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8CString)
        guard bytes.count <= MemoryLayout.size(ofValue: address.sun_path) else { return }
        address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        withUnsafeMutableBytes(of: &address.sun_path) { buffer in
            for (index, byte) in bytes.enumerated() { buffer[index] = UInt8(bitPattern: byte) }
        }
        unlink(path)
        umask(0o077)
        let status = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        guard status == 0, Darwin.listen(fd, 8) == 0 else { return }
        defer { unlink(path) }
        while true {
            let client = Darwin.accept(fd, nil, nil)
            if client < 0 { continue }
            defer { Darwin.close(client) }
            var uid: uid_t = 0
            var gid: gid_t = 0
            guard getpeereid(client, &uid, &gid) == 0, uid == getuid() else { continue }
            var timeout = timeval(tv_sec: 5, tv_usec: 0)
            setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
            var wire = [UInt8](repeating: 0, count: 16)
            let size = Darwin.read(client, &wire, wire.count)
            guard size > 0, size < wire.count else { continue }
            let action = String(decoding: wire.prefix(size), as: UTF8.self).trimmingCharacters(in: .newlines)
            let receipt = operate(action)
            if let response = try? JSONSerialization.data(withJSONObject: receipt) {
                response.withUnsafeBytes { buffer in
                    if let base = buffer.baseAddress { _ = Darwin.write(client, base, buffer.count) }
                }
            }
        }
    }
}

let app = NSApplication.shared
private let delegate = FanHelper()
app.delegate = delegate
app.run()
