"""Comprobaciones rápidas: python -m unittest discover -s V2 -v"""
import os
import sys
import json
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
import xml.etree.ElementTree as ET
from unittest import mock

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comicscrapper as cs


class AnalisisNombres(unittest.TestCase):
    def test_numero_issue(self):
        casos = {
            "Batman Vol 1 #001 (2011).cbz": "001",
            "Serie 12 de 50.cbz": "12",
            "Batman Annual 2019 #1.cbz": "1",
            "Batman Annual #1 (2019).cbz": "1",
            "Annual 2019.cbz": "1",
            "2000 AD 12.cbz": "12",
        }
        for nombre, esperado in casos.items():
            self.assertEqual(cs.extraer_numero_issue_del_nombre(nombre), esperado, nombre)

    def test_leetspeak_no_toca_numeros_reales(self):
        self.assertEqual(cs.decodificar_leetspeak("2000 AD"), "2000 AD")
        self.assertEqual(cs.decodificar_leetspeak("Star Wars 3PO"), "Star Wars 3PO")
        self.assertEqual(cs.decodificar_leetspeak("B4tm4n"), "Batman")

    def test_numero_api_coincide_ignora_ceros(self):
        self.assertTrue(cs.numero_api_coincide("1", "001"))
        self.assertTrue(cs.numero_api_coincide("133", None))
        self.assertFalse(cs.numero_api_coincide("133", "010"))

    def test_ocr_tiene_timeout(self):
        with mock.patch.object(cs, 'OCR_DISPONIBLE', True), \
             mock.patch.object(cs, 'Image', create=True), \
             mock.patch.object(cs, 'pytesseract', create=True) as pyt:
            pyt.image_to_string.return_value = 'hola'
            resultado = cs.extraer_texto_portada_ocr('/tmp/caratula.jpg')
        self.assertEqual(resultado, 'hola')
        self.assertEqual(pyt.image_to_string.call_args.kwargs.get('timeout'), 15)

    def test_patrones_cache_id_no_tocan_ids_que_contienen_el_numero(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE api_cache (url TEXT)")
        urls = ["https://x/api/issue/4000-12345/", "https://x/api/volume/4050-9123/",
                "https://x/api/issue/4000-123/", "https://metron/api/issue/?series_id=123&offset=0"]
        conn.executemany("INSERT INTO api_cache VALUES (?)", [(u,) for u in urls])
        for patron in cs.patrones_cache_id("123"):
            conn.execute("DELETE FROM api_cache WHERE url LIKE ?", (patron,))
        quedan = [r[0] for r in conn.execute("SELECT url FROM api_cache")]
        self.assertEqual(quedan, urls[:2])
        conn.close()


class Emparejamiento(unittest.TestCase):
    def _candidatos(self):
        return [
            {"id": 160294, "name": "Absolute Batman", "start_year": "2024",
             "count_of_issues": 25, "publisher": {"name": "DC Comics"}},
            {"id": 167340, "name": "Absolute Batman", "start_year": "2025",
             "count_of_issues": 2, "publisher": {"name": "DC Comics"}},
        ]

    def test_varios_volumenes_iguales_no_son_alta(self):
        res = cs.procesar_candidatos(self._candidatos(), "Absolute Batman", None, 1, "2024", "cv")
        self.assertEqual(res[2], "dudosa")

    def test_issue_de_muestra_desempata(self):
        with mock.patch.object(cs, "issue_existe_en_candidato",
                               side_effect=lambda cid, num, origen: str(cid) == "160294"):
            res = cs.procesar_candidatos(self._candidatos(), "Absolute Batman", None, 1,
                                         "2024", "cv", numero_issue_muestra="25")
        self.assertEqual((res[0], res[2], res[4]), ("160294", "alta", "issue_verificado"))

    def test_paginacion_metron(self):
        p1 = "https://metron.cloud/api/issue/?series_id=1"
        p2 = p1 + "&page=2"
        def api(url, *a, **k):
            if "/series/1/" in url:
                return {"name": "Serie", "issue_count": 2, "publisher": None}
            if url == p1:
                return {"next": p2, "results": [{"number": "1", "id": 11}]}
            return {"next": None, "results": [{"number": "2", "id": 12}]}
        with mock.patch.object(cs, "peticion_api_metron", side_effect=api):
            mapa, _, _, _, pub, _ = cs.obtener_datos_volumen_metron(1)
        self.assertEqual(mapa, {"1": 11, "2": 12})
        self.assertIsNone(pub)

    def test_paginacion_comicvine(self):
        def api(url, *a, **k):
            if "/api/volume/" in url:
                return {"results": {"name": "Serie", "count_of_issues": 150,
                                    "publisher": {"name": "DC"},
                                    "site_detail_url": "https://comicvine.gamespot.com/serie/4050-42/"}}
            if "/api/issues/" in url:
                offset = int(url.split("offset=")[1].split("&")[0])
                pagina = [{"issue_number": str(n), "id": 1000 + n, "name": "", "site_detail_url": ""}
                          for n in range(offset + 1, min(offset + 100, 150) + 1)]
                return {"results": pagina, "number_of_total_results": 150}
            return None

        with mock.patch.object(cs, "peticion_api_segura", side_effect=api):
            mapa, _, _, info, pub, tot = cs.obtener_datos_volumen(42)

        self.assertEqual(len(mapa), 150)
        self.assertEqual(mapa["150"], 1150)
        self.assertEqual(info["name"], "Serie")
        self.assertEqual(pub, "DC")


class Metadatos(unittest.TestCase):
    def _escribir(self, ruta, info, creditos=None):
        with zipfile.ZipFile(ruta, "w") as z:
            z.writestr("pagina.jpg", b"x")
            z.writestr("ComicInfo.xml",
                       "<ComicInfo><Publisher>DC</Publisher><Writer>Autor viejo</Writer>"
                       "<AgeRating>Mature 17+</AgeRating></ComicInfo>")
        if creditos is not None:
            info["person_credits"] = creditos
        with mock.patch.object(cs, "traducir_texto", side_effect=lambda t: t):
            ok, _, _ = cs.inyectar_metadatos_oficiales(ruta, info, "Serie", "1", "5",
                                                        None, 0, False, False)
        self.assertTrue(ok)
        with zipfile.ZipFile(ruta) as z:
            return {e.tag: e.text for e in ET.fromstring(z.read("ComicInfo.xml"))}

    def test_no_inventa_editorial_ni_edad(self):
        with tempfile.TemporaryDirectory() as tmp:
            valores = self._escribir(os.path.join(tmp, "a.cbz"),
                                     {"issue_number": "5", "name": "Historia"})
        self.assertEqual(valores["Publisher"], "DC")
        self.assertEqual(valores["AgeRating"], "Mature 17+")
        self.assertEqual(valores["Writer"], "Autor viejo")

    def test_creditos_oficiales_sustituyen_viejos(self):
        with tempfile.TemporaryDirectory() as tmp:
            valores = self._escribir(os.path.join(tmp, "a.cbz"),
                                     {"issue_number": "5", "name": "Historia"},
                                     [{"name": "Guionista nuevo", "role": "writer"}])
        self.assertEqual(valores["Writer"], "Guionista nuevo")

    def test_no_reescribe_si_el_xml_ya_esta_igual(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, 'a.cbz')
            with zipfile.ZipFile(ruta, "w") as z:
                z.writestr("pagina.jpg", b"x")
                z.writestr("ComicInfo.xml", "<ComicInfo/>")
            info = {"issue_number": "5", "name": "Historia"}
            conf = {"caratulas": {"guardar_como": "cbz_interno"}}
            with mock.patch.object(cs, "CONFIG_GENERAL", conf), \
                 mock.patch.object(cs, "traducir_texto", side_effect=lambda t: t):
                cs.inyectar_metadatos_oficiales(ruta, info, "Serie", "1", "5", None, 0, False, False)
                os.utime(ruta, (1000, 1000))
                ok, _, _ = cs.inyectar_metadatos_oficiales(
                    ruta, info, "Serie", "1", "5", None, 0, False, False)
            self.assertTrue(ok)
            self.assertEqual(os.path.getmtime(ruta), 1000)

    def test_caratula_ilegible_no_impide_escribir_el_xml(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, "a.cbz")
            with zipfile.ZipFile(ruta, "w") as z:
                z.writestr("pagina.jpg", b"x")
            caratula = tempfile.mkdtemp(suffix=".jpg")  # existe, pero open() falla
            conf = {"caratulas": {"guardar_como": "cbz_interno"}}
            with mock.patch.object(cs, "CONFIG_GENERAL", conf), \
                 mock.patch.object(cs, "traducir_texto", side_effect=lambda t: t):
                ok, _, _ = cs.inyectar_metadatos_oficiales(
                    ruta, {"issue_number": "1", "name": "Historia"}, "Serie", "1", "1",
                    None, 0, False, False, caratula)
            self.assertTrue(ok)
            with zipfile.ZipFile(ruta) as z:
                self.assertIn("ComicInfo.xml", z.namelist())
            os.rmdir(caratula)

    def test_no_reemplaza_el_cbz_si_el_temporal_sale_corrupto(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, "a.cbz")
            with zipfile.ZipFile(ruta, "w") as z:
                z.writestr("pagina.jpg", b"x")
            with open(ruta, "rb") as f:
                antes = f.read()
            real_testzip = zipfile.ZipFile.testzip

            def testzip_roto(self):
                if self.filename.endswith(".tmp_xml"):
                    return "pagina.jpg"
                return real_testzip(self)

            with mock.patch.object(zipfile.ZipFile, "testzip", testzip_roto), \
                 mock.patch.object(cs, "traducir_texto", side_effect=lambda t: t):
                ok, _, _ = cs.inyectar_metadatos_oficiales(
                    ruta, {"issue_number": "1", "name": "Historia"}, "Serie", "1", "1",
                    None, 0, False, False)
            self.assertFalse(ok)
            with open(ruta, "rb") as f:
                self.assertEqual(f.read(), antes)
            self.assertFalse(os.path.exists(ruta + ".tmp_xml"))


class Kavita(unittest.TestCase):
    def test_subcarpeta_y_etiquetas_de_evento(self):
        with tempfile.TemporaryDirectory() as tmp:
            cbr = os.path.join(tmp, "ejemplo.cbr")
            with open(cbr, "wb") as f:
                f.write(b"rar falso")
            contenido = {"pagina.jpg": b"pagina",
                         "2. Galeria de Portadas Variante/portada.png": b"portada"}
            def unrar_falso(args, *a, **k):
                args = list(args)
                if args and args[0] == "unrar" and len(args) > 2 and args[1] == "e":
                    dest = args[-1].rstrip("/\\")
                    for rel, datos in contenido.items():
                        p = os.path.join(dest, rel)
                        os.makedirs(os.path.dirname(p), exist_ok=True)
                        with open(p, "wb") as f:
                            f.write(datos)
                    return mock.Mock(returncode=0, stdout="", stderr="")
                return mock.Mock(returncode=1, stdout="", stderr="")
            with mock.patch.object(cs.subprocess, "run", side_effect=unrar_falso):
                cbz = cs.convertir_real_cbr_a_cbz(cbr)
            self.assertTrue(cbz.endswith(".cbz"))

            info = {"issue_number": "1", "name": "Historia",
                    "story_arc_credits": [{"name": "Absoluta"}, {"name": "Crossover"}]}
            with mock.patch.object(cs, "traducir_texto", side_effect=lambda t: t):
                ok, _, _ = cs.inyectar_metadatos_oficiales(cbz, info, "Serie", "1", "1",
                                                            None, 0, False, False)
            self.assertTrue(ok)
            with zipfile.ZipFile(cbz) as z:
                nombres = z.namelist()
                xml = {e.tag: e.text for e in ET.fromstring(z.read("ComicInfo.xml"))}
            self.assertIn("2. Galeria de Portadas Variante/portada.png", nombres)
            self.assertEqual(xml["StoryArc"], "Absoluta")
            self.assertEqual(xml["AlternativeSeries"], "Absoluta")
            self.assertEqual(xml["SeriesGroup"], "Absoluta, Crossover")
            self.assertNotIn("AlternateSeries", xml)


class MetronReal(unittest.TestCase):
    """Formas reales de la API de Metron (comprobadas en pi4 el 2026-12-18)."""
    SERIE = {"id": 8477, "series": "Absolute Batman (2024)", "year_began": 2024,
             "volume": 1, "issue_count": 27, "publisher": {"id": 2, "name": "DC Comics"},
             "cv_id": 160294}
    ISSUE = {"id": 127884, "number": "1", "name": ["The Zoo, Part One"], "title": "",
             "cover_date": "2024-12-01", "desc": "BATMAN LEGEND SCOTT SNYDER",
             "resource_url": "https://metron.cloud/issue/absolute-batman-2024-1/",
             "image": "https://static.metron.cloud/x.jpg",
             "rating": {"id": 3, "name": "Teen"},
             "series": {"id": 8477, "name": "Absolute Batman", "volume": 1},
             "credits": [{"creator": "Scott Snyder", "role": [{"id": 1, "name": "Writer"}]},
                         {"creator": "Nick Dragotta", "role": [{"id": 2, "name": "Artist"}]}],
             "characters": [{"name": "Batman"}], "arcs": []}

    def test_nombre_de_serie_esta_en_series(self):
        self.assertEqual(cs.nombre_candidato(self.SERIE, "mt"), "Absolute Batman (2024)")
        res = cs.procesar_candidatos([self.SERIE], "Absolute Batman", None, 1, "2024", "mt")
        self.assertEqual((res[0], res[1], res[2]), ("8477", "Absolute Batman (2024)", "alta"))

    def test_ficha_de_issue_real(self):
        with mock.patch.object(cs, "peticion_api_metron", return_value=self.ISSUE):
            info = cs.consultar_metron_issue(127884)
        self.assertEqual(info["name"], "The Zoo, Part One")
        self.assertEqual(info["site_detail_url"], "https://metron.cloud/issue/absolute-batman-2024-1/")
        self.assertEqual(info["rated"], "Teen")
        self.assertEqual(info["volume"], {"name": "Absolute Batman", "id": 8477})
        self.assertTrue(any(p["name"] == "Scott Snyder" and "writer" in p["role"].lower()
                            for p in info["person_credits"]))

    def test_inyeccion_con_respuesta_real(self):
        with mock.patch.object(cs, "peticion_api_metron", return_value=self.ISSUE):
            info = cs.consultar_metron_issue(127884)
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, "a.cbz")
            with zipfile.ZipFile(ruta, "w") as z:
                z.writestr("pagina.jpg", b"x")
            with mock.patch.object(cs, "traducir_texto", side_effect=lambda t: t):
                ok, _, _ = cs.inyectar_metadatos_oficiales(ruta, info, "Absolute Batman", "1",
                                                            "1", "DC Comics", 27, False, False)
            self.assertTrue(ok)
            with zipfile.ZipFile(ruta) as z:
                xml = {e.tag: e.text for e in ET.fromstring(z.read("ComicInfo.xml"))}
        self.assertEqual(xml["Title"], "The Zoo, Part One")
        self.assertEqual(xml["Writer"], "Scott Snyder")
        self.assertEqual(xml["AgeRating"], "Teen")

    def test_volumen_con_issues_reales(self):
        def api(url, *a, **k):
            if "/series/8477/" in url:
                return {"name": "Absolute Batman", "issue_count": 27,
                        "publisher": {"name": "DC Comics"}}
            return {"next": None, "results": [
                {"id": 127884, "number": "1", "issue": "Absolute Batman (2024) #1",
                 "series": {"id": 8477, "name": "Absolute Batman"}}]}
        with mock.patch.object(cs, "peticion_api_metron", side_effect=api):
            mapa, _, _, info, pub, tot = cs.obtener_datos_volumen_metron(8477)
        self.assertEqual(mapa, {"1": 127884})
        self.assertEqual((info["name"], pub, tot), ("Absolute Batman", "DC Comics", 27))


