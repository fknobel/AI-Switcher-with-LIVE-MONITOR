# Project Rules - HP Z840 Local AI Workstation (v1.8)
- Write all code comments, docstrings, and commit messages strictly in English.
- Keep shell blocks and code changes compact and modular.
- Always run `python3 tests/test_release_suite.py` before and after modifying core files (`scripts/ai_config.py`, `scripts/ai-router.py`, `scripts/ai-monitor.py`, `scripts/ai-tray.py`).
- Never start competing LLM servers on ports 8081, 8082, or 8085.
