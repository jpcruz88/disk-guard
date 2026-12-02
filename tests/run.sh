#!/bin/bash
# Pruebas de disk-guard. No tocan Docker ni el disco real: usan comandos falsos
# (tests/stubs) que solo anotan en $CALLS lo que les piden.
# Uso: tests/run.sh

AQUI="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$AQUI/../disk-guard.sh"
FALLAS=0
N=0

# Prepara un entorno limpio: HOME falso, comandos falsos primero en PATH.
nuevo_entorno() {
    CASA="$(mktemp -d)"
    TMPD="$(mktemp -d)"
    export HOME="$CASA"
    export CALLS="$CASA/calls.txt"
    export DISK_GUARD_TMPDIR="$TMPD"
    export DISK_GUARD_CONFIG="$CASA/no-existe"
    export PATH="$AQUI/stubs:/usr/bin:/bin:/usr/sbin:/sbin"
    export FAKE_FREE_GB=10
    export FAKE_VOLUMES=""
    : > "$CALLS"
    mkdir -p "$CASA/Library/Logs"
}

ok()   { N=$((N + 1)); echo "ok   $N - $1"; }
falla() { N=$((N + 1)); FALLAS=$((FALLAS + 1)); echo "FALLA $N - $1"; }

# afirma_llamo / afirma_no_llamo: buscan una línea en $CALLS
afirma_llamo()    { grep -qE "$2" "$CALLS" && ok "$1" || falla "$1 (no se llamó: $2)"; }
afirma_no_llamo() { grep -qE "$2" "$CALLS" && falla "$1 (se llamó: $2)" || ok "$1"; }

# 1. Con espacio de sobra no hace nada y no escribe log
nuevo_entorno; FAKE_FREE_GB=100 bash "$SCRIPT"
[ ! -s "$CALLS" ] && [ ! -f "$HOME/Library/Logs/disk-guard.log" ] \
    && ok "con espacio de sobra no limpia" || falla "con espacio de sobra no limpia"

# 2. Con poco espacio limpia Docker, hace fstrim y notifica
nuevo_entorno; bash "$SCRIPT"
afirma_llamo "limpia build cache"          '^docker builder prune -af'
afirma_llamo "limpia imágenes de más de 72h" '^docker image prune -af --filter until=72h'
afirma_llamo "recorta el disco de Colima"  '^colima ssh -- sudo fstrim -a'
afirma_llamo "notifica al terminar"        '^osascript'
grep -q "Limpieza terminada" "$HOME/Library/Logs/disk-guard.log" \
    && ok "escribe el log" || falla "escribe el log"

# 3. Solo borra volúmenes anónimos (64 hex); nunca los que tienen nombre
nuevo_entorno
ANON1=$(printf 'a%.0s' $(seq 64)); ANON2=$(printf 'b%.0s' $(seq 64))
FAKE_VOLUMES="$ANON1
mis_datos_pgdata
$ANON2" bash "$SCRIPT"
afirma_llamo    "borra volumen anónimo 1" "^docker volume rm .*$ANON1"
afirma_llamo    "borra volumen anónimo 2" "^docker volume rm .*$ANON2"
afirma_no_llamo "no borra volumen con nombre" 'mis_datos_pgdata'

# 4. Sin volúmenes huérfanos no llama a docker volume rm
nuevo_entorno; bash "$SCRIPT"
afirma_no_llamo "sin huérfanos no hay volume rm" '^docker volume rm'

# 5. Espera: una segunda ejecución inmediata se salta
nuevo_entorno; bash "$SCRIPT"; : > "$CALLS"; bash "$SCRIPT"
[ ! -s "$CALLS" ] && ok "no repite dentro de la espera" || falla "no repite dentro de la espera"

# 6. --now limpia aunque haya espacio y aunque esté en espera
nuevo_entorno; FAKE_FREE_GB=100 bash "$SCRIPT" --now
afirma_llamo "--now fuerza la limpieza" '^docker builder prune'

# 7. --simular no ejecuta nada destructivo
nuevo_entorno; bash "$SCRIPT" --simular > "$CASA/salida.txt"
afirma_no_llamo "--simular no poda Docker"   '^docker (builder|image|volume rm)'
afirma_no_llamo "--simular no recorta disco" '^colima ssh'
afirma_no_llamo "--simular no limpia brew"   '^brew cleanup'
grep -q "simulacro" "$CASA/salida.txt" && ok "--simular dice qué haría" || falla "--simular dice qué haría"

# 8. Temporales: solo borra los que coinciden con el patrón y son viejos
nuevo_entorno
export DISK_GUARD_TEMP_PATTERNS="build-*"
mkdir "$TMPD/build-viejo" "$TMPD/build-nuevo" "$TMPD/otro-viejo"
touch -t 202001010000 "$TMPD/build-viejo" "$TMPD/otro-viejo"
bash "$SCRIPT"
[ ! -e "$TMPD/build-viejo" ] && ok "borra temporal viejo con patrón" || falla "borra temporal viejo con patrón"
[ -e "$TMPD/build-nuevo" ]   && ok "conserva temporal reciente"      || falla "conserva temporal reciente"
[ -e "$TMPD/otro-viejo" ]    && ok "conserva lo que no coincide"      || falla "conserva lo que no coincide"
unset DISK_GUARD_TEMP_PATTERNS

# 9. Sin patrones configurados no toca temporales
nuevo_entorno
mkdir "$TMPD/algo-viejo"; touch -t 202001010000 "$TMPD/algo-viejo"
bash "$SCRIPT"
[ -e "$TMPD/algo-viejo" ] && ok "sin patrones no borra temporales" || falla "sin patrones no borra temporales"

# 10. Sin Docker ni Colima instalados no falla
nuevo_entorno; mkdir "$CASA/vacio"
for c in df osascript; do ln -s "$AQUI/stubs/$c" "$CASA/vacio/$c"; done
PATH="$CASA/vacio:/usr/bin:/bin:/usr/sbin:/sbin" bash "$SCRIPT"; RC=$?
[ "$RC" = 0 ] && ok "sin Docker termina bien" || falla "sin Docker termina bien (salida $RC)"

# 11. El archivo de configuración cambia el umbral
nuevo_entorno
echo 'UMBRAL_GB=5' > "$CASA/config"; DISK_GUARD_CONFIG="$CASA/config" FAKE_FREE_GB=10 bash "$SCRIPT"
[ ! -s "$CALLS" ] && ok "la configuración baja el umbral" || falla "la configuración baja el umbral"

echo; echo "$N pruebas, $FALLAS fallas"
[ "$FALLAS" = 0 ]
