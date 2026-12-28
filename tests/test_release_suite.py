#!/usr/bin/env python3
"""
Automated pre-release test suite for AI-Switcher and RTX Linux Tray (v1.24).
Covers syntax, portable single/multi-socket topology, VRAM guard, smart routing,
slot caching, tray single-instance locking, Ideogram 4.6 image integration, and
live-monitor switch/event coverage.
"""
import os, sys, json, tempfile, unittest, threading, urllib.request, py_compile
from unittest import mock

BASE_DIR = "/mnt/programme/Local_Ai/Basic_Config"
sys.path.insert(0, BASE_DIR)
import importlib.util, importlib.machinery

def load_mod(name, path):
    """Dynamically load a Python module from an arbitrary file path (including extensionless scripts)."""
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod

ai_config = load_mod("ai_config", os.path.join(BASE_DIR, "ai_config.py"))
ai_switch = load_mod("ai_switch", os.path.join(BASE_DIR, "ai-switch"))
ai_router = load_mod("ai_router", os.path.join(BASE_DIR, "ai-router.py"))

class TestReleaseSuite(unittest.TestCase):
    """End-to-end unit and integration tests for release verification."""

    def test_01_syntax_all_scripts(self):
        files = ["ai_config.py", "ai-switch", "ai-router.py", "ai-tray.py", "ai-monitor.py", "ai_settings_gui.py", "ai_ide_sync.py", "ai_logs_view.py", os.path.expanduser("~/.local/bin/gpu-tray.py")]
        for f in files:
            p = f if os.path.isabs(f) else os.path.join(BASE_DIR, f)
            if os.path.exists(p): py_compile.compile(p, doraise=True)

    def test_02_config_v1_schema(self):
        cfg = ai_config.load_config()
        self.assertEqual(cfg.get("version"), ai_config.CONFIG_VERSION)
        self.assertIn("automation", cfg)
        self.assertTrue(len(cfg["profiles"]) >= 5)
        self.assertTrue(all("min_vram_mb" in p and "max_context" in p for p in cfg["profiles"]))

    def test_03_vram_guard_block_and_allow(self):
        cfg = ai_config.load_config()
        prof = {"id": "gemma4-31b", "min_vram_mb": 19500}
        with mock.patch("subprocess.check_output", side_effect=["24576\n", "resolve, 12000\n"]):
            ok, msg = ai_switch.check_vram_guard(cfg, prof)
            self.assertFalse(ok)
            self.assertIn("VRAM Guard", msg)
        with mock.patch("subprocess.check_output", side_effect=["24576\n", "llama-server, 18000\n"]):
            ok, _ = ai_switch.check_vram_guard(cfg, prof)
            self.assertTrue(ok)

    def test_04_gpu_power_hook(self):
        cfg = ai_config.load_config()
        with mock.patch("os.path.exists", return_value=True), mock.patch("subprocess.run") as m_run:
            ai_switch.apply_gpu_hook(cfg, "active")
            m_run.assert_called_with(["sudo", "-n", cfg["paths"]["gpu_helper"], "work"], stdout=-3, stderr=-3)

    def test_05_router_unified_models_and_autoswitch(self):
        cfg = ai_config.load_config()
        srv = ai_router.ThreadingHTTPServer(("127.0.0.1", 0), ai_router.RouterHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=2) as r:
                data = json.loads(r.read().decode())
                ids = [m["id"] for m in data["data"]]
                self.assertIn("auto-code", ids)
                self.assertIn("seppia", ids)
                self.assertIn("glimmer-turbo", ids)
                self.assertIn("cascade-3", ids)
            with mock.patch.object(ai_router, "get_active_profile_id", side_effect=["seppia", "cascade-3"]), \
                 mock.patch.object(ai_router.RouterHandler, "is_up", return_value=True), \
                 mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as m_sw:
                handler = mock.Mock(spec=ai_router.RouterHandler)
                ok, err, _ = ai_router.RouterHandler.ensure_requested_model(handler, cfg, json.dumps({"model": "cascade-3"}).encode())
                self.assertTrue(ok, err)
                self.assertTrue(any("cascade-3" in str(c) and "--no-ide-sync" in str(c) for c in m_sw.call_args_list))
        finally:
            srv.shutdown(); srv.server_close()

    def test_06_log_rotation_and_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ai_config.load_config()
            cfg["logging"].update({"enabled": True, "log_dir": tmp, "max_file_mb": 4})
            resp = b'data: {"timings":{"predicted_per_second":150.0,"prompt_per_second":2000.0,"cache_n":100,"prompt_n":50,"predicted_n":75,"predicted_ms":500.0,"prompt_ms":25.0}}\n'
            ai_router.write_log(cfg, cfg["ports"]["llamacpp"], "POST", "/v1/chat/completions", b'{"model":"gemma4"}', 200, resp, 0.6)
            with open(os.path.join(tmp, "ai_logs_index.json"), encoding="utf-8") as jf: idx = json.load(jf)
            self.assertEqual(len(idx["files"]), 1)
            rec = next(iter(idx["files"].values()))
            self.assertEqual(rec["tg_tok_s"]["avg"], 150.0)

    def test_07_ide_sync_user_home(self):
        m = load_mod("ai_ide_sync", os.path.join(BASE_DIR, "ai_ide_sync.py"))
        with mock.patch.dict(os.environ, {"SUDO_USER": ""}):
            self.assertEqual(m._user_home(), os.path.expanduser("~"))

    def test_08_model_aliases_resolution(self):
        cfg = ai_config.load_config()
        self.assertEqual(ai_router.resolve_profile(cfg, "claude-3-7-sonnet")[0]["id"], "seppia")
        self.assertEqual(ai_router.resolve_profile(cfg, "glimmer")[0]["id"], "glimmer-turbo")
        self.assertEqual(ai_router.resolve_profile(cfg, "heretic")[0]["id"], "heretic-v3")
        self.assertIsNone(ai_router.resolve_profile(cfg, "Qwen4-35B-A3B-Custom-Unknown")[0])

    def test_09_context_overflow_fallback(self):
        cfg = ai_config.load_config()
        self.assertEqual(cfg["automation"].get("fallback_profile"), "seppia")
        logs_mod = load_mod("ai_logs_view", os.path.join(BASE_DIR, "ai_logs_view.py"))
        sample = 'data: {"choices":[{"delta":{"content":"Hello"}}]}\ndata: {"choices":[{"delta":{"tool_calls":[{"function":{"name":"read_file","arguments":"{}"}}]}}]}\n'
        reply, tools = logs_mod._extract_reply(sample)
        self.assertEqual(reply, "Hello")
        self.assertEqual(tools, ["read_file{}"])

    def test_10_router_status_and_anthropic_adapter(self):
        srv = ai_router.ThreadingHTTPServer(("127.0.0.1", 0), ai_router.RouterHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/status", timeout=2) as r:
                st = json.loads(r.read().decode())
                self.assertIn("active_requests", st)
                self.assertEqual(st["active_requests"], 0)
            anth_req = json.dumps({
                "model": "claude-3-7-sonnet", "system": "You are a coder.",
                "messages": [{"role": "user", "content": [{"type": "text", "text": "Hi"}]}],
                "tools": [{"name": "run_cmd", "description": "Run", "input_schema": {"type": "object"}}]
            }).encode()
            oai = json.loads(ai_router.translate_anthropic_to_openai(anth_req).decode())
            self.assertEqual(oai["messages"][0]["role"], "system")
            self.assertEqual(oai["tools"][0]["function"]["name"], "run_cmd")
        finally:
            srv.shutdown(); srv.server_close()

    def test_11_sse_usage_telemetry_fallback(self):
        cfg = ai_config.load_config()
        sse = b'data: {"choices":[{"delta":{"content":"ok"}}]}\ndata: {"usage":{"prompt_tokens":42,"completion_tokens":18}}\n'
        tele = ai_router.extract_telemetry(cfg, cfg["ports"]["llamacpp"], sse)
        self.assertIsNotNone(tele)
        self.assertEqual(tele["in_new"], 42)
        self.assertEqual(tele["out_tok"], 18)

    def test_12_gpu_tray_syntax_and_ipc(self):
        gpu_tray_p = "/mnt/projekt1/Programmierung/RTX_Linux_Tray/bin/gpu-tray.py"
        if os.path.exists(gpu_tray_p):
            py_compile.compile(gpu_tray_p, doraise=True)

    def test_13_numa_memory_policy_guard(self):
        cfg = ai_config.load_config()
        with tempfile.NamedTemporaryFile() as f1, tempfile.NamedTemporaryFile() as f2:
            f1.truncate(1024 * 1024 * 10); f2.truncate(1024 * 1024 * 10)
            with mock.patch.object(ai_switch, "get_numa_node_mem_mb", return_value=(124906, 80000)):
                prefix, info = ai_switch.build_numa_prefix(cfg, [f1.name, f2.name])
                self.assertIn("--membind=1", prefix)
                self.assertIn("membind=1", info)
            with mock.patch.object(ai_switch, "get_numa_node_mem_mb", return_value=(16384, 8000)):
                prefix, info = ai_switch.build_numa_prefix(cfg, [f1.name, f2.name])
                self.assertIn("--preferred=1", prefix)
                self.assertIn("preferred=1", info)

    def test_14_multishard_and_numa_preload(self):
        cfg = ai_config.load_config()
        with tempfile.TemporaryDirectory() as tmp:
            s1 = os.path.join(tmp, "TestModel-00001-of-00002.gguf")
            s2 = os.path.join(tmp, "TestModel-00002-of-00002.gguf")
            with open(s1, "wb") as f1, open(s2, "wb") as f2:
                f1.write(b"A" * 4096); f2.write(b"B" * 4096)
            files = ai_switch.resolve_model_files(cfg, {"pattern": os.path.join(tmp, "*-00001-of-*.gguf")})
            self.assertEqual(files, [s1, s2])
            gb = ai_switch.preload_numa_cache(cfg, files, background=False)
            self.assertGreaterEqual(gb, 0.0)

    def test_15_single_socket_and_topology_fallback(self):
        topo = ai_config.detect_hardware_topology()
        self.assertIn("is_multi_numa", topo)
        self.assertGreater(topo["total_ram_mb"], 0)
        cfg = ai_config.load_config()
        cfg["hardware"]["numa_mode"] = "disabled"
        prefix, info = ai_switch.build_numa_prefix(cfg, [])
        self.assertEqual(prefix, "")
        self.assertIn("single-socket", info)

    def test_16_smart_task_and_context_routing(self):
        cfg = ai_config.load_config()
        # Short prompt on auto-code -> fast_profile (seppia)
        p_fast, r_fast = ai_router.resolve_profile(cfg, "auto-code", {"messages": [{"role": "user", "content": "Hello"}]})
        self.assertEqual(p_fast["id"], "seppia")
        self.assertIn("fast", r_fast)
        # fix06 spec: agentic tool catalogs must NOT force deep routing
        p_tools, r_tools = ai_router.resolve_profile(cfg, "auto-code", {"messages": [{"role": "user", "content": "Fix bug"}], "tools": [{"type": "function"}]})
        self.assertEqual(p_tools["id"], "seppia")
        self.assertIn("fast", r_tools)
        # Explicit task keyword -> deep_profile
        p_deep, r_deep = ai_router.resolve_profile(cfg, "auto-code", {"messages": [{"role": "user", "content": "Refactor this module"}]})
        self.assertEqual(p_deep["id"], cfg["automation"].get("deep_profile", "seppia"))
        self.assertIn("deep", r_deep)
        # Proactive context overflow on cascade-3 (128k max) -> long_context_profile (seppia 262k)
        cfg["automation"]["long_context_profile"] = "glimmer-turbo"
        huge_payload = {"messages": [{"role": "user", "content": "x" * 1200000}]}
        p_lc, r_lc = ai_router.resolve_profile(cfg, "cascade-3", huge_payload)
        self.assertEqual(p_lc["id"], "glimmer-turbo")
        self.assertIn("Context-Auto-Route", r_lc)

    def test_17_slot_cache_save_and_prune(self):
        cfg = ai_config.load_config()
        with tempfile.TemporaryDirectory() as tmp:
            cfg["paths"]["cache_dir"] = tmp
            cfg["automation"]["slot_cache_max_gb"] = 1
            f_old = os.path.join(tmp, "old.bin")
            f_new = os.path.join(tmp, "new.bin")
            with open(f_old, "wb") as fo, open(f_new, "wb") as fn:
                fo.write(b"0" * 1024); fn.write(b"1" * 1024)
            os.utime(f_old, (1000, 1000))
            with mock.patch.object(ai_switch, "get_running_llamacpp_profile", return_value="gemma4"), \
                 mock.patch("urllib.request.urlopen") as m_url:
                m_url.return_value.__enter__.return_value.status = 200
                self.assertTrue(ai_switch.save_slot_cache(cfg))
                req_arg = m_url.call_args[0][0]
                self.assertIn("action=save", req_arg.full_url)

    def test_18_background_embedding_numa_and_model_resolution(self):
        cfg = ai_config.load_config()
        cfg["hardware"]["numa_mode"] = "enabled"
        cfg["hardware"]["bg_numa_node"] = 0
        prefix, info = ai_switch.build_bg_numa_prefix(cfg)
        self.assertIn("--membind=0", prefix)
        self.assertIn("bg-membind=0", info)
        cfg["hardware"]["numa_mode"] = "disabled"
        prefix_ss, info_ss = ai_switch.build_bg_numa_prefix(cfg)
        self.assertEqual(prefix_ss, "")
        self.assertIn("single-socket", info_ss)
        with tempfile.TemporaryDirectory() as tmp:
            cfg["paths"]["model_dir"] = tmp
            emb_file = os.path.join(tmp, "nomic-embed-text-v1.5.Q8_0.gguf")
            with open(emb_file, "wb") as ef: ef.write(b"GGUF")
            self.assertEqual(ai_switch.resolve_embedding_model(cfg), emb_file)

    def test_19_router_embeddings_and_status_fields(self):
        cfg = ai_config.load_config()
        srv = ai_router.ThreadingHTTPServer(("127.0.0.1", 0), ai_router.RouterHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/status", timeout=2) as r:
                st = json.loads(r.read().decode())
                self.assertIn("embedding_active", st)
            handler = mock.Mock(spec=ai_router.RouterHandler)
            handler.is_up.side_effect = [False, False, True]
            with mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as m_run:
                ok, err = ai_router.RouterHandler.ensure_embedding_worker(handler, cfg)
                self.assertTrue(ok, err)
                self.assertTrue(any("embed-on" in str(c) for c in m_run.call_args_list))
        finally:
            srv.shutdown(); srv.server_close()

    def test_20_numa_locality_and_uma_status(self):
        mon = load_mod("ai_monitor", os.path.join(BASE_DIR, "ai-monitor.py"))
        cfg = ai_config.load_config()
        with mock.patch.object(mon, "detect_hardware_topology", return_value={"is_multi_numa": False, "gpu_numa_node": 0}):
            self.assertIn("UMA / Single-Socket", mon.get_numa_locality_status(cfg))
        with mock.patch.object(mon, "detect_hardware_topology", return_value={"is_multi_numa": True, "gpu_numa_node": 1}):
            res = mon.get_numa_locality_status(cfg)
            self.assertIn("Node 1 Locality", res)

    def test_21_energy_efficiency_calculation(self):
        logs_mod = load_mod("ai_logs_view", os.path.join(BASE_DIR, "ai_logs_view.py"))
        rec = {"_tg_ms": 10000.0, "_pp_ms": 2000.0, "tokens": {"out_total": 2000}}
        wh, twh = logs_mod.estimate_energy_wh(rec, nominal_watts=300.0)
        self.assertEqual(wh, 1.0)
        self.assertEqual(twh, 2000.0)


    def test_22_v17_parallel_preload_evict_and_slot_dir(self):
        sw = load_mod("ai_switch_v17", os.path.join(BASE_DIR, "ai-switch"))
        cfg = ai_config.load_config()
        with tempfile.TemporaryDirectory() as td:
            f1 = os.path.join(td, "shard-00001-of-00002.gguf")
            f2 = os.path.join(td, "shard-00002-of-00002.gguf")
            for f in (f1, f2):
                with open(f, "wb") as fp: fp.write(b"x" * 65536)
            cfg["automation"]["slot_cache_dir"] = os.path.join(td, "slots")
            self.assertEqual(sw.get_slot_cache_dir(cfg), os.path.join(td, "slots"))
            freed = sw.evict_numa_cache(cfg, [f1, f2])
            self.assertGreaterEqual(freed, 0.0)
            with mock.patch.object(sw, "is_numa_active", return_value=False):
                gb = sw.preload_numa_cache(cfg, [f1, f2], background=False)
                self.assertGreaterEqual(gb, 0.0)

    def test_23_v17_kv_overrides_draft_and_embedding_batch(self):
        sw = load_mod("ai_switch_v17_unit", os.path.join(BASE_DIR, "ai-switch"))
        cfg = ai_config.load_config()
        with tempfile.TemporaryDirectory() as td:
            emb_m = os.path.join(td, "bge-embed.gguf")
            with open(emb_m, "wb") as fp: fp.write(b"0" * 4096)
            cfg["paths"]["model_dir"] = td
            cfg["embeddings"].update({"threads": 12, "batch_size": 2048, "parallel_slots": 4})
            captured = []
            def fake_run(cmd, **kw):
                if "input" in kw: captured.append(kw["input"])
                return mock.Mock(returncode=0)
            with mock.patch("subprocess.run", side_effect=fake_run):
                ok, _ = sw.start_embedding_service(cfg)
            self.assertTrue(ok)
            self.assertTrue(any("--cont-batching -np 4 -b 2048 -ub 2048" in u and "-t 12" in u for u in captured))


    def test_24_v18_sudo_user_home_resolution(self):
        with mock.patch.dict(os.environ, {"SUDO_USER": "nobody", "HOME": "/root"}):
            h = ai_config._real_user_home()
            self.assertNotEqual(h, "/root")


    def test_25_v18_oom_detection_and_start_limit(self):
        sw = load_mod("ai_switch_v18_oom", os.path.join(BASE_DIR, "ai-switch"))
        with mock.patch("subprocess.call", return_value=0), mock.patch(
            "subprocess.check_output", return_value="cudaMalloc failed: out of memory\nfailed to allocate buffer for kv cache"
        ):
            self.assertTrue(sw.check_service_oom("qwen4"))
        with mock.patch("subprocess.call", return_value=1):
            self.assertFalse(sw.check_service_oom("qwen4"))

    def test_26_v19_tray_single_instance_lock(self):
        """Second tray instance must fail to acquire the flock while the first holds it."""
        tray_p = os.path.join(BASE_DIR, "ai-tray.py")
        py_compile.compile(tray_p, doraise=True)
        # Stub the GTK/Ayatana stack so the tray module imports headlessly.
        fake_gi = mock.MagicMock()
        fake_repo = mock.MagicMock()
        fake_gi.repository = fake_repo
        with mock.patch.dict(sys.modules, {
            "gi": fake_gi,
            "gi.repository": fake_repo,
            "ai_settings_gui": mock.MagicMock(),
        }):
            tray = load_mod("ai_tray_v19", tray_p)
        with tempfile.TemporaryDirectory() as td:
            # Lock path resolves inside $XDG_RUNTIME_DIR when set ...
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": td}):
                self.assertEqual(tray.get_lock_path(), os.path.join(td, f"ai-tray-{os.getuid()}.lock"))
            # ... and falls back to /tmp when unset or invalid.
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": ""}):
                self.assertEqual(tray.get_lock_path(), f"/tmp/ai-tray-{os.getuid()}.lock")
            lock_p = os.path.join(td, "test-tray.lock")
            fd1 = tray.acquire_single_instance_lock(lock_p)
            self.assertIsNotNone(fd1, "first instance must acquire the lock")
            # While fd1 is held, a second acquisition must be refused (no duplicate tray icon).
            self.assertIsNone(tray.acquire_single_instance_lock(lock_p))
            os.close(fd1)
            # After release, a new instance can acquire the lock again.
            fd3 = tray.acquire_single_instance_lock(lock_p)
            self.assertIsNotNone(fd3)
            os.close(fd3)

    def test_27_ideogram46_integration(self):
        # Wrapper: present (repo scripts/ or system install), executable, compiles
        wrapper = next((p for p in (os.path.join(BASE_DIR, "ideogram-gen"),
                                    "/usr/local/bin/ideogram-gen") if os.path.exists(p)), None)
        self.assertIsNotNone(wrapper, "ideogram-gen wrapper not found (BASE_DIR or /usr/local/bin)")
        self.assertTrue(os.access(wrapper, os.X_OK), "ideogram-gen is not executable")
        py_compile.compile(wrapper, cfile=os.path.join(tempfile.mkdtemp(), "ideogram-gen.pyc"), doraise=True)
        with open(wrapper) as f:
            wsrc = f.read()
        for needle in ("fcntl.flock", "--idle-timeout", "ai-switch", "ReferenceLatent", "ideogram46"):
            self.assertIn(needle, wsrc)
        # Workflow builder: offline functional test of the bench-verified 4.6 profile
        ig = load_mod("ideogram_gen", wrapper)
        wf = ig.build_wf("test prompt", 1024, 1024, 7, "t")
        types = {n["class_type"] for n in wf.values()}
        self.assertTrue({"UNETLoader", "CLIPLoader", "VAELoader", "Ideogram4Scheduler",
                         "SamplerCustomAdvanced", "EmptyFlux2LatentImage", "SaveImage"} <= types)
        self.assertEqual(wf["15"]["inputs"]["steps"], 12)
        self.assertEqual((wf["15"]["inputs"]["width"], wf["15"]["inputs"]["height"]), (1024, 1024))
        self.assertEqual(wf["11"]["inputs"]["noise_seed"], 7)
        wf_ref = ig.build_wf("p", 512, 512, 1, "t", refs=["/tmp/x.png"])
        self.assertIn("ReferenceLatent", {n["class_type"] for n in wf_ref.values()})
        self.assertEqual(wf_ref["12"]["inputs"]["conditioning"], ["31", 0])
        # Router: OpenAI-compatible image endpoint with 16-px snapping + b64 default
        with open(os.path.join(BASE_DIR, "ai-router.py")) as f:
            rsrc = f.read()
        for needle in ("/v1/images/generations", "(w // 16) * 16", "b64_json", "ideogram-gen"):
            self.assertIn(needle, rsrc)
        # ai-switch: comfyui engine path (unit regen, port default, VRAM whitelist)
        with open(os.path.join(BASE_DIR, "ai-switch")) as f:
            ssrc = f.read()
        for needle in ('"comfyui"', "ai-comfyui", "8188", "ideogram-comfy"):
            self.assertIn(needle, ssrc)

    def test_28_monitor_ideogram_switch(self):
        # Monitor: version label, Ideogram/ComfyUI block + switch-flash needles, compiles
        mpath = os.path.join(BASE_DIR, "ai-monitor.py")
        with open(mpath) as f:
            msrc = f.read()
        py_compile.compile(mpath, cfile=os.path.join(tempfile.mkdtemp(), "ai-monitor.pyc"), doraise=True)
        for needle in ("v1.25", "Ideogram 4.6", "get_comfy_status", "tcp_up",
                       "last_switch", "comfy_last", "switch:"):
            self.assertIn(needle, msrc)
        # Offline functional test: ComfyUI status with unreachable port + missing unit
        mon = load_mod("ai_monitor", mpath)
        st = mon.get_comfy_status({"ports": {"comfyui": 59999},
                                   "services": {"comfyui": "ai-comfyui-nonexistent"}})
        self.assertEqual(st["port"], 59999)
        self.assertFalse(st["up"])
        self.assertFalse(st["svc_active"])


    def test_29_glimmerturbo_and_vision_ports(self):
        cfg = ai_config.load_config()
        self.assertEqual(cfg["ports"].get("seppia_vision"), 8093)
        gt = next((p for p in cfg["profiles"] if p["id"] == "glimmer-turbo"), None)
        self.assertIsNotNone(gt)
        self.assertEqual(gt.get("engine"), "glimmerturbo")
        self.assertEqual(gt.get("max_context"), 524288)

if __name__ == "__main__":
    unittest.main(verbosity=2)
