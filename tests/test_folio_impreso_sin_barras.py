"""Regression tests for the public photo reader now accepting the labelled folio."""
import base64
from datetime import date
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageFont

from arybot.portal_modelo import validar_entrada, EntradaPortalError
from arybot.ticket_foto import (analizar_codigo_barras_foto, FotoTicketError,
                                _folio_ocr_bajo_barras, _folios_codigo_barras)


FOLIO = '0008430573'


def foto():
    imagen = Image.new('RGB', (920, 460), 'white')
    draw = ImageDraw.Draw(imagen)
    font_path = Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf')
    font = ImageFont.truetype(str(font_path), 54) if font_path.exists() else ImageFont.load_default(size=54)
    draw.text((42, 45), 'TICKET ORIGINAL', fill='black', font=font)
    draw.text((42, 170), 'FOLIO: ' + FOLIO, fill='black', font=font)
    draw.text((42, 300), 'TOTAL: $500.00', fill='black', font=font)
    salida = BytesIO()
    imagen.save(salida, format='JPEG', quality=93)
    return base64.b64encode(salida.getvalue()).decode('ascii')


class FolioImpresoTests(TestCase):
    def setUp(self):
        self.foto = foto()
        for target, value in [
            ('arybot.ticket_foto._folios_codigo_barras', []),
            ('arybot.ticket_foto._folio_ocr_bajo_barras', None),
            ('arybot.ocr_ticket.find_tesseract', 'tesseract'),
        ]:
            p=patch(target,return_value=value)
            p.start();self.addCleanup(p.stop)
        self.ocr=Mock()
        modulo=SimpleNamespace(image_to_string=self.ocr,pytesseract=SimpleNamespace(tesseract_cmd=''))
        p=patch.dict(sys.modules,{'pytesseract':modulo})
        p.start();self.addCleanup(p.stop)

    def test_lee_folio_impreso_sin_barras_y_conserva_ceros(self):
        self.ocr.side_effect=['FOLIO: '+FOLIO, 'FOLIO '+FOLIO, 'FOLIO: '+FOLIO]
        self.assertEqual(analizar_codigo_barras_foto(self.foto),
                         {'folio':FOLIO,'lectura':'folio_impreso'})

    def test_respaldo_funciona_aun_sin_motor_de_barras(self):
        self.ocr.side_effect=['FOLIO '+FOLIO]*3
        with patch('arybot.ticket_foto._folios_codigo_barras',
                   side_effect=FotoTicketError('Motor de barras no disponible')):
            self.assertEqual(analizar_codigo_barras_foto(self.foto)['folio'],FOLIO)

    def test_codigo_decodificado_conserva_prioridad(self):
        with patch('arybot.ticket_foto._folios_codigo_barras',return_value=[FOLIO]):
            self.assertEqual(analizar_codigo_barras_foto(self.foto),{'folio':FOLIO})
        self.ocr.assert_not_called()

    def test_etiqueta_en_linea_anterior(self):
        self.ocr.side_effect=['FOLIO No.\n'+FOLIO, 'FOLIO:\n'+FOLIO, 'FOLIO '+FOLIO]
        self.assertEqual(analizar_codigo_barras_foto(self.foto)['folio'],FOLIO)

    def test_no_toma_telefono_importe_o_folio_fiscal(self):
        for texto in ('TEL 8711234567\nTOTAL $500.00', 'FOLIO FISCAL: '+FOLIO,
                      'FOLIO: 000843057312345678901', 'FOLIO: 000843O573', 'FOLIO: 000843 0573'):
            with self.subTest(texto=texto):
                self.ocr.side_effect=[texto]*3
                with self.assertRaises(FotoTicketError):
                    analizar_codigo_barras_foto(self.foto)

    def test_rechaza_folios_discrepantes_aunque_dos_voten_igual(self):
        self.ocr.side_effect=['FOLIO '+FOLIO, 'FOLIO '+FOLIO, 'FOLIO 0008430578']
        with self.assertRaisesRegex(FotoTicketError, 'distint|coincid'):
            analizar_codigo_barras_foto(self.foto)

    def test_no_acepta_una_sola_lectura(self):
        self.ocr.side_effect=['FOLIO '+FOLIO,'','']
        with self.assertRaises(FotoTicketError):
            analizar_codigo_barras_foto(self.foto)

    def test_reimpresion_visible_no_pasa_por_ocr(self):
        self.ocr.side_effect=['FOLIO '+FOLIO, 'FOLIO '+FOLIO, 'REIMPRESION\nFOLIO '+FOLIO]
        with self.assertRaisesRegex(FotoTicketError, 'REIMPRESI'):
            analizar_codigo_barras_foto(self.foto)

    def test_envio_revalida_la_foto_y_rechaza_folio_editado(self):
        self.ocr.side_effect=['FOLIO '+FOLIO]*6
        body=dict(tipo='FACTURA',estacion='ARY IV',rfc='AAA010101AAA',rfc_confirmacion='AAA010101AAA',
                  correo='prueba@example.com',correo_confirmacion='prueba@example.com',confirmado=True,
                  ticket=FOLIO,fecha_ticket=date.today().isoformat(),forma_pago='EFECTIVO',uso_cfdi='G03',
                  foto_ticket=self.foto,modo_ticket='codigo_barras')
        kind,sol,_=validar_entrada(body)
        self.assertEqual((kind,sol.ticket),('FACTURA',FOLIO))
        body['estacion']='ARY I'
        with self.assertRaisesRegex(EntradaPortalError,'requiere el código'):
            validar_entrada(body)
        body['estacion']='ARY IV'
        body['ticket']='0008430578'
        with self.assertRaisesRegex(EntradaPortalError,'no coincide'):
            validar_entrada(body)

    def test_ocr_real_sobre_ticket_sintetico_sin_barras(self):
        exe=shutil.which('tesseract')
        if not exe:
            self.skipTest('Tesseract no disponible en este entorno.')
        # Misma API que pytesseract, ejecutando el motor real; el adaptador
        # evita depender de la instalación del wrapper Python en Linux.
        def leer(imagen,lang,config,timeout):
            salida=BytesIO();imagen.save(salida,format='PNG')
            resultado=subprocess.run([exe,'stdin','stdout','-l',lang,*config.split()],
                                     input=salida.getvalue(),capture_output=True,timeout=timeout,check=True)
            return resultado.stdout.decode('utf-8')
        self.ocr.side_effect=leer
        with patch('arybot.ticket_foto._folios_codigo_barras',new=_folios_codigo_barras), \
             patch('arybot.ticket_foto._folio_ocr_bajo_barras',new=_folio_ocr_bajo_barras):
            self.assertEqual(analizar_codigo_barras_foto(self.foto),
                             {'folio':FOLIO,'lectura':'folio_impreso'})
