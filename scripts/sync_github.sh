#!/bin/bash
set -e

PROJ_DIR="/mnt/projekt1/Programmierung/AI-Switcher with LIVE-MONITOR"
MSG="${1:-chore: sync latest local scripts and configs}"

echo "--> [1/3] Aktuelle Produktiv-Dateien ins Repo synchronisieren..."
cp /mnt/programme/Local_Ai/Basic_Config/ai-switch "$PROJ_DIR/scripts/"
cp /mnt/programme/Local_Ai/Basic_Config/ai-router.py "$PROJ_DIR/scripts/"
cp /mnt/programme/Local_Ai/Basic_Config/ai-tray.py "$PROJ_DIR/scripts/"
cp /mnt/programme/Local_Ai/Basic_Config/ai-monitor.py "$PROJ_DIR/scripts/"
cp /mnt/programme/Local_Ai/Basic_Config/update_llama.sh "$PROJ_DIR/scripts/"
cp /mnt/programme/Local_Ai/Basic_Config/bench_aiswitch.py "$PROJ_DIR/scripts/"

cp /etc/systemd/system/qwen4.service "$PROJ_DIR/systemd/qwen4.service.example" 2>/dev/null || true
cp /etc/systemd/system/qwen4-strata.service "$PROJ_DIR/systemd/qwen4-strata.service.example" 2>/dev/null || true
cp /etc/systemd/system/nvidia-powerlimit.service "$PROJ_DIR/systemd/nvidia-powerlimit.service.example" 2>/dev/null || true

cp /mnt/programme/Local_Ai/strata/repo/terminal/strata-qwen4-35b-a3b-ud-q4_k_xl.json \
   "$PROJ_DIR/configs/strata/strata-qwen4-35b-a3b-ud-q4_k_xl.json.example" 2>/dev/null || true
cp ~/Documents/Cline/Rules/context-handoff.md "$PROJ_DIR/configs/cline/context-handoff.md" 2>/dev/null || true

cd "$PROJ_DIR"
if [ -z "$(git status --porcelain)" ]; then
    echo "[OK] Keine neuen Änderungen zum Hochladen vorhanden."
    exit 0
fi

echo "--> [2/3] Änderungen committen: '$MSG'"
git add .
git commit -m "$MSG"

echo "--> [3/3] Auf GitHub pushen..."
git push origin main
echo "[OK] GitHub-Repository ist auf dem neuesten Stand!"
