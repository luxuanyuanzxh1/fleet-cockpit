import CoreGraphics
import Foundation

func emit(_ obj: Any) {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
       let str = String(data: data, encoding: .utf8) {
        print(str)
    }
}

func modeInfo(_ m: CGDisplayMode, current: CGDisplayMode?) -> [String: Any] {
    let w = m.width
    let h = m.height
    let pw = m.pixelWidth
    let ph = m.pixelHeight
    let hz = m.refreshRate > 0 ? Int(round(m.refreshRate)) : 60
    let hiDPI = pw > w
    let isCur = current != nil && current!.width == w && current!.height == h && current!.pixelWidth == pw && Int(round(current!.refreshRate)) == hz
    let id = "\(w)x\(h)@\(hz)\(hiDPI ? ":hidpi" : "")"
    return [
        "id": id,
        "width": w,
        "height": h,
        "pixel_width": pw,
        "pixel_height": ph,
        "refresh_hz": hz,
        "hidpi": hiDPI,
        "current": isCur,
        "label": "\(w) × \(h)\(hiDPI ? " HiDPI" : "") · \(hz)Hz",
    ]
}

let args = CommandLine.arguments
let cmd = args.count > 1 ? args[1] : "list"
let mainId = CGMainDisplayID()
let opts: CFDictionary = [kCGDisplayShowDuplicateLowResolutionModes: kCFBooleanFalse!] as CFDictionary
let curMode = CGDisplayCopyDisplayMode(mainId)
let allModes = (CGDisplayCopyAllDisplayModes(mainId, opts) as? [CGDisplayMode]) ?? []

if cmd == "list" {
    var seen = Set<String>()
    var rows: [[String: Any]] = []
    for m in allModes {
        if !m.isUsableForDesktopGUI() { continue }
        if m.width < 1024 || m.height < 640 { continue }
        let info = modeInfo(m, current: curMode)
        let key = info["id"] as! String
        if seen.contains(key) { continue }
        seen.insert(key)
        rows.append(info)
    }
    rows.sort { a, b in
        let ha = (a["hidpi"] as? Bool ?? false) ? 1 : 0
        let hb = (b["hidpi"] as? Bool ?? false) ? 1 : 0
        if ha != hb { return ha > hb }
        let wa = a["width"] as? Int ?? 0
        let wb = b["width"] as? Int ?? 0
        if wa != wb { return wa > wb }
        return (a["refresh_hz"] as? Int ?? 0) > (b["refresh_hz"] as? Int ?? 0)
    }
    let curVal: Any = curMode != nil ? modeInfo(curMode!, current: curMode) : NSNull()
    emit([
        "ok": true,
        "display_id": mainId,
        "current": curVal,
        "modes": Array(rows.prefix(24)),
    ])
} else if cmd == "set", args.count >= 3 {
    let target = args[2]
    guard let matched = allModes.first(where: { m in
        m.isUsableForDesktopGUI() && (modeInfo(m, current: curMode)["id"] as? String) == target
    }) else {
        emit(["ok": false, "error": "mode_not_found", "target": target])
        exit(1)
    }
    let prevId = curMode != nil ? (modeInfo(curMode!, current: curMode)["id"] as? String ?? "") : ""
    var cfg: CGDisplayConfigRef?
    let beginErr = CGBeginDisplayConfiguration(&cfg)
    if beginErr != .success || cfg == nil {
        emit(["ok": false, "error": "begin_config_failed"])
        exit(1)
    }
    CGConfigureDisplayWithDisplayMode(cfg, mainId, matched, nil)
    let compErr = CGCompleteDisplayConfiguration(cfg, .forSession)
    if compErr != .success {
        emit(["ok": false, "error": "complete_config_failed"])
        exit(1)
    }
    emit(["ok": true, "applied": target, "previous": prevId])
} else {
    emit(["ok": false, "error": "usage"])
    exit(1)
}
