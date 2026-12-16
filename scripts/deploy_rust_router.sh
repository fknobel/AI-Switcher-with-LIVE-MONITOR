#!/usr/bin/env bash
# Deploy the Rust router (ai-router-rs) behind ai-router.service — backup,
# smoke-test and automatic rollback included (P2, see docs §12/§13).
#
# Usage (on the Z840 host):
#   scripts/deploy_rust_router.sh build     # cargo build --release + install binary
#   scripts/deploy_rust_router.sh deploy    # swap ExecStart, restart, verify (auto-rollback on failure)
#   scripts/deploy_rust_router.sh verify    # port + endpoint checks only
#   scripts/deploy_rust_router.sh rollback  # restore latest backup, restart, verify
#   scripts/deploy_rust_router.sh status    # current unit + service state
set -euo pipefail

ACTION="${1:-status}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$SCRIPT_DIR")"
UNIT="/etc/systemd/system/ai-router.service"
BIN="/usr/local/bin/ai-router-rs"
CRATE="$REPO/ai-router-rs"
STAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP="/etc/systemd/system/ai-router.service.bak-$STAMP"
export PATH="$HOME/.cargo/bin:$PATH"

log() { echo "[$(date +%H:%M:%S)] $*"; }

wait_port() { # wait_port <port> <seconds>
    local p="$1" t="${2:-15}" i=0
    while [ "$i" -lt "$((t * 2))" ]; do
        if (exec 3<>"/dev/tcp/127.0.0.1/$p") 2>/dev/null; then exec 3>&-; return 0; fi
        sleep 0.5; i=$((i + 1))
    done
    return 1
}

smoke() { # endpoint checks — NO chat POST (must not trigger production model switches)
    wait_port 8085 15 || { log "FAIL: port 8085 not listening"; return 1; }
    local m s
    m="$(curl -fsS --max-time 5 http://127.0.0.1:8085/v1/models 2>/dev/null)" || { log "FAIL: /v1/models"; return 1; }
    case "$m" in *'"object"'*) ;; *) log "FAIL: /v1/models body"; return 1 ;; esac
    s="$(curl -fsS --max-time 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8085/v1/status 2>/dev/null)" || true
    [ "$s" = "200" ] || { log "FAIL: /v1/status ($s)"; return 1; }
    log "smoke OK: 8085 up, /v1/models + /v1/status responding"
    return 0
}

rollback() {
    # Pick the NEWEST backup that still points at the python router — a later
    # deploy may have backed up an already-rust unit (polluted backup chain).
    local latest b
    for b in $(ls -1t /etc/systemd/system/ai-router.service.bak-* 2>/dev/null); do
        if grep -q "^ExecStart=/usr/bin/python3" "$b"; then latest="$b"; break; fi
    done
    [ -n "$latest" ] || { log "rollback: no python backup found"; return 1; }
    log "rollback: restoring $latest"
    sudo cp -a "$latest" "$UNIT"
    sudo systemctl daemon-reload
    sudo systemctl restart ai-router.service
    sleep 1
    local es
    es="$(systemctl show ai-router.service -p ExecStart --value)"
    case "$es" in
        *python3*) ;;
        *) log "rollback FAILED: ExecStart is '$es' (expected python3)"; return 1 ;;
    esac
    if systemctl is-active --quiet ai-router.service && smoke; then
        log "rollback OK (python router active, ExecStart verified)"
    else
        log "rollback FAILED — inspect: journalctl -u ai-router -n 30"
        return 1
    fi
}

case "$ACTION" in
build)
    # Build in a user-writable cache dir: the repo mount may deny cargo writes
    # (e.g. Cargo.lock/target on /mnt). Cargo.lock is committed for reproducibility.
    BUILD_DIR="$HOME/.cache/ai-router-rs-build"
    unset CARGO_TARGET_DIR  # a global redirect would move the artifact elsewhere
    log "building into $BUILD_DIR (source: $CRATE)"
    rm -rf "$BUILD_DIR/src" "$BUILD_DIR/Cargo.toml" "$BUILD_DIR/Cargo.lock"
    mkdir -p "$BUILD_DIR"
    cp "$CRATE/Cargo.toml" "$BUILD_DIR/"
    [ -f "$CRATE/Cargo.lock" ] && cp "$CRATE/Cargo.lock" "$BUILD_DIR/"
    cp -a "$CRATE/src" "$BUILD_DIR/"
    # Resolve the real artifact path from cargo's JSON output (robust against
    # target-dir redirects); fall back to the canonical location.
    OUT="$(cargo build --release --manifest-path "$BUILD_DIR/Cargo.toml" --message-format=json 2>/dev/null \
        | python3 -c 'import sys, json
for line in sys.stdin:
    try: m = json.loads(line)
    except Exception: continue
    if m.get("reason") == "compiler-artifact" and m.get("target", {}).get("name") == "ai-router-rs" and m.get("executable"):
        print(m["executable"])' | tail -1)"
    [ -n "$OUT" ] || OUT="$BUILD_DIR/target/release/ai-router-rs"
    [ -x "$OUT" ] || { log "FAIL: binary not found (expected $OUT)"; exit 1; }
    log "artifact: $OUT"
    sudo install -m 755 "$OUT" "$BIN"
    log "installed $BIN ($(stat -c%s "$BIN") bytes, sha256 $(sha256sum "$BIN" | cut -c1-16)…)"
    ;;
deploy)
    [ -x "$BIN" ] || { log "binary missing — run: $0 build"; exit 1; }
    # S11: refuse to deploy when sources are newer than the installed binary.
    if [ -n "$(find "$CRATE/src" "$CRATE/Cargo.toml" "$CRATE/Cargo.lock" -newer "$BIN" 2>/dev/null | head -1)" ]; then
        log "ABORT: sources newer than $BIN — run: $0 build first"
        exit 1
    fi
    if grep -q "^ExecStart=$BIN$" "$UNIT" 2>/dev/null; then
        log "unit already points at $BIN — keeping existing backups (not creating a rust-only backup)"
    else
        log "backing up unit -> $BACKUP"
        sudo cp -a "$UNIT" "$BACKUP"
    fi
    if sudo sed -i "s|^ExecStart=.*|ExecStart=$BIN|" "$UNIT" &&
       sudo systemctl daemon-reload && sudo systemctl restart ai-router.service; then
        es="$(systemctl show ai-router.service -p ExecStart --value)"
        case "$es" in
            *ai-router-rs*) ;;
            *) log "deploy FAILED: ExecStart is '$es' (expected $BIN) — rolling back"; rollback; exit 1 ;;
        esac
        if smoke; then
            log "deploy OK — ExecStart now $BIN"
        else
            log "smoke failed — rolling back"
            rollback
            exit 1
        fi
    else
        log "restart failed — rolling back"
        rollback
        exit 1
    fi
    ;;
verify)
    smoke
    ;;
rollback)
    rollback
    ;;
status)
    systemctl is-active ai-router.service || true
    systemctl show ai-router.service -p ExecStart --value || true
    wait_port 8085 2 && log "port 8085 up" || log "port 8085 DOWN"
    ls -1t /etc/systemd/system/ai-router.service.bak-* 2>/dev/null | head -3 || true
    ;;
*)
    echo "usage: $0 {build|deploy|verify|rollback|status}" >&2
    exit 2
    ;;
esac