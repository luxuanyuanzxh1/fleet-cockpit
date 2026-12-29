#!/bin/bash
set -euo pipefail

upstream=https://github.com/yetone/magpie.git
version=${FLEET_MODEL_GATEWAY_BUILD_VERSION:-0.1.5341}
case "$version" in
  0.1.5341) revision=9698622e0a091eb5d3fb76dadcf9dfb04337a200 ;;
  0.1.5356) revision=c2140d96259cacd667ed45cd405fa4190930e261 ;;
  *) printf '没有已核对的上游源码版本：%s\n' "$version" >&2; exit 2 ;;
esac

if [[ $# -lt 1 || $# -gt 2 || "$1" != /* || -e "$1" || -L "$1" ]]; then
  printf '%s\n' '用法: bash scripts/build_model_gateway.sh /未使用的绝对路径 [已检出的上游源码目录]' >&2
  exit 2
fi
output=$1
workspace=$(mktemp -d "$(dirname -- "$output")/.fleet-gateway-build.XXXXXX")
trap 'rm -rf -- "$workspace"' EXIT
source=${2:-"$workspace/upstream"}
if [[ $# -eq 1 ]]; then
  git init --quiet "$source"
  git -C "$source" remote add origin "$upstream"
  GIT_TERMINAL_PROMPT=0 git -C "$source" fetch --quiet --depth 1 origin "$revision"
  git -C "$source" checkout --quiet --detach FETCH_HEAD
fi
if [[ "$(git -C "$source" rev-parse HEAD)" != "$revision" || -n "$(git -C "$source" status --porcelain)" ]]; then
  printf '需要无本地修改的上游源码 %s\n' "$revision" >&2
  exit 2
fi

bundle="$workspace/bundle"
mkdir "$bundle"
(
  cd -- "$source"
  CGO_ENABLED=0 go build -mod=readonly -tags 'nogui grpcnotrace' -trimpath \
    -ldflags "-s -w -X main.version=$version" -o "$bundle/fleet-model-gateway" .
)
install -m 0644 "$source/LICENSE" "$bundle/LICENSE"
install -m 0644 "$source/THIRD_PARTY_NOTICES" "$bundle/THIRD_PARTY_NOTICES"
printf '%s\n%s\n' "$upstream" "$revision" > "$bundle/SOURCE"
printf '%s\n' "$version" > "$bundle/VERSION"
codesign --verify --strict "$bundle/fleet-model-gateway"
mv -n "$bundle" "$output"
if [[ -e "$bundle" ]]; then
  printf '%s\n' '目标目录已被占用。' >&2
  exit 1
fi
printf '无界面模型网关构建完成：%s\n' "$output"
