"""Reintentos web serializados, sin bloquear por un antecedente local."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from arybot.cola_local import ColaLocal
from arybot.cola_modelo import clave_trabajo, factura_datos
from arybot.cola_operaciones import ColaOperaciones
from arybot.factura_final import FacturaYaProcesada
from arybot.parser import Solicitud
from arybot.portal_modelo import estado_publico


class ReintentoWeb(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.store = ColaLocal(self.base)
        self.store.resume()
        self.sol = Solicitud(estacion='ARY IV', rfc='AAA010101AAA', ticket='321',
                             fecha_ticket=date.today().isoformat(), forma_pago='EFECTIVO',
                             correo_destino='demo@example.com', remitente='demo@example.com')
        self.data = factura_datos(self.sol)
        self.key = clave_trabajo('FACTURA', self.data)

    def add(self, req, data=None):
        return self.store.enqueue('FACTURA', data or self.data, source='Portal web',
                                  source_id=req, safe=False, clave=clave_trabajo('FACTURA', data or self.data))

    def test_reintento_de_resultado_incierto_se_acepta_y_polaris_decide(self):
        anterior, _ = self.add('web:anterior')
        self.store.claim()
        self.store.finish(anterior['id'], 'REVISION_REQUERIDA', comprobar_pantalla=True,
                          reason='Resultado de timbrado no confirmado')
        self.assertEqual(self.store.get(anterior['id'])['riesgo_cfdi'], 1)
        bot = Mock(diag=None, etapa_alerta='FACTURACION: agregar folio')
        bot.pantalla_libre_para_nueva_solicitud.return_value = True
        bot.invoice.side_effect = FacturaYaProcesada('Folio confirmado por Polaris')
        q = ColaOperaciones(self.base, {'app': {'modo_prueba': False}}, bot,
                            Mock(), store=self.store, avisos=Mock())
        self.addCleanup(q.detener)
        nuevo, created = q.encolar_factura(self.sol, source='Portal web', source_id='web:nuevo', safe=False)
        self.assertTrue(created)
        self.assertNotEqual(nuevo['id'], anterior['id'])
        with patch('arybot.evidencia_secuencia.Secuencia'):
            self.assertTrue(q.ejecutar_una())
        self.assertEqual(self.store.get(nuevo['id'])['estado'], 'YA_FACTURADO')
        self.assertEqual(self.store.get(anterior['id'])['estado'], 'REVISION_REQUERIDA')
        self.assertEqual(self.store.get(anterior['id'])['riesgo_cfdi'], 1)

    def test_distintos_envios_del_mismo_ticket_son_secuenciales(self):
        primero, _ = self.add('web:primero')
        segundo, created = self.add('web:segundo', dict(self.data, correo_destino='otro@example.com'))
        self.assertTrue(created)
        self.assertNotEqual(primero['id'], segundo['id'])
        self.assertEqual(self.store.claim()['id'], primero['id'])
        self.assertIsNone(self.store.claim())
        self.store.finish(primero['id'], 'YA_FACTURADO')
        self.assertEqual(self.store.claim()['id'], segundo['id'])
        mismo, nuevo = self.add('web:segundo')
        self.assertFalse(nuevo)
        self.assertEqual(mismo['id'], segundo['id'])

    def test_espera_vencida_termina_en_error_sin_tocar_solicitud_activa(self):
        activo, _ = self.add('web:activo')
        self.store.claim()
        vencido, _ = self.add('web:vencido', dict(self.data, ticket='322'))
        pendiente, _ = self.add('web:pendiente', dict(self.data, ticket='323'))
        with self.store.connect(True) as conn:
            conn.execute("UPDATE trabajos SET creado=1 WHERE id IN (?, ?)", (activo['id'], vencido['id']))
            conn.execute("UPDATE trabajos SET creado=1000 WHERE id=?", (pendiente['id'],))
        expired = self.store.expirar_espera_web(now=1000)
        self.assertEqual([job['id'] for job in expired], [vencido['id']])
        self.assertEqual(self.store.get(activo['id'])['estado'], 'EJECUTANDO')
        self.assertEqual(self.store.get(pendiente['id'])['estado'], 'EN_COLA')
        job = self.store.get(vencido['id'])
        self.assertEqual(job['estado'], 'REVISION_REQUERIDA')
        self.assertEqual(job['riesgo_cfdi'], 0)
        public = estado_publico(job)
        self.assertEqual(public['codigo_cliente'], 'SOLICITUD_NO_ATENDIDA')
        self.assertIn('volver a', public['mensaje'])
