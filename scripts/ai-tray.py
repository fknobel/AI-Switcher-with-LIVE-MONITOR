#!/usr/bin/env python3
import os, re, sys, time, json, fcntl, shutil, urllib.request, subprocess, threading, gi
gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import Gtk, GLib, AyatanaAppIndicator3
from ai_config import load_config, save_config, CONFIG_PATH
import importlib, ai_settings_gui
def open_settings_dialog(on_saved=None):
    importlib.reload(ai_settings_gui)
    ai_settings_gui.open_settings_dialog(on_saved=on_saved)

LOCK_NAME = f"ai-tray-{os.getuid()}.lock"

def get_lock_path():
    """Resolve the single-instance lock path ($XDG_RUNTIME_DIR preferred, /tmp fallback)."""
    xdg = os.environ.get("XDG_RUNTIME_DIR", "")
    base = xdg if xdg and os.path.isdir(xdg) else "/tmp"
    return os.path.join(base, LOCK_NAME)

def acquire_single_instance_lock(lock_path=None):
    """Acquire an exclusive non-blocking flock for the lifetime of this process.

    Returns the open file descriptor on success, or None when another tray
    instance already holds the lock. The caller must then exit immediately
    so no duplicate tray icon is spawned.
    """
    path = lock_path or get_lock_path()
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd

RE_STRATA = re.compile(r'prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms \((\d+(?:\.\d+)?) tok/s\),\s*(\d+) generated in (\d+) ms \((\d+(?:\.\d+)?) tok/s\)')

def ensure_svg(icons_dir, tag, color="#3b82f6"):
    os.makedirs(icons_dir, exist_ok=True)
    p = os.path.join(icons_dir, f"ai_{tag.lower()}.svg")
    if not os.path.exists(p):
        fs = 18 if len(tag) <= 3 else 14
        svg = f'<svg xmlns="http://w3.org" width="48" height="48"><rect width="48" height="48" rx="10" fill="{color}"/><text x="24" y="30" font-family="sans-serif" font-size="{fs}" font-weight="bold" fill="#fff" text-anchor="middle">{tag}</text></svg>'
        with open(p, "w", encoding="utf-8") as f:
            f.write(svg)
    return p

_GPU_CACHE = {}
_GPU_LOG_TS = [0.0]

def get_gpu():
    # Root cause of the fake-zeros bug (13.12.): temperature.gpu arrives as
    # '48.28' on this driver and bare int(t) raised ValueError on EVERY poll —
    # the except branch then returned fake zeros (old) / '--' (v1204b). Fixed
    # by float parsing below; kept for robustness: 8 s timeout, last-good
    # cache, rate-limited error log to ~/ai-tray-gpu-error.log.
    try:
        smi = shutil.which("nvidia-smi") or "/usr/bin/nvidia-smi"
        out = subprocess.check_output([smi, "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"], text=True, timeout=8).strip()
        u, mu, mt, t = [x.strip() for x in out.split(",")]
        # this driver reports temperature.gpu with decimals ('48.28'): parse via
        # float — the old bare int(t) raised ValueError on EVERY poll (fake zeros
        # before, '--' since v1204b; see ~/ai-tray-gpu-error.log 13.12. 08:07+)
        _GPU_CACHE.update(u=int(float(u)), mu=round(float(mu) / 1024, 1), mt=round(float(mt) / 1024, 1), t=round(float(t)))
    except Exception as e:
        if time.time() - _GPU_LOG_TS[0] > 30:
            _GPU_LOG_TS[0] = time.time()
            try:
                with open(os.path.expanduser("~/ai-tray-gpu-error.log"), "a") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} get_gpu failed: {type(e).__name__}: {e}\n")
            except Exception:
                pass
        if _GPU_CACHE:
            return _GPU_CACHE["u"], _GPU_CACHE["mu"], _GPU_CACHE["mt"], _GPU_CACHE["t"]
        return None, None, None, None
    return _GPU_CACHE["u"], _GPU_CACHE["mu"], _GPU_CACHE["mt"], _GPU_CACHE["t"]

