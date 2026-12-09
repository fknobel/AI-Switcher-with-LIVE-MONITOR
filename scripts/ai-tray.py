#!/usr/bin/env python3
import os, re, json, time, subprocess, threading, urllib.request, gi
gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import Gtk, GLib, AyatanaAppIndicator3

ICON_DIR = "/mnt/programme/Local_Ai/Basic_Config/icons"
STRATA_LOG = "/mnt/programme/Local_Ai/strata/repo/terminal/strata-qwen4-35b-a3b-ud-q4_k_xl.log"
MONITOR_SCRIPT = "/mnt/programme/Local_Ai/Basic_Config/ai-monitor.py"
CONFIG_FILE = os.path.expanduser("~/.config/ai-switcher/tray_config.json")
os.makedirs(ICON_DIR, exist_ok=True)
os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)

RE_STRATA = re.compile(
    r'prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms \((\d+(?:\.\d+)?) tok/s\),\s*'
    r'(\d+) generated in (\d+) ms \((\d+(?:\.\d+)?) tok/s\)'
)

PROFILES = [
    ("qwen4-strata", "Strata Qwen4 35XL"), ("qwen4", "llama.cpp Qwen4 35XS"),
    ("gemma4", "llama.cpp Gemma 4 26B"), ("gemma4-31b", "llama.cpp Gemma 4 31B"),
    ("deepseek-r1", "llama.cpp DeepSeek-R1 32B"), ("devstral", "llama.cpp Devstral 24B"),
    ("gpt120b", "llama.cpp gpt-oss 120B"), ("off", "AI Off (24 GB VRAM frei)"),
]

def load_cfg():
    try:
        if os.path.exists(CONFIG_FILE):
            return json.load(open(CONFIG_FILE, "r", encoding="utf-8"))
    except Exception:
        pass
    return {"logging_enabled": False, "log_dir": os.path.expanduser("~")}

def save_cfg(cfg):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    json.dump(cfg, open(CONFIG_FILE, "w", encoding="utf-8"), indent=2)

def ensure_badge(name, bg_color, fg_color, text):
    path = os.path.join(ICON_DIR, f"{name}.svg")
    if not os.path.exists(path):
        fs = 24 if len(text) <= 3 else 19
        svg = f'<svg xmlns="http://w3.org" width="64" height="64" viewBox="0 0 64 64"><rect x="2" y="8" width="60" height="48" rx="12" fill="{bg_color}" stroke="#fff" stroke-opacity="0.25" stroke-width="2"/><text x="32" y="40" font-family="sans-serif" font-weight="bold" font-size="{fs}" fill="{fg_color}" text-anchor="middle">{text}</text></svg>'
        open(path, "w").write(svg)
    return path

