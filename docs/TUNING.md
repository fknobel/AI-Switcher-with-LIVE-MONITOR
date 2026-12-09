# Workstation & RTX 3090 Tuning Guide

Hardware and engine optimizations used to achieve **210–350+ Tok/s** on an **HP Z840 + RTX 3090 (24 GB)** workstation.

## 1. NVIDIA RTX 3090 P0 Memory Clock Fix (Linux)
By default, NVIDIA Linux drivers drop GDDR6X memory clocks from `9751 MHz` (`P0`) to `9501 MHz` (`P2`) during CUDA compute workloads. Restoring `P0` clocks yields an immediate +10–15% speed boost without overvolting:
```bash
sudo nvidia-smi -pm 1
sudo nvidia-smi -pl 330
sudo nvidia-smi -lmc 405,9751
```

## 2. NUMA Pinning on Dual-Socket Workstations
Pin inference processes to the NUMA node physically connected to the GPU's PCIe x16 slot (`Node 1` on HP Z840) to eliminate cross-socket memory latency during MoE expert streaming:
```bash
numactl --cpunodebind=1 --membind=1 ...
```

## 3. Strata Engine Optimizations (`UD-Q4_K_XL`)
* **Filtered Draft Vocabulary (`draft_vocab_latin.bin`):** Replaces the full ~250K multilingual draft vocabulary with a Latin/English/German/Code subset in `mtp-rt/draft_vocab.bin`, increasing MTP acceptance rates to ~75%+.
* **Resident KV Cache (`--kv-resident 16384`):** Prevents system-RAM KV-cache overflow during long agentic coding sessions (20K–30K+ tokens) while keeping `int8` KV quantization enabled.
* **VRAM Reserve (`--vram-reserve-mib 1280`):** Leaves ~1.25–1.5 GB of free VRAM for desktop compositors and Electron-based IDEs (VS Code / Cline).

## 4. `llama.cpp` Optimizations
* **Quantized KV Cache + Flash Attention:** `-fa on --cache-type-k q8_0 --cache-type-v q8_0` fits full `131072` (128K) context windows within 24 GB VRAM.
* **Prompt Prefix Caching:** `--cache-reuse 256` avoids recomputing long IDE system prompts across consecutive turns.
* **Multi-Token Prediction:** `--spec-type draft-mtp --spec-draft-ngl 99 --spec-draft-n-max 2` accelerates Qwen4 generation on Ampere GPUs.
