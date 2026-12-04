#!/bin/bash
# Installs Big Jukebox for the current user on Linux Mint.
# Run it from this folder with:   bash install.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$HOME/.local/share/big-jukebox"

echo "Big Jukebox: installing the music parts it needs (you may be asked for your password)..."
sudo apt-get install -y python3-gi gir1.2-gtk-3.0 gir1.2-gstreamer-1.0 \
    gir1.2-gst-plugins-base-1.0 gstreamer1.0-plugins-base \
    gstreamer1.0-plugins-good gstreamer1.0-plugins-ugly gstreamer1.0-libav \
    python3-mutagen

echo "Copying the player..."
mkdir -p "$APP_DIR" "$HOME/.local/share/applications"
cp "$HERE/big_jukebox.py" "$HERE/icon.svg" "$APP_DIR/"
chmod +x "$APP_DIR/big_jukebox.py"

DESKTOP_FILE="$HOME/.local/share/applications/big-jukebox.desktop"
cat > "$DESKTOP_FILE" <<DESK
[Desktop Entry]
Type=Application
Name=Big Jukebox
Comment=Simple music player with large text
Exec=/usr/bin/python3 $APP_DIR/big_jukebox.py
Icon=$APP_DIR/icon.svg
Terminal=false
Categories=AudioVideo;Audio;Player;
DESK
chmod +x "$DESKTOP_FILE"

# Put a shortcut on the desktop too.
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
if [ -d "$DESKTOP_DIR" ]; then
    cp "$DESKTOP_FILE" "$DESKTOP_DIR/big-jukebox.desktop"
    chmod +x "$DESKTOP_DIR/big-jukebox.desktop"
    gio set "$DESKTOP_DIR/big-jukebox.desktop" metadata::trusted true 2>/dev/null || true
fi

echo
echo "Done! Open Big Jukebox from the Menu (under Sound & Video) or from the desktop icon."
