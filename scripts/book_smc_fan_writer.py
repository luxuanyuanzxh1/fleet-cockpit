#!/usr/bin/env python3
"""Root-owned allowlisted AppleSMC fan writer for MacBook Pro (F0md/F0Tg only).

Protocol references: exelban/stats SMC/smc.swift & project-0049/fan_control_probe.py.
Only permits:
  --action auto
  --action manual --rpm <int within [F0Mn, F0Mx]>
"""
from __future__ import annotations

import argparse
import ctypes as c
import json
import math
import os
import struct
import time


class Version(c.Structure):
    _fields_ = [
        ("major", c.c_uint8),
        ("minor", c.c_uint8),
        ("build", c.c_uint8),
        ("reserved", c.c_uint8),
        ("release", c.c_uint16),
    ]


class Limits(c.Structure):
    _fields_ = [
        ("version", c.c_uint16),
        ("length", c.c_uint16),
        ("cpu", c.c_uint32),
        ("gpu", c.c_uint32),
        ("memory", c.c_uint32),
    ]


class KeyInfo(c.Structure):
    _fields_ = [("size", c.c_uint32), ("type", c.c_uint32), ("attributes", c.c_uint8)]


class Packet(c.Structure):
    _fields_ = [
        ("key", c.c_uint32),
        ("version", Version),
        ("limits", Limits),
        ("info", KeyInfo),
        ("result", c.c_uint8),
        ("status", c.c_uint8),
        ("opcode", c.c_uint8),
        ("index", c.c_uint32),
        ("data", c.c_uint8 * 32),
    ]


def _finite(v: float) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class SMCPort:
    def __init__(self) -> None:
        if c.sizeof(Packet) != 80 or Packet.data.offset != 48:
            raise RuntimeError("SMC ABI mismatch")
        self.io = c.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        lib = c.CDLL("/usr/lib/libSystem.B.dylib")
        lib.mach_task_self.restype = c.c_uint
        self.io.IOServiceMatching.argtypes = [c.c_char_p]
        self.io.IOServiceMatching.restype = c.c_void_p
        self.io.IOServiceGetMatchingService.argtypes = [c.c_uint, c.c_void_p]
        self.io.IOServiceGetMatchingService.restype = c.c_uint
        self.io.IOServiceOpen.argtypes = [c.c_uint, c.c_uint, c.c_uint, c.POINTER(c.c_uint)]
        self.io.IOConnectCallStructMethod.argtypes = [
            c.c_uint,
            c.c_uint,
            c.c_void_p,
            c.c_size_t,
            c.c_void_p,
            c.POINTER(c.c_size_t),
        ]
        self.conn = c.c_uint(0)
        self.write_armed = False
        svc = self.io.IOServiceGetMatchingService(0, self.io.IOServiceMatching(b"AppleSMC"))
        if not svc:
            raise RuntimeError("AppleSMC unavailable")
        try:
            code = self.io.IOServiceOpen(svc, lib.mach_task_self(), 0, c.byref(self.conn))
        finally:
            self.io.IOObjectRelease(svc)
        if code:
            raise RuntimeError("SMC open denied")

    def call(self, packet: Packet) -> Packet:
        if packet.opcode not in (5, 6, 9):
            raise ValueError("unsupported opcode")
        if packet.opcode == 6:
            key = packet.key.to_bytes(4, "big").decode("ascii")
            if not self.write_armed or key not in ("F0md", "F0Tg"):
                raise PermissionError("write outside allowlist")
            if (key == "F0md" and (packet.info.size != 1 or packet.data[0] not in (0, 1))) or (
                key == "F0Tg" and packet.info.size != 4
            ):
                raise ValueError("invalid fan write")
        out = Packet()
        size = c.c_size_t(c.sizeof(out))
        code = self.io.IOConnectCallStructMethod(
            self.conn, 2, c.byref(packet), c.sizeof(packet), c.byref(out), c.byref(size)
        )
        if code or out.result or size.value != 80:
            raise RuntimeError("SMC call failed")
        return out

    def info(self, key: str) -> KeyInfo:
        p = Packet()
        p.key = int.from_bytes(key.encode("ascii"), "big")
        p.opcode = 9
        return self.call(p).info

    def read(self, key: str) -> float | int:
        info = self.info(key)
        kind = info.type.to_bytes(4, "big")
        if (kind, info.size) not in ((b"flt ", 4), (b"ui8 ", 1)):
            raise RuntimeError(f"unsupported SMC field type for {key}")
        p = Packet()
        p.key = int.from_bytes(key.encode("ascii"), "big")
        p.info = info
        p.opcode = 5
        out = self.call(p)
        return struct.unpack("<f", bytes(out.data[:4]))[0] if info.size == 4 else int(out.data[0])

    def write(self, key: str, value: float | int) -> None:
        if key == "F0md":
            if value not in (0, 1) or isinstance(value, bool):
                raise ValueError("invalid fan mode")
            kind, raw = b"ui8 ", bytes([int(value)])
        elif key == "F0Tg":
            if not _finite(value) or not (0 <= float(value) <= 20000):
                raise ValueError("invalid fan target")
            kind, raw = b"flt ", struct.pack("<f", float(value))
        else:
            raise PermissionError("fan key outside allowlist")
        info = self.info(key)
        if info.size != len(raw) or info.type != int.from_bytes(kind, "big"):
            raise RuntimeError(f"unexpected SMC key encoding for {key}")
        p = Packet()
        p.key = int.from_bytes(key.encode("ascii"), "big")
        p.info = info
        p.opcode = 6
        p.data[: len(raw)] = raw
        self.call(p)

    def close(self) -> None:
        self.write_armed = False
        self.io.IOServiceClose(self.conn)


