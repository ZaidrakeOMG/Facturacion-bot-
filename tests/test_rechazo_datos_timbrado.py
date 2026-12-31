"""Rechazo de datos del PAC: sólo pantallas simuladas, SQLite y API reales."""
from datetime import date
from unittest import TestCase
from unittest.mock import Mock, patch

from arybot.dialogos_cfdi import ControlDialogo, clasificar_dialogo
from arybot.factura_final import FinalFacturaError, PantallaFinalFactura
from arybot.polaris import PolarisBot, Rect
import test_final_factura_v316 as pantallas
import test_cola_astro_continua as portal


TITULO = 'Actualización de Datos para Timbrado'


def modal_rechazo(s, *, visible=True, con_texto=True):
    s.nodes[300].update(cls='TfrmActualizacionDatos', text=TITULO, vis=visible,
                        r=Rect(300, 250, 830, 580))
    if con_texto:
        s.nodes[301]=dict(parent=300,cls='TLabel',
                          text='Mensaje del PAC: CFDI40147 - El domicilio fiscal del receptor no coincide.',
                          r=Rect(315, 275, 815, 312),vis=True,enabled=True,state=0)
        s.nodes[302]=dict(parent=300,cls='TBitBtn',text='Guardar Cambios',
                          r=Rect(600, 535, 705, 565),vis=True,enabled=True,state=0)
        s.nodes[303]=dict(parent=300,cls='TBitBtn',text='Cancelar',
                          r=Rect(715, 535, 815, 565),vis=True,enabled=True,state=0)
        s.nodes[304]=dict(parent=300,cls='TEdit',text='12345',
                          r=Rect(420, 425, 480, 445),vis=True,enabled=True,state=0)


class VentanaTimbrado(TestCase):
    setUp=pantallas.FinalTests.setUp
    run_final=pantallas.FinalTests.run_final

    def test_titulo_vcl_es_aviso_aun_sin_texto_accesible(self):
        self.assertEqual(clasificar_dialogo('TfrmActualizacionDatos',TITULO,[]),'AVISO')
        self.assertEqual(clasificar_dialogo('TfrmActualizacionDatos','Actualización de clientes',[]),'OTRA')

    def test_rechazo_despues_de_aceptar_se_identifica_para_cierre(self):
        self.s.show_send=False
        modal_rechazo(self.s,visible=False)
        self.s.after_sleep=lambda s:s.nodes[300].update(vis=110 in s.actions)
        with self.assertRaisesRegex(FinalFacturaError,'datos fiscales') as ctx:
            self.run_final()
        self.assertEqual(ctx.exception.objetivo,(1,2))
        self.assertLess(self.s.now,5)
        self.assertEqual(self.s.actions,[110])

    def test_modal_ya_abierto_impide_intentar_factura_nueva(self):
        modal_rechazo(self.s,con_texto=False)
        with self.assertRaises(FinalFacturaError):
            self.run_final()
        self.assertEqual(self.s.actions,[])
        self.assertFalse(self.reg.path.exists())

    def test_modal_junto_a_envio_existente_no_autoriza_cierre(self):
        modal_rechazo(self.s,visible=False)
        self.s.after_sleep=lambda s:s.nodes[300].update(vis=s.nodes[200]['vis'])
        with self.assertRaises(FinalFacturaError) as ctx:
            self.run_final()
        self.assertFalse(hasattr(ctx.exception,'objetivo'))
        self.assertNotIn(240,self.s.actions)


