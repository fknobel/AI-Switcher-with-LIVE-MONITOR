#!/usr/bin/env python3
import os, json, copy

CONFIG_DIR = os.path.expanduser("~/.config/ai-switcher")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
LEGACY_TRAY_CONFIG = os.path.join(CONFIG_DIR, "tray_config.json")

DEFAULT_CONFIG = {
    "version": "0.5",
    "paths": {
        "base_dir": "/mnt/programme/Local_Ai/Basic_Config",
        "model_dir": "/mnt/programme/Local_Ai/models",
        "llama_bin": "/mnt/programme/Local_Ai/llama.cpp/build/bin/llama-server",
        "cache_dir": "/mnt/programme/Local_Ai/cache",
        "strata_log": "/mnt/programme/Local_Ai/strata/repo/terminal/strata-qwen4-35b-a3b-ud-q4_k_xl.log",
        "icons_dir": "/mnt/programme/Local_Ai/Basic_Config/icons",
    },
    "ports": {"router": 8085, "llamacpp": 8080, "strata": 8081},
    "services": {"llamacpp": "qwen4", "strata": "qwen4-strata", "router": "ai-router"},
    "hardware": {
        "numa_enabled": True,
        "numa_node": 1,
        "threads": 22,
        "cache_ram_mb": 16384,
        "kv_type": "q8_0",
        "flash_attn": True,
        "strata_enabled": True,
    },
    "ide": {"auto_sync": True},
    "logging": {
        "enabled": False,
        "log_dir": os.path.expanduser("~/ai-logs"),
        "max_file_mb": 4,
    },
    "profiles": [
        {"id": "qwen4-strata", "label": "Qwen4 35B XL (Strata)", "badge": "35XL", "engine": "strata", "pattern": "", "desc": "Qwen4-35B-A3B UD-Q4_K_XL (Strata)", "flags": ""},
        {"id": "qwen4", "label": "Qwen4 35B XS (llama.cpp)", "badge": "35XS", "engine": "llamacpp", "pattern": "*Qwen4-35B-A3B-UD-IQ4_XS*-00001-of-*.gguf", "desc": "Qwen4-35B-A3B UD-IQ4_XS (145 Tok/s)", "flags": "-c 131072 --spec-type draft-mtp --spec-draft-ngl 99 --spec-draft-n-max 2 --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0"},
        {"id": "gemma4", "label": "Gemma 4 26B-A4B", "badge": "G26", "engine": "llamacpp", "pattern": "*gemma-4-26B*.gguf", "desc": "Gemma 4 26B-A4B (141 Tok/s Reasoning)", "flags": "-c 131072 --temp 0.7 --top-p 0.95"},
        {"id": "gemma4-31b", "label": "Gemma 4 31B Dense", "badge": "G31", "engine": "llamacpp", "pattern": "*gemma-4-31B*.gguf", "desc": "Gemma 4 31B Dense (UD-Q4_K_XL)", "flags": "-c 65536 --temp 0.7 --top-p 0.95"},
        {"id": "deepseek-r1", "label": "DeepSeek-R1 32B", "badge": "R1", "engine": "llamacpp", "pattern": "*DeepSeek-R1*32B*.gguf", "desc": "DeepSeek-R1-Distill-Qwen-32B (Q4_K_M)", "flags": "-c 16384 --temp 0.6 --top-p 0.95"},
        {"id": "devstral", "label": "Devstral Small 2 24B", "badge": "DEV", "engine": "llamacpp", "pattern": "*Devstral*.gguf", "desc": "Devstral Small 2 24B (Agentic Coding)", "flags": "-c 131072 --temp 0.15"},
        {"id": "gpt120b", "label": "gpt-oss-120B (MoE)", "badge": "120B", "engine": "llamacpp", "pattern": "*gpt-oss-120b*.gguf", "desc": "gpt-oss-120B (117B Workstation MoE)", "flags": "-c 65536 --n-cpu-moe 24 --temp 0.7"},
    ],
}

def _deep_merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out

def load_config():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = _deep_merge(cfg, json.load(f))
        except Exception:
            pass
    elif os.path.exists(LEGACY_TRAY_CONFIG):
        try:
            with open(LEGACY_TRAY_CONFIG, "r", encoding="utf-8") as f:
                leg = json.load(f)
            cfg["logging"]["enabled"] = bool(leg.get("logging_enabled", False))
            if leg.get("log_dir"):
                cfg["logging"]["log_dir"] = leg["log_dir"]
            save_config(cfg)
        except Exception:
            pass
    else:
        save_config(cfg)
    return cfg

def save_config(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CONFIG_PATH)
    # Sync legacy tray_config.json for seamless backward compatibility
    leg = {"logging_enabled": bool(cfg["logging"]["enabled"]), "log_dir": cfg["logging"]["log_dir"]}
    with open(LEGACY_TRAY_CONFIG, "w", encoding="utf-8") as f:
        json.dump(leg, f, indent=2, ensure_ascii=False)

if __name__ == "__main__":
    load_config()
    print(CONFIG_PATH)
