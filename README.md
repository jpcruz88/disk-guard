# disk-guard

Libera espacio en tu Mac **solo cuando hace falta**: vigila el disco y, si quedan menos de 25 GB libres, borra lo que se puede volver a generar (caché de build de Docker, imágenes y volúmenes huérfanos, cachés de gestores de paquetes, temporales tuyos). Sin preguntar, sin ventanas, y con un registro de lo que hizo.

> **English, in short:** a small bash script plus a launchd agent for macOS. Every hour it checks free disk space; below a threshold (default 25 GB) it prunes Docker build cache, unused images and orphaned *anonymous* volumes, runs `fstrim` inside Colima so macOS actually gets the space back, and clears Homebrew/npm/bun/PlatformIO caches. Named Docker volumes are never touched. Use `--simular` for a dry run. The docs below are in Spanish.

## Por qué existe

Si desarrollas con Docker, el disco se llena con cosas que no ves: cada build deja caché y una imagen nueva, y cada contenedor de pruebas deja un volumen anónimo. Dos detalles lo hacen peor:

- **Colima (y Docker Desktop) no devuelven espacio solos.** Aunque borres imágenes, el disco virtual no encoge y macOS sigue viendo el espacio ocupado. disk-guard ejecuta `fstrim` dentro de la VM de Colima para recuperarlo. En una prueba real eso devolvió 20 GB de golpe.
- **Limpiar a mano se olvida.** Cuando macOS avisa que el disco está lleno ya casi no puede ni purgar.

## Qué limpia

| Qué | Cómo | Si falta la herramienta |
|---|---|---|
| Build cache de Docker | `docker builder prune -af` | se omite |
| Imágenes de Docker sin uso, de más de 72 h | `docker image prune -af --filter until=72h` | se omite |
| Volúmenes **anónimos** huérfanos | `docker volume rm` solo de los de nombre de 64 caracteres hex y sin contenedor | se omite |
| Espacio de la VM de Colima | `colima ssh -- sudo fstrim -a` | se omite |
| Caché de Homebrew | `brew cleanup --prune=all` | se omite |
| Caché de npm | `npm cache clean --force` y `~/.npm/_npx` | se omite |
| Caché de bun y PlatformIO | borra `~/.bun/install/cache` y `~/.platformio/.cache` | no hace nada |
| Temporales propios | solo los que tú pongas en `TEMP_PATRONES` | por omisión, ninguno |

## Qué no toca

- **Volúmenes de Docker con nombre.** Ahí viven tus bases de datos. Nunca se borran.
- Contenedores (en marcha o parados) y las imágenes que usan.
- Tus proyectos, `node_modules`, `~/Library/Caches` y cualquier otra carpeta que no esté en la tabla de arriba.

> **Ojo:** una imagen de Docker que construiste solo en local y llevas más de 72 h sin usar se borra, y no se puede volver a bajar de ningún registro. Si no quieres eso, pon `LIMPIAR_DOCKER=0` o sube `IMAGENES_EDAD`.

## Requisitos

- macOS (usa `launchd`, `stat -f` y `df -g` de macOS).
- Opcionales: Docker, Colima, Homebrew, npm. Lo que no esté instalado se omite.

## Instalación

```bash
git clone https://github.com/jpcruz88/disk-guard.git
cd disk-guard
./install.sh
```

Esto copia el script a `~/.local/bin/disk-guard`, crea `~/.config/disk-guard/config` y programa un agente de launchd (`local.disk-guard`) que corre cada hora y al iniciar sesión. No pide `sudo`. Para otro destino: `PREFIX=/ruta ./install.sh`.

`fstrim` dentro de Colima usa `sudo` **dentro de la VM**, donde Colima ya da acceso sin contraseña.

**Prueba antes de confiar** (no borra nada, solo muestra qué haría):

```bash
~/.local/bin/disk-guard --now --simular
```

## Uso

```text
disk-guard            limpia solo si quedan menos de UMBRAL_GB libres
disk-guard --now      limpia aunque haya espacio
disk-guard --simular  muestra qué haría, sin borrar nada (combinable con --now)
```

Cada limpieza real escribe en `~/Library/Logs/disk-guard.log` y manda una notificación con los GB recuperados. Después de limpiar no repite en `ESPERA_HORAS` horas, para no martillar el disco cuando lo que lo llena no es regenerable.

## Configuración

Edita `~/.config/disk-guard/config` (se lee como shell; el ejemplo está en [`config.example`](config.example)):

| Variable | Por omisión | Significado |
|---|---|---|
| `UMBRAL_GB` | `25` | limpia si quedan menos GB libres que esto |
| `ESPERA_HORAS` | `3` | tiempo mínimo entre limpiezas |
| `IMAGENES_EDAD` | `72h` | edad mínima de las imágenes de Docker que se borran |
| `LIMPIAR_DOCKER` | `1` | `0` para no tocar Docker |
| `LIMPIAR_CACHES` | `1` | `0` para no tocar cachés de Homebrew, npm, bun y PlatformIO |
| `TEMP_PATRONES` | vacío | nombres con comodines a borrar del directorio temporal del usuario, p. ej. `"build-* tmp-*"` |
| `TEMP_EDAD_MIN` | `1440` | solo borra temporales con más de estos minutos |

Los temporales son los de `getconf DARWIN_USER_TEMP_DIR` (bajo `/private/var/folders/…/T`). Solo se borran entradas directas de esa carpeta, de tu usuario, que coincidan con un patrón y sean más viejas que `TEMP_EDAD_MIN`.

## Desinstalar

```bash
./uninstall.sh
```

Quita el agente y el script. Tu configuración y el log se quedan.

## Pruebas

```bash
tests/run.sh
```

Las pruebas usan comandos falsos (`tests/stubs`) en lugar de Docker y del disco real, así que no borran nada. Cubren: no limpiar con espacio de sobra, borrar solo volúmenes anónimos, la espera entre limpiezas, `--now`, `--simular`, los patrones de temporales y que todo funcione sin Docker instalado. El CI las corre en macOS en cada cambio.

## Límites

- Libera lo regenerable. Si el disco se llena con tus propios archivos (proyectos, vídeos, fotos), disk-guard no lo ve ni lo borra.
- Si lo regenerable ya está limpio y sigues bajo el umbral, volverá a intentarlo cada `ESPERA_HORAS` horas sin lograr nada nuevo. Eso es la señal de que toca revisar a mano qué ocupa el disco.
- `fstrim` solo se ejecuta si tienes Colima. Con Docker Desktop no se hace y el disco virtual se encoge desde sus propios ajustes (no probado aquí).

## Licencia

[MIT](LICENSE)
