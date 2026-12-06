#!/bin/bash
# Installs BoomerJuke for the current user on Linux Mint.
# Run it from this folder with:   bash install.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$HOME/.local/share/boomerjuke"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"

echo "BoomerJuke: installing the music parts it needs (you may be asked for your password)..."
sudo apt-get install -y python3-gi python3-gi-cairo gir1.2-gtk-3.0 \
    gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 \
    gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-ugly gstreamer1.0-libav python3-mutagen \
    fonts-lobstertwo fonts-leckerli-one

echo "Copying the player..."
mkdir -p "$APP_DIR" "$HOME/.local/share/applications"
cp "$HERE/boomerjuke.py" "$HERE/icon.svg" "$APP_DIR/"
chmod +x "$APP_DIR/boomerjuke.py"

# Tidy away the older "Big Jukebox" version if it is there.
# (Its settings are carried over automatically.)
rm -rf "$HOME/.local/share/big-jukebox"
rm -f "$HOME/.local/share/applications/big-jukebox.desktop" \
      "$DESKTOP_DIR/big-jukebox.desktop"

DESKTOP_FILE="$HOME/.local/share/applications/boomerjuke.desktop"
cat > "$DESKTOP_FILE" <<DESK
[Desktop Entry]
Type=Application
Name=BoomerJuke
Comment=Jukebox music player with large text
Exec=/usr/bin/python3 $APP_DIR/boomerjuke.py
Icon=$APP_DIR/icon.svg
Terminal=false
Categories=AudioVideo;Audio;Player;
StartupWMClass=boomerjuke
DESK
chmod +x "$DESKTOP_FILE"

if [ -d "$DESKTOP_DIR" ]; then
    cp "$DESKTOP_FILE" "$DESKTOP_DIR/boomerjuke.desktop"
    chmod +x "$DESKTOP_DIR/boomerjuke.desktop"
    gio set "$DESKTOP_DIR/boomerjuke.desktop" metadata::trusted true 2>/dev/null || true
fi

echo
echo "Done! Open BoomerJuke from the Menu (under Sound & Video) or from the desktop icon."
