#!/usr/bin/env bash
# Register an Apple Silicon Mac as a private GitHub Actions runner for
# ntropey/vaporwave-runner-9000 and install it as a launchd service.
#
# Run this ON THE MAC, as the user that will own the build:
#
#   brew install gh
#   gh auth login
#   ./scripts/setup-macos-runner.sh
#
# Then dispatch the macOS DMG workflow with:
#   runner: dolce-macos
#
# Optional overrides:
#   REPO=ntropey/vaporwave-runner-9000 \
#   RUNNER_NAME=studio-mac \
#   RUNNER_LABELS=dolce-macos \
#   ./scripts/setup-macos-runner.sh

set -euo pipefail

REPO="${REPO:-ntropey/vaporwave-runner-9000}"
RUNNER_NAME="${RUNNER_NAME:-$(scutil --get ComputerName 2>/dev/null | tr ' ' '-')-dolce}"
RUNNER_LABELS="${RUNNER_LABELS:-dolce-macos}"
RUNNER_DIR="${RUNNER_DIR:-$HOME/actions-runner-dolce}"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "This script must run on macOS." >&2
  exit 1
fi

if [[ "$(uname -m)" != "arm64" ]]; then
  echo "Warning: Dolce Colore macOS builds target Apple Silicon; this Mac reports $(uname -m)." >&2
fi

if ! command -v gh >/dev/null 2>&1; then
  echo "GitHub CLI (gh) is required. Install it with: brew install gh" >&2
  exit 1
fi

if ! gh auth status >/dev/null 2>&1; then
  echo "Run 'gh auth login' first with an account that can administer ${REPO}." >&2
  exit 1
fi

if [[ -e "$RUNNER_DIR" ]]; then
  echo "Runner directory already exists: ${RUNNER_DIR}" >&2
  echo "Remove it or set RUNNER_DIR to a new path." >&2
  exit 1
fi

if ! xcodebuild -version >/dev/null 2>&1; then
  echo "Warning: Xcode is not selected. Install Xcode and run:" >&2
  echo "  sudo xcode-select -s /Applications/Xcode.app" >&2
fi

RUNNER_VERSION="$(gh api repos/actions/runner/releases/latest --jq .tag_name | sed 's/^v//')"
ARCHIVE="actions-runner-osx-arm64-${RUNNER_VERSION}.tar.gz"
URL="https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/${ARCHIVE}"

echo "Installing GitHub Actions runner ${RUNNER_VERSION} into ${RUNNER_DIR}"
mkdir -p "$RUNNER_DIR"
curl -fL "$URL" -o "${RUNNER_DIR}/${ARCHIVE}"
tar -xzf "${RUNNER_DIR}/${ARCHIVE}" -C "$RUNNER_DIR"
rm -f "${RUNNER_DIR}/${ARCHIVE}"

TOKEN="$(gh api -X POST "repos/${REPO}/actions/runners/registration-token" --jq .token)"

cd "$RUNNER_DIR"
./config.sh \
  --url "https://github.com/${REPO}" \
  --token "$TOKEN" \
  --name "$RUNNER_NAME" \
  --labels "$RUNNER_LABELS" \
  --unattended \
  --replace

./svc.sh install
./svc.sh start
./svc.sh status || true

cat <<EOF

Runner registered:
  repo:   ${REPO}
  name:   ${RUNNER_NAME}
  labels: ${RUNNER_LABELS}
  dir:    ${RUNNER_DIR}

Dispatch the macOS DMG workflow with:
  runner: dolce-macos

Check service status later:
  cd "${RUNNER_DIR}" && ./svc.sh status
EOF
