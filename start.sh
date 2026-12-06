#!/bin/sh
# Starts SeizuCutter on macOS and Linux. On the first start uv is installed if it is missing,
# then uv downloads Python and all packages (this takes a few minutes once).
cd "$(dirname "$0")" || exit 1

# System libraries the Qt window needs on Linux (Debian/Ubuntu package names)
QT_SYSTEM_PACKAGES="libxcb-cursor0 libegl1 libxkbcommon-x11-0"
# The same libraries as file names, checked on distributions without apt
QT_SYSTEM_LIBS="libxcb-cursor.so.0 libEGL.so.1 libxkbcommon-x11.so.0"

# Checks the Qt system libraries and offers to install missing ones with apt
check_linux_libraries() {
    if command -v dpkg-query >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
        missing=""
        for pkg in $QT_SYSTEM_PACKAGES; do
            if ! dpkg-query -W -f='${Status}\n' "$pkg" 2>/dev/null | grep -q "ok installed"; then
                missing="$missing $pkg"
            fi
        done
        [ -z "$missing" ] && return 0

        echo "Missing system libraries for the app window:$missing"
        if [ "$(id -u)" -eq 0 ]; then
            sudo_cmd=""
        elif command -v sudo >/dev/null 2>&1; then
            sudo_cmd="sudo "
        else
            echo "Install them as root with: apt-get install$missing"
            return 0
        fi

        # Only ask when someone can answer, otherwise just show the command
        if [ ! -t 0 ]; then
            echo "Install them with: ${sudo_cmd}apt-get install$missing"
            return 0
        fi
        printf "Install them now with '%sapt-get install%s'? [y/N] " "$sudo_cmd" "$missing"
        read -r answer
        case "$answer" in
            [yYjJ]*)
                # shellcheck disable=SC2086
                if ! ${sudo_cmd}apt-get install $missing; then
                    echo "Installation failed. Try '${sudo_cmd}apt-get update' first, then start again."
                fi
                ;;
            *)
                echo "Skipped. The app window may not open without them."
                ;;
        esac
    else
        ldconfig_cmd=$(command -v ldconfig || echo /sbin/ldconfig)
        [ -x "$ldconfig_cmd" ] || return 0
        missing=""
        for lib in $QT_SYSTEM_LIBS; do
            if ! "$ldconfig_cmd" -p | grep -qF "$lib"; then
                missing="$missing $lib"
            fi
        done
        if [ -n "$missing" ]; then
            echo "Missing system libraries for the app window:$missing"
            echo "Install them with your distribution's package manager, see README.md, section Linux notes."
        fi
    fi
}

if [ "$(uname -s)" = "Linux" ]; then
    check_linux_libraries
fi

UV=$(command -v uv)
if [ -z "$UV" ]; then
    UV="$HOME/.local/bin/uv"
fi
if [ ! -x "$UV" ]; then
    echo "uv is not installed yet, installing it now ..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
fi
if [ ! -x "$UV" ]; then
    echo "uv could not be installed. See README.md, section Installation."
    exit 1
fi
exec "$UV" run seizucutter "$@"
