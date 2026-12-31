"""CODE39 de prueba, sin imágenes de clientes ni dependencia de lectores nativos."""
import base64
from io import BytesIO
import sys
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw

from arybot import ticket_foto as tf

# CODE39 con inicio y fin *, trazo (mayúscula = ancho) y espacio entre caracteres.
PATRONES = dict(zip('*0123456789', (
    'bSbsBsBsb', 'bsbSBsBsb', 'BsbSbsbsB', 'bsBSbsbsB', 'BsBSbsbsb',
    'bsbSBsbsB', 'BsbSBsbsb', 'bsBSBsbsb', 'bsbSbsBsB', 'BsbSbsBsb', 'bsBSbsBsb',
)))


def ticket(numero, tenue=False, incompleto=False):
    img = Image.new('L', (900, 1150), 233)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 104, 1149), fill=30)
    d.rectangle((790, 0, 899, 1149), fill=49)
    x = 201
    for pos, simbolo in enumerate('*' + numero + ('' if incompleto else '*')):
        for k, c in enumerate(PATRONES[simbolo] + 'i'):
            ancho = 6 if c.isupper() else 3
            if c.lower() == 'b':
                color = 154 if tenue and pos > 7 and k in (2, 4) else 48
                d.rectangle((x, 715, x + ancho - 1, 843), fill=color)
            x += ancho
    return img


def codificar(img):
    salida = BytesIO()
    img.save(salida, format='PNG')
    return base64.b64encode(salida.getvalue()).decode()


class BarrasAry(TestCase):
    def setUp(self):
        motores = patch.dict(sys.modules, {'pyzbar.pyzbar': None, 'zxingcpp': None})
        motores.start()
        self.addCleanup(motores.stop)

    def test_codigo_39_sin_ocr_ni_vision(self):
        for valor in ('0123456789', '0008250471', '9528000036'):
            with self.subTest(valor=valor), \
                 patch.object(tf, '_folio_ocr_bajo_barras') as bajo, \
                 patch.object(tf, '_folio_ocr_impreso') as impreso, \
                 patch.object(tf, '_folio_vision_bajo_barras') as vision:
                foto = ticket(valor, tenue=True).rotate(3, Image.Resampling.BICUBIC, fillcolor=230)
                self.assertEqual(tf.analizar_codigo_barras_foto(codificar(foto), solo_barras=True, vision=True),
                                 {'folio': valor})
                bajo.assert_not_called()
                impreso.assert_not_called()
                vision.assert_not_called()

    def test_dos_codigos_distintos_rechazados(self):
        foto = ticket('0123456789')
        foto.paste(ticket('0123456799').crop((140, 670, 750, 860)), (140, 250))
        with self.assertRaisesRegex(tf.FotoTicketError, 'codigos distintos'):
            tf.analizar_codigo_barras_foto(codificar(foto))

    def test_no_completar_un_codigo_truncado_con_una_conjetura(self):
        foto = ticket('0123456789', incompleto=True)
        with patch.object(tf, '_folio_ocr_bajo_barras', return_value='0123456789'), \
             patch.object(tf, '_folio_ocr_impreso', return_value=None), \
             patch.object(tf, '_folio_vision_bajo_barras', return_value=('0123456789', True)), \
             self.assertRaises(tf.FotoTicketError):
            tf.analizar_codigo_barras_foto(codificar(foto), solo_barras=True, vision=True)
