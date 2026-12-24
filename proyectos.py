#!/usr/bin/env python3
"""Limpieza por proyecto de disk-guard.

Cada proyecto declara en su limpieza.json qué se regenera, qué caduca y qué no se
toca. Aquí se decide qué cumple las reglas y, solo si el usuario lo activó, se borra.
Ante cualquier duda no se borra: se avisa. Lo llama disk-guard.sh una vez al día.

Variables de entorno (las pone disk-guard.sh desde la configuración):
  DISK_GUARD_RAICES    carpetas donde buscar proyectos, separadas por «:»
  DISK_GUARD_CARPETAS  carpetas de fuera de los proyectos donde se permite caducar
  DISK_GUARD_ESTADO    archivo JSON con el último informe
"""
import argparse
import fnmatch
import glob
import json
import os
import shutil
import subprocess
import sys
import time

DIA = 86400
SIN_FUSIONAR_DIAS = 14        # desde cuándo se avisa de una rama sin fusionar
TAMANO_CADA_DIAS = 7          # cada cuánto se vuelve a medir un proyecto sin reglas
TAMANO_SEGUNDOS = 120         # tiempo máximo por día para medirlos
TEMPORAL_GRANDE_KB = 1024 * 1024
CLAVES = {"regenerable", "caduca", "ramas", "worktrees", "no_tocar", "nota"}


class ReglaInvalida(Exception):
    pass


# --- Rutas -------------------------------------------------------------------

def dentro(ruta, carpeta):
    """Verdadero si `ruta` es `carpeta` o está debajo de ella."""
    return ruta == carpeta or ruta.startswith(carpeta.rstrip("/") + "/")


def se_cruzan(a, b):
    return dentro(a, b) or dentro(b, a)


def medir(ruta):
    """(KB ocupados, fecha más reciente, si contiene un repositorio). No sigue enlaces."""
    datos = os.lstat(ruta)
    kb, nuevo, repositorio = datos.st_blocks / 2, datos.st_mtime, False
    if not os.path.isdir(ruta) or os.path.islink(ruta):
        return kb, nuevo, repositorio
    pendientes = [ruta]
    while pendientes:
        with os.scandir(pendientes.pop()) as entradas:
            for e in entradas:
                try:
                    datos = e.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                kb += datos.st_blocks / 2
                nuevo = max(nuevo, datos.st_mtime)
                repositorio = repositorio or e.name == ".git"
                if e.is_dir(follow_symlinks=False):
                    pendientes.append(e.path)
    return kb, nuevo, repositorio


# --- Qué está en uso ---------------------------------------------------------

class EnUso:
    def __init__(self, abiertos, carpetas, montajes, fiable):
        self.abiertos, self.carpetas, self.montajes = abiertos, carpetas, montajes
        self.fiable = fiable

    def toca(self, ruta):
        """Un proceso trabaja en esta ruta o tiene algo abierto en ella, o un contenedor la monta."""
        return (not self.fiable
                or any(dentro(a, ruta) for a in self.abiertos + self.carpetas)
                or any(se_cruzan(m, ruta) for m in self.montajes))


def correr(orden, segundos=60, **extra):
    try:
        r = subprocess.run(orden, capture_output=True, timeout=segundos, **extra)
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    return r.returncode, r.stdout.decode("utf-8", "replace")


def leer_uso():
    # lsof sale con 1 aunque liste bien; lo que cuenta es que se vea a sí mismo.
    _, salida = correr(["lsof", "-nP", "-Ffn", "-u", str(os.getuid())])
    abiertos, carpetas, tipo = set(), set(), ""
    for linea in salida.splitlines():
        if linea.startswith("f"):
            tipo = linea[1:]
        elif linea.startswith("n/"):
            (carpetas if tipo == "cwd" else abiertos).add(linea[1:])
    fiable = os.path.realpath(os.getcwd()) in carpetas

    montajes = []
    # Un Docker remoto monta carpetas de otra máquina; no dice nada de estas.
    destino = os.environ.get("DOCKER_HOST") or correr(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], 10)[1]
    if destino.startswith("unix://"):
        codigo, ids = correr(["docker", "ps", "-q"])
        if codigo == 0 and ids.split():
            codigo, salida = correr(["docker", "inspect", "--format",
                                     "{{range .Mounts}}{{println .Source}}{{end}}"] + ids.split())
            # Si un contenedor se apagó a media consulta no sabemos qué monta el resto.
            fiable = fiable and codigo == 0
            montajes = [m for m in salida.splitlines() if m.startswith("/")]
    return EnUso(sorted(abiertos), sorted(carpetas), montajes, fiable)


