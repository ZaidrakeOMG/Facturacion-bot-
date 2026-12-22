"""Borrar una fila incluso en ejecución, sin destruir el historial ni tocar Polaris."""
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch
from arybot.cola_local import ColaLocal
from arybot.cola_operaciones import ColaOperaciones
from arybot.cola_modelo import ColaError, SolicitudDuplicada
from arybot.cliente_model import AltaCliente, AltaClienteError


class StoreTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.s=ColaLocal(Path(self.tmp.name));self.s.resume()
    def add(self,key='folio-1',kind='FACTURA'):
        return self.s.enqueue(kind,{'ticket':key},source='Portal web',safe=False,correo='demo@example.com',clave=key)[0]
    def test_borrar_activa_conserva_reserva_resultado_y_evitar_duplicado(self):
        row=self.add();job=self.s.claim();self.assertEqual(job['id'],row['id'])
        self.s.notice(row,'procesando','aviso','mensaje',send=True)
        res=self.s.archivar_solicitudes(row['id'],confirmado=True,consumidor_activo=True)
        self.assertEqual(res['en_ejecucion'],1)
        self.assertEqual(self.s.list(),[])
        self.assertEqual(self.s.status()['activa'],row['id'])
        self.assertTrue(self.s.status()['activa_archivada'])
        self.assertEqual(self.s.get(row['id'])['estado'],'EJECUTANDO')
        self.assertIsNone(self.s.claim())
        with self.assertRaises(SolicitudDuplicada):self.add()
        self.assertIsNone(self.s.claim_notice())
        self.s.finish(row['id'],'ENVIO_SOLICITADO',result={'resultado':'ENVIO_SOLICITADO'})
        self.s.notice(row,'completada','aviso','mensaje',send=True)
        after=self.s.get(row['id'])
        self.assertEqual(after['estado'],'ENVIO_SOLICITADO')
        self.assertTrue(after['archivado'])
        self.assertTrue(after['resultado']['archivo_operador']['ocultada_en_ejecucion'])
        self.assertEqual(after['resultado']['resultado'],'ENVIO_SOLICITADO')
        self.assertFalse(after['resultado']['archivo_operador']['resultado_no_verificado'])
        self.assertEqual(len(self.s.notices()),1)
        self.assertIsNone(self.s.claim_notice())
        nextrow=self.add('folio-2');self.assertEqual(self.s.claim()['id'],nextrow['id'])
    def test_borrar_pendiente_mientras_otra_activa(self):
        a=self.add();b=self.add('folio-2');self.s.claim()
        res=self.s.archivar_solicitudes(b['id'],confirmado=True,consumidor_activo=True)
        self.assertEqual(res['canceladas'],1)
        self.assertEqual(self.s.get(b['id'])['estado'],'CANCELADA')
        self.assertEqual(self.s.status()['activa'],a['id'])
        self.s.finish(a['id'],'ENVIO_SOLICITADO');self.assertIsNone(self.s.claim())
    def test_retiro_activo_fallo_reservado_no_bloqueo_invisible(self):
        a=self.add();b=self.add('folio-2');self.s.claim()
        self.s.archivar_solicitudes(a['id'],confirmado=True,consumidor_activo=True)
        self.s.finish(a['id'],'REVISION_REQUERIDA',hold=True,reason='Posible CFDI timbrado')
        row=self.s.get(a['id']);self.assertEqual(row['estado'],'REVISION_CERRADA')
        self.assertTrue(row['riesgo_cfdi']);self.assertTrue(row['archivado'])
        self.assertEqual(self.s.status()['bloqueo'],'');self.assertTrue(self.s.status()['pausada'])
        self.assertEqual(self.s.meta('pendiente_comprobar_polaris'),'1');self.assertIsNone(self.s.claim())
        with self.assertRaises(ColaError):self.s.resume()
        self.s.resume(polaris_comprobado=True);self.assertEqual(self.s.claim()['id'],b['id'])
    def test_reinicio_antes_del_resultado_mantiene_oculta_y_protege(self):
        row=self.add();self.s.claim();self.s.archivar_solicitudes(row['id'],confirmado=True,consumidor_activo=True)
        restored=ColaLocal(Path(self.tmp.name));restored.recover()
        row=restored.get(row['id']);self.assertEqual(row['estado'],'REVISION_CERRADA')
        self.assertTrue(row['riesgo_cfdi']);self.assertEqual(restored.list(),[])
        self.assertTrue(restored.status()['pausada']);self.assertEqual(restored.meta('pendiente_comprobar_polaris'),'1')
    def test_borrar_huerfana_sin_consumidor_mantiene_comportamiento_anterior(self):
        row=self.add();self.s.claim()
        res=self.s.archivar_solicitudes(row['id'],confirmado=True)
        self.assertEqual(res['atascadas'],1);self.assertEqual(res['en_ejecucion'],0)
        self.assertEqual(self.s.get(row['id'])['estado'],'REVISION_CERRADA')
        self.assertTrue(self.s.status()['pausada'])
    def test_borrar_finalizada_no_modifica_resultado(self):
        row=self.add();self.s.claim();self.s.finish(row['id'],'ENVIO_SOLICITADO',result={'resultado':'ENVIO_SOLICITADO'})
        self.s.archivar_solicitudes(row['id'],confirmado=True)
        self.assertEqual(self.s.get(row['id'])['estado'],'ENVIO_SOLICITADO')
        self.assertEqual(self.s.get(row['id'])['resultado']['resultado'],'ENVIO_SOLICITADO')


