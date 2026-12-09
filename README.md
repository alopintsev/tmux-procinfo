# tmux-procinfo

Press **Ctrl-T** to show the active pane's foreground process status in the
tmux message line for up to three seconds:

```text
load: 0.30  cmd: sleep 506 [sleeping/hrtimer_nanosleep] 1.26r 0.00u 0.00s 0% 1280k
```

This is a standalone TPM plugin with a small Rust helper. It works while a
foreground command is running. It sends no signals and needs no daemon,
Python interpreter, or `ps` command at runtime.

## Requirements

- Linux with readable procfs (`/proc`).
- tmux 3.3a or newer and a POSIX shell.
- Source builds: Rust 1.85.1, Cargo and a C linker. The version is pinned in
  `rust-toolchain.toml`; rustup can install it automatically on the first build.
- Prebuilt release archives: no Rust toolchain is needed.

Linux x86-64 and ARM64 are the intended release platforms. macOS and BSD are
not implemented. On a restrictive procfs mount, some process details may be
unavailable.

## Install with one copy-paste block

Run this inside your own tmux session on a Linux host. It downloads the
matching release archive, verifies its checksum, and installs only in your
home directory. No `sudo`, Rust, Python or TPM is needed. The selected version
must be a published GitHub release with binary assets; a draft or an Actions
artifact is not a public release download.

```sh
sh <<'INSTALL_TMUX_PROCINFO'
set -eu

[ "$(uname -s)" = Linux ] || {
    echo 'Linux is required.' >&2
    exit 1
}
[ -n "${TMUX:-}" ] || {
    echo 'Run this inside your tmux session.' >&2
    exit 1
}
for tool in tmux curl sha256sum tar awk sort head; do
    command -v "$tool" >/dev/null || {
        echo "Required command is missing: $tool" >&2
        exit 1
    }
done
tmux_version=$(tmux display-message -p '#{version}')
oldest=$(printf '%s\n' 3.3a "$tmux_version" | LC_ALL=C sort -V | head -n 1)
[ "$oldest" = 3.3a ] || {
    echo "tmux 3.3a or newer is required (server: $tmux_version)." >&2
    exit 1
}
arch=$(uname -m)
case "$arch" in
    x86_64|aarch64) ;;
    *) echo "Unsupported architecture: $arch" >&2; exit 1 ;;
esac

version=0.1.0
archive="tmux-procinfo-$version-linux-$arch.tar.gz"
base="https://github.com/alopintsev/tmux-procinfo/releases/download/v$version"
procinfo_tmp=$(mktemp -d)
trap 'rm -rf "$procinfo_tmp"' 0
trap 'exit 1' HUP INT TERM
cd "$procinfo_tmp"

curl -fsSL --proto '=https' --proto-redir '=https' \
    "$base/$archive" -o "$archive"
curl -fsSL --proto '=https' --proto-redir '=https' \
    "$base/SHA256SUMS" -o SHA256SUMS
awk -v file="$archive" '$2 == file { print }' SHA256SUMS | sha256sum -c -

mkdir -p "$HOME/.tmux/plugins"
tar -xzf "$archive" -C "$HOME/.tmux/plugins"
line="run-shell '~/.tmux/plugins/tmux-procinfo/procinfo.tmux'"
conf="$HOME/.tmux.conf"
if ! grep -Fxq -- "$line" "$conf" 2>/dev/null; then
    printf '\n%s\n' "$line" >> "$conf"
fi
tmux run-shell 'exec "$HOME/.tmux/plugins/tmux-procinfo/procinfo.tmux"'
echo 'Installed. Run sleep 30 and press Ctrl-T.'
INSTALL_TMUX_PROCINFO
```

Each user runs the block under their own account. It configures that user's
tmux server. Repeating the block does not duplicate the configuration line.

## Install with TPM and build from source

Put this before TPM's initialization line in `~/.tmux.conf`:

```tmux
set -g @plugin 'alopintsev/tmux-procinfo'
```

For a private fork, use its SSH clone URL instead and give Git on the tmux
host read access to that repository.

Press **prefix + I** to fetch the plugin. Build the helper on the Linux host
where tmux runs, then load the plugin again:

```sh
~/.tmux/plugins/tmux-procinfo/scripts/build.sh
tmux run-shell 'exec "$HOME/.tmux/plugins/tmux-procinfo/procinfo.tmux"'
```

The launcher reports a missing helper until the build is complete. It never
downloads or compiles code implicitly. Repeat the build after updating the
source through TPM.

## Install a prebuilt release archive manually

When releases are published, download the archive for your Linux architecture
and `SHA256SUMS` from the same GitHub release. Check the archive's checksum.
For example, for x86-64:

