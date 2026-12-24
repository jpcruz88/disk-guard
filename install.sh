#!/bin/bash
# Instala disk-guard para tu usuario y lo programa cada hora con launchd.
# Uso: ./install.sh        (cambia el destino con PREFIX=/ruta ./install.sh)
set -euo pipefail

AQUI="$(cd "$(dirname "$0")" && pwd)"
PREFIX="${PREFIX:-$HOME/.local/bin}"
DESTINO="$PREFIX/disk-guard"
PLIST="$HOME/Library/LaunchAgents/local.disk-guard.plist"
CONFIG_DIR="$HOME/.config/disk-guard"
DATOS="$HOME/.local/share/disk-guard"

mkdir -p "$PREFIX" "$CONFIG_DIR" "$DATOS" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
install -m 755 "$AQUI/disk-guard.sh" "$DESTINO"
install -m 644 "$AQUI/proyectos.py" "$DATOS/proyectos.py"
[ -f "$CONFIG_DIR/config" ] || cp "$AQUI/config.example" "$CONFIG_DIR/config"

sed -e "s|__SCRIPT__|$DESTINO|" -e "s|__HOME__|$HOME|" \
    "$AQUI/launchd/local.disk-guard.plist.template" > "$PLIST"
plutil -lint "$PLIST" >/dev/null

# Recarga si ya estaba instalado.
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"

echo "Instalado en $DESTINO"
echo "Configuración: $CONFIG_DIR/config"
echo "Prueba sin borrar nada: $DESTINO --now --simular"
