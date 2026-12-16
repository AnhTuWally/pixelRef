#!/bin/sh
# Adds this copy of pixelRef to your applications menu and opens .pxref boards with it.
#
#     ./install-desktop.sh            set up, for you only (no root needed)
#     ./install-desktop.sh --remove   undo it
#
# Other file types only get pixelRef under "Open with"; their default apps are not changed.
# Run it again if you move the pixelRef folder.
set -eu

HERE=$(dirname "$(readlink -f "$0")")
APP=$(dirname "$HERE")/pixelRef
DATA=${XDG_DATA_HOME:-$HOME/.local/share}
DESKTOP=$DATA/applications/pixelref.desktop
MIME=$DATA/mime/packages/pixelref.xml
ICON=$DATA/icons/hicolor/256x256/apps/pixelref.png

refresh() {
    # Each is optional: desktops without these tools pick the files up by themselves.
    if command -v update-mime-database >/dev/null; then update-mime-database "$DATA/mime" || true; fi
    if command -v update-desktop-database >/dev/null; then update-desktop-database "$DATA/applications" || true; fi
}

case "${1:-}" in
--remove)
    rm -f "$DESKTOP" "$MIME" "$ICON"
    refresh
    echo "pixelRef was removed from your applications menu."
    ;;
"")
    [ -x "$APP" ] || { echo "Can't find pixelRef at $APP" >&2; exit 1; }
    case "$APP" in
    *[\"\`\$\\%]*) echo "The folder name has a character a menu entry can't use: $APP" >&2; exit 1;;
    esac
    mkdir -p "$(dirname "$DESKTOP")" "$(dirname "$MIME")" "$(dirname "$ICON")"
    cp "$HERE/pixelref-mime.xml" "$MIME"
    cp "$HERE/pixelref.png" "$ICON"
    while IFS= read -r line; do
        case "$line" in
        Exec=*) printf 'Exec="%s" %%F\n' "$APP";;
        *) printf '%s\n' "$line";;
        esac
    done < "$HERE/pixelref.desktop" > "$DESKTOP"
    refresh
    if command -v xdg-mime >/dev/null; then
        mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}"
        xdg-mime default pixelref.desktop application/x-pixelref || true
    fi
    echo "pixelRef is in your applications menu, and .pxref boards open with it."
    ;;
*)
    echo "usage: $0 [--remove]" >&2
    exit 2
    ;;
esac
