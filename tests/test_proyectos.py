"""Pruebas de la limpieza por proyecto. Usan repositorios Git temporales de verdad."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import proyectos  # noqa: E402

DIA = 86400


def git(carpeta, *args):
    entorno = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                   GIT_AUTHOR_NAME="p", GIT_AUTHOR_EMAIL="p@example.com",
                   GIT_COMMITTER_NAME="p", GIT_COMMITTER_EMAIL="p@example.com")
    return subprocess.run(["git", "-C", str(carpeta), *args], env=entorno, check=True,
                          capture_output=True, text=True).stdout.strip()


class Uso:
    """Sustituye a lsof y docker: dice qué rutas están en uso."""

    def __init__(self, abiertos=(), carpetas=(), montajes=(), fiable=True):
        self.datos = proyectos.EnUso([str(a) for a in abiertos], [str(c) for c in carpetas],
                                     [str(m) for m in montajes], fiable)

    def __call__(self):
        return self.datos


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.raiz = self.tmp / "proyectos con espacio"
        self.repo = self.raiz / "app"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / ".gitignore").write_text(".next/\nresultados/\nnode_modules\n.env.local\ndatos/\n")
        (self.repo / "codigo.txt").write_text("hola")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "inicio")
        self.ahora = time.time() + 30 * DIA  # todo lo creado tiene 30 días

    def declarar(self, **reglas):
        (self.repo / "limpieza.json").write_text(json.dumps(reglas))
        git(self.repo, "add", "limpieza.json")
        git(self.repo, "commit", "-qm", "reglas")

    def crear(self, ruta, texto="x"):
        ruta = Path(ruta)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(texto)
        return ruta

    def revisar(self, borrar=True, uso=None, carpetas=(), ahora=None):
        return proyectos.revisar([str(self.raiz)], [str(c) for c in carpetas], borrar,
                                 ahora or self.ahora, uso or Uso())

    def rutas(self, informe):
        return [c["ruta"] for c in informe["limpiar"]]

    def avisos(self, informe):
        return "\n".join(a["texto"] for a in informe["avisos"])


class Regenerable(Base):
    def test_borra_lo_declarado_ignorado_y_viejo(self):
        self.declarar(regenerable=[{"ruta": ".next", "dias": 2}])
        self.crear(self.repo / ".next/a")
        self.assertEqual(self.rutas(self.revisar()), [str(self.repo / ".next")])
        self.assertFalse((self.repo / ".next").exists())
        self.assertTrue((self.repo / "codigo.txt").exists())

    def test_sin_permiso_de_borrar_solo_informa(self):
        self.declarar(regenerable=[{"ruta": ".next", "dias": 2}])
        self.crear(self.repo / ".next/a", "x" * 9000)
        informe = self.revisar(borrar=False)
        self.assertTrue((self.repo / ".next/a").exists())
        self.assertFalse(informe["limpiar"][0]["hecho"])
        self.assertGreaterEqual(informe["limpiar"][0]["kb"], 8)

    def test_conserva_lo_reciente(self):
        self.declarar(regenerable=[{"ruta": ".next", "dias": 2}])
        self.crear(self.repo / ".next/a")
        self.assertEqual(self.rutas(self.revisar(ahora=time.time() + DIA)), [])

    def test_nunca_borra_lo_que_git_guarda_ni_lo_no_ignorado(self):
        self.declarar(regenerable=[{"ruta": "codigo.txt", "dias": 1}, {"ruta": "nuevo", "dias": 1}])
        self.crear(self.repo / "nuevo/a")
        informe = self.revisar()
        self.assertTrue((self.repo / "codigo.txt").exists())
        self.assertTrue((self.repo / "nuevo/a").exists())
        self.assertIn("no la ignora Git", self.avisos(informe))

    def test_ignorado_pero_con_un_archivo_guardado_no_se_toca(self):
        self.crear(self.repo / "resultados/guardado")
        git(self.repo, "add", "-f", "resultados/guardado")
        git(self.repo, "commit", "-qm", "guardado")
        self.declarar(regenerable=[{"ruta": "resultados", "dias": 1}])
        self.revisar()
        self.assertTrue((self.repo / "resultados/guardado").exists())

    def test_no_sale_del_proyecto(self):
        fuera = self.crear(self.tmp / "fuera/a")
        for ruta in ("../../fuera", str(self.tmp / "fuera"), ".", "", ".git", ".GIT", ".env.local"):
            self.crear(self.repo / ".env.local")
            self.declarar(regenerable=[{"ruta": ruta, "dias": 1}], nota=ruta)
            (self.repo / "limpieza.json").write_text(
                json.dumps({"regenerable": [{"ruta": ruta, "dias": 1}]}))
            self.assertEqual(self.rutas(self.revisar()), [], ruta)
            self.assertTrue(fuera.exists())
            self.assertTrue((self.repo / ".env.local").exists())
            self.assertTrue((self.repo / ".git").exists())

    def test_no_sigue_enlaces(self):
        fuera = self.crear(self.tmp / "fuera/a")
        (self.repo / "node_modules").symlink_to(self.tmp / "fuera")
        self.declarar(regenerable=[{"ruta": "node_modules", "dias": 1}])
        self.assertEqual(self.rutas(self.revisar()), [])
        self.assertTrue(fuera.exists())

    def test_respeta_no_tocar_aunque_este_dentro(self):
        self.crear(self.repo / "resultados/entrega/a")
        self.declarar(regenerable=[{"ruta": "resultados", "dias": 1}], no_tocar=["resultados/entrega"])
        self.assertEqual(self.rutas(self.revisar()), [])

    def test_no_borra_si_hay_un_proceso_trabajando_en_el_proyecto(self):
        self.declarar(regenerable=[{"ruta": ".next", "dias": 1}])
        abierto = self.crear(self.repo / ".next/a")
        for uso in (Uso(abiertos=[abierto]), Uso(carpetas=[self.repo]), Uso(carpetas=[self.repo / "src"]),
                    Uso(montajes=[self.repo])):
            self.assertEqual(self.rutas(self.revisar(uso=uso)), [])
            self.assertTrue(abierto.exists())

    def test_si_no_puede_saber_que_esta_en_uso_no_borra(self):
        self.declarar(regenerable=[{"ruta": ".next", "dias": 1}])
        self.crear(self.repo / ".next/a")
        informe = self.revisar(uso=Uso(fiable=False))
        self.assertEqual(self.rutas(informe), [])
        self.assertTrue((self.repo / ".next/a").exists())

    def test_vuelve_a_mirar_el_uso_justo_antes_de_borrar(self):
        self.declarar(regenerable=[{"ruta": ".next", "dias": 1}])
        abierto = self.crear(self.repo / ".next/a")
        respuestas = [Uso()(), Uso(abiertos=[abierto])()]
        informe = self.revisar(uso=lambda: respuestas.pop(0) if len(respuestas) > 1 else respuestas[0])
        self.assertTrue(abierto.exists())
        self.assertFalse(informe["limpiar"][0]["hecho"])

    def test_no_borra_un_repositorio_anidado(self):
        self.crear(self.repo / "resultados/otro/.git/HEAD")
        self.declarar(regenerable=[{"ruta": "resultados", "dias": 1}])
        self.assertEqual(self.rutas(self.revisar()), [])


class Caduca(Base):
    def test_borra_lo_vencido_y_conserva_los_mas_nuevos(self):
        for n in range(4):
            a = self.crear(self.repo / ("resultados/r%d/a" % n))
            for r in (a, a.parent):
                os.utime(r, (time.time() - (10 - n) * DIA,) * 2)
        self.declarar(caduca=[{"carpeta": "resultados", "patron": "r*", "dias": 7, "conservar": 3}])
        self.assertEqual(self.rutas(self.revisar()), [str(self.repo / "resultados/r0")])

    def test_el_patron_deja_fuera_lo_demas(self):
        self.crear(self.repo / "resultados/abc12345/a")
        self.crear(self.repo / "resultados/informe.md")
        self.declarar(caduca=[{"carpeta": "resultados", "patron": "[0-9a-f]" * 8, "dias": 7}])
        self.revisar()
        self.assertFalse((self.repo / "resultados/abc12345").exists())
        self.assertTrue((self.repo / "resultados/informe.md").exists())

    def test_carpeta_externa_solo_si_el_usuario_la_permitio(self):
        externo = self.crear(self.tmp / "salidas/v1/a")
        self.declarar(caduca=[{"carpeta": str(self.tmp / "salidas"), "patron": "v*", "dias": 7}])
        informe = self.revisar()
        self.assertTrue(externo.exists())
        self.assertIn("no está permitida", self.avisos(informe))
        self.revisar(carpetas=[self.tmp / "salidas"])
        self.assertFalse(externo.exists())
        self.assertTrue((self.tmp / "salidas").exists())

    def test_no_toca_una_salida_en_uso(self):
        a = self.crear(self.repo / "resultados/r1/a")
        self.declarar(caduca=[{"carpeta": "resultados", "patron": "r*", "dias": 7}])
        self.assertEqual(self.rutas(self.revisar(uso=Uso(abiertos=[a]))), [])


class RamasYCarpetas(Base):
    def setUp(self):
        super().setUp()
        self.declarar(ramas={"dias": 7}, worktrees={"dias": 7}, regenerable=[{"ruta": ".next", "dias": 90}])

    def rama(self, nombre, fusionar):
        git(self.repo, "checkout", "-qb", nombre)
        self.crear(self.repo / (nombre + ".txt"))
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", nombre)
        git(self.repo, "checkout", "-q", "main")
        if fusionar:
            git(self.repo, "merge", "-q", "--no-ff", "-m", "une", nombre)

    def ramas(self):
        return git(self.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()

    def test_borra_la_fusionada_y_avisa_de_la_que_no(self):
        self.rama("lista", True)
        self.rama("pendiente", False)
        punta = git(self.repo, "rev-parse", "lista")
        informe = self.revisar()
        self.assertEqual(self.ramas(), ["main", "pendiente"])
        self.assertIn("pendiente", self.avisos(informe))
        self.assertIn(punta, json.dumps(informe["limpiar"]))

    def test_rama_fusionada_reciente_se_queda(self):
        self.rama("lista", True)
        self.revisar(ahora=time.time() + DIA)
        self.assertIn("lista", self.ramas())

    def test_fusionada_pero_sin_subir_se_queda(self):
        git(self.tmp, "init", "-q", "--bare", "-b", "main", "remoto.git")
        git(self.repo, "remote", "add", "origin", str(self.tmp / "remoto.git"))
        git(self.repo, "push", "-q", "origin", "main")
        self.rama("lista", True)
        self.revisar()
        self.assertIn("lista", self.ramas())
        git(self.repo, "push", "-q", "origin", "main")
        self.revisar()
        self.assertNotIn("lista", self.ramas())

    def test_rama_protegida_se_queda(self):
        self.rama("entrega", True)
        self.declarar(ramas={"dias": 7, "no_tocar": ["entre*"]})
        self.revisar()
        self.assertIn("entrega", self.ramas())

    def carpeta(self, nombre="wt"):
        ruta = self.tmp / nombre
        git(self.repo, "worktree", "add", "-q", "-b", nombre, str(ruta))
        return ruta

    def test_quita_la_carpeta_fusionada_y_limpia(self):
        ruta = self.carpeta()
        self.crear(ruta / ".next/a")
        self.revisar()
        self.assertFalse(ruta.exists())

    def test_conserva_carpetas_con_algo_pendiente(self):
        cambiada, privada, usada, cerrada = (self.carpeta(n) for n in ("w1", "w2", "w3", "w4"))
        self.crear(cambiada / "nuevo.txt")
        self.crear(privada / ".env.local")
        git(self.repo, "worktree", "lock", str(cerrada))
        informe = self.revisar(uso=Uso(carpetas=[usada]))
        for ruta in (cambiada, privada, usada, cerrada):
            self.assertTrue(ruta.exists(), ruta)
        self.assertIn(str(cambiada), self.avisos(informe))
        self.assertIn(str(privada), self.avisos(informe))

    def test_carpeta_sin_fusionar_se_queda(self):
        ruta = self.carpeta()
        self.crear(ruta / "b.txt")
        git(ruta, "add", ".")
        git(ruta, "commit", "-qm", "b")
        self.revisar()
        self.assertTrue(ruta.exists())

    def test_limpia_lo_regenerable_de_una_carpeta_sin_fusionar(self):
        ruta = self.carpeta()
        self.crear(ruta / "b.txt")
        git(ruta, "add", ".")
        git(ruta, "commit", "-qm", "b")
        self.crear(ruta / ".next/a")
        self.revisar(ahora=time.time() + 100 * DIA)
        self.assertTrue((ruta / "b.txt").exists())
        self.assertFalse((ruta / ".next").exists())

    def test_carpeta_protegida_no_se_toca_ni_por_dentro(self):
        ruta = self.carpeta("entrega")
        self.crear(ruta / ".next/a")
        self.declarar(worktrees={"dias": 7, "no_tocar": ["entre*"]}, regenerable=[{"ruta": ".next", "dias": 1}])
        self.revisar()
        self.assertTrue((ruta / ".next/a").exists())

    def test_revisar_no_cambia_el_indice(self):
        indice = self.repo / ".git/index"
        antes = indice.stat().st_mtime_ns
        os.utime(self.repo / "codigo.txt")
        self.revisar(borrar=False)
        self.assertEqual(indice.stat().st_mtime_ns, antes)


class Declaracion(Base):
    def test_sin_archivo_no_limpia_y_dice_cuanto_ocupa(self):
        self.crear(self.repo / ".next/a", "x" * 9000)
        informe = self.revisar()
        self.assertEqual(informe["limpiar"], [])
        self.assertTrue((self.repo / ".next/a").exists())
        self.assertGreater(informe["sin_reglas"][str(self.repo)]["kb"], 8)

    def test_archivo_mal_escrito_no_borra_nada(self):
        self.crear(self.repo / ".next/a")
        malos = ("{", "[]", '{"regenerables": []}', '{"regenerable": [{"ruta": ".next"}]}',
                 '{"regenerable": [{"ruta": ".next", "dias": 0}]}',
                 '{"regenerable": [{"ruta": ".next", "dias": true}]}',
                 '{"regenerable": [{"ruta": ".next", "dias": 1}], "no_tocar": "x"}')
        for texto in malos:
            (self.repo / "limpieza.json").write_text(texto)
            informe = self.revisar()
            self.assertTrue((self.repo / ".next/a").exists(), texto)
            self.assertIn("limpieza.json", self.avisos(informe), texto)

    def test_encuentra_proyectos_un_nivel_mas_abajo(self):
        nieto = self.raiz / "grupo/otro"
        nieto.mkdir(parents=True)
        git(nieto, "init", "-q")
        self.assertIn(str(nieto), proyectos.encontrar([str(self.raiz)]))

    def test_raiz_que_no_esta_montada_se_avisa(self):
        informe = proyectos.revisar([str(self.tmp / "no-hay")], [], True, self.ahora, Uso())
        self.assertIn("no-hay", self.avisos(informe))


    def test_raiz_sin_permiso_de_lectura_se_avisa(self):
        self.raiz.chmod(0o000)
        self.addCleanup(self.raiz.chmod, 0o755)
        self.assertIn("no se puede leer", self.avisos(self.revisar()))


class UsoReal(Base):
    def test_ve_un_proceso_que_trabaja_en_la_carpeta(self):
        proceso = subprocess.Popen(["sleep", "30"], cwd=self.repo)
        self.addCleanup(proceso.wait)
        self.addCleanup(proceso.terminate)
        uso = proyectos.leer_uso()
        self.assertTrue(uso.fiable)
        self.assertTrue(uso.toca(str(self.repo)))
        self.assertFalse(uso.toca(str(self.tmp / "otra")))


if __name__ == "__main__":
    unittest.main()
