#!/bin/bash
# disk-guard: cuando el disco baja de UMBRAL_GB libres, limpia solo lo regenerable.
# Pensado para correr cada hora con launchd (ver launchd/ e install.sh).
#
# Uso:
#   disk-guard.sh             limpia solo si quedan menos de UMBRAL_GB libres
#   disk-guard.sh --now       limpia aunque haya espacio
#   disk-guard.sh --simular   muestra qué haría, sin borrar nada (se puede combinar con --now)
#   disk-guard.sh --proyectos revisa ahora los proyectos (con --simular solo informa)
#   disk-guard.sh --diario    revisa los proyectos si hoy no se ha hecho, y nada más
#   disk-guard.sh --informe   enseña el último informe de proyectos
#
# Configuración opcional: ~/.config/disk-guard/config (se lee como shell).
# Todas las opciones están documentadas en el README.

# Las pruebas vacían DISK_GUARD_PATH para no encontrar nunca las herramientas reales.
export PATH="$PATH:${DISK_GUARD_PATH-/opt/homebrew/bin:/usr/local/bin:$HOME/.bun/bin}:/usr/bin:/bin:/usr/sbin:/sbin"

# --- Valores por omisión (la configuración los puede cambiar) ---
UMBRAL_GB=25                 # limpia si hay menos de estos GB libres
ESPERA_HORAS=3               # no repite la limpieza antes de este tiempo
IMAGENES_EDAD=72h            # solo borra imágenes de Docker sin uso más viejas que esto
TEMP_PATRONES=""             # nombres (glob) a borrar en el directorio temporal, p. ej. "build-* tmp-*"
TEMP_EDAD_MIN=1440           # los temporales deben tener más de estos minutos
LIMPIAR_DOCKER=1
LIMPIAR_CACHES=1             # Homebrew, npm, bun y PlatformIO
PROYECTOS_RAICES=""          # carpetas con proyectos, separadas por «:»; vacío = no se revisan
PROYECTOS_CARPETAS=""        # carpetas fuera de los proyectos donde pueden caducar cosas
PROYECTOS_BORRAR=0           # 0 solo informa; 1 borra lo que cumpla limpieza.json

CONFIG="${DISK_GUARD_CONFIG:-$HOME/.config/disk-guard/config}"
[ -f "$CONFIG" ] && . "$CONFIG"
# Las variables de entorno mandan sobre el archivo (útil para probar).
UMBRAL_GB="${DISK_GUARD_UMBRAL_GB:-$UMBRAL_GB}"
TEMP_PATRONES="${DISK_GUARD_TEMP_PATTERNS:-$TEMP_PATRONES}"

LOG="$HOME/Library/Logs/disk-guard.log"
MARCA="$HOME/.disk-guard-ultima"
LOG_PROYECTOS="$HOME/Library/Logs/disk-guard-proyectos.log"
MARCA_PROYECTOS="$HOME/.disk-guard-proyectos"
MARCA_AVISO="$HOME/.disk-guard-proyectos-aviso"
PROYECTOS_PY="${DISK_GUARD_PROYECTOS_PY:-$HOME/.local/share/disk-guard/proyectos.py}"

FORZAR=false
SIMULAR=false
PROYECTOS=false
INFORME=false
DIARIO=false
for arg in "$@"; do
    case "$arg" in
        --now) FORZAR=true ;;
        --simular) SIMULAR=true ;;
        --proyectos) PROYECTOS=true ;;
        --informe) INFORME=true ;;
        --diario) DIARIO=true ;;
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

# Con un contexto remoto, `docker` habla con otra máquina: limpiarla no libera este disco
# y borraría imágenes de un servidor.
docker_es_local() {
    local destino="${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null)}"
    case "$destino" in unix://*) return 0 ;; *) return 1 ;; esac
}

limpiar_docker() {
    existe docker || return 0
    if ! docker_es_local; then
        log "Docker apunta a otra máquina, se omite"
        return 0
    fi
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

# Horas desde que se tocó un archivo; muchas si no existe.
horas_de() {
    [ -f "$1" ] || { echo 999999; return; }
    echo $(( ($(date +%s) - $(stat -f %m "$1")) / 3600 ))
}

notificar() { osascript -e "display notification \"$1\" with title \"disk-guard\" sound name \"Glass\"" 2>/dev/null; }

# Las reglas viven en el limpieza.json de cada proyecto; aquí solo se decide si se borra.
revisar_proyectos() {
    [ -n "$PROYECTOS_RAICES" ] && [ -f "$PROYECTOS_PY" ] && existe python3 || return 0
    local salida borrar="" tamano
    [ "$PROYECTOS_BORRAR" = 1 ] && ! $SIMULAR && borrar="--borrar"
    mkdir -p "$(dirname "$LOG_PROYECTOS")"
    $SIMULAR || touch "$MARCA_PROYECTOS"
    # shellcheck disable=SC2086  # $borrar vacío no debe contar como argumento
    if ! salida=$(DISK_GUARD_RAICES="$PROYECTOS_RAICES" DISK_GUARD_CARPETAS="$PROYECTOS_CARPETAS" \
                  nice -n 15 python3 "$PROYECTOS_PY" $borrar 2>> "$LOG_PROYECTOS"); then
        echo "$(date '+%Y-%m-%d %H:%M:%S') la revisión de proyectos falló" | tee -a "$LOG_PROYECTOS"
        return 1
    fi
    echo "$salida" >> "$LOG_PROYECTOS"
    $PROYECTOS && { echo "$salida"; return 0; }
    # Si solo informa, avisa una vez por semana; si borró algo, ese mismo día.
    tamano=$(echo "$salida" | head -1 | sed 's/^[^·]*· //')
    if [ -n "$borrar" ]; then
        echo "$salida" | grep -q '^  borrado ·' && notificar "Proyectos: $tamano."
    elif [ "$(horas_de "$MARCA_AVISO")" -ge 168 ]; then
        touch "$MARCA_AVISO"
        notificar "Proyectos: $tamano. Detalle: disk-guard --informe"
    fi
    return 0
}

# Una vez al día. macOS no deja que launchd lea discos externos: en ese caso se espera
# a que una terminal corra --diario, y si en dos días nadie lo hizo se revisa y se avisa.
toca_revisar() {
    [ -n "$PROYECTOS_RAICES" ] || return 1
    local horas raiz raices
    [ -f "$MARCA_PROYECTOS" ] || touch -t "$(date -v-23H '+%Y%m%d%H%M')" "$MARCA_PROYECTOS"
    horas=$(horas_de "$MARCA_PROYECTOS")
    [ "$horas" -ge 23 ] || return 1
    [ "$horas" -ge 48 ] && return 0
    IFS=: read -ra raices <<< "$PROYECTOS_RAICES"
    for raiz in "${raices[@]}"; do
        ls "$raiz" >/dev/null 2>&1 || return 1
    done
}

if $INFORME; then python3 "$PROYECTOS_PY" --informe; exit; fi
if $PROYECTOS; then revisar_proyectos; exit; fi
if ! $SIMULAR && toca_revisar; then revisar_proyectos; fi
$DIARIO && exit 0

ANTES=$(libres_gb)
if ! $FORZAR; then
    [ "$ANTES" -ge "$UMBRAL_GB" ] && exit 0
    [ "$(horas_de "$MARCA")" -lt "$ESPERA_HORAS" ] && exit 0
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
notificar "Había ${ANTES} GB libres, ahora ${DESPUES} GB."
exit 0
