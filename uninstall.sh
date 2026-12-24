#!/bin/bash
# Quita el agente de launchd y el script. No borra tu configuración ni el log.
set -euo pipefail

PREFIX="${PREFIX:-$HOME/.local/bin}"
PLIST="$HOME/Library/LaunchAgents/local.disk-guard.plist"

launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
rm -f "$PLIST" "$PREFIX/disk-guard" "$HOME/.disk-guard-ultima" \
    "$HOME/.disk-guard-proyectos" "$HOME/.disk-guard-proyectos-aviso" \
    "$HOME/.local/share/disk-guard/proyectos.py" "$HOME/.local/state/disk-guard/proyectos.json"
echo "Desinstalado. Quedan ~/.config/disk-guard y ~/Library/Logs/disk-guard.log (bórralos si quieres)."