class AiTrayApp:
    def __init__(self):
        self.cfg = load_cfg()
        off_icon = ensure_badge("off", "#4b5563", "#e5e7eb", "OFF")
        self.indicator = AyatanaAppIndicator3.Indicator.new_with_path("hp-z840-ai-switcher", "off", AyatanaAppIndicator3.IndicatorCategory.APPLICATION_STATUS, ICON_DIR)
        self.indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
        self.indicator.set_icon_full(off_icon, "AI Off")
        self.indicator.set_title("AI: Prüfe...")
        self.switching, self.prev_llama_tok, self.prev_llama_t, self.llama_samples = False, 0.0, 0.0, []
        self.build_menu()
        self.update_status()
        GLib.timeout_add_seconds(2, self.update_status)

    def build_menu(self):
        menu = Gtk.Menu()
        self.status_item = Gtk.MenuItem(label="Status: Wird ermittelt...")
        self.speed_item = Gtk.MenuItem(label="Speed: Bereit")
        self.tg_stat_item = Gtk.MenuItem(label="TG: -")
        self.pp_stat_item = Gtk.MenuItem(label="PP: -")
        self.tok_stat_item = Gtk.MenuItem(label="Tokens: -")
        for it in (self.status_item, self.speed_item, self.tg_stat_item, self.pp_stat_item, self.tok_stat_item):
            it.set_sensitive(False)
            menu.append(it)
        menu.append(Gtk.SeparatorMenuItem())
        for mode, title in PROFILES:
            item = Gtk.MenuItem(label=title)
            item.connect("activate", self.on_select_profile, mode, title)
            menu.append(item)
        menu.append(Gtk.SeparatorMenuItem())
        self.log_chk = Gtk.CheckMenuItem(label=self.get_log_label())
        self.log_chk.set_active(bool(self.cfg.get("logging_enabled", False)))
        self.log_chk.connect("toggled", self.on_toggle_logging)
        menu.append(self.log_chk)
        mon = Gtk.MenuItem(label="Terminal Live-Monitor öffnen")
        mon.connect("activate", lambda _: [subprocess.Popen([t, "-e", f"python3 {MONITOR_SCRIPT}"]) for t in ["konsole", "gnome-terminal"] if subprocess.run(["which", t], capture_output=True).returncode == 0][:1])
        quit_item = Gtk.MenuItem(label="Applet beenden")
        quit_item.connect("activate", lambda _: Gtk.main_quit())
        menu.append(mon); menu.append(quit_item); menu.show_all()
        self.indicator.set_menu(menu)

    def get_log_label(self):
        d = self.cfg.get("log_dir", "")
        short_d = os.path.basename(d) if d else "kein Ordner"
        return f"Logging aktiv ({short_d})" if self.cfg.get("logging_enabled") else f"Logging aktivieren ({short_d})"

    def choose_log_folder(self):
        dlg = Gtk.FileChooserDialog(title="Zielverzeichnis für AI-Logs wählen", action=Gtk.FileChooserAction.SELECT_FOLDER)
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
        if (sd := self.cfg.get("log_dir")) and os.path.isdir(sd): dlg.set_current_folder(sd)
        res = dlg.run()
        folder = dlg.get_filename() if res == Gtk.ResponseType.OK else None
        dlg.destroy()
        while Gtk.events_pending(): Gtk.main_iteration()
        return folder

    def on_toggle_logging(self, widget):
        if widget.get_active():
            if (folder := self.choose_log_folder()):
                self.cfg["log_dir"], self.cfg["logging_enabled"] = folder, True
            else:
                self.cfg["logging_enabled"] = False
                widget.set_active(False)
        else:
            self.cfg["logging_enabled"] = False
        save_cfg(self.cfg)
        self.log_chk.set_label(self.get_log_label())

    def on_select_profile(self, _w, mode, title):
        if self.switching: return
        self.switching, self.prev_llama_tok, self.llama_samples = True, 0.0, []
        self.indicator.set_icon_full(ensure_badge("wait", "#d97706", "#fff", "..."), "Wechselt")
        self.indicator.set_title(f"AI: Wechselt zu {title}...")
        self.status_item.set_label(f"Lade: {title} ...")
        self.speed_item.set_label("Speed: Wechselt...")
        threading.Thread(target=lambda: (subprocess.run(["sudo", "/usr/local/bin/ai-switch", mode]), GLib.idle_add(self.finish_switch)), daemon=True).start()

    def finish_switch(self):
        self.switching = False
        self.update_status()

    def get_gpu_info(self):
        try:
            u, used, tot, temp = [x.strip() for x in subprocess.check_output(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"], text=True).split(",")]
            return int(u), f"{int(used)/1024:.1f}/{int(tot)/1024:.0f} GB | {float(temp):.0f}°C"
        except Exception: return 0, "VRAM n/a"

    def get_strata_speed(self, gpu_util):
        if not os.path.exists(STRATA_LOG): return "", "Bereit", "TG: -", "PP: -", "Tokens: -"
        try:
            with open(STRATA_LOG, "rb") as f:
                f.seek(0, 2); f.seek(max(0, f.tell() - 262144))
                lines = f.read().decode(errors="ignore").splitlines()
            start_idx = next((i for i in range(len(lines)-1, -1, -1) if "engine started:" in lines[i]), 0)
            tg_v, pp_v, in_re, in_rd, out_t, tg_ms, pp_ms, c = [], [], 0, 0, 0, 0, 0, ""
            for l in lines[start_idx:]:
                if "decode expert cache hit rate:" in l and (mc := re.search(r'hit rate:\s*(\d+(?:\.\d+)?%)', l)): c = f" | Cache {mc.group(1)}"
                elif "generated in" in l and (m := RE_STRATA.search(l)):
                    _, ru, rd, pm, pt, gt, gm, tt = m.groups()
                    in_re += int(ru); in_rd += int(rd); out_t += int(gt); pp_ms += int(pm); tg_ms += int(gm)
                    pp_v.append(float(pt)); tg_v.append(float(tt))
            p = "⚡ " if gpu_util > 25 else ""
            if not tg_v: return "", f"{p}Bereit", "TG: -", "PP: -", "Tokens: -"
            tg_avg = out_t / (tg_ms / 1000.0) if tg_ms > 0 else 0.0
            pp_avg = in_rd / (pp_ms / 1000.0) if pp_ms > 0 else 0.0
            return (
                f"{p}{tg_v[-1]:.0f} Tok/s",
                f"{p}Last TG: {tg_v[-1]:.1f} | PP: {pp_v[-1]:.0f} Tok/s{c}",
                f"TG: Min {min(tg_v):.1f} | Ø {tg_avg:.1f} | Max {max(tg_v):.1f} Tok/s",
                f"PP: Min {min(pp_v):.0f} | Ø {pp_avg:.0f} | Max {max(pp_v):.0f} Tok/s",
                f"Tokens: In {in_re+in_rd:,} ({in_rd:,} neu) | Out {out_t:,}"
            )
        except Exception: return "", "Bereit", "TG: -", "PP: -", "Tokens: -"

    def get_llama_speed(self):
        try:
            txt = urllib.request.urlopen("http://localhost:8080/metrics", timeout=0.3).read().decode()
            tok = sum(float(l.split()[-1]) for l in txt.splitlines() if l.startswith("llamacpp:tokens_predicted_total"))
            sec = sum(float(l.split()[-1]) for l in txt.splitlines() if l.startswith("llamacpp:tokens_predicted_seconds_total"))
            ptok = sum(float(l.split()[-1]) for l in txt.splitlines() if l.startswith("llamacpp:prompt_tokens_total"))
            psec = sum(float(l.split()[-1]) for l in txt.splitlines() if l.startswith("llamacpp:prompt_seconds_total"))
            now = time.time()
            live = (tok - self.prev_llama_tok) / (now - self.prev_llama_t) if self.prev_llama_tok > 0 and tok > self.prev_llama_tok else 0.0
            if live > 1.0: self.llama_samples.append(live)
            avg = tok / sec if sec > 0 else 0.0
            pavg = ptok / psec if psec > 0 else 0.0
            self.prev_llama_tok, self.prev_llama_t = tok, now
            t_min, t_max = (min(self.llama_samples), max(self.llama_samples)) if self.llama_samples else (avg, avg)
            tg_s = f"TG: Min {t_min:.1f} | Ø {avg:.1f} | Max {t_max:.1f} Tok/s" if avg > 0 else "TG: -"
            pp_s = f"PP: Ø {pavg:.0f} Tok/s" if pavg > 0 else "PP: -"
            tk_s = f"Tokens: In {int(ptok):,} | Out {int(tok):,}"
            if live > 0.5: return f"⚡ {live:.0f} Tok/s", f"⚡ Live: {live:.1f} Tok/s | Ø {avg:.1f} Tok/s", tg_s, pp_s, tk_s
            return (f"{avg:.0f} Tok/s", f"Ø {avg:.1f} Tok/s", tg_s, pp_s, tk_s) if avg > 0 else ("", "Bereit", "TG: -", "PP: -", "Tokens: -")
        except Exception: return "", "Bereit", "TG: -", "PP: -", "Tokens: -"

    def update_status(self):
        if self.switching: return True
        util, vram = self.get_gpu_info()
        if subprocess.run(["systemctl", "is-active", "--quiet", "qwen4-strata"]).returncode == 0:
            lbl, bid, sh, (st, dt, tg_s, pp_s, tk_s) = "Strata Qwen4 35XL", "35xl", "35XL", self.get_strata_speed(util)
            icon = ensure_badge(bid, "#16a34a", "#fff", sh)
        elif subprocess.run(["systemctl", "is-active", "--quiet", "qwen4"]).returncode == 0:
            d = subprocess.check_output(["systemctl", "show", "-p", "Description", "--value", "qwen4"], text=True).strip()
            m = next(((k, b, s) for k, b, s in [("Gemma 4 31B","g31","G31"),("Gemma 4 26B","g26","G26"),("DeepSeek-R1","r1","R1"),("Devstral","dev","DEV"),("120B","120b","120B")] if k in d), ("Qwen4 35XS","35xs","35XS"))
            lbl, icon, (st, dt, tg_s, pp_s, tk_s) = m[0], ensure_badge(m[1], "#16a34a", "#fff", m[2]), self.get_llama_speed()
        else:
            lbl, icon, st, dt, tg_s, pp_s, tk_s = "Off", ensure_badge("off", "#4b5563", "#e5e7eb", "OFF"), "", "Inaktiv", "TG: -", "PP: -", "Tokens: -"
        self.indicator.set_icon_full(icon, lbl)
        self.indicator.set_title(f"AI: {lbl}{' | ' + st if st else ''} ({vram})")
        self.status_item.set_label(f"Aktiv: {lbl} ({vram})")
        self.speed_item.set_label(f"Speed: {dt}")
        self.tg_stat_item.set_label(tg_s)
        self.pp_stat_item.set_label(pp_s)
        self.tok_stat_item.set_label(tk_s)
        return True

if __name__ == "__main__":
    AiTrayApp(); Gtk.main()
