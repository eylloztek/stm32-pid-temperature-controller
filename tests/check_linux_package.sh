#!/usr/bin/env bash
# Verify the distributed archive from a fresh directory with no local GUI source.
set -euo pipefail
: "${VERSION:?Set VERSION to the package version without v}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
tar -xzf "out/PID-Temperature-GUI-$VERSION-linux-x64.tar.gz" -C "$work"
cd "$work/PID-Temperature-GUI"
test -x ./PID-Temperature-GUI
test -f LICENSE.txt
test -d _internal
timeout 45s xvfb-run -a -s "-screen 0 1600x1000x24" bash -eu -c '
  ./PID-Temperature-GUI >gui.log 2>&1 &
  pid=$!
  trap "kill $pid 2>/dev/null || true" EXIT
  for i in {1..100}; do
    if ! kill -0 "$pid" 2>/dev/null; then break; fi
    if xdotool search --onlyvisible --name "^STM32 PID Temperature Controller$" >/dev/null; then
      sleep 2
      if kill -0 "$pid" 2>/dev/null && ! grep -qE "Traceback|Exception in Tkinter callback" gui.log; then
        echo "Packaged Linux GUI opened successfully."
        exit 0
      fi
      break
    fi
    sleep 0.2
  done
  cat gui.log >&2
  echo "No working application window detected." >&2
  exit 1
'