class ContrasenasRar(unittest.TestCase):
    def _fake_unrar(self, correcta, intentos):
        def falso(args, *a, **k):
            args = list(args)
            intentos.append(args)
            if not args or args[0] not in ("unrar", "unzip"):
                return mock.Mock(returncode=1, stdout="", stderr="")
            if correcta and any(x == f"-p{correcta}" for x in args):
                dest = args[-1].rstrip("/\\")
                with open(os.path.join(dest, "pagina.jpg"), "wb") as f:
                    f.write(b"x")
                return mock.Mock(returncode=0, stdout="", stderr="")
            return mock.Mock(returncode=1, stdout="", stderr="")
        return falso

    def test_prueba_lista_hasta_abrir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cbr = os.path.join(tmp, "protegido.cbr")
            with open(cbr, "wb") as f:
                f.write(b"rar falso")
            intentos = []
            with mock.patch.object(cs.subprocess, "run", side_effect=self._fake_unrar("SECRETA", intentos)), \
                 mock.patch.object(cs, "CONFIG_GENERAL", {"claves_rar": ["", "MALA", "SECRETA"]}):
                cbz = cs.convertir_real_cbr_a_cbz(cbr)
            self.assertTrue(cbz.endswith(".cbz"))
            with zipfile.ZipFile(cbz) as z:
                self.assertIn("pagina.jpg", z.namelist())
            self.assertTrue(any("-pSECRETA" in a for a in intentos))
            self.assertFalse(any(x == "-p" for a in intentos for x in a))

    def test_sin_claves_no_cuelga_y_deja_intacto(self):
        with tempfile.TemporaryDirectory() as tmp:
            cbr = os.path.join(tmp, "protegido.cbr")
            with open(cbr, "wb") as f:
                f.write(b"rar falso")
            intentos = []
            with mock.patch.object(cs.subprocess, "run", side_effect=self._fake_unrar(None, intentos)), \
                 mock.patch.object(cs, "CONFIG_GENERAL", {}):
                resultado = cs.convertir_real_cbr_a_cbz(cbr)
            self.assertEqual(resultado, cbr)
            self.assertTrue(os.path.exists(cbr))
            self.assertFalse(any(any(x.startswith("-p") for x in a) for a in intentos))


