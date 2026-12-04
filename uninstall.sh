#!/bin/bash
# Removes BoomerJuke. Your music files are not touched.
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
rm -rf "$HOME/.local/share/boomerjuke" "$HOME/.config/boomerjuke" "$HOME/.cache/boomerjuke"
rm -f "$HOME/.local/share/applications/boomerjuke.desktop" "$DESKTOP_DIR/boomerjuke.desktop"
echo "BoomerJuke has been removed. Your music is still where it was."
