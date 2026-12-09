#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
helper=${TMUX_PROCINFO_BIN:-"$root/bin/tmux-procinfo"}
key=$(tmux show-option -gqv @procinfo-key)
duration=$(tmux show-option -gqv @procinfo-duration)
key=${key:-C-t}
duration=${duration:-3000}

fail() {
    printf 'tmux-procinfo: %s\n' "$1" >&2
    tmux display-message -- "tmux-procinfo: $1" 2>/dev/null || :
    exit 1
}

clear_old_binding() {
    old_key=$(tmux show-option -gqv @procinfo-owned-key)
    old_binding=$(tmux show-option -gqv @procinfo-owned-binding)
    if [ -n "$old_key" ] && [ -n "$old_binding" ] && [ "$old_key" != "$key" ]; then
        current=$(tmux list-keys -T root "$old_key" 2>/dev/null || :)
        if [ "$current" = "$old_binding" ]; then
            tmux unbind-key -n "$old_key"
        fi
    fi
}

if [ "$key" = none ]; then
    clear_old_binding
    tmux set-option -gu @procinfo-owned-key
    tmux set-option -gu @procinfo-owned-binding
    exit 0
fi

[ "$(uname -s)" = Linux ] || fail 'Linux is required.'
case "$duration" in
    ''|*[!0-9]*) fail '@procinfo-duration must be an integer from 1 to 60000.' ;;
esac
[ "${#duration}" -le 5 ] || fail '@procinfo-duration must be from 1 to 60000.'
[ "$duration" -ge 1 ] && [ "$duration" -le 60000 ] || fail '@procinfo-duration must be from 1 to 60000.'
[ -x "$helper" ] || fail 'Helper is missing. Run scripts/build.sh or install a release binary.'

# Protect the executable path for /bin/sh and then for tmux's format expander.
# tmux supplies the remaining arguments using its q: shell-quoting modifier.
quoted_helper=$(printf '%s' "$helper" | sed "s/'/'\\\\''/g; s/#/##/g")
command="exec '$quoted_helper' --tty #{q:pane_tty} --pane-pid #{pane_pid} --socket #{q:socket_path} --client #{q:client_name} --duration $duration"
tmux bind-key -n "$key" run-shell -b "$command"
clear_old_binding
binding=$(tmux list-keys -T root "$key")
tmux set-option -g @procinfo-owned-key "$key"
tmux set-option -g @procinfo-owned-binding "$binding"
