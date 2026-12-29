#!/bin/bash
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "用法: bash scripts/build_macos_app.sh /绝对路径/全设备中控台.app [模板 App 路径]" >&2
    exit 2
fi

output=$1
template=${2:-/Applications/全设备中控台.app}

if [[ "$output" != /*.app || -e "$output" || -L "$output" ]]; then
    echo "请选择一个尚不存在的 .app 绝对路径作为输出。" >&2
    exit 2
fi
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
source="$root/macos_app/FleetCockpitApp.swift"
parent=$(dirname -- "$output")
work=$(mktemp -d "$parent/.fleet-build.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
stage="$work/全设备中控台.app"

if ! node --test "$root/tests/test_web_action_contracts.cjs" > "$work/web-tests.txt" 2>&1; then
    cat "$work/web-tests.txt" >&2
    exit 1
fi

if [[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$template/Contents/Info.plist")" != "local.dualmac.fleet-cockpit-app" ]]; then
    echo "模板必须为全设备中控台 App。" >&2
    exit 2
fi
ditto "$template" "$stage"
install -m 0644 "$root/backend/mini_fan_client.py" "$stage/Contents/Resources/mini_fan_client.py"
mkdir -p "$stage/Contents/Helpers"
check="$stage/Contents/Helpers/FleetWindowCloseCheck"

/usr/bin/swiftc -parse-as-library -D FLEET_WINDOW_CLOSE_TEST \
    "$source" "$root/tests/check_macos_window_close.swift" \
    -framework Cocoa -framework WebKit -o "$check"
"$check"

/usr/bin/swiftc -O "$source" -framework Cocoa -framework WebKit \
    -o "$stage/Contents/MacOS/FleetCockpit"
/usr/bin/codesign --force --sign - "$check"
/usr/bin/codesign --force --sign - "$stage"
/usr/bin/codesign --verify --deep --strict "$stage"

/bin/mv -n "$stage" "$output"
if [[ -d "$stage" ]]; then
    echo "目标在构建期间已被占用。" >&2
    exit 1
fi
printf '已通过关窗回归、交互回执回归和签名校验。构建产物为 %s\n' "$output"