def read_strata_stats(slog):
    if not os.path.exists(slog): return None
    try:
        with open(slog, "rb") as f:
            f.seek(0, os.SEEK_END); f.seek(max(0, f.tell() - 262144))
            lines = f.read().decode(errors="ignore").splitlines()
        start = 0
        for i, l in enumerate(lines):
            if "engine started:" in l: start = i
        tgs, pps, in_n, in_c, out_t, tg_ms, pp_ms = [], [], 0, 0, 0, 0.0, 0.0
        for l in lines[start:]:
            if "generated in" in l and (m := RE_STRATA.search(l)):
                _, ru, rd, pm, pt, gt, gm, tt = m.groups()
                tgs.append(float(tt)); pps.append(float(pt))
                in_c += int(ru); in_n += int(rd); out_t += int(gt)
                tg_ms += float(gm); pp_ms += float(pm)
        if not tgs: return None
        return {"last_tg": tgs[-1], "tg": (min(tgs), round(out_t / max(0.001, tg_ms / 1000), 1), max(tgs)),
                "pp": (min(pps), round(in_n / max(0.001, pp_ms / 1000), 1), max(pps)),
                "in_tot": in_n + in_c, "in_new": in_n, "in_cached": in_c, "out": out_t}
    except Exception:
        return None

