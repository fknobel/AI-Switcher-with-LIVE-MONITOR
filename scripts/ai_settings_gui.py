#!/usr/bin/env python3
import os, re, shutil, subprocess, gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
from ai_config import load_config, save_config, CONFIG_PATH
from ai_ide_sync import sync_all_ides

class SettingsWindow(Gtk.Window):
    def __init__(self, on_saved=None):
        super().__init__(title="AI-Switcher & RTX Tray – Einstellungen (v0.5)")
        self.set_default_size(760, 540)
        self.set_border_width(10)
        self.on_saved = on_saved
        self.cfg = load_config()

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add(vbox)

        nb = Gtk.Notebook()
        vbox.pack_start(nb, True, True, 0)
        nb.append_page(self._build_profiles_tab(), Gtk.Label(label="Modelle & Profile"))
        nb.append_page(self._build_paths_hw_tab(), Gtk.Label(label="Pfade, Ports & Hardware"))
        nb.append_page(self._build_setup_tab(), Gtk.Label(label="System-Check & Setup"))

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_cfg = Gtk.Label(label=f"Config: {CONFIG_PATH}")
        lbl_cfg.set_xalign(0)
        btn_box.pack_start(lbl_cfg, True, True, 0)
        btn_cancel = Gtk.Button(label="Schließen")
        btn_cancel.connect("clicked", lambda *_: self.destroy())
        btn_save = Gtk.Button(label="Speichern & Anwenden")
        btn_save.get_style_context().add_class("suggested-action")
        btn_save.connect("clicked", self._on_save)
        btn_box.pack_end(btn_save, False, False, 0)
        btn_box.pack_end(btn_cancel, False, False, 0)
        vbox.pack_end(btn_box, False, False, 0)

    def _build_profiles_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(8)
        self.store = Gtk.ListStore(str, str, str, str, str, str)
        for p in self.cfg.get("profiles", []):
            self.store.append([p["id"], p["badge"], p["label"], p["engine"], p.get("pattern", ""), p.get("flags", "")])

        tree = Gtk.TreeView(model=self.store)
        for idx, title in enumerate(["ID", "Badge", "Anzeigename", "Engine", "GGUF-Pfad / Muster", "Extra-Flags"]):
            r = Gtk.CellRendererText()
            r.set_property("editable", True)
            r.connect("edited", self._on_cell_edited, idx)
            col = Gtk.TreeViewColumn(title, r, text=idx)
            col.set_resizable(True)
            tree.append_column(col)
        self.tree = tree

        sw = Gtk.ScrolledWindow()
        sw.add(tree)
        box.pack_start(sw, True, True, 0)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        b_add = Gtk.Button(label="+ GGUF-Modell hinzufügen...")
        b_add.connect("clicked", self._on_add_gguf)
        b_del = Gtk.Button(label="Ausgewähltes entfernen")
        b_del.connect("clicked", self._on_del_profile)
        bar.pack_start(b_add, False, False, 0)
        bar.pack_start(b_del, False, False, 0)
        box.pack_start(bar, False, False, 0)
        return box

    def _on_cell_edited(self, _r, path, text, col):
        self.store[path][col] = text.strip()

    def _on_add_gguf(self, _btn):
        dlg = Gtk.FileChooserDialog(title="GGUF-Modell wählen", parent=self, action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
        if os.path.isdir(self.cfg["paths"]["model_dir"]):
            dlg.set_current_folder(self.cfg["paths"]["model_dir"])
        flt = Gtk.FileFilter(); flt.set_name("GGUF Modelle (*.gguf)"); flt.add_pattern("*.gguf")
        dlg.add_filter(flt)
        if dlg.run() == Gtk.ResponseType.OK:
            fp = dlg.get_filename()
            base = os.path.basename(fp).replace(".gguf", "")
            clean = re.sub(r'-00001-of-\d+$', '', base)
            pid = re.sub(r'[^a-zA-Z0-9]+', '-', clean).strip('-').lower()[:24]
            badge = re.sub(r'[^A-Z0-9]', '', clean.upper())[:4] or "LLM"
            self.store.append([pid, badge, clean[:32], "llamacpp", fp, "-c 65536 --temp 0.7"])
        dlg.destroy()

    def _on_del_profile(self, _btn):
        sel = self.tree.get_selection()
        model, it = sel.get_selected()
        if it:
            model.remove(it)

    def _build_paths_hw_tab(self):
        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        grid.set_border_width(10)
        self.entries = {}
        fields = [
            ("paths.model_dir", "Modell-Verzeichnis:"),
            ("paths.llama_bin", "llama-server Binary:"),
            ("paths.cache_dir", "KV-Cache / Slot-Ordner:"),
            ("paths.strata_log", "Strata Log-Datei:"),
            ("logging.log_dir", "Session-Log-Ordner:"),
            ("ports.router", "Router-Port:"),
            ("ports.llamacpp", "llama.cpp-Port:"),
            ("ports.strata", "Strata-Port:"),
            ("hardware.threads", "CPU-Threads (-t):"),
            ("hardware.numa_node", "NUMA-Node (bei Dual-CPU):"),
            ("logging.max_file_mb", "Max. Log-Dateigröße (MB):"),
        ]
        for row, (key, label) in enumerate(fields):
            sec, sub = key.split(".")
            lbl = Gtk.Label(label=label); lbl.set_xalign(0)
            ent = Gtk.Entry(); ent.set_text(str(self.cfg[sec][sub])); ent.set_hexpand(True)
            self.entries[key] = ent
            grid.attach(lbl, 0, row, 1, 1)
            grid.attach(ent, 1, row, 1, 1)

        self.chk_numa = Gtk.CheckButton(label="NUMA-Binding aktivieren (numactl --cpunodebind / --membind)")
        self.chk_numa.set_active(bool(self.cfg["hardware"]["numa_enabled"]))
        self.chk_strata = Gtk.CheckButton(label="Strata Engine im Monitor & Router berücksichtigen")
        self.chk_strata.set_active(bool(self.cfg["hardware"]["strata_enabled"]))
        grid.attach(self.chk_numa, 0, len(fields), 2, 1)
        self.chk_ide_sync = Gtk.CheckButton(label="VS Code Extensions (Cline & Continue) bei Modellwechsel automatisch aktualisieren")
        self.chk_ide_sync.set_active(bool(self.cfg.get("ide", {}).get("auto_sync", True)))
        grid.attach(self.chk_strata, 0, len(fields) + 1, 2, 1)
        grid.attach(self.chk_ide_sync, 0, len(fields) + 2, 2, 1)
        return grid

    def _build_setup_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(12)
        self.status_lbl = Gtk.Label(); self.status_lbl.set_xalign(0)
        box.pack_start(self.status_lbl, False, False, 0)

        b_auto = Gtk.Button(label="Desktop-Autostart aktivieren (~/.config/autostart/rtx-linux-tray.desktop)")
        b_auto.connect("clicked", self._install_autostart)
        box.pack_start(b_auto, False, False, 0)
        b_ide = Gtk.Button(label="VS Code Extensions (Cline & Continue) automatisch konfigurieren")
        b_ide.connect("clicked", self._sync_ides)
        box.pack_start(b_ide, False, False, 0)
        self.ide_lbl = Gtk.Label(); self.ide_lbl.set_xalign(0)
        box.pack_start(self.ide_lbl, False, False, 0)
        self._refresh_checks()
        return box

    def _refresh_checks(self):
        checks = [
            ("NVIDIA GPU (nvidia-smi)", shutil.which("nvidia-smi") is not None),
            ("CLI Switcher (/usr/local/bin/ai-switch)", os.path.exists("/usr/local/bin/ai-switch")),
            ("Sudoers NOPASSWD (/etc/sudoers.d/ai-switch)", os.path.exists("/etc/sudoers.d/ai-switch")),
            ("Smart Router Service (ai-router.service)", subprocess.call(["systemctl", "is-active", "--quiet", "ai-router"]) == 0),
            ("Desktop Autostart Eintrag", os.path.exists(os.path.expanduser("~/.config/autostart/rtx-linux-tray.desktop"))),
        ]
        lines = ["<b>System-Status &amp; Abhängigkeiten:</b>\n"]
        for name, ok in checks:
            lines.append(f"{'✅' if ok else '❌'}  {name}")
        self.status_lbl.set_markup("\n".join(lines))

    def _sync_ides(self, _btn):
        res = sync_all_ides()
        self.ide_lbl.set_text("✅ " + res.replace("\n", "  |  "))

    def _install_autostart(self, _btn):
        ad = os.path.expanduser("~/.config/autostart")
        os.makedirs(ad, exist_ok=True)
        tray_py = os.path.join(self.cfg["paths"]["base_dir"], "ai-tray.py")
        with open(os.path.join(ad, "rtx-linux-tray.desktop"), "w", encoding="utf-8") as f:
            f.write(f"[Desktop Entry]\nType=Application\nName=RTX Linux Tray\nExec=python3 {tray_py}\nIcon=utilities-system-monitor\nTerminal=false\nX-GNOME-Autostart-enabled=true\n")
        self._refresh_checks()

    def _on_save(self, _btn):
        profs = []
        for row in self.store:
            if row[0]:
                profs.append({"id": row[0], "badge": row[1] or "LLM", "label": row[2] or row[0], "engine": row[3] or "llamacpp", "pattern": row[4], "desc": row[2] or row[0], "flags": row[5]})
        self.cfg["profiles"] = profs
        int_keys = {"ports.router", "ports.llamacpp", "ports.strata", "hardware.threads", "hardware.numa_node", "logging.max_file_mb"}
        for key, ent in self.entries.items():
            sec, sub = key.split(".")
            val = ent.get_text().strip()
            self.cfg[sec][sub] = int(val) if key in int_keys and val.isdigit() else val
        self.cfg["hardware"]["numa_enabled"] = self.chk_numa.get_active()
        self.cfg["hardware"]["strata_enabled"] = self.chk_strata.get_active()
        self.cfg.setdefault("ide", {})["auto_sync"] = self.chk_ide_sync.get_active()
        save_config(self.cfg)
        if self.on_saved:
            self.on_saved()
        self.destroy()

def open_settings_dialog(on_saved=None):
    win = SettingsWindow(on_saved=on_saved)
    win.show_all()

if __name__ == "__main__":
    w = SettingsWindow(on_saved=Gtk.main_quit)
    w.connect("destroy", Gtk.main_quit)
    w.show_all()
    Gtk.main()

    def _build_paths_hw_tab(self):
        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        grid.set_border_width(10)
        self.entries = {}
        fields = [
            ("paths.model_dir", "Modell-Verzeichnis:"),
            ("paths.llama_bin", "llama-server Binary:"),
            ("paths.cache_dir", "KV-Cache / Slot-Ordner:"),
            ("paths.strata_log", "Strata Log-Datei:"),
            ("logging.log_dir", "Session-Log-Ordner:"),
            ("ports.router", "Router-Port:"),
            ("ports.llamacpp", "llama.cpp-Port:"),
            ("ports.strata", "Strata-Port:"),
            ("hardware.threads", "CPU-Threads (-t):"),
            ("hardware.numa_node", "NUMA-Node (bei Dual-CPU):"),
            ("logging.max_file_mb", "Max. Log-Dateigröße (MB):"),
        ]
        for row, (key, label) in enumerate(fields):
            sec, sub = key.split(".")
            lbl = Gtk.Label(label=label); lbl.set_xalign(0)
            ent = Gtk.Entry(); ent.set_text(str(self.cfg[sec][sub])); ent.set_hexpand(True)
            self.entries[key] = ent
            grid.attach(lbl, 0, row, 1, 1)
            grid.attach(ent, 1, row, 1, 1)

        self.chk_numa = Gtk.CheckButton(label="NUMA-Binding aktivieren (numactl --cpunodebind / --membind)")
        self.chk_numa.set_active(bool(self.cfg["hardware"]["numa_enabled"]))
        self.chk_strata = Gtk.CheckButton(label="Strata Engine im Monitor & Router berücksichtigen")
        self.chk_strata.set_active(bool(self.cfg["hardware"]["strata_enabled"]))
        grid.attach(self.chk_numa, 0, len(fields), 2, 1)
        self.chk_ide_sync = Gtk.CheckButton(label="VS Code Extensions (Cline & Continue) bei Modellwechsel automatisch aktualisieren")
        self.chk_ide_sync.set_active(bool(self.cfg.get("ide", {}).get("auto_sync", True)))
        grid.attach(self.chk_strata, 0, len(fields) + 1, 2, 1)
        grid.attach(self.chk_ide_sync, 0, len(fields) + 2, 2, 1)
        return grid

    def _build_setup_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(12)
        self.status_lbl = Gtk.Label(); self.status_lbl.set_xalign(0)
        box.pack_start(self.status_lbl, False, False, 0)

        b_auto = Gtk.Button(label="Desktop-Autostart aktivieren (~/.config/autostart/rtx-linux-tray.desktop)")
        b_auto.connect("clicked", self._install_autostart)
        box.pack_start(b_auto, False, False, 0)
        b_ide = Gtk.Button(label="VS Code Extensions (Cline & Continue) automatisch konfigurieren")
        b_ide.connect("clicked", self._sync_ides)
        box.pack_start(b_ide, False, False, 0)
        self.ide_lbl = Gtk.Label(); self.ide_lbl.set_xalign(0)
        box.pack_start(self.ide_lbl, False, False, 0)
        self._refresh_checks()
        return box

    def _refresh_checks(self):
        checks = [
            ("NVIDIA GPU (nvidia-smi)", shutil.which("nvidia-smi") is not None),
            ("CLI Switcher (/usr/local/bin/ai-switch)", os.path.exists("/usr/local/bin/ai-switch")),
            ("Sudoers NOPASSWD (/etc/sudoers.d/ai-switch)", os.path.exists("/etc/sudoers.d/ai-switch")),
            ("Smart Router Service (ai-router.service)", subprocess.call(["systemctl", "is-active", "--quiet", "ai-router"]) == 0),
            ("Desktop Autostart Eintrag", os.path.exists(os.path.expanduser("~/.config/autostart/rtx-linux-tray.desktop"))),
        ]
        lines = ["<b>System-Status &amp; Abhängigkeiten:</b>\n"]
        for name, ok in checks:
            lines.append(f"{'✅' if ok else '❌'}  {name}")
        self.status_lbl.set_markup("\n".join(lines))

    def _sync_ides(self, _btn):
        res = sync_all_ides()
        self.ide_lbl.set_text("✅ " + res.replace("\n", "  |  "))

    def _install_autostart(self, _btn):
        ad = os.path.expanduser("~/.config/autostart")
        os.makedirs(ad, exist_ok=True)
        tray_py = os.path.join(self.cfg["paths"]["base_dir"], "ai-tray.py")
        with open(os.path.join(ad, "rtx-linux-tray.desktop"), "w", encoding="utf-8") as f:
            f.write(f"[Desktop Entry]\nType=Application\nName=RTX Linux Tray\nExec=python3 {tray_py}\nIcon=utilities-system-monitor\nTerminal=false\nX-GNOME-Autostart-enabled=true\n")
        self._refresh_checks()

    def _on_save(self, _btn):
        profs = []
        for row in self.store:
            if row[0]:
                profs.append({"id": row[0], "badge": row[1] or "LLM", "label": row[2] or row[0], "engine": row[3] or "llamacpp", "pattern": row[4], "desc": row[2] or row[0], "flags": row[5]})
        self.cfg["profiles"] = profs
        int_keys = {"ports.router", "ports.llamacpp", "ports.strata", "hardware.threads", "hardware.numa_node", "logging.max_file_mb"}
        for key, ent in self.entries.items():
            sec, sub = key.split(".")
            val = ent.get_text().strip()
            self.cfg[sec][sub] = int(val) if key in int_keys and val.isdigit() else val
        self.cfg["hardware"]["numa_enabled"] = self.chk_numa.get_active()
        self.cfg["hardware"]["strata_enabled"] = self.chk_strata.get_active()
        self.cfg.setdefault("ide", {})["auto_sync"] = self.chk_ide_sync.get_active()
        save_config(self.cfg)
        if self.on_saved:
            self.on_saved()
        self.destroy()

def open_settings_dialog(on_saved=None):
    win = SettingsWindow(on_saved=on_saved)
    win.show_all()

if __name__ == "__main__":
    w = SettingsWindow(on_saved=Gtk.main_quit)
    w.connect("destroy", Gtk.main_quit)
    w.show_all()
    Gtk.main()
