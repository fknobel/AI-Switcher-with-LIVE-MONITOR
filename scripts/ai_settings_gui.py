#!/usr/bin/env python3
import os, re, shutil, subprocess, gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk
from ai_config import load_config, save_config, CONFIG_PATH
from ai_ide_sync import sync_all_ides

APP_CSS = b"""
window, .background { background-color: #0f172a; color: #e2e8f0; }
headerbar { background: #1e293b; border-bottom: 1px solid #334155; padding: 6px 12px; }
headerbar .title { color: #f8fafc; font-weight: bold; font-size: 14px; }
headerbar .subtitle { color: #94a3b8; font-size: 11px; }
stackswitcher button { background: #0f172a; color: #94a3b8; border: 1px solid #334155; border-radius: 8px; padding: 6px 14px; margin: 0 3px; font-weight: 600; }
stackswitcher button:checked { background: #2563eb; color: #ffffff; border-color: #3b82f6; }
.card { background-color: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 14px; }
.card-title { color: #38bdf8; font-weight: bold; font-size: 13px; margin-bottom: 6px; }
entry { background-color: #0f172a; color: #f8fafc; border: 1px solid #334155; border-radius: 7px; padding: 6px 10px; }
entry:focus { border-color: #3b82f6; }
treeview { background-color: #0f172a; color: #e2e8f0; border-radius: 8px; }
treeview:selected { background-color: #2563eb; color: #ffffff; }
button.action-btn { background: #334155; color: #f8fafc; border: 1px solid #475569; border-radius: 8px; padding: 7px 14px; font-weight: 600; }
button.action-btn:hover { background: #475569; }
button.primary-btn { background: #10b981; color: #06281e; border: none; border-radius: 8px; padding: 8px 18px; font-weight: bold; }
button.primary-btn:hover { background: #34d399; }
.footer-bar { background: #1e293b; border-top: 1px solid #334155; padding: 10px 14px; }
"""

