#!/bin/sh
# Restricted SSH forced command for PyAgentDeck.
#
# Install root-owned at /usr/local/sbin/pyagentdeck-radiance (0755) and add
# the dedicated public key to ~stliu/.ssh/authorized_keys with:
#   restrict,command="/usr/local/sbin/pyagentdeck-radiance" ssh-ed25519 AAAA... pyagentdeck
#
# It is not a daemon and accepts only: status, start, stop.
set -eu
umask 077
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

DOCKER=/usr/bin/docker
COMPOSE=/srv/radiance/compose.yaml
PROJECT=radiance-qwen4
SERVICE=radiance
CONTAINER=radiance-qwen4

fail() {
    printf '{"ok":false,"error":"%s"}\n' "$1"
    exit 1
}

# OpenSSH puts the client's requested command here when forced command is set.
# Only the exact helper name and one of three literal actions are accepted.
original_command=${SSH_ORIGINAL_COMMAND:-}
set -f
# shellcheck disable=SC2086
set -- $original_command
[ "$#" -eq 2 ] || fail "action not allowed"
case "$1" in
    /usr/local/sbin/pyagentdeck-radiance|pyagentdeck-radiance) ;;
    *) fail "action not allowed" ;;
esac
action=$2
case "$action" in
    status|start|stop) ;;
    *) fail "action not allowed" ;;
esac

[ -x "$DOCKER" ] || fail "docker is unavailable"
"$DOCKER" info >/dev/null 2>&1 || fail "Docker daemon is unavailable"

inspect_container() {
    if out=$("$DOCKER" inspect \
        --format '{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.State.ExitCode}}' \
        "$CONTAINER" 2>/dev/null); then
        state=${out%%|*}
        rest=${out#*|}
        health=${rest%%|*}
        code=${rest#*|}
        printf '{"ok":true,"state":"%s","health":"%s","exit_code":%s}\n' "$state" "$health" "$code"
        return 0
    fi
    return 1
}

if [ "$action" = "status" ]; then
    if ! inspect_container; then
        printf '{"ok":true,"state":"not_found","health":"none","exit_code":null}\n'
    fi
    exit 0
fi

if [ "$action" = "start" ]; then
    "$DOCKER" compose -p "$PROJECT" -f "$COMPOSE" up -d "$SERVICE" >/dev/null 2>&1 \
        || fail "docker compose up failed"
else
    "$DOCKER" compose -p "$PROJECT" -f "$COMPOSE" stop "$SERVICE" >/dev/null 2>&1 \
        || fail "docker compose stop failed"
fi

inspect_container || fail "container missing after $action"
