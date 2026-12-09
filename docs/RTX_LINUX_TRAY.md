# RTX_Linux_Tray (`ai-tray.py`) Documentation

**RTX_Linux_Tray** (`scripts/ai-tray.py`) is a lightweight GTK3 / Ayatana AppIndicator desktop applet for Linux that provides one-click LLM profile switching and real-time GPU/inference telemetry directly in your system tray.

---

## ⚠️ Important Dependency Notice

**`RTX_Linux_Tray` is a frontend controller and is NOT standalone.**  
It strictly depends on the **AI-Switcher** core ecosystem to function:

1. **CLI Switcher (`ai-switch`):** Must be installed at `/usr/local/bin/ai-switch` with passwordless `sudo` permissions (`NOPASSWD` in `/etc/sudoers.d/`) so the tray applet can switch models without blocking on a terminal password prompt.
2. **Systemd Backend Services:** Requires the configured systemd units (`qwen4.service` for `llama.cpp` and `qwen4-strata.service` for Strata Engine) to query active states and switch profiles.
3. **NVIDIA Driver & NVML (`nvidia-smi`):** Required for real-time VRAM, GPU utilization, and temperature polling.
4. **Live Terminal Monitor (`ai-monitor.py`):** Optional companion script launched when clicking *"Terminal Live-Monitor öffnen"* in the tray menu.

---

## Features

* **Dynamic Status Badges:** Automatically generates clean SVG taskbar icons (`OFF`, `...`, `35XL`, `35XS`, `G26`, `G31`, `R1`, `DEV`, `120B`) reflecting the currently loaded model.
* **Live Telemetry in Tooltip & Menu:** Polls every **2 seconds** to display:
  * Active model name & backend (`Strata` or `llama.cpp`)
  * Real-time generation speed (`⚡ Tok/s`), prompt prefill (`PP`), and expert cache hit rates
  * Allocated / total VRAM (`GB`) and GPU core temperature (`°C`)
* **Asynchronous Profile Switching:** Executes `sudo /usr/local/bin/ai-switch <profile>` in a background worker thread so the desktop UI never freezes while loading multi-gigabyte models into VRAM.
* **Quick-Launch Terminal Monitor:** Built-in menu action to spawn `ai-monitor.py` in your default terminal emulator (`konsole`, `gnome-terminal`, `xfce4-terminal`, or `x-terminal-emulator`).

---

## System Requirements & Installation

### 1. Install GTK3 & AppIndicator Dependencies (Ubuntu / Debian / Kubuntu)
```bash
sudo apt update && sudo apt install -y python3 python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1
```

### 2. Configure Passwordless `sudo` for `ai-switch`
To allow `RTX_Linux_Tray` to trigger profile switches seamlessly from the desktop GUI, add a restricted `sudoers` rule for your user:
```bash
echo "\$USER ALL=(ALL) NOPASSWD: /usr/local/bin/ai-switch" | sudo tee /etc/sudoers.d/ai-switch
sudo chmod 0440 /etc/sudoers.d/ai-switch
```

### 3. Launch & Autostart
Run manually in the background:
```bash
nohup python3 /mnt/programme/Local_Ai/Basic_Config/ai-tray.py >/dev/null 2>&1 &
```
To start automatically on desktop login, add a `.desktop` entry under `~/.config/autostart/rtx-linux-tray.desktop`:
```ini
[Desktop Entry]
Type=Application
Name=RTX Linux Tray (AI-Switcher)
Comment=System tray controller and live Tok/s monitor for AI-Switcher
Exec=python3 /mnt/programme/Local_Ai/Basic_Config/ai-tray.py
Icon=utilities-system-monitor
Terminal=false
Categories=Development;Utility;
X-GNOME-Autostart-enabled=true
```