class EnlacesEIDs(unittest.TestCase):
    def test_web_incluye_url_de_issue_y_de_coleccion(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, "a.cbz")
            with zipfile.ZipFile(ruta, "w") as z:
                z.writestr("pagina.jpg", b"x")
            info = {"issue_number": "1", "name": "Historia",
                    "site_detail_url": "https://comicvine.gamespot.com/x/4000-817716/"}
            with mock.patch.object(cs, "traducir_texto", side_effect=lambda t: t):
                ok, _, _ = cs.inyectar_metadatos_oficiales(
                    ruta, info, "Serie", "1", "1", None, 0, False, False,
                    url_serie="https://comicvine.gamespot.com/absolute-batman/4050-160294/")
            self.assertTrue(ok)
            with zipfile.ZipFile(ruta) as z:
                xml = {e.tag: e.text for e in ET.fromstring(z.read("ComicInfo.xml"))}
        self.assertEqual(xml["Web"],
                         "https://comicvine.gamespot.com/absolute-batman/4050-160294/, "
                         "https://comicvine.gamespot.com/x/4000-817716/")

    def test_url_de_coleccion_viene_del_volumen(self):
        with mock.patch.object(cs, "peticion_api_segura", return_value={"results": {
                "name": "Absolute Batman", "count_of_issues": 27,
                "publisher": {"name": "DC Comics"},
                "site_detail_url": "https://comicvine.gamespot.com/absolute-batman/4050-160294/",
                "issues": []}}):
            _, _, _, info, _, _ = cs.obtener_datos_volumen(160294)
        self.assertEqual(info["site_detail_url"],
                         "https://comicvine.gamespot.com/absolute-batman/4050-160294/")