class RechazoEnPortal(TestCase):
    setUp=portal.ColaAstro.setUp
    http=portal.ColaAstro.http
    estado=portal.ColaAstro.estado

    def enviar(self,ticket,n,code=201):
        payload=dict(tipo='FACTURA',estacion='ARY IV',ticket=str(ticket),
                     fecha_ticket=date.today().isoformat(),forma_pago='EFECTIVO',
                     uso_cfdi='G03',correo='demo@example.com',correo_confirmacion='demo@example.com',
                     confirmado=True,modo_ticket='codigo_barras',foto_ticket='PRUEBA',
                     rfc='AAAA010101AAA',rfc_confirmacion='AAAA010101AAA')
        with patch('arybot.portal_modelo.analizar_codigo_barras_foto',return_value={'folio':str(ticket)}):
            return self.http('/solicitudes',payload,n,code)

    def simular_factura_rechazada(self,sol,*,test_mode):
        # Camino productivo _send_dialog_estable: sólo Windows y su reloj son dobles.
        s=pantallas.Scene(self.base)
        modal_rechazo(s,con_texto=False)
        s.bot._screenshot_error=Mock()
        self.bot.etapa_alerta='TIMBRADO: Aceptar factura'
        ui=PantallaFinalFactura(s.bot,texto=s.texto,reloj=lambda:s.now,dormir=s.sleep)
        with patch('arybot.polaris.win32gui',s,create=True), \
             patch('arybot.factura_final.PantallaFinalFactura',return_value=ui):
            return PolarisBot._send_dialog_estable(s.bot,1,100,sol.correo_destino)

    def test_pac_error_web_terminal_cierre_pid_y_siguiente_solicitud(self):
        uno=self.enviar(333001,1)
        dos=self.enviar(333002,2)
        self.bot.cerrar_polaris_tras_solicitud.return_value=True
        self.bot.invoice.side_effect=lambda sol,**kwargs: (
            self.simular_factura_rechazada(sol,**kwargs) if sol.ticket=='333001'
            else 'ENVIO_SOLICITADO')
        self.assertTrue(self.q.ejecutar_una())
        detalle=self.http('/estado',{'seguimiento':uno['seguimiento']})
        self.assertEqual(detalle['estado'],'REVISION_CERRADA')
        self.assertEqual(detalle['codigo_cliente'],'DATOS_TIMBRADO_RECHAZADOS')
        self.assertIn('datos fiscales',detalle['mensaje'])
        self.assertIn('código postal',detalle['mensaje'])
        self.assertNotIn('12345',detalle['mensaje'])
        self.bot.cerrar_polaris_tras_solicitud.assert_called_once_with(
            'RECHAZO DATOS TIMBRADO',objetivo=(1,2))
        fallo=next(j for j in self.q.store.list() if j['datos'].get('ticket')=='333001')
        self.assertTrue(fallo['terminado'])
        self.assertFalse(fallo['riesgo_cfdi'])
        from arybot.cola_modelo import texto_cliente
        _,aviso=texto_cliente(fallo,'datos_timbrado_rechazados',{})
        self.assertIn('datos fiscales',aviso)
        self.assertIn('código postal',aviso)
        self.assertFalse(self.q.store.status()['pausada'])
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.estado(dos),'ENVIO_SOLICITADO')
        self.assertEqual(self.bot.invoice.call_count,2)
        # La misma solicitud no se repite; otro intento web sí puede consultar Polaris.
        self.assertEqual(self.enviar(333001,1,code=200)['referencia'],uno['referencia'])
        nuevo=self.enviar(333001,3)
        self.assertNotEqual(nuevo['referencia'],uno['referencia'])
        self.assertEqual(self.estado(nuevo),'EN_COLA')

    def test_si_falla_cierre_no_abre_siguiente_sobre_el_modal(self):
        uno=self.enviar(333003,1)
        dos=self.enviar(333004,2)
        self.bot.invoice.side_effect=self.simular_factura_rechazada
        self.bot.cerrar_polaris_tras_solicitud.return_value=False
        self.bot.pantalla_libre_para_nueva_solicitud.return_value=False
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.http('/estado',{'seguimiento':uno['seguimiento']})['codigo_cliente'],
                         'DATOS_TIMBRADO_RECHAZADOS')
        self.assertFalse(self.q.ejecutar_una())
        self.assertEqual(self.estado(dos),'EN_COLA')
        self.bot.invoice.assert_called_once()
