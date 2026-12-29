import CoreWLAN
import Foundation

let args = CommandLine.arguments
let cmd = args.count > 1 ? args[1] : "status"

guard let iface = CWWiFiClient.shared().interface() else {
    print("{\"ok\":false,\"error\":\"no_wifi_interface\",\"networks\":[]}")
    exit(0)
}

func emit(_ obj: Any) {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
       let str = String(data: data, encoding: .utf8) {
        print(str)
    }
}

if cmd == "scan" {
    let curSsid = iface.ssid() ?? ""
    var list: [[String: Any]] = []
    var seen = Set<String>()
    if let nets = try? iface.scanForNetworks(withName: nil) {
        let sorted = nets.sorted { $0.rssiValue > $1.rssiValue }
        for n in sorted {
            guard let ssid = n.ssid, !ssid.isEmpty, !seen.contains(ssid) else { continue }
            seen.insert(ssid)
            list.append([
                "ssid": ssid,
                "rssi_dbm": n.rssiValue,
                "signal": "\(n.rssiValue) dBm",
                "channel": n.wlanChannel?.channelNumber ?? 0,
                "current": !curSsid.isEmpty && ssid == curSsid,
            ])
        }
    }
    emit(["ok": true, "current_ssid": curSsid, "networks": list])
} else {
    emit([
        "ok": true,
        "iface": iface.interfaceName ?? "en0",
        "power_on": iface.powerOn(),
        "ssid": iface.ssid() ?? "",
        "rssi_dbm": iface.rssiValue(),
        "noise_dbm": iface.noiseMeasurement(),
        "tx_rate_mbps": Int(round(iface.transmitRate())),
        "channel": iface.wlanChannel()?.channelNumber ?? 0,
    ])
}
