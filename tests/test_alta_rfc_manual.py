"""Pruebas de alta manual, sin SAT, Windows ni datos reales."""
import unittest
from unittest.mock import patch
from arybot.portal_modelo import validar_entrada, EntradaPortalError, catalogos
from arybot.constancia_fiscal import IdentidadFiscal
from arybot.cola_modelo import datos_alta, clave_trabajo

def cuerpo(**kwargs):
    datos = dict(tipo='ALTA', estacion='ARY I', rfc='aaa010101aaa',
                 rfc_confirmacion='AAA010101AAA', razon_social='EMPRESA DEMO',
                 codigo_postal='01234', regimen_fiscal='601', correo='prueba@example.com',
                 correo_confirmacion='prueba@example.com', confirmado=True, sitio_web='')
    datos.update(kwargs)
    return datos

class AltaRFCManualTests(unittest.TestCase):
    def test_sin_pdf(self):
        with patch('arybot.portal_modelo.leer_constancia_pdf_base64') as lector:
            tipo, sol, datos = validar_entrada(cuerpo())
            lector.assert_not_called()
        self.assertEqual(tipo,'ALTA')
        self.assertEqual(sol.rfc,'AAA010101AAA')
        self.assertEqual(datos['codigo_postal'],'01234')
        self.assertEqual(datos['razon_social'],'EMPRESA DEMO')
        self.assertEqual(datos['idcif'],'')
        self.assertNotIn('rfc_confirmacion',datos)
        self.assertNotIn('constancia_pdf',datos)
        self.assertEqual(datos_alta(sol.validar()),datos)
        self.assertTrue(catalogos()['alta_rfc_manual'])

    def test_invalido(self):
        for cambios in [
            {'rfc_confirmacion':'BBB010101BBB'}, {'codigo_postal':''},
            {'codigo_postal':'1234'}, {'codigo_postal':'1234A'}, {'codigo_postal':12345},
            {'razon_social':''}, {'razon_social':'123'}, {'idcif':'12345678901'},
            {'regimen_fiscal':''}, {'regimen_fiscal':'612'},
            {'correo_confirmacion':'otro@example.com'},
            {'rfc':'XAXX010101000','rfc_confirmacion':'XAXX010101000'},
            {'razon_social':'EMPRESA\nDEMO'},
        ]:
            with self.subTest(cambios=cambios), self.assertRaises(EntradaPortalError):
                validar_entrada(cuerpo(**cambios))

    def test_pdf_conserva_flujo_y_clave_duplicados(self):
        fiscal=IdentidadFiscal('AAA010101AAA','EMPRESA DEMO','CALLE DEMO','00123456789')
        with patch('arybot.portal_modelo.leer_constancia_pdf_base64',return_value=fiscal):
            datos=cuerpo(constancia_pdf='SIMULADO')
            with self.assertRaisesRegex(EntradaPortalError,'no ambas'):
                validar_entrada(datos)
            for clave in ['rfc','rfc_confirmacion','razon_social','codigo_postal']: datos.pop(clave)
            sol=validar_entrada(datos)[1]
            self.assertEqual(sol.idcif,'00123456789')
            self.assertNotIn('codigo_postal',datos_alta(sol))
            self.assertEqual(clave_trabajo('ALTA',datos_alta(sol)),
                             clave_trabajo('ALTA',validar_entrada(cuerpo())[2]))

if __name__=='__main__':
    unittest.main()
