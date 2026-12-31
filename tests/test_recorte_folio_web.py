"""Recibos de prueba sin datos de ventas. Ejecuta el lector del portal."""
import base64
import io
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw

from arybot import ocr_folio_matricial as m
from arybot.ticket_foto import analizar_codigo_barras_foto, FotoTicketError


def mapa(palabras):
    claves = ('text', 'left', 'top', 'width', 'height', 'line_num', 'conf')
    datos = {k: [p[i] for p in palabras] for i, k in enumerate(claves)}
    datos['block_num'] = datos['par_num'] = [1] * len(palabras)
    return datos


class RecorteFolioWeb(TestCase):
    def setUp(self):
        # Comprobante de pago junto a una tira de venta con otra alineación.
        self.img = Image.new('L', (1100, 1200), 240)
        self.rotulo = (620, 390, 55, 23)
        self.palabras = [
            ('BANORTE', 65, 110, 240, 44, 1, 97),
            ('REF.', 104, 389, 62, 22, 2, 94),
            ('1234567890', 180, 389, 140, 22, 2, 85),
            ('FOLIO', *self.rotulo, 2, 92),
            ('ilegible', 690, 395, 60, 18, 2, 10),
        ]
        self.lecturas = ['0003215478'] * 4
        self.palabra_aislada = ''
        self.zonas = []
        self.mapa_local = [
            ('FOLIO', 90, 90, 275, 100, 1, 80),
            ('ilegible', 450, 90, 485, 95, 1, 2),
            ('DIGITO', 90, 240, 310, 90, 2, 70),
            ('VERIFICADOR', 490, 240, 560, 90, 2, 50),
            ('9', 1130, 240, 42, 90, 2, 85),
        ]
        d = ImageDraw.Draw(self.img)
        d.rectangle((60, 100, 330, 440), fill=10)
        # Una fila de diez glifos separados, con cortes horizontales.
        d.rectangle((620, 390, 674, 409), fill=55)
        for i in range(10):
            x = 692 + 10 * i
            for y in range(390, 409, 4):
                d.rectangle((x, y, x+6, y+2), fill=30)
        d.rectangle((620, 420, 846, 437), fill=55)

    def leer(self):
        foto = io.BytesIO()
        self.img.save(foto, format='PNG')
        def datos(imagen, **kwargs):
            if imagen.size == self.img.size:
                return mapa(self.palabras)
            if imagen.width > 2 * imagen.height:
                self.zonas.append(imagen)
                return mapa(self.mapa_local)
            return mapa([])
        def texto(imagen, **kwargs):
            if 'whitelist' in kwargs['config']:
                return self.lecturas.pop(0)
            if kwargs['config'] == '--psm 7':
                return self.palabra_aislada
            return 'BANORTE\nREF. 1234567890 FOLIO ilegible'
        motor = SimpleNamespace(image_to_data=datos, image_to_string=texto,
                                Output=SimpleNamespace(DICT='dict'), pytesseract=SimpleNamespace())
        with patch.dict(sys.modules, {'pytesseract': motor}), \
             patch('arybot.ocr_ticket.find_tesseract', return_value='tesseract'), \
             patch('arybot.ticket_foto._folios_codigo_barras', return_value=[]):
            return analizar_codigo_barras_foto(base64.b64encode(foto.getvalue()).decode())

    def test_localiza_rotulo_entre_dos_recibos_y_solo_lee_la_fila_de_venta(self):
        self.assertEqual(self.leer(), {'folio':'0003215478', 'lectura':'folio_impreso'})
        self.assertGreater(self.zonas[0].width, 1000)

    def test_dos_folios_en_la_misma_foto_se_rechazan(self):
        self.palabras.append(('FOLIO', 680, 760, 55, 23, 8, 91))
        with self.assertRaisesRegex(FotoTicketError, 'solo ticket|varios|distintos'):
            self.leer()

    def test_reimpresion_fuera_del_recorte_tambien_bloquea(self):
        self.palabras.append(('REIMPRESIÓN', 678, 920, 145, 19, 9, 94))
        with self.assertRaisesRegex(FotoTicketError, 'REIMPRESI'):
            self.leer()

    def test_referencia_bancaria_sola_no_es_folio(self):
        self.palabras = self.palabras[:3]
        with self.assertRaises(FotoTicketError):
            self.leer()
        self.assertFalse(self.zonas)

    def test_rechaza_cifras_locales_contradictorias(self):
        self.lecturas[-1] = '0003215479'
        with self.assertRaisesRegex(FotoTicketError, 'confirmó el folio|distintos'):
            self.leer()

    def test_rotulo_roto_necesita_confirmacion_exacta(self):
        self.mapa_local[0] = ('FULIO', *self.mapa_local[0][1:])
        self.palabra_aislada = 'FULIO'
        with self.assertRaises(FotoTicketError):
            self.leer()
        self.assertEqual(len(self.lecturas), 4)
        self.palabra_aislada = 'FOLIO'
        self.assertEqual(self.leer()['folio'], '0003215478')

    def test_rechaza_si_ocr_de_la_linea_contradice_las_cifras_segmentadas(self):
        self.mapa_local[1] = ('0003215479', *self.mapa_local[1][1:])
        with self.assertRaises(FotoTicketError):
            self.leer()

    def test_una_lectura_aislada_no_se_olvida_al_cambiar_de_escala(self):
        recortar = m._recortes_locales
        def dos_escalas(*args):
            zona = next(recortar(*args))
            yield zona
            yield zona.copy()
        self.lecturas = ['0003215479', '', '', ''] + self.lecturas
        with patch.object(m, '_recortes_locales', dos_escalas):
            with self.assertRaises(FotoTicketError):
                self.leer()

    def test_no_tomar_folio_de_voucher_sin_indicadores_de_ticket(self):
        self.mapa_local = self.mapa_local[:2]
        with self.assertRaises(FotoTicketError):
            self.leer()

    def test_folio_fiscal_no_autoriza_ocr_numerico(self):
        self.palabras[4] = ('FISCAL', 688, 393, 65, 21, 2, 94)
        with self.assertRaises(FotoTicketError):
            self.leer()
        self.assertFalse(self.zonas)