class SettingsWindow(Gtk.Window):
    def __init__(self, on_saved=None):
        super().__init__()
        self.set_default_size(840, 600)
        self.on_saved = on_saved
        self.cfg = load_config()

        prov = Gtk.CssProvider()
        prov.load_from_data(APP_CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        stack.set_transition_duration(180)
        stack.add_titled(self._build_profiles_tab(), "profiles", "Modelle & Profile")
        stack.add_titled(self._build_paths_hw_tab(), "hardware", "Pfade & Hardware")
        stack.add_titled(self._build_setup_tab(), "setup", "Setup & IDE-Sync")

        hb = Gtk.HeaderBar()
        hb.set_show_close_button(True)
        hb.set_title("Local AI Control Center")
        hb.set_subtitle("v0.7 • Router, Profiles & IDE Automation")
        switcher = Gtk.StackSwitcher()
        switcher.set_stack(stack)
        hb.set_custom_title(switcher)
        self.set_titlebar(hb)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)
        root.pack_start(stack, True, True, 0)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.get_style_context().add_class("footer-bar")
        lbl_cfg = Gtk.Label(label=f"Konfiguration: {CONFIG_PATH}")
        lbl_cfg.set_xalign(0)
        footer.pack_start(lbl_cfg, True, True, 0)

        btn_close = Gtk.Button(label="Schließen")
        btn_close.get_style_context().add_class("action-btn")
        btn_close.connect("clicked", lambda *_: self.destroy())
        btn_save = Gtk.Button(label="✓ Speichern & Anwenden")
        btn_save.get_style_context().add_class("primary-btn")
        btn_save.connect("clicked", self._on_save)
        footer.pack_end(btn_save, False, False, 0)
        footer.pack_end(btn_close, False, False, 0)
        root.pack_end(footer, False, False, 0)

    def _card(self, title):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.get_style_context().add_class("card")
        lbl = Gtk.Label(); lbl.set_markup(f"<span foreground='#38bdf8'><b>{title}</b></span>"); lbl.set_xalign(0)
        lbl.get_style_context().add_class("card-title")
        box.pack_start(lbl, False, False, 0)
        return box

    def _build_profiles_tab(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_border_width(14)
        card = self._card("Aktive LLM-Profile (Doppelklick in Zelle zum Bearbeiten)")
        self.store = Gtk.ListStore(str, str, str, str, str, str)
        for p in self.cfg.get("profiles", []):
            self.store.append([p["id"], p["badge"], p["label"], p["engine"], p.get("pattern", ""), p.get("flags", "")])

        tree = Gtk.TreeView(model=self.store)
        for idx, title in enumerate(["Profil-ID", "Badge", "Anzeigename", "Engine", "GGUF-Muster / Pfad", "Start-Flags"]):
            r = Gtk.CellRendererText(); r.set_property("editable", True)
            r.connect("edited", lambda _r, path, txt, c=idx: self.store[path].__setitem__(c, txt.strip()))
            col = Gtk.TreeViewColumn(title, r, text=idx); col.set_resizable(True)
            tree.append_column(col)
        self.tree = tree

        sw = Gtk.ScrolledWindow(); sw.add(tree)
        card.pack_start(sw, True, True, 0)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b_add = Gtk.Button(label="+ GGUF-Modell hinzufügen..."); b_add.get_style_context().add_class("action-btn")
        b_add.connect("clicked", self._on_add_gguf)
        b_del = Gtk.Button(label="Profil entfernen"); b_del.get_style_context().add_class("action-btn")
        b_del.connect("clicked", self._on_del_profile)
        bar.pack_start(b_add, False, False, 0); bar.pack_start(b_del, False, False, 0)
        card.pack_start(bar, False, False, 0)
        outer.pack_start(card, True, True, 0)
        return outer

    def _on_add_gguf(self, _btn):
        dlg = Gtk.FileChooserDialog(title="GGUF-Modell wählen", parent=self, action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
        if os.path.isdir(self.cfg["paths"]["model_dir"]): dlg.set_current_folder(self.cfg["paths"]["model_dir"])
        flt = Gtk.FileFilter(); flt.set_name("GGUF Modelle (*.gguf)"); flt.add_pattern("*.gguf"); dlg.add_filter(flt)
        if dlg.run() == Gtk.ResponseType.OK:
            fp = dlg.get_filename()
            clean = re.sub(r'-00001-of-\d+$', '', os.path.basename(fp).replace(".gguf", ""))
            pid = re.sub(r'[^a-zA-Z0-9]+', '-', clean).strip('-').lower()[:24]
            badge = re.sub(r'[^A-Z0-9]', '', clean.upper())[:4] or "LLM"
            self.store.append([pid, badge, clean[:32], "llamacpp", fp, "-c 65536 --temp 0.7"])
        dlg.destroy()

    def _on_del_profile(self, _btn):
        model, it = self.tree.get_selection().get_selected()
        if it: model.remove(it)

    def _build_paths_hw_tab(self):
        sw = Gtk.ScrolledWindow()
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_border_width(14)
        self.entries = {}

        c1 = self._card("Verzeichnisse & Logging")
        g1 = Gtk.Grid(column_spacing=12, row_spacing=8)
        for r, (k, lbl) in enumerate([("paths.model_dir", "Modell-Ordner"), ("paths.llama_bin", "llama-server Binary"),
            ("paths.cache_dir", "KV-Cache Ordner"), ("paths.strata_log", "Strata Log-Datei"), ("logging.log_dir", "Session-Log Ordner")]):
            sec, sub = k.split(".")
            l = Gtk.Label(label=lbl); l.set_xalign(0)
            e = Gtk.Entry(); e.set_text(str(self.cfg[sec][sub])); e.set_hexpand(True)
            self.entries[k] = e; g1.attach(l, 0, r, 1, 1); g1.attach(e, 1, r, 1, 1)
        c1.pack_start(g1, False, False, 0); outer.pack_start(c1, False, False, 0)

        c2 = self._card("Ports, CPU-Threads & Automatisierung")
        g2 = Gtk.Grid(column_spacing=12, row_spacing=8)
        for r, (k, lbl) in enumerate([("ports.router", "Smart-Router Port"), ("ports.llamacpp", "llama.cpp Port"),
            ("ports.strata", "Strata Port"), ("hardware.threads", "CPU-Threads (-t)"), ("hardware.numa_node", "NUMA-Node"), ("logging.max_file_mb", "Log-Split (MB)")]):
            sec, sub = k.split(".")
            l = Gtk.Label(label=lbl); l.set_xalign(0)
            e = Gtk.Entry(); e.set_text(str(self.cfg[sec][sub])); e.set_hexpand(True)
            self.entries[k] = e; g2.attach(l, 0, r, 1, 1); g2.attach(e, 1, r, 1, 1)
        c2.pack_start(g2, False, False, 0)

        self.chk_numa = Gtk.CheckButton(label="NUMA-Binding aktivieren (für Multi-Socket Workstations)")
        self.chk_numa.set_active(bool(self.cfg["hardware"]["numa_enabled"]))
        self.chk_strata = Gtk.CheckButton(label="Strata Engine im Monitor & Router aktivieren")
        self.chk_strata.set_active(bool(self.cfg["hardware"]["strata_enabled"]))
        self.chk_ide_sync = Gtk.CheckButton(label="VS Code (Cline & Continue) bei Modellwechsel automatisch synchronisieren")
        self.chk_ide_sync.set_active(bool(self.cfg.get("ide", {}).get("auto_sync", True)))
        for chk in (self.chk_numa, self.chk_strata, self.chk_ide_sync): c2.pack_start(chk, False, False, 0)
        outer.pack_start(c2, False, False, 0)
        sw.add(outer)
        return sw

    def _build_setup_tab(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_border_width(14)

        c1 = self._card("System-Diagnose & Dienste")
        self.status_lbl = Gtk.Label(); self.status_lbl.set_xalign(0)
        c1.pack_start(self.status_lbl, False, False, 0)
        outer.pack_start(c1, False, False, 0)

        c2 = self._card("1-Klick Integration & IDE-Konfiguration")
        b_auto = Gtk.Button(label="🚀 Desktop-Autostart aktivieren")
        b_auto.get_style_context().add_class("action-btn")
        b_auto.connect("clicked", self._install_autostart)

        b_ide = Gtk.Button(label="⚡ VS Code Extensions (Cline & Continue) jetzt synchronisieren")
        b_ide.get_style_context().add_class("action-btn")
        b_ide.connect("clicked", lambda *_: self.ide_lbl.set_markup(f"<span foreground='#34d399'>✅ {sync_all_ides().replace(chr(10), '  |  ')}</span>"))
        self.ide_lbl = Gtk.Label(); self.ide_lbl.set_xalign(0)

        c2.pack_start(b_auto, False, False, 0)
        c2.pack_start(b_ide, False, False, 0)
        c2.pack_start(self.ide_lbl, False, False, 0)
        outer.pack_start(c2, False, False, 0)
        self._refresh_checks()
        return outer

    def _refresh_checks(self):
        checks = [
            ("NVIDIA GPU (nvidia-smi)", shutil.which("nvidia-smi") is not None),
            ("CLI Switcher (/usr/local/bin/ai-switch)", os.path.exists("/usr/local/bin/ai-switch")),
            ("Sudoers NOPASSWD (/etc/sudoers.d/ai-switch)", os.path.exists("/etc/sudoers.d/ai-switch")),
            ("Smart Router Service (ai-router.service)", subprocess.call(["systemctl", "is-active", "--quiet", "ai-router"]) == 0),
            ("Desktop Autostart Eintrag", os.path.exists(os.path.expanduser("~/.config/autostart/rtx-linux-tray.desktop"))),
        ]
        lines = []
        for name, ok in checks:
            badge = "<span foreground='#34d399'><b>● AKTIV</b></span>" if ok else "<span foreground='#f87171'><b>● FEHLT</b></span>"
            lines.append(f"{badge}   {name}")
        self.status_lbl.set_markup("\n".join(lines))

    def _install_autostart(self, _btn):
        ad = os.path.expanduser("~/.config/autostart"); os.makedirs(ad, exist_ok=True)
        tray_py = os.path.join(self.cfg["paths"]["base_dir"], "ai-tray.py")
        with open(os.path.join(ad, "rtx-linux-tray.desktop"), "w", encoding="utf-8") as f:
            f.write(f"[Desktop Entry]\nType=Application\nName=RTX Linux Tray\nExec=python3 {tray_py}\nIcon=utilities-system-monitor\nTerminal=false\nX-GNOME-Autostart-enabled=true\n")
        self._refresh_checks()

    def _on_save(self, _btn):
        self.cfg["profiles"] = [{"id": r[0], "badge": r[1] or "LLM", "label": r[2] or r[0], "engine": r[3] or "llamacpp", "pattern": r[4], "desc": r[2] or r[0], "flags": r[5]} for r in self.store if r[0]]
        int_keys = {"ports.router", "ports.llamacpp", "ports.strata", "hardware.threads", "hardware.numa_node", "logging.max_file_mb"}
        for key, ent in self.entries.items():
            sec, sub = key.split("."); val = ent.get_text().strip()
            self.cfg[sec][sub] = int(val) if key in int_keys and val.isdigit() else val
        self.cfg["hardware"]["numa_enabled"] = self.chk_numa.get_active()
        self.cfg["hardware"]["strata_enabled"] = self.chk_strata.get_active()
        self.cfg.setdefault("ide", {})["auto_sync"] = self.chk_ide_sync.get_active()
        save_config(self.cfg)
        if self.on_saved: self.on_saved()
        self.destroy()

def open_settings_dialog(on_saved=None):
    win = SettingsWindow(on_saved=on_saved); win.show_all()

if __name__ == "__main__":
    w = SettingsWindow(on_saved=Gtk.main_quit); w.connect("destroy", Gtk.main_quit); w.show_all(); Gtk.main()
