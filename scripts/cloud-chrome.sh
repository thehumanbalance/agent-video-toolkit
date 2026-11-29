#!/usr/bin/env bash
# Chrome for Remotion in a cloud session (Claude Code on the web) or any sandbox whose only way
# out is an HTTPS proxy.
#
# Remotion launches Chrome with --no-proxy-server, so a page that fetches anything from the
# internet at render time (@remotion/google-fonts, a remote <Img>) hangs until the 30 s
# delayRender timeout. This wrapper drops those switches and hands Chrome the session's
# HTTPS_PROXY instead. Chrome reads the proxy CA from the NSS store the session sets up, so TLS
# stays verified. localhost (Remotion's own bundle server) never goes through the proxy.
#
# Use it with any Remotion command:
#   npx remotion render ... --browser-executable="$PWD/../../scripts/cloud-chrome.sh"
# or let the setup script export REMOTION_CHROME and pass --browser-executable="$REMOTION_CHROME".
#
# The real browser: $CLOUD_CHROME_REAL, else the preinstalled Playwright headless shell, else the
# one Remotion downloaded into the current project.
set -euo pipefail

real="${CLOUD_CHROME_REAL:-}"
if [ -z "$real" ]; then
  for c in /opt/pw-browsers/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell \
           "$PWD"/node_modules/.remotion/chrome-headless-shell/linux64/chrome-headless-shell-linux64/chrome-headless-shell; do
    if [ -x "$c" ]; then real="$c"; break; fi
  done
fi
if [ -z "$real" ]; then
  echo "cloud-chrome.sh: no Chrome found. Set CLOUD_CHROME_REAL, or run: npx remotion browser ensure" >&2
  exit 127
fi

proxy="${HTTPS_PROXY:-${https_proxy:-}}"
args=()
for a in "$@"; do
  if [ -n "$proxy" ]; then
    case "$a" in
      --no-proxy-server|--proxy-server=*|--proxy-bypass-list=*) continue ;;
    esac
  fi
  args+=("$a")
done
if [ -n "$proxy" ]; then
  args+=("--proxy-server=$proxy" "--proxy-bypass-list=localhost;127.0.0.1;[::1]")
fi
exec "$real" "${args[@]}"
