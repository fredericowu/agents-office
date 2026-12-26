#!/usr/bin/env bash
# Secret and denylist scan: gitleaks + trufflehog, same config locally and in CI.
#
#   scripts/scan.sh                 scan the full history
#   scripts/scan.sh <base-sha>      scan only commits after <base-sha> (PR range)
#
# Tool binaries are downloaded once into $SCAN_BIN (default .scan-bin/, gitignored) and
# verified against the SHA-256 pinned below before they are unpacked. Findings are never
# echoed with the matched value: gitleaks runs with --redact and trufflehog's raw output
# goes to a file that is reduced to detector, commit, file and line before printing.
# Reports land in $SCAN_OUT (default .scan-out/) and hold no secret values.
set -euo pipefail

GITLEAKS_VERSION=8.30.1
TRUFFLEHOG_VERSION=3.101.0

declare -A SHA256=(
  [gitleaks_${GITLEAKS_VERSION}_linux_x64]=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
  [gitleaks_${GITLEAKS_VERSION}_linux_arm64]=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080
  [gitleaks_${GITLEAKS_VERSION}_darwin_x64]=dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709
  [gitleaks_${GITLEAKS_VERSION}_darwin_arm64]=b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5
  [trufflehog_${TRUFFLEHOG_VERSION}_linux_amd64]=6e23e5a51c4be627243c31300c3b00f0aa8582d8de691c6be1d0a0b4e4108b67
  [trufflehog_${TRUFFLEHOG_VERSION}_linux_arm64]=24238c8ce1fd697755db00a229378c629e1f99bef43649e26632e845c3dcf0ea
  [trufflehog_${TRUFFLEHOG_VERSION}_darwin_amd64]=029a4f24b93f0c5e4854ca47ca9ddbfb28f86d28647ab1e28d6ab4a230cbe5f0
  [trufflehog_${TRUFFLEHOG_VERSION}_darwin_arm64]=d6877745ab92dfec44e80b56c88e32c0605997e680daaf161c1c88200e6a5a8c
)

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
BIN=${SCAN_BIN:-$ROOT/.scan-bin}
OUT=${SCAN_OUT:-$ROOT/.scan-out}
BASE=${1:-}
mkdir -p "$BIN" "$OUT"

os=$(uname -s | tr '[:upper:]' '[:lower:]')
case "$(uname -m)" in
  x86_64|amd64) gl_arch=x64;   th_arch=amd64 ;;
  aarch64|arm64) gl_arch=arm64; th_arch=arm64 ;;
  *) echo "unsupported architecture: $(uname -m)" >&2; exit 2 ;;
esac

sha256() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }

fetch() { # <name> <url> <binary>
  local name=$1 url=$2 binary=$3 tmp
  [ -x "$BIN/$binary-$4" ] && return 0
  tmp=$(mktemp -d)
  curl -fsSL --retry 3 -o "$tmp/$name.tar.gz" "$url"
  [ "$(sha256 "$tmp/$name.tar.gz")" = "${SHA256[$name]}" ] || { echo "checksum mismatch for $name" >&2; exit 2; }
  tar -xzf "$tmp/$name.tar.gz" -C "$tmp" "$binary"
  mv "$tmp/$binary" "$BIN/$binary-$4"
  rm -rf "$tmp"
}

gl_name=gitleaks_${GITLEAKS_VERSION}_${os}_${gl_arch}
th_name=trufflehog_${TRUFFLEHOG_VERSION}_${os}_${th_arch}
fetch "$gl_name" "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/$gl_name.tar.gz" gitleaks "$GITLEAKS_VERSION"
fetch "$th_name" "https://github.com/trufflesecurity/trufflehog/releases/download/v${TRUFFLEHOG_VERSION}/$th_name.tar.gz" trufflehog "$TRUFFLEHOG_VERSION"
GITLEAKS=$BIN/gitleaks-$GITLEAKS_VERSION
TRUFFLEHOG=$BIN/trufflehog-$TRUFFLEHOG_VERSION

cd "$ROOT"
status=0

scope="full history"
[ -n "$BASE" ] && scope="range ${BASE:0:12}..HEAD"

echo "== gitleaks ${GITLEAKS_VERSION} ($scope)"
gl_args=(git . --config .gitleaks.toml --redact --no-banner --report-format json --report-path "$OUT/gitleaks.json")
[ -n "$BASE" ] && gl_args+=(--log-opts "${BASE}..HEAD")
"$GITLEAKS" "${gl_args[@]}" || status=1

echo "== trufflehog ${TRUFFLEHOG_VERSION} ($scope)"
# Candidates are not sent to third-party APIs (--no-verification); every hit is reported
# as unverified. The raw JSON holds the matched value, so it stays out of the log and out
# of the uploaded artifacts: only the reduced summary below is printed or kept.
th_args=(git file://. --no-update --no-verification --json --fail)
[ -n "$BASE" ] && th_args+=(--since-commit "$BASE" --branch HEAD)
raw=$(mktemp)
trap 'rm -f "$raw"' EXIT
"$TRUFFLEHOG" "${th_args[@]}" >"$raw" 2>"$OUT/trufflehog.log" || status=1
python3 -I - "$raw" "$OUT/trufflehog-summary.txt" <<'PY' || status=1
import json, sys

hits = []
with open(sys.argv[1], encoding="utf-8") as fh:
    for line in fh:
        line = line.strip()
        if not line.startswith("{"):
            continue
        rec = json.loads(line)
        git = (rec.get("SourceMetadata") or {}).get("Data", {}).get("Git", {})
        if "DetectorName" not in rec:
            continue
        hits.append(f"{rec['DetectorName']}: {git.get('file', '?')}:{git.get('line', '?')} commit {str(git.get('commit', '?'))[:12]}")
text = "\n".join(hits) + ("\n" if hits else "")
with open(sys.argv[2], "w", encoding="utf-8") as out:
    out.write(text)
print(text + f"trufflehog findings: {len(hits)}")
sys.exit(1 if hits else 0)
PY

if [ "$status" -ne 0 ]; then
  echo "scan FAILED (values are redacted; see reports in ${OUT#$ROOT/})" >&2
  exit 1
fi
echo "scan clean"