```sh
archive=tmux-procinfo-0.1.0-linux-x86_64.tar.gz
awk -v file="$archive" '$2 == file { print }' SHA256SUMS | sha256sum -c - &&
    mkdir -p "$HOME/.tmux/plugins" &&
    tar -xzf "$archive" -C "$HOME/.tmux/plugins"
```

Use the `linux-aarch64` archive for ARM64. Add this to `~/.tmux.conf`:

```tmux
run-shell '~/.tmux/plugins/tmux-procinfo/procinfo.tmux'
```

Then reload the configuration:

```sh
tmux source-file "$HOME/.tmux.conf"
```

Manual release installations are updated by replacing the extracted plugin
with the next release. TPM's Git-based updater does not manage these archives.
Release helpers are statically linked with musl. The archive includes the
launcher, helper, README and license; the source remains in Git.

## Configure

Set options before the plugin is loaded:

```tmux
# Defaults:
set -g @procinfo-key 'C-t'
set -g @procinfo-duration '3000'

# Alternative key:
# set -g @procinfo-key 'M-t'

# Disable and remove the plugin's current binding:
# set -g @procinfo-key 'none'
```

The key is bound without the tmux prefix. It replaces any existing tmux root
binding for that key. The duration is 1–60000 milliseconds. Another key press
can dismiss the message sooner. Loading the plugin again updates its binding;
disabling it preserves a replacement binding you have installed afterwards.

## Try it

In a pane, run `sleep 30` and press **Ctrl-T**. The status should name `sleep`.
The command continues running. Press **Ctrl-C** to stop it normally.
For a busy process, run `yes >/dev/null`, press **Ctrl-T**, then **Ctrl-C**.

## What is measured

- `load`: one-minute load average visible on the tmux host.
- `cmd`: one visible process in the pane's foreground process group. The
  lowest PID is selected; if the group leader has exited, a surviving member
  can still be shown. The pane's session ID disambiguates TTY device numbers
  reused by separate terminal namespaces. A pipeline is not reported as an
  aggregate.
- Brackets: Linux process state, plus its wait channel when available.
- `r`, `u`, `s`: elapsed, user CPU and system CPU time in seconds.
- `%`: average CPU use over that process's lifetime. This differs from
  FreeBSD's scheduler-based Ctrl-T percentage.
- `k`: current resident memory in KiB, from procfs RSS pages.

During SSH, the report describes the SSH client on the machine running tmux.
It does not inspect the remote server's processes. It cannot provide an
application-specific progress report such as bytes copied by `dd`.
The data is a best-effort snapshot: processes can exit or change foreground
groups while it is collected. Control characters in process names are
replaced with `?`; tmux format and style markers are escaped.

## Build and test

```sh
cargo fmt --check
cargo clippy --locked --offline --all-targets -- -D warnings
cargo test --locked --offline
scripts/build.sh
python3 -B -m unittest discover -s tests -v
```

The Rust helper has no Cargo dependencies and uses no unsafe code. It reads
procfs directly. On Ctrl-T, tmux starts a shell which uses `exec` to run the
helper. The helper uses `exec` again to become the tmux message client; it
does not fork further helper processes. Python is used only for the Linux
acceptance tests, which attach a real PTY to isolated tmux servers.

For standalone CLI use, pass `--tty /dev/pts/N --pane-pid PID`, where `PID` is
tmux's `#{pane_pid}` for that pane. The plugin always supplies this anchor.
The optional `--tty`-only CLI mode cannot distinguish different devpts mounts
that reuse device numbers while sharing process visibility.

Every GitHub CI run tests native Linux x86-64 and ARM64, builds static musl
helpers, and tests the extracted packages. The run's **Artifacts** section
contains a combined `tmux-procinfo-<version>` download with both archives and
`SHA256SUMS`. Downloading Actions artifacts requires GitHub sign-in.

Pushing a `v<version>` tag automatically runs **Draft release** and attaches
the CI-built packages to a draft. The tag must match `Cargo.toml`.
To build an existing release tag with the current workflow, select
**Actions → Draft release → Run workflow**, leave the branch at `main`, and
enter its version without `v`. The command-line equivalent is:

```sh
gh workflow run release.yml --ref main -f version=0.1.0
```

Maintainers using Git SSH without GitHub API authentication can instead push
an explicit `build/v<version>` tag at the current workflow commit. This runs
the current automation against the existing immutable `v<version>` source
tag; it does not move that release tag. For example:

```sh
git tag build/v0.1.0
git push origin build/v0.1.0
```

Review and publish the resulting draft explicitly in GitHub. The workflow
can update its known binary assets in an existing draft, but refuses to
overwrite a published release. No workflow changes repository visibility or
publishes a public release automatically. GitHub supplies source archives
from the release tag.

## License

MIT. See [LICENSE](LICENSE).
