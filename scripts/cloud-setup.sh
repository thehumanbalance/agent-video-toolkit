#!/usr/bin/env bash
# Set up claude-code-video-toolkit in a cloud session (Claude Code on the web) or on a fresh Linux box.
#
# Versions come from the lockfiles: uv.lock and .python-version for Python, each package-lock.json for
# Remotion and the rest of the Node side. This script pins uv itself and adds nothing unpinned.
# It is idempotent, and it never fails: a step that fails is reported and the rest carry on, because a
# failing environment setup script stops a cloud session from starting.
#
#   bash scripts/cloud-setup.sh                 # everything
#   bash scripts/cloud-setup.sh --check         # report what is there, install nothing
#   CLOUD_SETUP_TEMPLATES="product-demo howto" bash scripts/cloud-setup.sh   # only these templates
#
# Credentials are not handled here (a setup script cannot read the environment's variables or
# secrets). They live in the cloud environment's settings; see docs/cloud.md.

set -u
UV_VERSION=0.11.32
PY_EXTRAS=(modal youtube prosody mcp vision) # not whisper: torch is several GB, and Scribe makes captions
NODE_MIN=22
PRESET_PLAYWRIGHT=/opt/node-tools/node_modules # the cloud image's Playwright, matching its browser

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root" || exit 0
check=0
[ "${1:-}" = "--check" ] && check=1
export PATH="$HOME/.local/bin:$PATH"
failed=()

say() { printf '[cloud-setup] %s\n' "$*"; }
run() { # run "label" cmd...: report a failure and carry on
  local label="$1"; shift
  if [ "$check" = 1 ]; then say "would run: $label"; return 0; fi
  say "$label"
  if ! "$@"; then failed+=("$label"); say "FAILED: $label (continuing)"; fi
}

# uv, pinned
if ! command -v uv >/dev/null 2>&1; then
  run "install uv $UV_VERSION" sh -c "curl -LsSf https://astral.sh/uv/$UV_VERSION/install.sh | sh"
else
  say "uv $(uv --version 2>/dev/null | awk '{print $2}') present (installer pin: $UV_VERSION)"
fi

# Python environment from uv.lock (--locked refuses a lockfile that no longer matches pyproject.toml)
extras=(); for e in "${PY_EXTRAS[@]}"; do extras+=(--extra "$e"); done
run "uv sync --locked ${extras[*]}" uv sync --locked "${extras[@]}"

# FFmpeg (the image ships it; install only if missing)
if ! command -v ffmpeg >/dev/null 2>&1; then
  run "apt-get install ffmpeg" sh -c "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends ffmpeg"
fi

# Node (the image ships it under /opt/node22)
node_major="$(node --version 2>/dev/null | sed -E 's/^v([0-9]+).*/\1/')"
if [ -z "$node_major" ] || [ "$node_major" -lt "$NODE_MIN" ]; then
  failed+=("node >= $NODE_MIN"); say "Node $NODE_MIN or later is needed for Remotion (found: ${node_major:-none})"
fi

# Remotion templates from their lockfiles
templates="${CLOUD_SETUP_TEMPLATES:-$(for d in templates/*/; do [ -f "$d/package-lock.json" ] && basename "$d"; done)}"
for t in $templates; do
  [ -f "templates/$t/package-lock.json" ] || { say "skip $t (no package-lock.json)"; continue; }
  run "npm ci templates/$t" sh -c "cd 'templates/$t' && npm ci --no-audit --no-fund --loglevel=error"
done

# playwright/ (record-demo, qc.py --layout): its lockfile pins an older Playwright that would want its own
# browser download. Point it at the image's Playwright, whose browser is already installed.
run "npm ci playwright" sh -c "cd playwright && npm ci --no-audit --no-fund --loglevel=error"
if [ -d "$PRESET_PLAYWRIGHT/playwright" ] && [ -d playwright/node_modules ]; then
  for p in playwright playwright-core; do
    run "link playwright/node_modules/$p to the preinstalled one" sh -c \
      "rm -rf 'playwright/node_modules/$p' && ln -s '$PRESET_PLAYWRIGHT/$p' 'playwright/node_modules/$p'"
  done
fi

# Chrome for Remotion through the session proxy (REMOTION_CHROME points here)
chmod +x scripts/cloud-chrome.sh 2>/dev/null
chrome="$(scripts/cloud-chrome.sh --version 2>/dev/null)" || chrome="none found"

say "-------------------------------------------"
say "node    $(node --version 2>/dev/null)"
say "python  $(uv run --no-sync python --version 2>/dev/null)"
say "uv      $(uv --version 2>/dev/null | awk '{print $2}')"
say "ffmpeg  $(ffmpeg -version 2>/dev/null | head -1 | awk '{print $3}')"
say "chrome  $chrome"
say "remotion $(node -p "require('./templates/product-demo/node_modules/remotion/package.json').version" 2>/dev/null || echo 'not installed')"
if [ "${#failed[@]}" -gt 0 ]; then
  say "finished with ${#failed[@]} failed step(s): ${failed[*]}"
else
  say "finished: all steps ok"
fi
exit 0
