#!/bin/bash
set -e

LLAMA_DIR="/mnt/programme/Local_Ai/llama.cpp"
BACKUP_DIR="/mnt/programme/Local_Ai/Basic_Config/backup_bin"

echo "================================================================="
echo "  HP Z840: llama.cpp Update & CUDA-Rebuild (RTX 3090 Arch 86)"
echo "================================================================="

if [ ! -d "$LLAMA_DIR" ]; then
    echo "FEHLER: $LLAMA_DIR wurde nicht gefunden!"
    exit 1
fi

echo "--> [1/4] Aktuelle llama-server Binärdatei sichern..."
mkdir -p "$BACKUP_DIR"
cp -f "$LLAMA_DIR/build/bin/llama-server" "$BACKUP_DIR/llama-server.bak" 2>/dev/null || true

echo "--> [2/4] Neuesten Stand von GitHub abrufen..."
cd "$LLAMA_DIR"
git fetch --depth 1 origin master
git reset --hard origin/master

echo "--> [3/4] Mit CUDA (Arch 86) & Flash Attention neu kompilieren..."
cmake -B "$LLAMA_DIR/build" -S "$LLAMA_DIR" \
    -DGGML_CUDA=ON \
    -DCMAKE_CUDA_ARCHITECTURES=86 \
    -DGGML_CUDA_FA_QUANTS=all
cmake --build "$LLAMA_DIR/build" --config Release -j 44

sudo ldconfig

echo "--> [4/4] qwen4.service neu starten & Status prüfen..."
sudo systemctl restart qwen4
sleep 12

if systemctl is-active --quiet qwen4; then
    echo "[OK] qwen4.service läuft erfolgreich!"
    nvidia-smi --query-gpu=name,memory.used,memory.total,temperature.gpu --format=csv
else
    echo "[WARNUNG] Dienst hat nicht sauber gestartet! Prüfe mit: journalctl -u qwen4 -n 30"
    exit 1
fi

echo "================================================================="
echo "  UPDATE ABGESCHLOSSEN!"
echo "================================================================="
