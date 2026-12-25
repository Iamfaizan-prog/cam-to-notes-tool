#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
BIN_DIR="${PREFIX:-$HOME/.local}/bin"
mkdir -p "$BIN_DIR"

# Include PYTHONPATH so `notes` works from any folder
cat > "$BIN_DIR/notes" <<EOF
#!/usr/bin/env bash
PYTHONPATH="$APP_DIR:\${PYTHONPATH:-}" exec python3 -m notes_cli "\$@"
EOF

chmod +x "$BIN_DIR/notes"
echo "Installed 'notes' to $BIN_DIR/notes"
echo "Run: notes --help"
