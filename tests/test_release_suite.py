#!/usr/bin/env python3
import os, sys, json, tempfile, unittest, threading, urllib.request, py_compile
from unittest import mock

BASE_DIR = "/mnt/programme/Local_Ai/Basic_Config"
sys.path.insert(0, BASE_DIR)
import importlib.util, importlib.machinery

def load_mod(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod

ai_config = load_mod("ai_config", os.path.join(BASE_DIR, "ai_config.py"))
ai_switch = load_mod("ai_switch", os.path.join(BASE_DIR, "ai-switch"))
ai_router = load_mod("ai_router", os.path.join(BASE_DIR, "ai-router.py"))

class TestReleaseSuite(unittest.TestCase):
    def test_01_syntax_all_scripts(self):
        files = ["ai_config.py", "ai-switch", "ai-router.py", "ai-tray.py", "ai-monitor.py", "ai_settings_gui.py", "ai_ide_sync.py", "ai_logs_view.py", os.path.expanduser("~/.local/bin/gpu-tray.py")]
        for f in files:
            p = f if os.path.isabs(f) else os.path.join(BASE_DIR, f)
            if os.path.exists(p): py_compile.compile(p, doraise=True)

    def test_02_config_v1_schema(self):
        cfg = ai_config.load_config()
        self.assertIn("automation", cfg)
        self.assertTrue(len(cfg["profiles"]) >= 5)
        self.assertTrue(all("min_vram_mb" in p for p in cfg["profiles"]))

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
                self.assertIn("qwen4-strata", ids)
                self.assertIn("gemma4", ids)
            with mock.patch.object(ai_router, "get_active_profile_id", side_effect=["qwen4-strata", "gemma4"]), \
                 mock.patch.object(ai_router.RouterHandler, "is_up", return_value=True), \
                 mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as m_sw:
                handler = mock.Mock(spec=ai_router.RouterHandler)
                ok, err = ai_router.RouterHandler.ensure_requested_model(handler, cfg, json.dumps({"model": "gemma4"}).encode())
                self.assertTrue(ok, err)
                self.assertTrue(any("gemma4" in str(c) and "--no-ide-sync" in str(c) for c in m_sw.call_args_list))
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
        self.assertEqual(ai_router.resolve_profile(cfg, "gpt-4o")["id"], "gemma4")
        self.assertEqual(ai_router.resolve_profile(cfg, "claude-3-7-sonnet")["id"], "qwen4-strata")
        self.assertEqual(ai_router.resolve_profile(cfg, "o3-mini")["id"], "deepseek-r1")
        self.assertIsNone(ai_router.resolve_profile(cfg, "Qwen4-35B-A3B-Custom-Unknown"))

    def test_09_context_overflow_fallback(self):
        cfg = ai_config.load_config()
        self.assertEqual(cfg["automation"].get("fallback_profile"), "qwen4-strata")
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
            open(s1, "wb").write(b"A" * 4096); open(s2, "wb").write(b"B" * 4096)
            files = ai_switch.resolve_model_files(cfg, {"pattern": os.path.join(tmp, "*-00001-of-*.gguf")})
            self.assertEqual(files, [s1, s2])
            gb = ai_switch.preload_numa_cache(cfg, files, background=False)
            self.assertGreaterEqual(gb, 0.0)

if __name__ == "__main__":
    unittest.main(verbosity=2)
