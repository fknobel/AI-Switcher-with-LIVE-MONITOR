#!/usr/bin/env bash
# Rust dev environment setup for the ai-router-rs port (docs/RUST_PORT_FEASIBILITY.md).
# Installs system build deps + rustup stable toolchain, scaffolds a compiling
# cargo project for the P0 router spike, and runs a compile check.
# Usage: ./setup_rust_dev.sh [project_dir]   (default: ~/ai-router-rs)
set -euo pipefail

PROJ_DIR="${1:-$HOME/ai-router-rs}"
if [ "$(id -u)" -eq 0 ]; then SUDO=""; else SUDO="sudo"; fi

echo "==> [1/5] System build dependencies (apt)"
$SUDO apt-get update -qq
$SUDO apt-get install -y -qq build-essential pkg-config curl ca-certificates

echo "==> [2/5] Rust toolchain via rustup"
if ! command -v rustup >/dev/null 2>&1 && [ ! -x "$HOME/.cargo/bin/rustup" ]; then
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs -o /tmp/rustup-init.sh
    # rustup-init executes the installer from $TMPDIR; containers with /tmp on
    # noexec need the retry with a TMPDIR inside $HOME.
    sh /tmp/rustup-init.sh -y --default-toolchain stable \
      || { mkdir -p "$HOME/.cache/rusttmp"; TMPDIR="$HOME/.cache/rusttmp" sh /tmp/rustup-init.sh -y --default-toolchain stable; }
    rm -f /tmp/rustup-init.sh
fi
if [ -f "$HOME/.cargo/env" ]; then . "$HOME/.cargo/env"; fi
export PATH="$HOME/.cargo/bin:$PATH"
rustup component add clippy rustfmt
rustc --version && cargo --version

echo "==> [3/5] Scaffold cargo project at $PROJ_DIR"
mkdir -p "$PROJ_DIR/src" "$PROJ_DIR/tests"
cat > "$PROJ_DIR/Cargo.toml" <<'EOF'
[package]
name = "ai-router-rs"
version = "0.1.0"
edition = "2021"

[dependencies]
axum = { version = "0.8", features = ["multipart"] }
tokio = { version = "1", features = ["full"] }
reqwest = { version = "0.12", default-features = false, features = ["rustls-tls", "stream"] }
futures = "0.3"
serde = { version = "1", features = ["derive"] }
serde_json = "1"
regex = "1"
notify = "8"
tracing = "0.1"
tracing-subscriber = "0.3"
tempfile = "3"
uuid = { version = "1", features = ["v4"] }
EOF

cat > "$PROJ_DIR/src/main.rs" <<'EOF'
//! P0 stub: minimal axum listener on 127.0.0.1:8085 (parity target: ai-router.py).
use axum::{routing::get, Json, Router};
use serde_json::{json, Value};

async fn models() -> Json<Value> {
    Json(json!({"object": "list", "data": []}))
}

#[tokio::main]
async fn main() {
    let app = Router::new().route("/v1/models", get(models));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:8085").await.unwrap();
    println!("ai-router-rs stub listening on {}", listener.local_addr().unwrap());
    axum::serve(listener, app).await.unwrap();
}
EOF

printf 'target/\n' > "$PROJ_DIR/.gitignore"

echo "==> [4/5] Compile check (fetches crates once)"
cd "$PROJ_DIR" && cargo check --quiet

echo "==> [5/5] Done"
echo "Project: $PROJ_DIR"
echo "Next: cargo build --release, then benchmark vs the Python router (feasibility doc, phase P0)"