import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import monitor_incidencias as m

class IncidenciasTest(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.base=Path(self.t.name)
        self.ident="20261201_120000_abcdef12"
        self.folder=self.base/"logs"/"diagnosticos"/self.ident
        self.folder.mkdir(parents=True)
    def write(self,error):
        (self.folder/"diagnostico.json").write_text(json.dumps({"id":self.ident,"error":error,"etapa":"FACTURACION: preparar Polaris","contexto":{"id_solicitud":"abcdef123456","correo":"secret@example.com"}}),encoding="utf8")
    def test_foco_no_confirma_rdp(self):
        self.write("Polaris no quedó en primer plano")
        with patch.object(m,"ask") as ask:
            ask.return_value.data={"resumen":"Hipótesis de foco","siguiente_paso":"Verificar escritorio","requiere_revision":True}
            self.assertEqual(m.explicar(self.base,self.ident)["estado"],"groq")
            self.assertIn("no demuestra que RDP sea la causa",ask.call_args.args[1])
    def test_privacidad(self):
        self.write("Fecha no coincide secret@example.com")
        with patch.object(m,"ask") as ask:
            ask.return_value.data={"resumen":"Hipótesis","siguiente_paso":"Verificar","requiere_revision":True}
            self.assertEqual(m.explicar(self.base,self.ident)["estado"],"groq")
            self.assertNotIn("secret",ask.call_args.args[1])
            self.assertNotIn("abcdef",ask.call_args.args[1])
        self.assertEqual(m.listar(self.base)[0]["referencia"],"ABCDEF123456")
    def test_imagen_opt_in_y_ruta(self):
        self.write("Fecha no coincide")
        (self.folder/"pantalla.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        self.assertFalse(m.resumen(self.base,self.ident)["captura"])
        with self.assertRaises(ValueError):m.imagen(self.base,self.ident)
        (self.base/"data").mkdir()
        (self.base/"data"/"monitor_capturas_privadas.enabled").touch()
        self.assertTrue(m.imagen(self.base,self.ident).startswith(b"\x89PNG"))
        with self.assertRaises(ValueError):m.carpeta(self.base,"../secreto")
