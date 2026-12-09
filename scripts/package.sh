#!/bin/sh
set -eu

if [ "$#" -gt 2 ]; then
    printf 'Usage: %s [helper [output-directory]]\n' "$0" >&2
    exit 2
fi

name=tmux-procinfo
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
helper=${1:-${HELPER_PATH:-"$root/target/release/$name"}}
output=${2:-"$root/dist"}

if [ "$(uname -s)" != Linux ]; then
    printf 'Run this script on Linux with a native helper.\n' >&2
    exit 1
fi
arch=$(uname -m)
case "$arch" in
    x86_64|aarch64) ;;
    *)
        printf 'Unsupported release architecture: %s\n' "$arch" >&2
        exit 1
        ;;
esac
if [ ! -f "$helper" ] || [ ! -x "$helper" ]; then
    printf 'Helper is missing or not executable: %s\n' "$helper" >&2
    exit 1
fi

version=$(sed -n 's/^version = "\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)"$/\1/p' "$root/Cargo.toml")
if [ -z "$version" ]; then
    printf 'Expected an x.y.z package version in Cargo.toml.\n' >&2
    exit 1
fi

umask 022
mkdir -p -- "$output"
staging=$(mktemp -d -- "$output/.package.XXXXXX")
trap 'rm -rf -- "$staging"' 0
trap 'exit 1' HUP INT TERM

mkdir -p -- "$staging/$name/bin"
install -m 755 -- "$root/procinfo.tmux" "$staging/$name/procinfo.tmux"
install -m 755 -- "$helper" "$staging/$name/bin/$name"
install -m 644 -- "$root/README.md" "$root/LICENSE" "$staging/$name"

archive="$name-$version-linux-$arch.tar.gz"
tar -C "$staging" -czf "$staging/$archive" "$name"
mv -fT -- "$staging/$archive" "$output/$archive"
printf '%s\n' "$output/$archive"
