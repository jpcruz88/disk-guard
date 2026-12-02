#!/bin/bash
# disk-guard: cuando el disco baja de UMBRAL_GB libres, limpia solo lo regenerable.
# Pensado para correr cada hora con launchd (ver launchd/ e install.sh).
#
# Uso:
#   disk-guard.sh             limpia solo si quedan menos de UMBRAL_GB libres
#   disk-guard.sh --now       limpia aunque haya espacio
#   disk-guard.sh --simular   muestra qué haría, sin borrar nada (se puede combinar con --now)
#
# Configuración opcional: ~/.config/disk-guard/config (se lee como shell).
# Todas las opciones están documentadas en el README.

export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.bun/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# --- Valores por omisión (la configuración los puede cambiar) ---
UMBRAL_GB=25                 # limpia si hay menos de estos GB libres
ESPERA_HORAS=3               # no repite la limpieza antes de este tiempo
IMAGENES_EDAD=72h            # solo borra imágenes de Docker sin uso más viejas que esto
TEMP_PATRONES=""             # nombres (glob) a borrar en el directorio temporal, p. ej. "build-* tmp-*"
TEMP_EDAD_MIN=1440           # los temporales deben tener más de estos minutos
LIMPIAR_DOCKER=1
LIMPIAR_CACHES=1             # Homebrew, npm, bun y PlatformIO

CONFIG="${DISK_GUARD_CONFIG:-$HOME/.config/disk-guard/config}"
[ -f "$CONFIG" ] && . "$CONFIG"
# Las variables de entorno mandan sobre el archivo (útil para probar).
UMBRAL_GB="${DISK_GUARD_UMBRAL_GB:-$UMBRAL_GB}"
TEMP_PATRONES="${DISK_GUARD_TEMP_PATTERNS:-$TEMP_PATRONES}"

LOG="$HOME/Library/Logs/disk-guard.log"
MARCA="$HOME/.disk-guard-ultima"

FORZAR=false
SIMULAR=false
for arg in "$@"; do
    case "$arg" in
        --now) FORZAR=true ;;
        --simular) SIMULAR=true ;;
        *) echo "Opción desconocida: $arg" >&2; exit 2 ;;
    esac
done

log() { mkdir -p "$(dirname "$LOG")"; echo "$(date '+%Y-%m-%d %H:%M:%S') $1" >> "$LOG"; }
libres_gb() { df -g /System/Volumes/Data | tail -1 | awk '{print $4}'; }
existe() { command -v "$1" >/dev/null 2>&1; }

# Ejecuta el comando, o solo lo muestra en modo --simular.
ejecutar() {
    if $SIMULAR; then
        echo "[simulacro] $*"
    else
        "$@" >> "$LOG" 2>&1
    fi
}

limpiar_docker() {
    existe docker || return 0
    if ! docker info >/dev/null 2>&1; then
        log "Docker no está corriendo, se omite"
        return 0
    fi
    ejecutar docker builder prune -af
    ejecutar docker image prune -af --filter "until=$IMAGENES_EDAD"

    # Solo volúmenes anónimos (nombre de 64 hex) sin contenedor. Los que tienen
    # nombre guardan datos de verdad y nunca se tocan.
    local huerfanos
    huerfanos=$(docker volume ls -qf dangling=true | grep -E '^[0-9a-f]{64}$')
    if [ -n "$huerfanos" ]; then
        # shellcheck disable=SC2086  # separar por palabras es lo que queremos
        ejecutar docker volume rm $huerfanos
    fi

    # Sin esto Docker libera espacio dentro de la VM, pero macOS no lo recupera.
    existe colima && ejecutar colima ssh -- sudo fstrim -a
}

limpiar_temporales() {
    [ -n "$TEMP_PATRONES" ] || return 0
    local dir patron
    dir="${DISK_GUARD_TMPDIR:-$(getconf DARWIN_USER_TEMP_DIR)}"
    [ -d "$dir" ] || return 0
    for patron in $TEMP_PATRONES; do
        if $SIMULAR; then
            find "$dir" -mindepth 1 -maxdepth 1 -name "$patron" -user "$USER" -mmin +"$TEMP_EDAD_MIN" -print |
                sed 's/^/[simulacro] rm -rf /'
        else
            find "$dir" -mindepth 1 -maxdepth 1 -name "$patron" -user "$USER" -mmin +"$TEMP_EDAD_MIN" -exec rm -rf {} + 2>/dev/null
        fi
    done
}

limpiar_caches() {
    existe brew && ejecutar brew cleanup --prune=all
    existe npm  && ejecutar npm cache clean --force
    ejecutar rm -rf "$HOME/.npm/_npx" "$HOME/.bun/install/cache" "$HOME/.platformio/.cache"
}

ANTES=$(libres_gb)
if ! $FORZAR; then
    [ "$ANTES" -ge "$UMBRAL_GB" ] && exit 0
    if [ -f "$MARCA" ]; then
        EDAD=$(( ($(date +%s) - $(stat -f %m "$MARCA")) / 3600 ))
        [ "$EDAD" -lt "$ESPERA_HORAS" ] && exit 0
    fi
fi

if $SIMULAR; then
    echo "[simulacro] ${ANTES} GB libres, umbral ${UMBRAL_GB}. No se borra nada."
else
    log "Limpieza iniciada (${ANTES} GB libres, umbral ${UMBRAL_GB})"
    touch "$MARCA"
fi

[ "$LIMPIAR_DOCKER" = 1 ] && limpiar_docker
limpiar_temporales
[ "$LIMPIAR_CACHES" = 1 ] && limpiar_caches

$SIMULAR && exit 0

DESPUES=$(libres_gb)
log "Limpieza terminada (${DESPUES} GB libres, ganó $((DESPUES - ANTES)) GB)"
osascript -e "display notification \"Había ${ANTES} GB libres, ahora ${DESPUES} GB.\" with title \"disk-guard\" sound name \"Glass\"" 2>/dev/null
exit 0
