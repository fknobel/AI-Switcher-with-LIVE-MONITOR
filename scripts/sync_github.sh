#!/bin/bash
set -e

PROJ_DIR="/mnt/programme/Local_Ai/AI-Switcher"
MSG="${1:-chore: sync latest local scripts and configs}"
VERSION="$2"

echo "--> [1/4] Aktuelle Produktiv-Dateien ins Repo synchronisieren..."
cp /usr/local/bin/ai-switch "$PROJ_DIR/scripts/ai-switch"
cp /mnt/programme/Local_Ai/Basic_Config/ai_config.py "$PROJ_DIR/scripts/" 2>/dev/null || true
cp /mnt/programme/Local_Ai/Basic_Config/ai_ide_sync.py "$PROJ_DIR/scripts/"
cp /mnt/programme/Local_Ai/Basic_Config/ai-router.py "$PROJ_DIR/scripts/" 2>/dev/null || true
cp /mnt/programme/Local_Ai/Basic_Config/ai-tray.py "$PROJ_DIR/scripts/"
cp /mnt/programme/Local_Ai/Basic_Config/ai-monitor.py "$PROJ_DIR/scripts/"
cp /mnt/programme/Local_Ai/Basic_Config/update_llama.sh "$PROJ_DIR/scripts/" 2>/dev/null || true
cp /mnt/programme/Local_Ai/Basic_Config/bench_aiswitch.py "$PROJ_DIR/scripts/" 2>/dev/null || true
mkdir -p "$PROJ_DIR/tests" && cp /mnt/programme/Local_Ai/Basic_Config/tests/test_release_suite.py "$PROJ_DIR/tests/" 2>/dev/null || true

cp /etc/systemd/system/qwen4.service "$PROJ_DIR/systemd/qwen4.service.example" 2>/dev/null || true
cp /etc/systemd/system/heretic-strata.service "$PROJ_DIR/systemd/heretic-strata.service.example" 2>/dev/null || true
cp /etc/systemd/system/nvidia-powerlimit.service "$PROJ_DIR/systemd/nvidia-powerlimit.service.example" 2>/dev/null || true

cd "$PROJ_DIR"
if [ -n "$(git status --porcelain)" ]; then
    echo "--> [2/4] Änderungen committen: '$MSG'"
    git add .
    git commit -m "$MSG"
    echo "--> [3/4] Auf GitHub (main) pushen..."
    git push origin main
else
    echo "--> [2-3/4] Keine neuen Dateiänderungen zum Committen."
fi

if [ -n "$VERSION" ]; then
    echo "--> [4/4] Release-Tag '$VERSION' erstellen & auf GitHub veröffentlichen..."
    git tag -a "$VERSION" -m "$VERSION: $MSG"
    git push origin "$VERSION"
    gh release create "$VERSION" --title "$VERSION" --notes "$MSG"
fi

echo "[OK] AI-Switcher Repository ist aktuell!"
