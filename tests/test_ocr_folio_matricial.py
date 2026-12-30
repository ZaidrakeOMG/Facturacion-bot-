"""Impresión discontinua sintética; no contiene fotos ni ventas reales."""
import csv
import io
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageFont
from arybot import ocr_folio_matricial as matricial
from arybot.ticket_foto import _es_reimpresion, _zona_numero_bajo_barras

FOLIO = '0008430573'


def foto_matricial():
    imagen = Image.new('L', (1020, 330), 255)
    dibujo = ImageDraw.Draw(imagen)
    ruta = Path('/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf')
    if not ruta.exists():
        raise FileNotFoundError('Fuente de prueba no instalada')
    fuente = ImageFont.truetype(str(ruta), 100)
    dibujo.text((18, 20), 'FOLIO', fill=0, font=fuente)
    dibujo.text((350, 20), FOLIO, fill=0, font=fuente)
    # Huecos de tinta horizontales como los de la impresión por puntos.
    for y in range(44, 114, 9):
        dibujo.rectangle((350, y, 980, y + 2), fill=255)
    dibujo.text((20, 170), 'DIGITO VERIFICADOR 7', fill=0,
                font=ImageFont.truetype(str(ruta), 44))
    return imagen


def datos(textos=None):
    return {
        'text': textos or ['FOLIO', 'textoilegible', 'DIGITO', 'VERIFICADOR', '7'],
        'left': [20, 350, 20, 220, 580],
        'top': [40, 40, 180, 180, 180],
        'width': [302, 610, 170, 340, 30],
        'height': [77, 77, 45, 45, 45],
        'conf': [85, 10, 90, 90, 90],
        'block_num': [1] * 5, 'par_num': [1] * 5, 'line_num': [1, 1, 2, 2, 2],
    }


class FolioMatricialTests(TestCase):
    def setUp(self):
        try:
            self.foto = foto_matricial()
        except FileNotFoundError:
            self.skipTest('Fuente monoespaciada de pruebas no instalada')

    def test_recorta_solo_numero_de_folio(self):
        zona, _ = matricial._zona_folio(self.foto, datos(), _es_reimpresion)
        self.assertLess(zona.height, 115)
        self.assertGreater(zona.width, 600)
        self.assertIsNone(matricial._zona_folio(self.foto, datos(
            ['FOLIO', 'FISCAL', 'DIGITO', 'VERIFICADOR', '7']), _es_reimpresion))
        self.assertIsNone(matricial._zona_folio(self.foto, datos(
            ['VENTA', 'textoilegible', 'DIGITO', 'VERIFICADOR', '7']), _es_reimpresion))

    def test_reimpresion_en_localizador(self):
        with self.assertRaises(matricial.ReimpresionMatricial):
            matricial._zona_folio(self.foto, datos(
                ['FOLIO', 'textoilegible', 'REIMPRESION', 'VERIFICADOR', '7']), _es_reimpresion)

    def lectura(self, lecturas):
        ocr = SimpleNamespace(image_to_data=Mock(return_value=datos()),
                              image_to_string=Mock(side_effect=lecturas),
                              Output=SimpleNamespace(DICT='dict'))
        with patch.object(matricial, '_alinear', return_value=self.foto):
            return matricial.leer_folio_matricial(self.foto, ocr, _es_reimpresion)

    def test_conserva_ceros_con_dos_umbrales(self):
        self.assertEqual(self.lectura([FOLIO] * 4), FOLIO)

    def test_no_acepta_contradiccion_ni_digito_extra(self):
        with self.assertRaises(matricial.FolioMatricialAmbiguo):
            self.lectura([FOLIO, FOLIO, FOLIO, '0008430578'])
        self.assertIsNone(self.lectura([FOLIO + '7'] * 4))
        self.assertIsNone(self.lectura([FOLIO, FOLIO, '', '']))

    def test_ocr_real_matricial(self):
        exe = shutil.which('tesseract')
        if not exe:
            self.skipTest('Motor Tesseract no disponible')
        def ejecutar(imagen, lang, config, timeout, extra=()):
            archivo = io.BytesIO()
            imagen.save(archivo, format='PNG')
            return subprocess.run([exe, 'stdin', 'stdout', '-l', lang, *config.split(), *extra],
                                  input=archivo.getvalue(), capture_output=True, timeout=timeout,
                                  check=True).stdout.decode('utf-8')
        def texto(imagen, lang, config, timeout):
            return ejecutar(imagen, lang, config, timeout)
        def tsv(imagen, lang, config, timeout, output_type):
            filas = list(csv.DictReader(io.StringIO(ejecutar(imagen, lang, config, timeout, ('tsv',))),
                                        delimiter='\t'))
            return {k: [f[k] for f in filas] for k in filas[0]}
        ocr = SimpleNamespace(image_to_data=tsv, image_to_string=texto,
                              Output=SimpleNamespace(DICT='dict'))
        self.assertEqual(matricial.leer_folio_matricial(self.foto, ocr, _es_reimpresion), FOLIO)


class BandaBarrasTests(TestCase):
    def test_detecta_barras_reales_aun_inclinadas(self):
        imagen = Image.new('L', (650, 500), 255)
        d = ImageDraw.Draw(imagen)
        for x in range(75, 575, 17):
            d.rectangle((x, 130, x + 7, 310), fill=0)
        self.assertIsNotNone(_zona_numero_bajo_barras(imagen))
        self.assertIsNotNone(_zona_numero_bajo_barras(imagen.rotate(4, fillcolor=255)))

    def test_no_confunde_texto_discontinuo_con_barras(self):
        imagen = Image.new('L', (650, 500), 255)
        d = ImageDraw.Draw(imagen)
        # Muchos cambios negro/blanco, pero sin patrón vertical estable.
        import random
        rng = random.Random(42)
        for y in range(130, 190):
            for x in range(80, 570, 13):
                if rng.random() > .3:
                    inicio = x + rng.randrange(6)
                    d.line((inicio, y, inicio + rng.randrange(3, 8), y), fill=0)
        self.assertIsNone(_zona_numero_bajo_barras(imagen))