class ZipY7z(unittest.TestCase):
    def test_desempaquetar_zip_coloca_por_serie_y_volumen(self):
        with tempfile.TemporaryDirectory() as tmp:
            bib = os.path.join(tmp, "comics")
            os.makedirs(bib)
            zp = os.path.join(tmp, "entrada.zip")
            with zipfile.ZipFile(zp, "w") as z:
                for n in range(1, 4):
                    z.writestr(f"V0l 3 CBRc0m1cs/Taskmaster Vol.3 #{n:02d}.cbr", b"x")
            raiz = cs.desempaquetar_zip(zp, bib)
            self.assertEqual(raiz, os.path.join(bib, "Taskmaster"))
            self.assertEqual(len(os.listdir(os.path.join(bib, "Taskmaster", "Vol 3"))), 3)

    def test_rar_con_extension_cbz_no_se_borra(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, 'Serie #002.cbz')
            with open(ruta, 'wb') as f:
                f.write(b'Rar!\x1a\x07\x01\x00')

            def falso_unrar(cmd, *a, **k):
                with open(os.path.join(cmd[-1], 'pagina.jpg'), 'wb') as f:
                    f.write(b'x')
                return mock.Mock(returncode=0)

            with mock.patch.object(cs.subprocess, 'run', side_effect=falso_unrar), \
                 mock.patch.object(cs, 'CONFIG_GENERAL', {'claves_rar': []}):
                resultado = cs.convertir_real_cbr_a_cbz(ruta)

            self.assertEqual(resultado, ruta)
            with zipfile.ZipFile(ruta) as z:
                self.assertIn('pagina.jpg', z.namelist())

    def test_7z_prueba_contrasenas_de_la_lista(self):
        with tempfile.TemporaryDirectory() as tmp:
            cbr = os.path.join(tmp, "ejemplo.cbr")
            with open(cbr, "wb") as f: f.write(b"x")
            bin7z = os.path.join(tmp, "7zz")
            with open(bin7z, "wb") as f: f.write(b"x")
            def falso(args, *a, **k):
                args = list(args)
                if not args or args[0] not in ("unrar", "unzip", bin7z):
                    return mock.Mock(returncode=1, stdout="", stderr="")
                if args[0] == bin7z and any(x == "-pCBRcomics" for x in args):
                    dest = [x[2:] for x in args if x.startswith("-o")][0]
                    with open(os.path.join(dest, "pagina.jpg"), "wb") as f: f.write(b"x")
                    return mock.Mock(returncode=0, stdout="", stderr="")
                return mock.Mock(returncode=1, stdout="", stderr="")
            with mock.patch.object(cs.shutil, "which", side_effect=lambda n: bin7z if n == "7zz" else None), \
                 mock.patch.object(cs.subprocess, "run", side_effect=falso), \
                 mock.patch.object(cs, "CONFIG_GENERAL", {"claves_rar": ["MALA", "CBRcomics"]}):
                cbz = cs.convertir_real_cbr_a_cbz(cbr)
            self.assertTrue(cbz.endswith(".cbz"))
            with zipfile.ZipFile(cbz) as z:
                self.assertIn("pagina.jpg", z.namelist())


