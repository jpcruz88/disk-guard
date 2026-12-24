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
    export DISK_GUARD_PATH=""   # sin esto el guion encontraría el Docker y el brew de verdad
    unset DOCKER_HOST FAKE_DOCKER_HOST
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
[ ! -s "$CALLS" ] || ! grep -qv '^osascript' "$CALLS" && ! grep -q "Docker" "$HOME/Library/Logs/disk-guard.log" \
    && ok "la prueba no alcanza el Docker real" || falla "la prueba no alcanza el Docker real"

# 10b. Un Docker de otra máquina no se limpia: su disco no es el que está lleno
for remoto in "ssh://usuario@servidor" "tcp://10.0.0.2:2375"; do
    nuevo_entorno; FAKE_DOCKER_HOST="$remoto" bash "$SCRIPT"
    afirma_no_llamo "no limpia Docker remoto (${remoto%%:*})" '^docker (builder|image|volume rm)'
done
nuevo_entorno; DOCKER_HOST="ssh://usuario@servidor" bash "$SCRIPT"
afirma_no_llamo "no limpia Docker remoto (DOCKER_HOST)" '^docker (builder|image|volume rm)'

# 11. El archivo de configuración cambia el umbral
nuevo_entorno
echo 'UMBRAL_GB=5' > "$CASA/config"; DISK_GUARD_CONFIG="$CASA/config" FAKE_FREE_GB=10 bash "$SCRIPT"
[ ! -s "$CALLS" ] && ok "la configuración baja el umbral" || falla "la configuración baja el umbral"

# 12. Proyectos: por omisión solo informa; borra únicamente si el usuario lo activó
export DISK_GUARD_PROYECTOS_PY="$AQUI/../proyectos.py"
proyecto_falso() {
    nuevo_entorno
    export FAKE_FREE_GB=100
    P="$(cd "$CASA" && pwd -P)/mis proyectos/app"
    mkdir -p "$P/.next"; git -C "$P" init -q -b main
    echo ".next/" > "$P/.gitignore"; echo x > "$P/.next/a"
    echo '{"regenerable": [{"ruta": ".next", "dias": 2}]}' > "$P/limpieza.json"
    git -C "$P" add .; git -C "$P" -c user.name=p -c user.email=p@example.com commit -qm x
    touch -t 202001010000 "$P/.next/a" "$P/.next" "$P/.git/logs/HEAD"
    printf 'PROYECTOS_RAICES="%s"\n' "$CASA/mis proyectos" > "$CASA/config"
    export DISK_GUARD_CONFIG="$CASA/config"
}
proyecto_falso; bash "$SCRIPT"
[ -e "$P/.next/a" ] && ok "sin activar no borra compilaciones" || falla "sin activar no borra compilaciones"
grep -q "borraría.*\.next" "$HOME/Library/Logs/disk-guard-proyectos.log" \
    && ok "deja el informe" || falla "deja el informe"
afirma_llamo    "avisa del primer informe" '^osascript'
afirma_no_llamo "con espacio de sobra no toca Docker" '^docker (builder|image)'
: > "$CALLS"; bash "$SCRIPT"
[ ! -s "$CALLS" ] && ok "revisa proyectos una vez al día" || falla "revisa proyectos una vez al día"

# Si macOS no deja leer una carpeta (disco externo desde launchd), espera a que lo haga la terminal
proyecto_falso; chmod 000 "$CASA/mis proyectos"; bash "$SCRIPT"
chmod 755 "$CASA/mis proyectos"; ANTES_LOG=$(ls "$HOME/Library/Logs"); bash "$SCRIPT"
[ -z "$ANTES_LOG" ] && [ -s "$HOME/Library/Logs/disk-guard-proyectos.log" ] && ok "sin permiso de lectura no gasta la revisión del día" \
    || falla "sin permiso de lectura no gasta la revisión del día"
proyecto_falso; chmod 000 "$CASA/mis proyectos"
touch -t 202001010000 "$HOME/.disk-guard-proyectos"; bash "$SCRIPT"
grep -q "no se puede leer" "$HOME/Library/Logs/disk-guard-proyectos.log" 2>/dev/null \
    && ok "si pasan dos días sin poder leer, lo dice" || falla "si pasan dos días sin poder leer, lo dice"
chmod 755 "$CASA/mis proyectos"
proyecto_falso; FAKE_FREE_GB=10 bash "$SCRIPT" --diario
[ -e "$HOME/.disk-guard-proyectos" ] && [ ! -e "$HOME/.disk-guard-ultima" ] \
    && ok "--diario revisa proyectos y no limpia cachés" || falla "--diario revisa proyectos y no limpia cachés"

proyecto_falso; echo 'PROYECTOS_BORRAR=1' >> "$CASA/config"
bash "$SCRIPT" --proyectos --simular > /dev/null
[ -e "$P/.next/a" ] && ok "--simular manda sobre PROYECTOS_BORRAR" || falla "--simular manda sobre PROYECTOS_BORRAR"
bash "$SCRIPT"
[ ! -e "$P/.next" ] && [ -e "$P/limpieza.json" ] && ok "activado borra solo lo declarado" || falla "activado borra solo lo declarado"
bash "$SCRIPT" --informe | grep -q "borrado.*\.next" && ok "--informe enseña el último" || falla "--informe enseña el último"

echo; echo "$N pruebas, $FALLAS fallas"
[ "$FALLAS" = 0 ]
