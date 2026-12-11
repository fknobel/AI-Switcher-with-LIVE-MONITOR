#!/bin/bash
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "=== AI-Switcher & RTX Linux Tray Installer ==="
sudo apt update && sudo apt install -y python3 python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 numactl

python3 "$DIR/ai_config.py"
python3 -c "import json,os; p=os.path.expanduser('~/.config/ai-switcher/config.json'); c=json.load(open(p)); c['paths']['base_dir']='$DIR'; c['paths']['icons_dir']='$DIR/icons'; json.dump(c,open(p,'w'),indent=2)"

echo "$USER ALL=(ALL) NOPASSWD: /usr/local/bin/ai-switch" | sudo tee /etc/sudoers.d/ai-switch >/dev/null
sudo chmod 0440 /etc/sudoers.d/ai-switch

mkdir -p ~/.config/autostart
# Remove stale duplicate tray autostart entries (legacy ai-tray vs rtx-linux-tray naming)
rm -f ~/.config/autostart/ai-tray.desktop ~/.config/autostart/rtx-linux-tray.desktop
cat << DESK > ~/.config/autostart/rtx-linux-tray.desktop
[Desktop Entry]
Type=Application
Name=RTX Linux Tray
Exec=python3 $DIR/ai-tray.py
Icon=utilities-system-monitor
Terminal=false
X-GNOME-Autostart-enabled=true
DESK

echo "[OK] Installation complete! Launching Control Center to verify paths and models..."
python3 "$DIR/ai_settings_gui.py" &
nohup python3 "$DIR/ai-tray.py" >/dev/null 2>&1 &