class FlujoDesatendido(unittest.TestCase):
    def _config(self, tmp, bib):
        with open(os.path.join(tmp, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"api_keys": {"comicvine": "", "metron": ""}, "rutas_comics": [bib],
                       "borrar_basura": False, "forzar_copia_seguridad": False,
                       "claves_rar": [], "caratulas": {"descargar_caratulas_hq": False},
                       "rendimiento": {"modo_escaneo_multiple": False}}, f, indent=4)

    def test_duplicado_por_serie_y_numero(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = os.path.join(tmp, "Serie #01 (2020).cbz")
            entrante = os.path.join(tmp, "Serie 1.cbr")
            for p, num in ((original, "1"), (entrante, "1")):
                with zipfile.ZipFile(p, "w") as z:
                    z.writestr("ComicInfo.xml", f"<ComicInfo><Series>Serie</Series><Number>{num}</Number></ComicInfo>")
            self.assertEqual(cs.ya_existe_issue(tmp, entrante, "Serie", "01"),
                             os.path.basename(original))
            self.assertIsNone(cs.ya_existe_issue(tmp, original, "Serie", "1"))

    def test_listar_duplicados_cbz_y_cbr(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "comics")
            carp = os.path.join(base, "Serie", "Vol 1")
            os.makedirs(carp)
            cbz = os.path.join(carp, "Serie Vol 1 #001.cbz")
            cbr = os.path.join(carp, "Serie #01.cbr")
            with zipfile.ZipFile(cbz, "w") as z:
                z.writestr("ComicInfo.xml", "<ComicInfo><Series>Serie</Series><Number>1</Number></ComicInfo>")
            with open(cbr, "wb") as f: f.write(b"x")
            grupos = cs.listar_duplicados(base)
            self.assertEqual(len(grupos), 1)
            self.assertEqual(sorted(os.path.basename(p) for p in next(iter(grupos.values()))),
                             ["Serie #01.cbr", "Serie Vol 1 #001.cbz"])

    def test_comando_duplicados_borra_el_seleccionado(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "comics")
            carp = os.path.join(base, "Serie")
            os.makedirs(carp)
            a = os.path.join(carp, "Serie #01.cbz")
            b = os.path.join(carp, "Serie 1.cbz")
            for p in (a, b):
                with zipfile.ZipFile(p, "w") as z:
                    z.writestr("ComicInfo.xml", "<ComicInfo><Series>Serie</Series><Number>1</Number></ComicInfo>")
            with mock.patch("builtins.input", return_value="2"):
                cs.comando_duplicados({"rutas_comics": [base]})
            self.assertTrue(os.path.exists(a))
            self.assertFalse(os.path.exists(b))

    def test_start_sin_terminal_no_pregunta(self):
        with tempfile.TemporaryDirectory() as tmp:
            bib = os.path.join(tmp, "comics")
            os.makedirs(bib)
            script = os.path.join(os.path.dirname(cs.__file__), "comicscrapper.py")
            self._config(tmp, bib)
            r = subprocess.run([sys.executable, script, "start", "--no-input"], cwd=tmp,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            self.assertIn("Sin terminal", r.stdout)
            self.assertNotIn("Traceback", r.stderr)

    def test_archivo_suelto_como_argumento_no_revienta(self):
        with tempfile.TemporaryDirectory() as tmp:
            bib = os.path.join(tmp, "comics")
            os.makedirs(bib)
            suelto = os.path.join(tmp, "Serie #01.cbr")
            with open(suelto, "wb") as f: f.write(b"x")
            script = os.path.join(os.path.dirname(cs.__file__), "comicscrapper.py")
            self._config(tmp, bib)
            r = subprocess.run([sys.executable, script, "start", suelto], cwd=tmp,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            self.assertIn("archivo suelto", r.stdout)


class Traduccion(unittest.TestCase):
    def test_motor_solo_procesa_la_carpeta_dada(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "comics")
            c1 = os.path.join(base, "Serie A")
            c2 = os.path.join(base, "Serie B")
            os.makedirs(c1)
            os.makedirs(c2)
            for carpeta, nombre in ((c1, "A #1.cbz"), (c2, "B #1.cbz")):
                with zipfile.ZipFile(os.path.join(carpeta, nombre), "w") as z:
                    z.writestr("pagina.jpg", b"x")
            vistos = []
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.execute("CREATE TABLE archivos (ruta_relativa TEXT PRIMARY KEY, cv_id TEXT, mtime REAL)")
            conn.execute("""CREATE TABLE series (ruta_carpeta TEXT PRIMARY KEY, cv_id TEXT, mt_id TEXT,
                            nombre_oficial TEXT, metodo TEXT, fecha_asignacion REAL,
                            total_intentos INTEGER DEFAULT 0, total_fallos INTEGER DEFAULT 0,
                            sospechosa INTEGER DEFAULT 0, pendiente_confirmar INTEGER DEFAULT 0)""")
            with mock.patch.multiple(
                cs, DB_CONN=conn, CONFIG_GENERAL={"rendimiento": {}, "caratulas": {}},
                iniciar_db=lambda *a: None,
                obtener_ids_carpeta=lambda *a: (None, None),
                asignar_id_a_carpeta_si_falta=lambda *a: (None, None),
                procesar_un_archivo=lambda *a, **k: vistos.append(a[1])
            ):
                cs.ejecutar_motor_procesamiento(base, [c2])
            self.assertEqual(vistos, ["B #1.cbz"])
            conn.close()


    class Resp:
        def __init__(self, cuerpo): self.cuerpo = cuerpo
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return self.cuerpo.encode("utf-8")

    def test_resumen_html_se_limpia(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, "a.cbz")
            with zipfile.ZipFile(ruta, "w") as z:
                z.writestr("pagina.jpg", b"x")
            info = {"issue_number": "1", "name": "Historia",
                    "description": "<p>TASKMASTER HAS MURDERED MARIA HILL!<br>Or at least &amp; more.</p>"
                                   "<p>List of covers and their creators:CoverName</p>"}
            with mock.patch.object(cs, "traducir_texto", side_effect=lambda t: t):
                ok, _, _ = cs.inyectar_metadatos_oficiales(ruta, info, "Serie", "1", "1",
                                                            None, 0, False, False)
            self.assertTrue(ok)
            with zipfile.ZipFile(ruta) as z:
                xml = {e.tag: e.text for e in ET.fromstring(z.read("ComicInfo.xml"))}
        self.assertEqual(xml["Summary"], "TASKMASTER HAS MURDERED MARIA HILL! Or at least & more.")

    def test_traductor_principal(self):
        with mock.patch.object(cs, "urlopen", return_value=self.Resp(json.dumps(["¡HOLA!"]))):
            self.assertEqual(cs.traducir_texto("HELLO!"), "¡HOLA!")

    def test_traductor_plan_b_por_trozos(self):
        llamadas = []
        def falso(req, timeout=None):
            llamadas.append(req.full_url)
            if "clients5.google" in req.full_url: raise OSError("429")
            return self.Resp(json.dumps({"responseData": {"translatedText": "¡HOLA!"}}))
        with mock.patch.object(cs, "urlopen", side_effect=falso):
            salida = cs.traducir_texto("Frase uno. " * 60)
        self.assertTrue(salida.startswith("¡HOLA!"))
        self.assertGreater(len([u for u in llamadas if "mymemory" in u]), 1)


class SinConfirmacion(unittest.TestCase):
    def test_issue_huerfano_deja_el_archivo_intacto(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "comics")
            carp = os.path.join(base, "Absolute Batman")
            os.makedirs(carp)
            ruta = os.path.join(carp, "Absolute Batman #25.cbz")
            with zipfile.ZipFile(ruta, "w") as z:
                z.writestr("pagina.jpg", b"x")
            with open(ruta, "rb") as f:
                antes = f.read()

            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.execute("CREATE TABLE archivos (ruta_relativa TEXT PRIMARY KEY, cv_id TEXT, mtime REAL)")
            conn.execute("""CREATE TABLE series (ruta_carpeta TEXT PRIMARY KEY, cv_id TEXT, mt_id TEXT,
                            nombre_oficial TEXT, metodo TEXT, fecha_asignacion REAL,
                            total_intentos INTEGER DEFAULT 0, total_fallos INTEGER DEFAULT 0,
                            sospechosa INTEGER DEFAULT 0, pendiente_confirmar INTEGER DEFAULT 0)""")
            conn.execute("INSERT INTO series (ruta_carpeta, cv_id, nombre_oficial) VALUES (?, ?, ?)",
                         ("Absolute Batman", "4321", "Absolute Batman"))
            conn.commit()
            vol = {"name": "Absolute Batman", "count_of_issues": 25,
                   "publisher": {"name": "DC Comics"}, "issues": [{"issue_number": "1", "id": 9001}]}
            def api(url, *a, **k):
                if "/api/volume/" in url:
                    return {"results": vol}
                return None

            with mock.patch.multiple(cs, DB_CONN=conn, COMICVINE_API_KEY="FAKE", METRON_TOKEN="",
                                     CONFIG_GENERAL={"rendimiento": {}, "caratulas": {}},
                                     peticion_api_segura=api):
                res = cs.procesar_un_archivo(carp, "Absolute Batman #25.cbz", base,
                                             ["Absolute Batman #25.cbz"], "4321", None, False)
            self.assertIsNone(res)
            with open(ruta, "rb") as f:
                self.assertEqual(f.read(), antes)
            self.assertEqual(sorted(f for f in os.listdir(carp) if not f.startswith(".")),
                             ["Absolute Batman #25.cbz"])
            conn.close()

    def test_numero_distinto_no_renombra_ni_toca_el_archivo(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "comics")
            carp = os.path.join(base, "Trials of X")
            os.makedirs(carp)
            nombre = "Trials of X #010.cbz"
            ruta = os.path.join(carp, nombre)
            with zipfile.ZipFile(ruta, "w") as z:
                z.writestr("pagina.jpg", b"x")
            with open(ruta, "rb") as f:
                antes = f.read()

            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.execute("CREATE TABLE archivos (ruta_relativa TEXT PRIMARY KEY, cv_id TEXT, mtime REAL)")
            conn.execute("""CREATE TABLE series (ruta_carpeta TEXT PRIMARY KEY, cv_id TEXT, mt_id TEXT,
                            nombre_oficial TEXT, metodo TEXT, fecha_asignacion REAL,
                            total_intentos INTEGER DEFAULT 0, total_fallos INTEGER DEFAULT 0,
                            sospechosa INTEGER DEFAULT 0, pendiente_confirmar INTEGER DEFAULT 0)""")
            conn.execute("INSERT INTO archivos (ruta_relativa, cv_id, mtime) VALUES (?, ?, ?)",
                         (os.path.join("Trials of X", nombre), "13106", 0))
            conn.commit()
            issue = {"issue_number": "133", "volume": {"id": 99, "name": "The Trials of Shazam!"},
                     "name": "Fantastic Four"}
            with mock.patch.multiple(cs, DB_CONN=conn, COMICVINE_API_KEY="FAKE", METRON_TOKEN="",
                                     CONFIG_GENERAL={"rendimiento": {}, "caratulas": {}},
                                     consultar_comic_vine_issue=lambda i: issue):
                res = cs.procesar_un_archivo(carp, nombre, base, [nombre], None, None, False)

            self.assertIsNone(res)
            with open(ruta, "rb") as f:
                self.assertEqual(f.read(), antes)
            self.assertEqual(os.listdir(carp), [nombre])
            conn.close()


class ApiCache(unittest.TestCase):
    def test_cache_evita_llamada_a_red(self):
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.execute("CREATE TABLE api_cache (url TEXT PRIMARY KEY, respuesta TEXT, timestamp REAL)")
        conn.execute("INSERT INTO api_cache VALUES (?, ?, ?)",
                     ("https://x/api", '{"results":[1]}', time.time()))
        with mock.patch.multiple(cs, DB_CONN=conn, CONFIG_GENERAL={"rendimiento": {}}), \
             mock.patch.object(cs, "urlopen") as red:
            resultado = cs.peticion_api_segura("https://x/api")
        self.assertEqual(resultado, {"results": [1]})
        red.assert_not_called()
        conn.close()

    def test_metron_sin_token_no_llama(self):
        with mock.patch.object(cs, "METRON_TOKEN", ""), \
             mock.patch.object(cs, "urlopen") as red:
            self.assertIsNone(cs.peticion_api_metron("https://x/api"))
        red.assert_not_called()


class Configurador(unittest.TestCase):
    def test_carga_config_quita_claves_muertas(self):
        import configurar
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, 'config.json')
            datos = {"api_keys": {"comicvine": "CV", "metron": "MT"},
                     "watchdog_enabled": True, "buscador_principal": "comicvine",
                     "automatizacion": {"borrar_basura": True},
                     "watchdog": {"activo": False},
                     "caratulas": {"descargar_caratulas_hq": False,
                                   "busqueda_visual_por_portada": True}}
            with open(ruta, 'w', encoding='utf-8') as f:
                json.dump(datos, f)
            with mock.patch.object(configurar, 'CONFIG_FILE', ruta):
                conf = configurar.cargar_config()
            for clave in ('watchdog_enabled', 'buscador_principal', 'automatizacion', 'watchdog'):
                self.assertNotIn(clave, conf)
            self.assertNotIn('busqueda_visual_por_portada', conf['caratulas'])
            self.assertEqual(conf['api_keys']['comicvine'], 'CV')

    def test_menu_claves_rar_anade_y_borra(self):
        import configurar
        config = {"claves_rar": ["vieja"]}
        respuestas = iter(["a", "b", "1", "v"])
        with mock.patch("builtins.input", side_effect=lambda *a: next(respuestas)), \
             mock.patch.object(configurar, "getpass", return_value="nueva"):
            configurar.gestionar_claves_rar(config)
        self.assertEqual(config["claves_rar"], ["nueva"])


if __name__ == "__main__":
    unittest.main()
