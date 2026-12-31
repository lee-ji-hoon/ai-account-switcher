#!/usr/bin/env bash
# 저장소의 bin/switchboard 가 이 판의 소스에서 CI 가 만든 것인지 확인한다. 하나라도 어긋나면 실패한다.
set -euo pipefail

cd "$(dirname "$0")/.."
REPOSITORY=lee-ji-hoon/ai-account-switcher
SOURCES=(cli .claude-plugin/plugin.json)

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

test -x bin/switchboard || fail "bin/switchboard is missing or not executable"
(cd bin && shasum -a 256 -c switchboard.sha256) || fail "bin/switchboard does not match its recorded SHA-256"
ARCHITECTURES="$(lipo -archs bin/switchboard | tr ' ' '\n' | sort | tr '\n' ' ')"
test "$ARCHITECTURES" = "arm64 x86_64 " || fail "bin/switchboard must hold arm64 and x86_64, found: $ARCHITECTURES"
codesign --verify --strict bin/switchboard || fail "bin/switchboard has a broken signature"

git diff --quiet HEAD -- "${SOURCES[@]}" || fail "commit the command line source before checking its binary"
SOURCE_SHA="$(git log -1 --format=%H -- "${SOURCES[@]}")"
gh attestation verify bin/switchboard \
    --repo "$REPOSITORY" \
    --signer-workflow "$REPOSITORY/.github/workflows/binary.yml" \
    --source-ref refs/heads/develop \
    --source-digest "$SOURCE_SHA" \
    --deny-self-hosted-runners \
    || fail "bin/switchboard was not built by CI from $SOURCE_SHA"

# 어디서 온 것인지 확인한 뒤에만 실행한다.
EXPECTED="switchboard $(python3 -c 'import json; print(json.load(open(".claude-plugin/plugin.json"))["version"])')"
ACTUAL="$(bin/switchboard --version)"
test "$ACTUAL" = "$EXPECTED" || fail "bin/switchboard reports '$ACTUAL', expected '$EXPECTED'"
