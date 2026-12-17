#!/bin/bash
# Public Setup Wizard entry. The shared Bootstrap owns traps and lifecycle.
umask 077

SCRIPT_PATH=${BASH_SOURCE[0]}
case "$SCRIPT_PATH" in
    /*) ;;
    *) SCRIPT_PATH="$PWD/$SCRIPT_PATH" ;;
esac
if [ -L "$SCRIPT_PATH" ]; then
    printf '%s\n' "Bootstrap script may not be a symlink." >&2
    exit 1
fi
SCRIPT_DIR=$(/usr/bin/dirname "$SCRIPT_PATH") || {
    printf '%s\n' "Cannot locate Bootstrap script." >&2
    exit 1
}
SCRIPT_DIR=$(cd -P "$SCRIPT_DIR" 2>/dev/null && pwd -P) || {
    printf '%s\n' "Cannot resolve Bootstrap directory." >&2
    exit 1
}
BOOTSTRAP_SCRIPT="$SCRIPT_DIR/bootstrap.sh"
if [ -L "$BOOTSTRAP_SCRIPT" ] || [ ! -f "$BOOTSTRAP_SCRIPT" ]; then
    printf '%s\n' "Shared Bootstrap is missing or unsafe." >&2
    exit 1
fi

exec /bin/bash "$BOOTSTRAP_SCRIPT" wizard "$@"