class AITrayApp:
    def __init__(self):
        self.cfg = load_config()
        self.switching = False
        self.llama_samples = []
        ic = ensure_svg(self.cfg["paths"]["icons_dir"], "OFF", "#475569")
        self.ind = AyatanaAppIndicator3.Indicator.new("ai-switcher-tray", ic, AyatanaAppIndicator3.IndicatorCategory.APPLICATION_STATUS)
        self.ind.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
        self.build_menu()
        GLib.timeout_add_seconds(2, self.update_status)
        self.update_status()

    def build_menu(self):
        self.cfg = load_config()
        m = Gtk.Menu()
        self.lbl_model = Gtk.MenuItem(label="Status: Checking...")
        self.lbl_gpu = Gtk.MenuItem(label="GPU: --")
        self.lbl_tg = Gtk.MenuItem(label="TG: --")
        self.lbl_pp = Gtk.MenuItem(label="PP: --")
        self.lbl_tok = Gtk.MenuItem(label="Tokens: --")
        for it in (self.lbl_model, self.lbl_gpu, self.lbl_tg, self.lbl_pp, self.lbl_tok):
            it.set_sensitive(False); m.append(it)
        m.append(Gtk.SeparatorMenuItem())

        preset_sub = Gtk.Menu()
        for plabel, pkey in (("💻 Coding Mode (Fast LLM + Embeddings)", "coding"),
                            ("🔬 Deep Research Mode (Dense/Thinking + Embeddings)", "research"),
                            ("🎮 Gaming Mode (Evict VRAM + Max Boost)", "gaming")):
            pi = Gtk.MenuItem(label=plabel)
            pi.connect("activate", self.on_workflow_preset, pkey)
            preset_sub.append(pi)
        it_presets = Gtk.MenuItem(label="⚡ Workflow Presets")
        it_presets.set_submenu(preset_sub)
        m.append(it_presets)
        m.append(Gtk.SeparatorMenuItem())

        for p in self.cfg.get("profiles", []):
            if p.get("engine") == "comfyui": continue
            if p.get("engine") == "strata" and not self.cfg["hardware"].get("strata_enabled", True):
                continue
            lbl = p["label"]
            ctx = int(p.get("max_context") or 0)
            if ctx > 0 and not re.search(r'\b\d+k\b', lbl, re.IGNORECASE):
                ctx_k = f"{ctx // 1024}k" if ctx >= 1024 else str(ctx)
                lbl = f"{lbl} ({ctx_k})"
            item = Gtk.MenuItem(label=lbl)
            item.connect("activate", self.on_switch, p["id"], p["badge"])
            m.append(item)

        it_off = Gtk.MenuItem(label="⏹ Stop all AI services (Free VRAM)")
        it_off.connect("activate", self.on_switch, "off", "OFF")
        m.append(it_off)
        m.append(Gtk.SeparatorMenuItem())

        self.chk_log = Gtk.CheckMenuItem(label="Enable Session Logging (4 MB Auto-Split)")
        self.chk_log.set_active(bool(self.cfg["logging"].get("enabled", False)))
        self.chk_log.connect("toggled", self.on_toggle_log)
        m.append(self.chk_log)

        it_mon = Gtk.MenuItem(label="📊 Open Terminal Live Monitor")
        it_mon.connect("activate", self.on_open_monitor)
        m.append(it_mon)

        it_cfg = Gtk.MenuItem(label="⚙ Settings & Setup...")
        it_cfg.connect("activate", lambda *_: open_settings_dialog(on_saved=self.build_menu))
        m.append(it_cfg)

        it_quit = Gtk.MenuItem(label="Quit Tray")
        it_quit.connect("activate", Gtk.main_quit)
        m.append(it_quit)
        m.show_all()
        self.ind.set_menu(m)

    def on_workflow_preset(self, _w, preset_name):
        """Execute combined GPU-power, model, preload, and embedding workflow presets."""
        if self.switching: return
        self.switching = True
        self.ind.set_icon_full(ensure_svg(self.cfg["paths"]["icons_dir"], "...", "#f59e0b"), "Preset")
        def worker():
            try:
                cfg = load_config()
                auto = cfg.get("automation", {})
                if preset_name == "coding":
                    subprocess.run(["sudo", "/usr/local/bin/ai-switch", auto.get("fast_profile", "seppia")])
                    subprocess.run(["sudo", "/usr/local/bin/ai-switch", "embed-on"], stderr=subprocess.DEVNULL)
                elif preset_name == "research":
                    subprocess.run(["sudo", "/usr/local/bin/ai-switch", auto.get("deep_profile", "seppia")])
                    subprocess.run(["sudo", "/usr/local/bin/ai-switch", "embed-on"], stderr=subprocess.DEVNULL)
                elif preset_name == "gaming":
                    subprocess.run(["sudo", "/usr/local/bin/ai-switch", "off"])
                    helper = cfg.get("paths", {}).get("gpu_helper", "/usr/local/bin/gpu-tray-helper")
                    if os.path.exists(helper):
                        subprocess.run(["sudo", "-n", helper, "game"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            finally:
                self.llama_samples.clear()
                self.switching = False
                GLib.idle_add(self.update_status)
        threading.Thread(target=worker, daemon=True).start()

    def on_switch(self, _w, mode, badge):
        if self.switching: return
        self.switching = True
        self.ind.set_icon_full(ensure_svg(self.cfg["paths"]["icons_dir"], "...", "#f59e0b"), "Switching")
        def worker():
            try:
                subprocess.run(["sudo", "/usr/local/bin/ai-switch", mode])
            finally:
                self.llama_samples.clear()
                self.switching = False
                GLib.idle_add(self.update_status)
        threading.Thread(target=worker, daemon=True).start()

    def on_toggle_log(self, widget):
        cfg = load_config()
        if widget.get_active():
            dlg = Gtk.FileChooserDialog(title="Select Log Folder", action=Gtk.FileChooserAction.SELECT_FOLDER)
            dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
            if os.path.isdir(cfg["logging"]["log_dir"]): dlg.set_current_folder(cfg["logging"]["log_dir"])
            if dlg.run() == Gtk.ResponseType.OK:
                cfg["logging"]["log_dir"] = dlg.get_filename()
                cfg["logging"]["enabled"] = True
                save_config(cfg)
            else:
                widget.set_active(False)
            dlg.destroy()
        else:
            cfg["logging"]["enabled"] = False
            save_config(cfg)

    def on_open_monitor(self, _w):
        mon = os.path.join(self.cfg["paths"]["base_dir"], "ai-monitor.py")
        for term in ("konsole", "gnome-terminal", "xfce4-terminal", "x-terminal-emulator"):
            if subprocess.call(["which", term], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
                cmd = [term, "-e", f"python3 {mon}"] if term != "gnome-terminal" else [term, "--", "python3", mon]
                subprocess.Popen(cmd); break

    def update_status(self):
        if self.switching: return True
        cfg = load_config()
        # Rebuild the profile menu when config.json changed on disk (profiles
        # added/edited outside the tray, e.g. config.json edits or ai-switch).
        try:
            _mt = os.path.getmtime(CONFIG_PATH)
        except OSError:
            _mt = None
        if _mt != getattr(self, "_cfg_mtime", None):
            self._cfg_mtime = _mt
            self.build_menu()
        u, mu, mt, temp = get_gpu()
        if u is None:
            self.lbl_gpu.set_label("GPU: -- | VRAM: -- | --°C")
        else:
            self.lbl_gpu.set_label(f"GPU: {u}% | VRAM: {mu}/{mt} GB | {temp}°C")
        h_svc = cfg["services"].get("strata_heretic", "heretic-strata")
        h_act = subprocess.call(["systemctl", "is-active", "--quiet", h_svc]) == 0
        s_act = (subprocess.call(["systemctl", "is-active", "--quiet", cfg["services"]["strata"]]) == 0) or h_act
        l_act = subprocess.call(["systemctl", "is-active", "--quiet", cfg["services"]["llamacpp"]]) == 0
        c_act = subprocess.call(["systemctl", "is-active", "--quiet", cfg.get("services", {}).get("comfyui", "ai-comfyui")]) == 0
        # Seppia runs as USER units — dynamically check all configured Seppia profiles/units
        active_sp = None
        for p in cfg.get("profiles", []):
            if str(p.get("engine", "")).lower() == "seppia":
                u_name = p.get("seppia_unit") or "seppia"
                if subprocess.call(["systemctl", "--user", "is-active", "--quiet", u_name]) == 0:
                    active_sp = p
                    break
        if active_sp:
            port_s = int(active_sp.get("port") or cfg.get("ports", {}).get("seppia", 8090))
            badge_s = active_sp.get("badge") or "SEP"
            lbl_s = active_sp.get("label") or active_sp.get("id")
            self.ind.set_icon_full(ensure_svg(cfg["paths"]["icons_dir"], badge_s, "#f59e0b"), badge_s)
            self.lbl_model.set_label(f"Active: {lbl_s} (:{port_s})")
            try:
                st_sp = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port_s}/v1/stats", timeout=0.4).read().decode())
                lr = st_sp.get("last_request") or {}
                kv = st_sp.get("kv") or {}
                if lr.get("generated_tokens"):
                    self.lbl_tg.set_label(f"TG Last: {lr.get('decode_tok_s', 0):.1f} Tok/s | TTFT: {lr.get('ttft_s', 0):.2f}s")
                    self.lbl_pp.set_label(f"PP Last: {lr.get('prefill_tok_s', 0):.1f} Tok/s")
                else:
                    self.lbl_tg.set_label("TG: Ready (waiting for request)")
                    self.lbl_pp.set_label("PP: Ready")
                if kv.get("max_tokens"):
                    self.lbl_tok.set_label(f"KV: {int(kv.get('used_tokens') or 0):,} / {int(kv['max_tokens']):,} ({kv.get('format', '?')})")
                else:
                    self.lbl_tok.set_label(f"Ctx: {active_sp.get('max_context', 262144):,}")
            except Exception:
                self.lbl_tg.set_label("Engine: Seppia (starting / loading weights...)")
                self.lbl_pp.set_label(f"Port: {port_s}")
                self.lbl_tok.set_label("Tokens: --")
        elif s_act:
            st = read_strata_stats(("/mnt/programme/Local_Ai/strata/repo/terminal/strata-heretic-v3-qwen4-35b-hybrid.log" if h_act else cfg["paths"]["strata_log"]))
            self.ind.set_icon_full(ensure_svg(cfg["paths"]["icons_dir"], "35XL", "#10b981"), "Strata")
            self.lbl_model.set_label("Active: Heretic v3 35B XL (Strata :8081)" if h_act else "Active: Qwen4-35B XL (Strata :8081)")
            if st:
                live = f"⚡ {st['last_tg']:.1f} | " if (u or 0) > 25 else ""
                self.lbl_tg.set_label(f"TG: {live}Min {st['tg'][0]:.1f} / Ø {st['tg'][1]:.1f} / Max {st['tg'][2]:.1f} Tok/s")
                self.lbl_pp.set_label(f"PP: Min {st['pp'][0]:.0f} / Ø {st['pp'][1]:.0f} / Max {st['pp'][2]:.0f} Tok/s")
                self.lbl_tok.set_label(f"Tokens: In {st['in_tot']:,} ({st['in_new']:,} new) | Out {st['out']:,}")
        elif l_act:
            desc = subprocess.check_output(["systemctl", "show", "-p", "Description", "--value", cfg["services"]["llamacpp"]], text=True).strip()
            matched_p = next((p for p in cfg["profiles"] if p.get("desc") and p["desc"] in desc), {})
            badge = matched_p.get("badge", "LLM")
            b_color = "#06b6d4" if str(matched_p.get("engine", "")).lower() == "llamampere" else "#3b82f6"
            self.ind.set_icon_full(ensure_svg(cfg["paths"]["icons_dir"], badge, b_color), badge)
            self.lbl_model.set_label(f"Active: {desc.replace('Local AI Server - ', '')}")
            try:
                mtxt = urllib.request.urlopen(f"http://127.0.0.1:{cfg['ports']['llamacpp']}/metrics", timeout=0.5).read().decode()
                pt = float(re.search(r'llamacpp:tokens_predicted_total\s+([0-9.]+)', mtxt).group(1))
                ps = float(re.search(r'llamacpp:tokens_predicted_seconds_total\s+([0-9.]+)', mtxt).group(1))
                it = float(re.search(r'llamacpp:prompt_tokens_total\s+([0-9.]+)', mtxt).group(1))
                isec = float(re.search(r'llamacpp:prompt_seconds_total\s+([0-9.]+)', mtxt).group(1))
                kv_str = ""
                try:
                    slots = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{cfg['ports']['llamacpp']}/slots", timeout=0.3).read().decode())
                    if isinstance(slots, list) and slots:
                        used = sum(int(s.get("n_past", 0) or len(s.get("cache_tokens", []))) for s in slots)
                        tot = sum(int(s.get("n_ctx", 0)) for s in slots)
                        if tot > 0: kv_str = f" | KV: {round((used/tot)*100, 1)}%"
                except Exception: pass
                if ps > 0: self.lbl_tg.set_label(f"TG Ø: {pt/ps:.1f} Tok/s | Out: {int(pt):,}")
                if isec > 0: self.lbl_pp.set_label(f"PP Ø: {it/isec:.1f} Tok/s | In: {int(it):,}")
                self.lbl_tok.set_label(f"Tokens: In {int(it):,} | Out {int(pt):,}{kv_str}")
            except Exception:
                pass
        elif c_act:
            port_c = cfg.get("ports", {}).get("comfyui", 8188)
            self.ind.set_icon_full(ensure_svg(cfg["paths"]["icons_dir"], "IMG", "#8b5cf6"), "Ideogram 4.6")
            self.lbl_model.set_label(f"Active: Ideogram 4.6 Dev (ComfyUI :{port_c})")
            self.lbl_tg.set_label("Engine: INT8 ConvRot | 12 Steps (Euler)")
            self.lbl_pp.set_label("Power: 400W Boost | NUMA-Node 1")
            self.lbl_tok.set_label("Status: Generating / Warm in VRAM")
        else:
            oom = False
            if subprocess.call(["systemctl", "is-failed", "--quiet", cfg["services"]["llamacpp"]]) == 0:
                try:
                    jlog = subprocess.check_output(["journalctl", "-u", cfg["services"]["llamacpp"], "-n", "25", "--no-pager"], text=True, stderr=subprocess.DEVNULL)
                    oom = any(k in jlog for k in ("cudaMalloc failed: out of memory", "failed to allocate CUDA", "failed to allocate buffer for kv cache"))
                except Exception:
                    pass
            if oom:
                self.ind.set_icon_full(ensure_svg(cfg["paths"]["icons_dir"], "OOM", "#ef4444"), "OOM")
                self.lbl_model.set_label("[!] VRAM OOM — reduce context (-c) or set kv_type=q4_0")
                self.lbl_tg.set_label("CUDA allocation exceeded 24 GB VRAM (restart loop halted)")
                self.lbl_pp.set_label("Tip: close GPU apps or lower -c in Control Center")
                self.lbl_tok.set_label("Tokens: --")
                if not getattr(self, "_oom_notified", False):
                    self._oom_notified = True
                    subprocess.Popen(["notify-send", "-u", "critical", "AI Switcher: VRAM Overflow (OOM)", "Model exceeded 24 GB VRAM during startup. Reduce context (-c) or use kv_type=q4_0."], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                self._oom_notified = False
                self.ind.set_icon_full(ensure_svg(cfg["paths"]["icons_dir"], "OFF", "#475569"), "OFF")
                self.lbl_model.set_label("Status: No AI model active (VRAM free)")
                self.lbl_tg.set_label("TG: --"); self.lbl_pp.set_label("PP: --"); self.lbl_tok.set_label("Tokens: --")
        return True

if __name__ == "__main__":
    # Single-instance guard: hold the flock for the whole process lifetime so a
    # second launch (autostart + manual start, duplicate .desktop entries) exits
    # immediately instead of spawning a second tray icon.
    _tray_lock_fd = acquire_single_instance_lock()
    if _tray_lock_fd is None:
        sys.exit(0)
    AITrayApp()
    Gtk.main()
