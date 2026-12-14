#!/usr/bin/env python3
"""
Central configuration management and hardware topology detection for AI-Switcher.
Supports both single-socket desktop systems and multi-socket NUMA workstations.
"""
import os
import re
import glob
import json
import copy
import shutil
import subprocess

import pwd as _pwd
def _real_user_home():
    su = os.environ.get("SUDO_USER", "").strip()
    if su and su != "root":
        try: return _pwd.getpwnam(su).pw_dir
        except KeyError: pass
    return os.path.expanduser("~")

CONFIG_DIR = os.path.join(_real_user_home(), ".config", "ai-switcher")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
LEGACY_TRAY_CONFIG = os.path.join(CONFIG_DIR, "tray_config.json")


def detect_hardware_topology():
    """
    Probe CPU sockets/NUMA nodes, system RAM, GPU VRAM, and GPU-local NUMA node.
    Returns a portable dictionary safe for single-socket and multi-socket Linux hosts.
    """
    nodes = []
    for path in sorted(glob.glob("/sys/devices/system/node/node[0-9]*")):
        try:
            nodes.append(int(os.path.basename(path).replace("node", "")))
        except ValueError:
            continue
    if not nodes:
        nodes = [0]

    # Detect total system RAM in MB from /proc/meminfo
    total_ram_mb = 16384
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total_ram_mb = int(line.split()[1]) // 1024
                    break
    except Exception:
        pass

    # Detect primary NVIDIA GPU VRAM and its PCI-attached NUMA node
    gpu_vram_mb = 0
    gpu_numa_node = 0
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.total,pci.bus_id", "--format=csv,noheader,nounits"],
            text=True, stderr=subprocess.DEVNULL, timeout=2
        ).strip().splitlines()
        if out and "," in out[0]:
            vram_str, bus_id = [x.strip() for x in out[0].split(",", 1)]
            gpu_vram_mb = int(float(vram_str))
            # Normalize PCI domain (e.g., 00000000:81:00.0 -> 0000:81:00.0)
            pci_short = re.sub(r"^0000([0-9a-fA-F]{4}:)", r"\1", bus_id).lower()
            numa_file = f"/sys/bus/pci/devices/{pci_short}/numa_node"
            if os.path.exists(numa_file):
                with open(numa_file, "r", encoding="utf-8") as nf:
                    val = int(nf.read().strip())
                if val in nodes:
                    gpu_numa_node = val
    except Exception:
        pass

    is_multi_numa = len(nodes) > 1 and shutil.which("numactl") is not None
    bg_numa_node = next((n for n in nodes if n != gpu_numa_node), nodes[0])
    cpu_count = os.cpu_count() or 8
    rec_threads = max(4, cpu_count // max(1, len(nodes)))

    return {
        "numa_nodes": nodes,
        "is_multi_numa": is_multi_numa,
        "gpu_numa_node": gpu_numa_node,
        "bg_numa_node": bg_numa_node,
        "total_ram_mb": total_ram_mb,
        "gpu_vram_mb": gpu_vram_mb,
        "recommended_threads": rec_threads,
    }


CONFIG_VERSION = "1.11"


def _build_default_config():
    """Build default configuration adapted to the detected host hardware."""
    topo = detect_hardware_topology()
    rec_cache_ram = min(16384, max(2048, topo["total_ram_mb"] // 8))
    return {
        "version": CONFIG_VERSION,
        "paths": {
            "base_dir": "/mnt/programme/Local_Ai/Basic_Config",
            "model_dir": "/mnt/programme/Local_Ai/models",
            "llama_bin": "/mnt/programme/Local_Ai/llama.cpp/build/bin/llama-server",
            "cache_dir": "/mnt/programme/Local_Ai/cache",
            "strata_log": "/mnt/programme/Local_Ai/strata/repo/terminal/strata-swift-qwen4-35b-a3b-q4_k_xl.log",
            "icons_dir": "/mnt/programme/Local_Ai/Basic_Config/icons",
            "gpu_helper": "/usr/local/bin/gpu-tray-helper",
        },
        "ports": {"router": 8085, "llamacpp": 8080, "strata": 8081, "embedding": 8082},
        "services": {"llamacpp": "qwen4", "strata": "qwen4-strata", "strata_heretic": "heretic-strata", "router": "ai-router", "embedding": "ai-embedding"},
        "hardware": {
            "numa_mode": "auto",
            "numa_enabled": topo["is_multi_numa"],
            "numa_node": topo["gpu_numa_node"],
            "bg_numa_node": topo["bg_numa_node"],
            "numa_preload_enabled": topo["is_multi_numa"],
            "preload_workers": 4,
            "numa_evict_on_switch": True,
            "threads": topo["recommended_threads"],
            "cache_ram_mb": rec_cache_ram,
            "kv_type": "q8_0",
            "flash_attn": True,
            "strata_enabled": True,
            "idle_timeout_min": 0,
        },
        "automation": {
            "auto_switch_on_request": True,
            "notify_on_switch": True,
            "switch_timeout_sec": 90,
            "vram_guard_enabled": True,
            "vram_safety_margin_mb": 1024,
            "gpu_power_hook_enabled": True,
            "gpu_profile_active": "work",
            "gpu_profile_idle": "silent",
            "fallback_profile": "qwen4-strata",
            "long_context_profile": "gpt120b",
            "auto_route_context_enabled": True,
            "smart_task_routing": True,
            "fast_profile": "qwen4-strata",
            "deep_profile": "gemma4-31b",
            "slot_cache_enabled": True,
            "slot_cache_dir": "",
            "slot_cache_max_gb": 32,
        },
        "embeddings": {"enabled": True, "auto_start": True, "model_pattern": "*embed*.gguf", "threads": min(16, max(4, topo["recommended_threads"])), "context_size": 8192, "batch_size": 2048, "parallel_slots": 4},
        "whisper": {"enabled": False, "bin_path": "/mnt/programme/Local_Ai/whisper.cpp/build/bin/whisper-cli", "model_path": "/mnt/programme/Local_Ai/models/ggml-base.bin", "threads": 4},
        "ide": {"auto_sync": True},
        "logging": {"enabled": False, "log_dir": os.path.join(_real_user_home(), "ai-logs"), "max_file_mb": 4},
        "profiles": [
            {"id": "qwen4-strata", "aliases": ["claude-3-7-sonnet", "claude-sonnet-4", "qwen-coder"], "label": "Qwen4 35B XL (Strata)", "badge": "35XL", "engine": "strata", "min_vram_mb": 18000, "max_context": 32768, "pattern": "", "desc": "Qwen4-35B-A3B UD-Q4_K_XL (Strata)", "flags": ""},
            {"id": "heretic-v3", "aliases": ["heretic", "qwen4-heretic", "qwen4-uncensored"], "label": "Heretic v3 35B XL (Strata)", "badge": "HER3", "engine": "strata", "service": "heretic-strata", "min_vram_mb": 18000, "max_context": 262144, "pattern": "", "desc": "Qwen4-35B-A3B Heretic v3 Hybrid (Uncensored Q4+Q8 PLE)", "flags": ""},
            {"id": "qwen4", "aliases": ["qwen4-fast"], "label": "Qwen4 35B XS (llama.cpp)", "badge": "35XS", "engine": "llamacpp", "min_vram_mb": 16500, "max_context": 131072, "pattern": "*Qwen4-35B-A3B-UD-IQ4_XS*-00001-of-*.gguf", "desc": "Qwen4-35B-A3B UD-IQ4_XS (145 Tok/s)", "flags": "-c 131072 --spec-type draft-mtp --spec-draft-ngl 99 --spec-draft-n-max 2 --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0"},
            {"id": "gemma4", "aliases": ["gpt-4o", "gpt-4o-mini"], "label": "Gemma 4 26B-A4B", "badge": "G26", "engine": "llamacpp", "min_vram_mb": 15000, "max_context": 131072, "pattern": "*gemma-4-26B*.gguf", "desc": "Gemma 4 26B-A4B (141 Tok/s Reasoning)", "flags": "-c 131072 --temp 0.7 --top-p 0.95"},
            {"id": "gemma4-31b", "aliases": ["gpt-4.1"], "label": "Gemma 4 31B Dense", "badge": "G31", "engine": "llamacpp", "min_vram_mb": 19500, "max_context": 65536, "pattern": "*gemma-4-31B*.gguf", "desc": "Gemma 4 31B Dense (UD-Q4_K_XL)", "flags": "-c 65536 --temp 0.7 --top-p 0.95"},
            {"id": "deepseek-r1", "aliases": ["o1", "o3-mini", "deepseek-reasoner"], "label": "DeepSeek-R1 32B", "badge": "R1", "engine": "llamacpp", "min_vram_mb": 19000, "max_context": 16384, "pattern": "*DeepSeek-R1*32B*.gguf", "desc": "DeepSeek-R1-Distill-Qwen-32B (Q4_K_M)", "flags": "-c 16384 --temp 0.6 --top-p 0.95"},
            {"id": "devstral", "aliases": ["codestral", "devstral-small"], "label": "Devstral Small 2 24B", "badge": "DEV", "engine": "llamacpp", "min_vram_mb": 15000, "max_context": 131072, "pattern": "*Devstral*.gguf", "desc": "Devstral Small 2 24B (Agentic Coding)", "flags": "-c 131072 --temp 0.15"},
            {"id": "gpt120b", "aliases": ["gpt-4.5", "o1-pro"], "label": "gpt-oss-120B (MoE)", "badge": "120B", "engine": "llamacpp", "min_vram_mb": 18000, "max_context": 65536, "pattern": "*gpt-oss-120b*.gguf", "desc": "gpt-oss-120B (117B Workstation MoE)", "flags": "-c 65536 --n-cpu-moe 24 --temp 0.7"},
        ],
    }


DEFAULT_CONFIG = _build_default_config()


def _deep_merge(base, override):
    """Recursively merge user overrides into default configuration."""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


_CFG_CACHE = {}  # memo: {"val": ((mtime_ns, size), deep_copied_cfg)} — swap is atomic under the GIL

def load_config():
    """Load configuration from disk, applying non-destructive schema v1.4 migrations.
    Memoized by (mtime_ns, size) of config.json; callers always receive a deep copy
    so mutating the result can never corrupt the cache or other consumers."""
    try:
        st = os.stat(CONFIG_PATH)
        hit = _CFG_CACHE.get("val")
        if hit and hit[0] == (st.st_mtime_ns, st.st_size):
            return copy.deepcopy(hit[1])
    except OSError:
        pass
    os.makedirs(CONFIG_DIR, exist_ok=True)
    cfg = _build_default_config()
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            def_profs = cfg["profiles"]
            cfg = _deep_merge(cfg, raw)
            vmap = {x["id"]: x.get("min_vram_mb", 14000) for x in def_profs}
            amap = {x["id"]: x.get("aliases", []) for x in def_profs}
            cmap = {x["id"]: x.get("max_context", 32768) for x in def_profs}
            changed = cfg.get("version") != CONFIG_VERSION
            cfg["version"] = CONFIG_VERSION
            for pr in cfg.get("profiles", []):
                if "min_vram_mb" not in pr:
                    pr["min_vram_mb"] = vmap.get(pr.get("id"), 14000)
                    changed = True
                if "aliases" not in pr:
                    pr["aliases"] = amap.get(pr.get("id"), [])
                    changed = True
                if "max_context" not in pr:
                    pr["max_context"] = cmap.get(pr.get("id"), 32768)
                    changed = True
            if changed:
                save_config(cfg)
        except Exception:
            pass
    else:
        save_config(cfg)
    try:
        st = os.stat(CONFIG_PATH)
        _CFG_CACHE["val"] = ((st.st_mtime_ns, st.st_size), copy.deepcopy(cfg))
    except OSError:
        pass
    return cfg


def save_config(cfg):
    """Atomically write configuration JSON and keep legacy tray config synchronized."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CONFIG_PATH)
    leg = {"logging_enabled": bool(cfg["logging"]["enabled"]), "log_dir": cfg["logging"]["log_dir"]}
    with open(LEGACY_TRAY_CONFIG, "w", encoding="utf-8") as f:
        json.dump(leg, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    print("Topology:", json.dumps(detect_hardware_topology()))
    load_config()
    print("Config saved:", CONFIG_PATH)