class CoordinatorTests(TestCase):
    def test_borrar_desde_coordinador_mientras_el_hilo_trabaja(self):
        with TemporaryDirectory() as folder:
            bot=Mock();alta=Mock();avisos=Mock();cfg={'app':{'modo_prueba':False}}
            entered=threading.Event();release=threading.Event()
            def registrar(*args,**kwargs):
                entered.set()
                if not release.wait(3):raise AltaClienteError('timeout de prueba')
                return {'numero_cliente':'123'}
            alta.registrar.side_effect=registrar
            q=ColaOperaciones(Path(folder),cfg,bot,Mock(),alta=alta,avisos=avisos)
            sol=AltaCliente.crear('ARY IV','AAAA010101AAA','','','demo@example.com',razon_social='CLIENTE DEMO',codigo_postal='01234',regimen_fiscal='626')
            row,_=q.encolar_alta(sol,safe=False);q.iniciar_cola()
            t=threading.Thread(target=q.ejecutar_una);t.start()
            try:
                self.assertTrue(entered.wait(2))
                res=q.archivar_solicitudes(row['id'],confirmado=True)
                self.assertEqual(res['en_ejecucion'],1)
                self.assertTrue(q._consumer.locked());self.assertTrue(q.ocupada)
                self.assertEqual(q.store.list(),[])
                alta.liberar.assert_not_called();bot.cerrar_polaris_tras_solicitud.assert_not_called()
                self.assertFalse(q.ejecutar_una())
            finally:release.set();t.join(3);q.detener()
            self.assertFalse(t.is_alive());self.assertEqual(q.store.get(row['id'])['estado'],'ALTA_CONFIRMADA')
            self.assertTrue(q.store.get(row['id'])['archivado'])
            alta.registrar.assert_called_once()
    def test_boton_archiva_sin_modal_ni_espera_en_actividad(self):
        from arybot.cola_gui import ColaTab
        ui=SimpleNamespace(cola=Mock(),selected=Mock(return_value={'id':'a'*32}),refresh=Mock(),status=Mock())
        ui.cola._consumer.locked.return_value=True
        ui.cola.archivar_solicitudes.return_value={'en_ejecucion':1}
        with patch('arybot.cola_gui.messagebox.askyesno') as dialog:
            ColaTab.archive_one(ui)
        dialog.assert_not_called()
        ui.cola.archivar_solicitudes.assert_called_once_with('a'*32,confirmado=True)
        ui.refresh.assert_called_once()

if __name__=='__main__':main()
