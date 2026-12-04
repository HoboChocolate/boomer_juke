#!/bin/bash
# Removes Big Jukebox. Your music files are not touched.
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
rm -rf "$HOME/.local/share/big-jukebox" "$HOME/.config/big-jukebox" "$HOME/.cache/big-jukebox"
rm -f "$HOME/.local/share/applications/big-jukebox.desktop" "$DESKTOP_DIR/big-jukebox.desktop"
echo "Big Jukebox has been removed. Your music is still where it was."
