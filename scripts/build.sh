#!/bin/sh
# Build locally; the TPM launcher never downloads or compiles code implicitly.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ "$(uname -s)" != Linux ]; then
    echo 'tmux-procinfo currently supports Linux only.' >&2
    exit 1
fi
cd "$root"
CARGO_TARGET_DIR="$root/target" cargo build --release --locked --offline
mkdir -p bin
install -m 755 target/release/tmux-procinfo bin/tmux-procinfo
printf '%s\n' "Built $root/bin/tmux-procinfo"