def wait_for_fan_state(
    port: SMCPort,
    expected_mode: int,
    expected_target: float | None,
    *,
    timeout: float = 2.0,
) -> None:
    """Wait for the asynchronous SMC target update to become visible."""
    deadline = time.monotonic() + timeout
    while True:
        observed_mode = int(port.read("F0md"))
        observed_target = float(port.read("F0Tg"))
        target_matches = expected_target is None or abs(observed_target - expected_target) <= 2.0
        if observed_mode == expected_mode and target_matches:
            return
        if time.monotonic() >= deadline:
            reason = "auto" if expected_mode == 0 else "manual"
            raise RuntimeError(f"{reason}_readback_mismatch")
        time.sleep(0.12)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", choices=("auto", "manual"), required=True)
    ap.add_argument("--rpm", type=int, default=0)
    args = ap.parse_args()
    if os.geteuid() != 0:
        print(json.dumps({"ok": False, "reason": "root_required"}))
        return 2
    port = None
    try:
        port = SMCPort()
        fnum = int(port.read("FNum"))
        if fnum < 1:
            raise RuntimeError("no_fan_found")
        low = float(port.read("F0Mn"))
        high = float(port.read("F0Mx"))
        if not (_finite(low) and _finite(high) and 0 < low < high <= 20000):
            raise RuntimeError("invalid_fan_bounds")
        port.write_armed = True
        if args.action == "auto":
            port.write("F0md", 0)
            port.write("F0Tg", 0.0)
            # Firmware may retain the last F0Tg value while F0md=0 means auto.
            wait_for_fan_state(port, 0, None)
        else:
            target = int(args.rpm)
            if not (low <= target <= high):
                raise ValueError(f"rpm_out_of_range:{int(low)}..{int(high)}")
            port.write("F0md", 1)
            port.write("F0Tg", float(target))
            wait_for_fan_state(port, 1, float(target))
        out = {
            "ok": True,
            "mode": "auto" if int(port.read("F0md")) == 0 else "manual",
            "rpm": int(round(float(port.read("F0Ac")))),
            "target_rpm": int(round(float(port.read("F0Tg")))),
            "min_rpm": int(round(low)),
            "max_rpm": int(round(high)),
        }
        print(json.dumps(out))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "reason": str(exc)[:120]}))
        return 1
    finally:
        if port is not None:
            port.close()


if __name__ == "__main__":
    raise SystemExit(main())