# --- Git ---------------------------------------------------------------------

def git(carpeta, *args):
    # Sin candados opcionales: revisar no debe cambiar el índice de nadie.
    codigo, salida = correr(["git", "-C", carpeta] + list(args),
                            env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C"))
    return codigo, salida.strip("\n")


def carpetas_de_trabajo(repo):
    codigo, salida = git(repo, "worktree", "list", "--porcelain")
    if codigo != 0:
        return []
    lista = []
    for bloque in salida.split("\n\n"):
        campos = dict((l.split(" ", 1) + [""])[:2] for l in bloque.splitlines())
        if "worktree" in campos and "prunable" not in campos and os.path.isdir(campos["worktree"]):
            lista.append({"ruta": os.path.realpath(campos["worktree"]),
                          "rama": campos.get("branch", "").replace("refs/heads/", "", 1),
                          "cerrada": "locked" in campos})
    return lista


def base_publicada(repo):
    """La rama principal ya subida; la local solo si el proyecto no tiene remoto."""
    _, remotos = git(repo, "remote")
    prefijo = "refs/remotes/origin/" if remotos else "refs/heads/"
    for nombre in ("main", "master"):
        if git(repo, "rev-parse", "-q", "--verify", prefijo + nombre)[0] == 0:
            return nombre, prefijo + nombre
    return None, None


def fecha_de_rama(repo, rama):
    _, fecha = git(repo, "log", "-1", "--format=%ct", "refs/heads/" + rama)
    _, comun = git(repo, "rev-parse", "--git-common-dir")
    return max(float(fecha or time.time()),
               fecha_de(os.path.join(repo, comun, "logs/refs/heads", rama)))


def fecha_de(ruta):
    try:
        return os.path.getmtime(ruta)
    except OSError:
        return 0


# --- Reglas ------------------------------------------------------------------

def dias_de(regla):
    dias = regla.get("dias")
    if type(dias) is not int or dias < 1:
        raise ReglaInvalida("«dias» debe ser un entero de 1 o más")
    return dias


def textos(valor, nombre):
    if not isinstance(valor, list) or not all(isinstance(v, str) and v for v in valor):
        raise ReglaInvalida("«%s» debe ser una lista de textos" % nombre)
    return valor


def leer_reglas(archivo):
    try:
        with open(archivo, encoding="utf-8") as f:
            reglas = json.load(f)
    except (OSError, ValueError) as e:
        raise ReglaInvalida("no se puede leer (%s)" % e)
    if not isinstance(reglas, dict) or set(reglas) - CLAVES:
        raise ReglaInvalida("claves permitidas: " + ", ".join(sorted(CLAVES)))
    textos(reglas.setdefault("no_tocar", []), "no_tocar")
    for lista, necesarias, opcionales in (("regenerable", {"ruta", "dias"}, set()),
                                          ("caduca", {"carpeta", "patron", "dias"}, {"conservar"})):
        if not isinstance(reglas.setdefault(lista, []), list):
            raise ReglaInvalida("«%s» debe ser una lista" % lista)
        for r in reglas[lista]:
            if not isinstance(r, dict) or not necesarias <= set(r) <= necesarias | opcionales:
                raise ReglaInvalida("cada «%s» lleva %s" % (lista, ", ".join(sorted(necesarias))))
            dias_de(r)
            textos([r[c] for c in necesarias - {"dias"}], lista)
            if type(r.get("conservar", 0)) is not int or r.get("conservar", 0) < 0:
                raise ReglaInvalida("«conservar» debe ser un entero de 0 o más")
    for clave in ("ramas", "worktrees"):
        if clave in reglas:
            if not isinstance(reglas[clave], dict) or set(reglas[clave]) - {"dias", "no_tocar"}:
                raise ReglaInvalida("«%s» lleva dias y, si hace falta, no_tocar" % clave)
            dias_de(reglas[clave])
            textos(reglas[clave].setdefault("no_tocar", []), "no_tocar")
    return reglas


def encontrar(raices):
    """Repositorios principales en cada raíz, hasta dos niveles abajo."""
    hallados = []
    for raiz in raices:
        if os.path.isdir(os.path.join(raiz, ".git")):
            hallados.append(os.path.realpath(raiz))
            continue
        for patron in ("*", "*/*"):
            for git_dir in glob.glob(os.path.join(glob.escape(raiz), patron, ".git")):
                ruta = os.path.realpath(os.path.dirname(git_dir))
                if os.path.isdir(git_dir) and not any(dentro(ruta, h) for h in hallados):
                    hallados.append(ruta)
    return sorted(set(hallados))


# --- Revisión de un proyecto -------------------------------------------------

class Revision:
    def __init__(self, repo, reglas, permitidas, ahora, uso):
        self.repo, self.reglas, self.permitidas = repo, reglas, permitidas
        self.ahora, self.uso = ahora, uso
        self.limpiar, self.avisos = [], []

    def avisar(self, texto):
        self.avisos.append({"proyecto": self.repo, "texto": texto})

    def viejo(self, fecha, dias):
        return self.ahora - fecha >= dias * DIA

    def protegido(self, ruta, base):
        return any(se_cruzan(ruta, p) for patron in self.reglas["no_tocar"]
                   for p in glob.glob(os.path.join(glob.escape(base), os.path.expanduser(patron))))

    def dentro_del_proyecto(self, base, relativa):
        """Ruta absoluta si es una carpeta propia del proyecto, sin salir ni pasar por enlaces."""
        ruta = os.path.normpath(os.path.join(base, relativa))
        partes = os.path.relpath(ruta, base).split("/")
        if os.path.isabs(relativa) or ruta == base or ".." in partes or any(
                p.lower() == ".git" or p.lower().startswith(".env") for p in partes):
            self.avisar("limpieza.json: «%s» no se puede declarar" % relativa)
            return None
        return ruta if os.path.realpath(ruta) == ruta else None

    def solo_de_git_ignorado(self, base, ruta):
        ignorada = git(base, "check-ignore", "-q", "--", ruta)[0] == 0
        codigo, guardados = git(base, "ls-files", "--", ruta)
        if ignorada and codigo == 0 and not guardados:
            return True
        self.avisar("%s: no se limpia porque no la ignora Git o tiene archivos guardados" % ruta)
        return False

    def agregar(self, tipo, ruta, kb, motivo, **extra):
        self.limpiar.append(dict(proyecto=self.repo, tipo=tipo, ruta=ruta, kb=round(kb),
                                 motivo=motivo, hecho=False, **extra))

    def regenerables(self, carpeta):
        base = carpeta["ruta"]
        _, git_dir = git(base, "rev-parse", "--absolute-git-dir")
        actividad = fecha_de(os.path.join(git_dir, "logs/HEAD"))
        for regla in self.reglas["regenerable"]:
            ruta = self.dentro_del_proyecto(base, regla["ruta"])
            if (not ruta or not os.path.lexists(ruta) or not self.viejo(actividad, regla["dias"])
                    or self.uso.toca(base) or self.protegido(ruta, base)
                    or not self.solo_de_git_ignorado(base, ruta)):
                continue
            kb, nuevo, repositorio = medir(ruta)
            if self.viejo(nuevo, regla["dias"]) and not repositorio:
                self.agregar("regenerable", ruta, kb, "sin uso en %d días" % regla["dias"], base=base)

    def caducos(self):
        for regla in self.reglas["caduca"]:
            carpeta = os.path.expanduser(regla["carpeta"])
            externa = os.path.isabs(carpeta)
            if externa:
                carpeta = os.path.normpath(carpeta)
                if os.path.realpath(carpeta) not in self.permitidas:
                    self.avisar("%s: no está permitida en PROYECTOS_CARPETAS" % carpeta)
                    continue
                carpeta = os.path.realpath(carpeta)
            else:
                carpeta = self.dentro_del_proyecto(self.repo, carpeta)
            if not carpeta or not os.path.isdir(carpeta):
                continue
            medidos = []
            for nombre in os.listdir(carpeta):
                ruta = os.path.join(carpeta, nombre)
                if fnmatch.fnmatchcase(nombre, regla["patron"]) and not os.path.islink(ruta):
                    medidos.append((ruta,) + medir(ruta))
            medidos.sort(key=lambda m: m[2], reverse=True)
            for ruta, kb, nuevo, repositorio in medidos[regla.get("conservar", 0):]:
                if (self.viejo(nuevo, regla["dias"]) and not repositorio and not self.uso.toca(ruta)
                        and not self.protegido(ruta, carpeta if externa else self.repo)
                        and (externa or self.solo_de_git_ignorado(self.repo, ruta))):
                    self.agregar("caduco", ruta, kb, "más de %d días" % regla["dias"])

    def fusionada(self, rama, base):
        return git(self.repo, "merge-base", "--is-ancestor", "refs/heads/" + rama, base)[0] == 0

    def pendientes_de(self, ruta):
        """Lo que se perdería al quitar la carpeta: cambios, o ignorados que nadie declaró."""
        codigo, estado = git(ruta, "status", "--porcelain", "--ignored", "-z")
        if codigo != 0:
            return ["no se pudo revisar"]
        regenerables = [os.path.normpath(r["ruta"]) for r in self.reglas["regenerable"]]
        return [e[3:] for e in estado.split("\0") if e and not (
            e.startswith("!! ") and (os.path.basename(e[3:].rstrip("/")).startswith("._")
                                     or any(dentro(e[3:].rstrip("/"), r) for r in regenerables)))]

    def carpetas_fusionadas(self, carpetas, base):
        regla = self.reglas.get("worktrees")
        if not regla or not base:
            return
        for c in carpetas:
            if (c["ruta"] == self.repo or not c["rama"] or c["cerrada"]
                    or any(fnmatch.fnmatchcase(c["rama"], p) for p in regla["no_tocar"])
                    or not self.fusionada(c["rama"], base)
                    or not self.viejo(fecha_de_rama(self.repo, c["rama"]), regla["dias"])
                    or self.uso.toca(c["ruta"]) or self.protegido(c["ruta"], self.repo)):
                continue
            pendientes = self.pendientes_de(c["ruta"])
            if pendientes:
                self.avisar("%s: rama ya fusionada, pero la carpeta tiene algo sin guardar (%s)"
                            % (c["ruta"], ", ".join(pendientes[:3])))
                continue
            kb, nuevo, _ = medir(c["ruta"])
            if self.viejo(nuevo, regla["dias"]):
                self.agregar("carpeta de trabajo", c["ruta"], kb, "rama %s ya fusionada" % c["rama"])

    def ramas(self, carpetas, principal, base):
        regla = self.reglas.get("ramas")
        if not regla or not base:
            return
        ocupadas = {c["rama"] for c in carpetas} | {principal}
        _, lista = git(self.repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads")
        for linea in lista.splitlines():
            referencia, punta = linea.rsplit(" ", 1)
            rama = referencia[len("refs/heads/"):]
            if rama == principal or any(fnmatch.fnmatchcase(rama, p) for p in regla["no_tocar"]):
                continue
            fecha = fecha_de_rama(self.repo, rama)
            if not self.fusionada(rama, base):
                if self.viejo(fecha, SIN_FUSIONAR_DIAS):
                    self.avisar("rama %s sin fusionar, quieta desde hace %d días"
                                % (rama, (self.ahora - fecha) / DIA))
            elif rama not in ocupadas and self.viejo(fecha, regla["dias"]):
                self.agregar("rama", rama, 0, "ya fusionada", punta=punta)

    def todo(self):
        carpetas = carpetas_de_trabajo(self.repo)
        principal, base = base_publicada(self.repo)
        self.carpetas_fusionadas(carpetas, base)
        protegidas = self.reglas.get("worktrees", {}).get("no_tocar", [])
        quitar = {c["ruta"] for c in self.limpiar} | {
            c["ruta"] for c in carpetas if any(fnmatch.fnmatchcase(c["rama"], p) for p in protegidas)}
        for c in carpetas:
            if c["ruta"] not in quitar:
                self.regenerables(c)
        self.caducos()
        self.ramas(carpetas, principal, base)


# --- Borrado -----------------------------------------------------------------

def quitar_arbol(ruta):
    def fallo(funcion, donde, error):
        # En discos exFAT el archivo «._x» desaparece solo al borrar «x».
        if not isinstance(error[1], FileNotFoundError):
            raise error[1]
    if os.path.isdir(ruta) and not os.path.islink(ruta):
        shutil.rmtree(ruta, onerror=fallo)
    else:
        os.remove(ruta)


def borrar(cosa, leer):
    if cosa["tipo"] == "rama":
        # Con -d, Git se niega si algo no está fusionado. Nunca se usa -D.
        return git(cosa["proyecto"], "branch", "-d", "--", cosa["ruta"])[0] == 0 or "Git se negó"
    uso = leer()
    if uso.toca(cosa["ruta"]) or uso.toca(cosa.get("base", cosa["ruta"])):
        return "se empezó a usar"
    if cosa["tipo"] == "carpeta de trabajo":
        return git(cosa["proyecto"], "worktree", "remove", "--", cosa["ruta"])[0] == 0 or "Git se negó"
    try:
        quitar_arbol(cosa["ruta"])
    except OSError as e:
        return str(e)
    return True


def tamanos(repos, previos, ahora):
    """Cuánto ocupan los proyectos sin reglas; mide pocos por día, primero lo más viejo."""
    datos = {r: previos.get(r, {"kb": None, "fecha": 0}) for r in repos}
    limite = time.monotonic() + TAMANO_SEGUNDOS
    for repo in sorted(repos, key=lambda r: datos[r]["fecha"]):
        queda = limite - time.monotonic()
        if ahora - datos[repo]["fecha"] < TAMANO_CADA_DIAS * DIA or queda <= 1:
            continue
        _, salida = correr(["du", "-skx", repo], segundos=queda)
        kb = int(salida.split()[0]) if salida.split() else datos[repo]["kb"]
        datos[repo] = {"kb": kb, "fecha": ahora}
    return datos


def temporales_grandes():
    """Temporales de sesiones de Claude: solo se avisa, pueden ser de una sesión abierta."""
    avisos = []
    for carpeta in glob.glob("/private/tmp/claude-%d/*" % os.getuid()):
        codigo, salida = correr(["du", "-skx", carpeta], segundos=30)
        if salida.split() and int(salida.split()[0]) >= TEMPORAL_GRANDE_KB:
            avisos.append({"proyecto": "", "texto": "%s: temporal de sesión de %s"
                           % (carpeta, tamano(int(salida.split()[0])))})
    return avisos


def revisar(raices, carpetas, puede_borrar, ahora, leer=leer_uso, previos=None):
    informe = {"fecha": ahora, "borrar": puede_borrar, "limpiar": [], "avisos": []}
    uso = leer()
    if not uso.fiable:
        informe["avisos"].append({"proyecto": "", "texto": "no se pudo saber qué está en uso: no se borran archivos"})
    legibles = []
    for raiz in raices:
        try:
            os.listdir(raiz)  # macOS puede negar esto aunque los permisos digan que sí
            legibles.append(raiz)
        except OSError:
            informe["avisos"].append({"proyecto": "", "texto": "%s: no se puede leer (¿disco desconectado o sin permiso?)" % raiz})
    permitidas = {os.path.realpath(os.path.expanduser(c)) for c in carpetas}
    sin_reglas = []
    for repo in encontrar(legibles):
        archivo = os.path.join(repo, "limpieza.json")
        if not os.path.isfile(archivo):
            sin_reglas.append(repo)
            continue
        try:
            r = Revision(repo, leer_reglas(archivo), permitidas, ahora, uso)
            r.todo()
        except ReglaInvalida as e:
            informe["avisos"].append({"proyecto": repo, "texto": "limpieza.json: %s" % e})
            continue
        except OSError as e:
            informe["avisos"].append({"proyecto": repo, "texto": "no se terminó de revisar: %s" % e})
            continue
        if puede_borrar:
            for cosa in r.limpiar:
                resultado = borrar(cosa, leer)
                cosa["hecho"] = resultado is True
                if resultado is not True:
                    cosa["error"] = resultado
        informe["limpiar"] += r.limpiar
        informe["avisos"] += r.avisos
    informe["sin_reglas"] = tamanos(sin_reglas, previos or {}, ahora)
    return informe


# --- Salida ------------------------------------------------------------------

def tamano(kb):
    if kb is None:
        return "sin medir"
    return "%.1f GB" % (kb / 1048576) if kb >= 1048576 else "%d MB" % (kb / 1024)


def total(informe):
    return sum(c["kb"] for c in informe["limpiar"] if c["hecho"] or not informe["borrar"])


def texto(informe):
    hecho = informe["borrar"]
    lineas = ["%s · %s %s" % (time.strftime("%Y-%m-%d %H:%M", time.localtime(informe["fecha"])),
                              "liberado" if hecho else "solo informa, no borró nada; liberaría",
                              tamano(total(informe)))]
    for c in informe["limpiar"]:
        estado = "borrado" if c["hecho"] else "no se borró: " + c["error"] if "error" in c else "borraría"
        punta = " (punta %s)" % c["punta"] if "punta" in c else ""
        lineas.append("  %s · %s · %s%s · %s · %s" % (estado, c["tipo"], c["ruta"], punta, tamano(c["kb"]), c["motivo"]))
    if informe["avisos"]:
        lineas.append("Avisos (no se toca nada de esto):")
        lineas += ["  %s%s" % (os.path.basename(a["proyecto"]) + ": " if a["proyecto"] else "", a["texto"])
                   for a in informe["avisos"]]
    if informe["sin_reglas"]:
        lineas.append("Proyectos sin limpieza.json (no se limpian):")
        lineas += ["  %s · %s" % (tamano(d["kb"]), r) for r, d in
                   sorted(informe["sin_reglas"].items(), key=lambda x: -(x[1]["kb"] or 0))]
    return "\n".join(lineas)


def principal():
    p = argparse.ArgumentParser(description="Limpieza por proyecto de disk-guard")
    p.add_argument("--borrar", action="store_true", help="borra; sin esto solo informa")
    p.add_argument("--informe", action="store_true", help="enseña el último informe y termina")
    a = p.parse_args()
    estado = os.environ.get("DISK_GUARD_ESTADO") or os.path.expanduser("~/.local/state/disk-guard/proyectos.json")
    try:
        with open(estado, encoding="utf-8") as f:
            anterior = json.load(f)
    except (OSError, ValueError):
        anterior = {}
    if a.informe:
        print(texto(anterior) if anterior else "Aún no hay informe. Corre: disk-guard --proyectos")
        return 0
    lista = lambda n: [os.path.expanduser(x) for x in os.environ.get(n, "").split(":") if x]
    informe = revisar(lista("DISK_GUARD_RAICES"), lista("DISK_GUARD_CARPETAS"), a.borrar, time.time(),
                      previos=anterior.get("sin_reglas"))
    informe["avisos"] += temporales_grandes()
    os.makedirs(os.path.dirname(estado), exist_ok=True)
    with open(estado + ".nuevo", "w", encoding="utf-8") as f:
        json.dump(informe, f, ensure_ascii=False, indent=1)
    os.replace(estado + ".nuevo", estado)
    print(texto(informe))
    return 0


if __name__ == "__main__":
    sys.exit(principal())
