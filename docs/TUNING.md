# Workstation & RTX 3090 Tuning Guide

Hardware, driver, and engine optimizations used to achieve **210–353.8 Tok/s** sustained/peak generation and **~3,650 Tok/s** prefill on an **HP Z840 Dual-Xeon Workstation + NVIDIA RTX 3090 (24 GB)** with **256 GB ECC RAM**.

## 1. NVIDIA RTX 3090 P0 Memory Clock Fix (Linux)
By default, NVIDIA Linux drivers drop GDDR6X memory clocks from `9751 MHz` (`P0`) to `9501 MHz` (`P2`) during CUDA compute workloads. Because MoE token generation is heavily memory-bandwidth bound, restoring `P0` clocks yields an immediate +10–15% speed boost without overvolting while keeping power capped at 330W (~58–67°C):

```bash
sudo nvidia-smi -pm 1
sudo nvidia-smi -pl 330
sudo nvidia-smi -lmc 405,9751
```
See `systemd/nvidia-powerlimit.service.example` to persist these clocks across reboots.

## 2. NUMA Pinning on Dual-Socket Workstations
Pin inference processes to the NUMA node physically connected to the GPU's PCIe x16 slot (`Node 1` on HP Z840) to eliminate cross-socket memory latency during MoE expert streaming:

```bash
numactl --cpunodebind=1 --membind=1 ...
```

## 3. Strata Engine Optimizations (`UD-Q4_K_XL`)
* **Filtered Draft Vocabulary (`draft_vocab_latin.bin`):** Replaces the full ~250K multilingual draft vocabulary with a Latin/English/German/Code subset in `mtp-rt/draft_vocab.bin`, increasing MTP acceptance rates to ~75%+.
* **RAM-Locked Per-Layer Embeddings (`--ple-io ram`):** Locks the N-gram/PLE table into system ECC RAM via `mlock` at startup, eliminating per-token SSD I/O latency.
* **Hybrid `k8v4` KV Cache + Dynamic Sizing (`--kv k8v4 --kv-grow --kv-resident 24576`):** Uses INT8 keys with rotated Q4_0 values (816 B/cell vs. 1,056 B/cell for INT8, saving ~23% VRAM) and dynamically shifts unused KV VRAM to the MoE expert cache.
* **256K Context Safety Buffer (`--max-context 262144`):** Prevents `HTTP 400 Bad Request` errors during large agentic code analyses without statically allocating 256K in VRAM.
* **Desktop & IDE VRAM Reserve (`--vram-reserve-mib 1280`):** Guarantees ~1.3–2.0 GB of free VRAM for desktop compositors, browsers, and Electron-based IDEs (VS Code / Cline).

## 4. `llama.cpp` Optimizations
* **Quantized KV Cache + Flash Attention:** `-fa on --cache-type-k q8_0 --cache-type-v q8_0` fits full `131072` (128K) context windows within 24 GB VRAM.
* **Prompt Prefix Caching:** `--cache-reuse 256` avoids recomputing long IDE system prompts across consecutive turns.
* **Multi-Token Prediction:** `--spec-type draft-mtp --spec-draft-ngl 99 --spec-draft-n-max 2` accelerates Qwen4 generation on Ampere GPUs.

## 5. Agentic IDE Context Handoff (`configs/cline/context-handoff.md`)
To maintain peak accuracy and throughput during massive repository analyses, Cline is configured with a `105,000`-token context threshold and a global rule (`context-handoff.md`) that triggers an automatic structured summary and `new_task` handoff before hitting the native 128K boundary.
