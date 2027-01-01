#!/usr/bin/env bash
# Apple 칩과 Intel 맥에서 모두 도는 실행 파일 하나를 만든다.
# 저장소의 bin/switchboard 에는 .github/workflows/binary.yml 이 만든 것만 넣는다.
# 실행: scripts/build-binary.sh <만들 파일>
set -euo pipefail

OUTPUT="${1:?만들 파일의 경로가 필요하다}"
CLI="$(cd "$(dirname "$0")/../cli" && pwd)"

HALVES=()
for TARGET in aarch64-apple-darwin x86_64-apple-darwin; do
    cargo build --release --locked --manifest-path "$CLI/Cargo.toml" --target-dir "$CLI/target" --target "$TARGET"
    HALVES+=("$CLI/target/$TARGET/release/switchboard")
done
lipo -create "${HALVES[@]}" -output "$OUTPUT"
codesign --force --sign - "$OUTPUT"
