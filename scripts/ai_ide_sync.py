#!/usr/bin/env python3
import os, re, json, time, shutil, sqlite3, subprocess, socket
from ai_config import load_config
import pwd

def _user_home():
    su = os.environ.get("SUDO_USER")
    return pwd.getpwnam(su).pw_dir if su else os.path.expanduser("~")

def _backup(path):
    if os.path.exists(path):
        ts = time.strftime("%Y-%m-%d_%H-%M-%S")
        shutil.copy2(path, f"{path}.bak_{ts}")

def _tcp_up(port, timeout=0.25):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except Exception:
        return False

def _extract_ctx(prof):
    m = re.search(r'-c\s+(\d+)', prof.get("flags", ""))
    if m:
        raw = int(m.group(1))
        return int(raw * 0.88)
    return int(prof.get("max_context", 262144) * 0.88)

def detect_active_profile(cfg):
    # 1. Seppia User-Units über aktive Ports prüfen (8090, 8091, 8092, 8093, ...)
    for p in cfg.get("profiles", []):
        if str(p.get("engine", "")).lower() == "seppia":
            pt = int(p.get("port") or cfg.get("ports", {}).get("seppia", 8090))
            if _tcp_up(pt):
                return p
    # 2. Strata Services prüfen (heretic-strata & qwen4-strata)
    for key in ("strata_heretic", "strata"):
        svc = cfg.get("services", {}).get(key)
        if svc and subprocess.call(["systemctl", "is-active", "--quiet", svc]) == 0:
            return next((p for p in cfg["profiles"] if p.get("service") == svc or p.get("engine") == "strata"), cfg["profiles"][0])
    # 3. llama.cpp / llamAmpere / glimmer-turbo Unit prüfen
    svc_l = cfg.get("services", {}).get("llamacpp", "qwen4")
    if subprocess.call(["systemctl", "is-active", "--quiet", svc_l]) == 0:
        desc = subprocess.check_output(["systemctl", "show", "-p", "Description", "--value", svc_l], text=True).strip()
        return next((p for p in cfg["profiles"] if p.get("desc") and p["desc"] in desc), cfg["profiles"][0])
    return cfg["profiles"][0]

def sync_cline(cfg):
    prof = detect_active_profile(cfg)
    port = cfg["ports"]["router"]
    base_url = f"http://127.0.0.1:{port}/v1"
    ctx_limit = _extract_ctx(prof)
    # Sweetspot für lokale 30B/35B-Modelle: Handoff bei max. 180k Tokens (schneller Prefill & präzise Diffs)
    handoff_at = min(180000, max(12000, ctx_limit - 8000))
    supports_images = prof.get("id") in ("vision", "seppia-vision")

    # 1. Global Cline Context-Handoff Rule
    rules_dir = os.path.join(_user_home(), "Documents/Cline/Rules")
    os.makedirs(rules_dir, exist_ok=True)
    rule_path = os.path.join(rules_dir, "context-handoff.md")
    with open(rule_path, "w", encoding="utf-8") as f:
        f.write(
            f"# Context Window Safety Handoff\n\n"
            f"When conversation context reaches ~{handoff_at:,} tokens (backend limit: {ctx_limit:,}), "
            f"summarize progress, modified files, and next steps, then use `new_task` to continue cleanly with fast prefill.\n"
        )

    # 2. Cline state.vscdb (if VS Code is installed)
    vscdb = os.path.join(_user_home(), ".config/Code/User/globalStorage/state.vscdb")
    if os.path.exists(vscdb):
        _backup(vscdb)
        con = sqlite3.connect(vscdb)
        cur = con.cursor()
        row = cur.execute("SELECT value FROM ItemTable WHERE key='saoudrizwan.claude-dev'").fetchone()
        if row:
            data = json.loads(row[0])
            data["apiProvider"] = "openai"
            data["openAiBaseUrl"] = base_url
            data["openAiModelId"] = prof["id"]
            data["openAiModelInfo"] = {
                "maxTokens": 24576,
                "contextWindow": ctx_limit,
                "supportsImages": supports_images,
                "supportsPromptCache": True
            }
            cur.execute("UPDATE ItemTable SET value=? WHERE key='saoudrizwan.claude-dev'", (json.dumps(data),))
            con.commit()
        con.close()
    return f"Cline: {base_url} | Model: {prof['id']} | Context: {ctx_limit:,} (Handoff ~{handoff_at:,}) | MaxOut: 24,576"

def sync_continue(cfg):
    port = cfg["ports"]["router"]
    base_url = f"http://127.0.0.1:{port}/v1"
    cdir = os.path.join(_user_home(), ".continue")
    os.makedirs(cdir, exist_ok=True)
    yaml_path = os.path.join(cdir, "config.yaml")
    _backup(yaml_path)

    lines = [
        "name: Local AI Workstation (Smart Router)",
        "version: 0.0.1",
        "schema: v1",
        "models:",
    ]
    for p in cfg.get("profiles", []):
        if p.get("engine") == "strata" and not cfg["hardware"].get("strata_enabled", True):
            continue
        ctx = _extract_ctx(p)
        lines.extend([
            f"  - name: {p['label']}",
            "    provider: openai",
            f"    model: {p['id']}",
            f"    apiBase: {base_url}",
            "    apiKey: local-ai",
            "    roles: [chat, edit, apply]",
            "    defaultCompletionOptions:",
            f"      contextLength: {ctx}",
        ])
    with open(yaml_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return f"Continue: {len(cfg.get('profiles', []))} Profile -> {yaml_path}"

def sync_hermes_config(profile_id, max_ctx):
    """Keep ~/.hermes/config.yaml model.default and context_length synced with active AI-Switcher profile."""
    h_cfg = os.path.expanduser("~/.hermes/config.yaml")
    if not os.path.exists(h_cfg):
        return None
    try:
        with open(h_cfg, "r", encoding="utf-8") as f:
            txt = f.read()
        orig = txt
        if not re.search(r'(?m)^\s*default:\s*(active|current)\s*$', txt):
            txt = re.sub(r'(?m)^(\s*default:\s*).*$', lambda m: f"{m.group(1)}{profile_id}", txt, count=1)
        if max_ctx and int(max_ctx) > 0:
            txt = re.sub(r'(?m)^(\s*context_length:\s*).*$', lambda m: f"{m.group(1)}{int(max_ctx)}", txt, count=1)
        if txt != orig:
            with open(h_cfg, "w", encoding="utf-8") as f:
                f.write(txt)
        return f"Hermes: {profile_id} ({int(max_ctx):,})"
    except Exception:
        return None

def sync_all_ides():
    cfg = load_config()
    r1 = sync_cline(cfg)
    r2 = sync_continue(cfg)
    return f"{r1}\n{r2}"

if __name__ == "__main__":
    print(sync_all_ides())
