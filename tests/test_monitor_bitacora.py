import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from monitor_bitacora import folios,eventos
from arybot.auditoria import registrar,trabajo_actual

class BitacoraTests(unittest.TestCase):
    def test_historico_archivado_y_ceros_sin_datos_fiscales(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"cola.sqlite3"
            with sqlite3.connect(p) as c:
                c.execute("CREATE TABLE trabajos(id,tipo,origen,estado,seguro,datos,motivo,creado,actualizado,riesgo_cfdi,archivado)")
                for i,state,safe,risk,arch in [(1,"ENVIO_SOLICITADO",0,0,1),(2,"YA_FACTURADO",0,0,0),(3,"REVISION_REQUERIDA",0,1,0),(4,"ENVIO_SOLICITADO",1,0,0)]:
                    c.execute("INSERT INTO trabajos VALUES(?,?,?,?,?,?,?,?,?,?,?)",(str(i)*32,"FACTURA","Portal web",state,safe,json.dumps({"ticket":"000012345"+str(i),"estacion":"ARY VI","rfc":"NO-EXPORTAR","correo":"privado@example.test","dispositivo_origen":"telefono","fecha_ticket":"2026-11-28"}),"fecha incorrecta",i,i,risk,arch))
            before=p.read_bytes()
            result=folios(p)
            self.assertEqual(result["total"],3)
            self.assertTrue(result["filas"][-1]["archivado"])
            self.assertEqual(result["filas"][-1]["folio"],"0000123451")
            self.assertEqual(result["filas"][0]["grupo"],"revision")
            self.assertEqual(folios(p,buscar="0000123451")["total"],1)
            self.assertEqual(len(folios(p,offset=1,limit=1)["filas"]),1)
            self.assertNotIn("NO-EXPORTAR",json.dumps(result))
            self.assertNotIn("privado@example",json.dumps(result))
            self.assertEqual(before,p.read_bytes())
    def test_eventos_correlacionados_sin_cuerpos_ni_secretos(self):
        with tempfile.TemporaryDirectory() as d:
            token=trabajo_actual.set("a"*32)
            try:registrar(d,"FACTURACION: fecha","ERROR","Fecha incorrecta contraseña SECRETXYZ",{"fecha_objetivo":"28/11/2026","fecha_observada":"21/11/2026","correo":"privado@example.test","token":"NO-GUARDAR"},error="PolarisError")
            finally:trabajo_actual.reset(token)
            ev=eventos(d)
            self.assertEqual(len(ev),1)
            self.assertEqual(ev[0]["referencia"],"A"*12)
            self.assertEqual(ev[0]["datos"]["fecha_objetivo"],"28/11/2026")
            self.assertEqual(ev[0]["error"],"PolarisError")
            raw=(Path(d)/"logs"/"auditoria_operativa.jsonl").read_text()
            for private in ("SECRETXYZ","NO-GUARDAR","privado@example"):self.assertNotIn(private,raw)
