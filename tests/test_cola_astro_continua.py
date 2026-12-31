"""Portal WSGI + cola SQLite reales con un escritorio y datos fiscales simulados."""
from datetime import date
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace

from arybot.alta_clientes import AltaClientes, PantallaAlta
from arybot.alta_gui import AltaClientesTab
from arybot.cliente_model import AltaClienteError, AltaCliente
from arybot.polaris import PolarisBot, PolarisError
from arybot.cola_modelo import SolicitudDuplicada
from arybot.cola_operaciones import ColaOperaciones
from arybot.constancia_fiscal import IdentidadFiscal
from arybot.parser import Solicitud
from arybot.portal_http import PortalWSGI, DEFAULTS, MAX_BODY
from arybot.portal_red import PortalRedWSGI


def alta(letra):
    rfc=letra*4+'010101AAA'
    return dict(tipo='ALTA',estacion='ARY IV',rfc=rfc,rfc_confirmacion=rfc,
                correo='demo@example.com',correo_confirmacion='demo@example.com',
                confirmado=True,razon_social='DEMO',codigo_postal='01234',regimen_fiscal='626')


def factura(ticket):
    return Solicitud(estacion='ARY IV',rfc='AAA010101AAA',ticket=str(ticket),
                     fecha_ticket=date.today().isoformat(),forma_pago='EFECTIVO',
                     correo_destino='demo@example.com',remitente='demo@example.com')


class ColaAstro(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.cfg={'app':{'modo_prueba':False}}
        self.bot=Mock(base=self.base,cfg=self.cfg,diag=None)
        self.bot._lock=threading.Lock()
        self.bot._pid.return_value=100
        self.bot.pantalla_libre_para_nueva_solicitud.return_value=True
        self.bot.invoice.return_value='ENVIO_SOLICITADO'
        self.alta=Mock(pendiente=None)
        self.alta.registrar.return_value={'numero_cliente':'123'}
        self.q=ColaOperaciones(self.base,self.cfg,self.bot,Mock(),alta=self.alta,avisos=Mock())
        self.addCleanup(self.q.detener)
        for target in ('arybot.evidencia_sql.publicar_solicitud','arybot.evidencia_factura.guardar',
                       'arybot.evidencia_secuencia.guardar_fallo','arybot.evidencia_secuencia.Secuencia',
                       'arybot.portal_http.piloto_habilitado'):
            p=patch(target,return_value=Mock() if target.endswith('.Secuencia') else False)
            p.start()
            self.addCleanup(p.stop)
        settings=dict(DEFAULTS,permitir_facturacion_real=True)
        app=PortalWSGI(self.q,self.cfg,settings,self.base,secret=b'x'*48)
        self.web=PortalRedWSGI(app,settings)
        self.cookie=self.csrf=''
        options=self.http('/opciones')
        self.csrf=options['csrf']

    def http(self,path,data=None,n=1,code=200):
        raw=json.dumps(data).encode()
        env={'REMOTE_ADDR':'127.0.0.1','REQUEST_METHOD':'POST' if data else 'GET',
             'PATH_INFO':'/api/facturacion'+path,'HTTP_ORIGIN':'http://127.0.0.1:8765',
             'CONTENT_TYPE':'application/json','CONTENT_LENGTH':str(len(raw)),
             'wsgi.input':BytesIO(raw),'HTTP_X_ARY_MODE':'real','HTTP_COOKIE':self.cookie,
             'HTTP_X_ARY_CSRF':self.csrf,'HTTP_X_ARY_REQUEST_ID':f'{n:032x}'}
        start=Mock()
        body=json.loads(b''.join(self.web(env,start)))
        status,headers=start.call_args.args
        self.assertEqual(int(status[:3]),code,body)
        if 'Set-Cookie' in dict(headers):
            self.cookie=dict(headers)['Set-Cookie'].split(';')[0]
        return body

    def estado(self,recibo):
        return self.http('/estado',{'seguimiento':recibo['seguimiento']})['estado']

    def test_dos_altas_automaticas_web_manual_y_pdf_un_aceptar_por_cliente(self):
        # Cola, diario y coordinador reales. Sólo se simulan el lector PDF y la pantalla.
        ui=Mock()
        campos={}
        def nuevo(*args):
            campos.update(dict.fromkeys(PantallaAlta.CAMPOS,''))
        def escribir(main,form,nombre,valor):
            campos[nombre]=valor
        ui.nuevo.side_effect=nuevo
        ui.snapshot.side_effect=lambda *args:campos.copy()
        ui.escribir.side_effect=escribir
        ui.esperar_fiscales.side_effect=lambda *args:campos.update(nombre='DEMO PDF',cp='01233')
        ui.verificar_guardado.side_effect=['101','102']
        self.q.alta=AltaClientes(self.bot,ui=ui)
        a=self.http('/solicitudes',alta('A'),1,201)
        pdf=alta('B')
        for campo in ('rfc','rfc_confirmacion','razon_social','codigo_postal'):
            pdf.pop(campo)
        pdf['constancia_pdf']='PRUEBA'
        identidad=IdentidadFiscal('BBBB010101AAA','DEMO PDF','CALLE','00123456789')
        with patch('arybot.portal_modelo.leer_constancia_pdf_base64',return_value=identidad):
            b=self.http('/solicitudes',pdf,2,201)
        for i,recibo in enumerate((a,b),1):
            self.assertTrue(self.q.ejecutar_una())
            self.assertEqual(self.estado(recibo),'ALTA_CONFIRMADA')
            self.assertEqual(ui.aceptar.call_count,i)
            self.assertEqual(ui.verificar_guardado.call_count,i)
        ui.validar_codigo_postal_manual.assert_called_once()
        ui.consultar_idcif.assert_called_once()
        ui.rechazar_rfc_duplicado.assert_not_called()
        self.assertFalse(self.q.ejecutar_una())

    def test_revision_terminada_no_inhabilita_otra_alta_en_la_pestana(self):
        self.http('/solicitudes',alta('A'),1,201)
        job=self.q.store.list()[0]
        self.q.store.finish(job['id'],'REVISION_REQUERIDA',reason='Alta no guardada')
        tab=AltaClientesTab.__new__(AltaClientesTab)
        tab.app=SimpleNamespace(cola=self.q)
        tab._closed=True
        tab._last_state=None
        tab.job_id=job['id']
        tab.status=Mock()
        tab._sync_buttons=Mock()
        tab._drain()
        self.assertFalse(tab.holding)
        self.assertFalse(tab.busy)
        self.assertEqual(self.q.store.get(job['id'])['estado'],'REVISION_REQUERIDA')

    def test_exito_error_y_exito_con_seguimiento_astro(self):
        def registrar(sol,**kwargs):
            if sol.rfc.startswith('B'):
                self.bot.etapa_alerta='ALTA EFECTIVO 5/7: régimen'
                raise AltaClienteError('No se reconoció el régimen')
            return {'numero_cliente':'10'}
        self.alta.registrar.side_effect=registrar
        self.alta.cancelar_borrador_fallido.return_value=True
        recibos=[self.http('/solicitudes',alta(letra),i,201) for i,letra in enumerate('ABC')]
        for _ in recibos:self.assertTrue(self.q.ejecutar_una())
        self.assertFalse(self.q.ejecutar_una())
        self.assertEqual([self.estado(r) for r in recibos],
                         ['ALTA_CONFIRMADA','REVISION_REQUERIDA','ALTA_CONFIRMADA'])
        self.assertEqual(self.alta.registrar.call_count,3)
        self.assertEqual(self.alta.cancelar_borrador_fallido.call_count,1)
        self.assertIn('régimen',self.q.store.list()[0]['motivo'])
        self.assertFalse(self.q.store.status()['bloqueo'])
        self.assertFalse(self.q.store.status()['pausada'])
        self.assertEqual(self.http('/solicitudes',alta('B'),1)['referencia'],recibos[1]['referencia'])
        self.assertFalse(self.q.ejecutar_una())

    def test_lectura_sin_barras_exclusiva_de_ary_iv(self):
        from arybot.parser import STATIONS
        ruta = '/validar-ticket'
        foto = dict(modo_ticket='codigo_barras', foto_ticket='DEMO')
        resultado = {'folio': '0001234567', 'lectura': 'folio_impreso'}
        with patch('arybot.portal_modelo.analizar_codigo_barras_foto',
                   return_value=resultado) as leer:
            self.http(ruta, dict(foto, estacion='ARY IV X'), code=400)
            leer.assert_not_called()
            self.http(ruta, foto, code=400)
            leer.assert_called_once_with('DEMO', solo_barras=True)
            self.assertEqual(self.http(ruta, dict(foto, estacion='ARY IV')), resultado)
            for estacion in STATIONS:
                if estacion == 'ARY IV':
                    continue
                self.http(ruta, dict(foto, estacion=estacion), code=400)
                leer.assert_called_with('DEMO', solo_barras=True)
            leer.return_value = {'folio': '0001234567'}
            self.assertEqual(self.http(ruta, dict(foto, estacion='ARY VI')), leer.return_value)
        with patch('arybot.portal_modelo.analizar_ticket_foto', return_value=resultado) as viejo:
            self.http(ruta, dict(foto, estacion='ARY VI', modo_ticket='ticket_completo'), code=400)
            viejo.assert_called_once_with('DEMO', solo_barras=True)
        self.bot.invoice.assert_not_called()

    def test_pagina_anterior_acepta_solo_barras_sin_estacion_en_prelectura(self):
        foto = dict(modo_ticket='codigo_barras', foto_ticket='DEMO')
        with patch('arybot.portal_modelo.analizar_codigo_barras_foto',
                   return_value={'folio': '0001234567'}) as leer:
            self.assertEqual(self.http('/validar-ticket', foto), leer.return_value)
            leer.assert_called_once_with('DEMO', solo_barras=True)
            self.http('/validar-ticket', dict(foto, estacion=''), code=400)
            self.http('/validar-ticket', dict(foto, modo_ticket='ticket_completo'), code=400)
            self.assertEqual(leer.call_count, 1)
        self.bot.invoice.assert_not_called()

    def test_factura_grande_con_pdf_y_foto_llega_al_mismo_receptor(self):
        payload=dict(tipo='FACTURA',estacion='ARY IV',ticket='12345678',fecha_ticket=date.today().isoformat(),
                     forma_pago='EFECTIVO',uso_cfdi='G03',correo='demo@example.com',
                     correo_confirmacion='demo@example.com',confirmado=True,modo_ticket='codigo_barras',
                     constancia_pdf='A'*1600000,foto_ticket='B'*1800000)
        self.assertLess(len(json.dumps(payload)),MAX_BODY)
        with patch('arybot.portal_modelo.leer_constancia_pdf_base64',
                   return_value=IdentidadFiscal('AAA010101AAA','DEMO','CALLE')), \
             patch('arybot.portal_modelo.analizar_codigo_barras_foto',return_value={'folio':'12345678'}):
            recibo=self.http('/solicitudes',payload,code=201)
        self.assertEqual(self.estado(recibo),'EN_COLA')
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.estado(recibo),'ENVIO_SOLICITADO')
        self.bot.invoice.assert_called_once()

    def test_incierto_bloquea_solo_su_folio(self):
        self.bot.invoice.side_effect=[RuntimeError('Tiempo agotado'),'ENVIO_SOLICITADO']
        self.bot.etapa_alerta='TIMBRADO: comprobación'
        uno,_=self.q.encolar_factura(factura(321),safe=False)
        dos,_=self.q.encolar_factura(factura(322),safe=False)
        self.assertTrue(self.q.ejecutar_una())
        self.bot.cerrar_polaris_tras_solicitud.assert_not_called()
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.q.store.get(uno['id'])['riesgo_cfdi'],1)
        self.assertEqual(self.q.store.get(dos['id'])['estado'],'ENVIO_SOLICITADO')
        with self.assertRaises(SolicitudDuplicada):self.q.encolar_factura(factura(321),safe=False)
        self.assertEqual(self.bot.invoice.call_count,2)

    def test_error_de_cierre_no_exige_reanudar(self):
        self.bot.cerrar_polaris_tras_solicitud.side_effect=[RuntimeError('cierre lento'),True]
        for n in (120,121):self.q.encolar_factura(factura(n),safe=False)
        self.assertTrue(self.q.ejecutar_una())
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.bot.invoice.call_count,2)
        self.assertFalse(self.q.store.status()['pausada'])

    def test_reinicio_con_bloqueo_anterior_y_pendiente(self):
        primera,_=self.q.encolar_factura(factura(700),safe=False)
        otra,_=self.q.encolar_factura(factura(701),safe=False)
        self.q.store.finish(primera['id'],'REVISION_REQUERIDA',hold=True,reason='Posible CFDI')
        self.q.detener()
        q=ColaOperaciones(self.base,self.cfg,self.bot,Mock(),avisos=Mock())
        self.addCleanup(q.detener)
        self.assertTrue(q.ejecutar_una())
        self.assertEqual(q.store.get(primera['id'])['estado'],'REVISION_REQUERIDA')
        self.assertEqual(q.store.get(primera['id'])['riesgo_cfdi'],1)
        self.assertEqual(q.store.get(otra['id'])['estado'],'ENVIO_SOLICITADO')
        self.bot.invoice.assert_called_once()

    def test_espera_web_vencida_y_nuevo_intento_desde_http(self):
        self.q.pausar()
        payload = alta('E')
        primero = self.http('/solicitudes',payload,41,201)
        job = self.q.store.list()[0]
        with self.q.store.connect(True) as conn:
            conn.execute("UPDATE trabajos SET creado=0 WHERE id=?",(job['id'],))
        estado = self.http('/estado',{'seguimiento':primero['seguimiento']})
        self.assertEqual(estado['estado'],'REVISION_REQUERIDA')
        self.assertEqual(estado['codigo_cliente'],'SOLICITUD_NO_ATENDIDA')
        nuevo = self.http('/solicitudes',payload,42,201)
        self.assertNotEqual(nuevo['referencia'],primero['referencia'])
        self.q.iniciar_cola()
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.estado(nuevo),'ALTA_CONFIRMADA')
        self.assertEqual(self.estado(primero),'REVISION_REQUERIDA')

    def test_pausa_explicita_permite_recepcion_pero_no_procesa(self):
        self.q.pausar()
        recibo=self.http('/solicitudes',alta('D'),code=201)
        self.assertFalse(self.q.ejecutar_una())
        self.assertEqual(self.estado(recibo),'EN_COLA')
        self.q.iniciar_cola()
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.estado(recibo),'ALTA_CONFIRMADA')

    def test_consume_mientras_el_portal_recibe_sin_repetir(self):
        dentro=threading.Event()
        salir=threading.Event()
        terminado=threading.Event()
        def registrar(sol,**kwargs):
            if sol.rfc.startswith('A'):
                dentro.set()
                if not salir.wait(4):raise AssertionError('Tiempo de prueba agotado')
                raise AltaClienteError('fallo de datos')
            return {'numero_cliente':'123'}
        def evento(tipo,ident):
            if tipo=='trabajo' and self.q.store.get(ident)['estado']=='ALTA_CONFIRMADA':
                terminado.set()
        self.q.on_event=evento
        self.alta.registrar.side_effect=registrar
        self.q.iniciar_hilos()
        try:
            uno=self.http('/solicitudes',alta('A'),1,201)
            self.assertTrue(dentro.wait(3))
            dos=self.http('/solicitudes',alta('B'),2,201)
            self.assertEqual(self.estado(dos),'EN_COLA')
            self.assertEqual(self.estado(uno),'EJECUTANDO')
            self.assertEqual(self.http('/solicitudes',alta('A'),1)['referencia'],uno['referencia'])
            salir.set()
            self.assertTrue(terminado.wait(3))
            self.assertEqual(self.estado(dos),'ALTA_CONFIRMADA')
            self.assertEqual(self.estado(uno),'REVISION_REQUERIDA')
            self.assertEqual(self.alta.registrar.call_count,2)
        finally:
            salir.set()
            self.q.detener()
            self.q.thread.join(3)
            self.q._clip_publisher.join(3)

    def test_excepcion_tras_reservar_no_deja_fila_ejecutando(self):
        a=self.http('/solicitudes',alta('A'),1,201)
        b=self.http('/solicitudes',alta('B'),2,201)
        with patch.object(self.q,'_changed',side_effect=RuntimeError('falla del panel')):
            self.assertTrue(self.q.ejecutar_una())
        self.assertFalse(self.q.store.status()['activa'])
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.estado(a),'REVISION_REQUERIDA')
        self.assertEqual(self.estado(b),'ALTA_CONFIRMADA')
        self.alta.registrar.assert_called_once()

    def simular_aviso_rfc(self):
        # Ventana principal 10, formulario 20, modal 30, icono, texto y Sí/No.
        textos={20:'Clientes de Efectivo',30:'Clientes de Efectivo',31:'icono',
                32:'Existe otro cliente con ese RFC, ¿Desea continuar?',33:'&Sí',34:'&No'}
        clases={30:'#32770',31:'Static',32:'Static',33:'Button',34:'Button'}
        self.bot._change_station.return_value=10
        self.bot._class_name.side_effect=lambda h:clases.get(h,'')
        self.bot._cleanup_chain.return_value=[30,10]
        self.bot._station_is_active.return_value=True
        self.bot._window_exists_visible.return_value=True
        self.bot._is_descendant_or_same.side_effect=lambda padre,h:padre==30 and h in clases
        win=Mock()
        win.GetForegroundWindow.return_value=30
        win.GetWindowText.side_effect=lambda h:textos.get(h,'')
        win.GetWindowLong.side_effect=lambda h,i:3 if h==31 else 0
        win.IsWindowEnabled.side_effect=lambda h:h not in (10,20)
        win.EnumChildWindows.side_effect=lambda h,cb,arg:[cb(k,arg) for k in clases if k!=30]
        for name,obj in [('win32gui',win),('pyautogui',Mock())]:
            p=patch('arybot.polaris.'+name,obj,create=True)
            p.start()
            self.addCleanup(p.stop)
        pantalla=PantallaAlta(self.bot,texto=Mock())
        pantalla._texto.leer.side_effect=textos.get
        ui=Mock()
        ui.abrir.return_value=20
        ui.snapshot.return_value=dict(rfc='',numero='',nombre='',idcif='',correo='')
        ui.escribir.side_effect=[None,AltaClienteError('No se obtuvo foco al salir de RFC')]
        ui.rechazar_rfc_duplicado=pantalla.rechazar_rfc_duplicado
        ui.verificar_contexto.side_effect=AltaClienteError('Hay un aviso')
        self.q.alta=AltaClientes(self.bot,ui=ui)
        return win,textos,ui

    def test_duplicado_web_rechaza_solo_no_cierra_y_factura_la_siguiente(self):
        win,_,ui=self.simular_aviso_rfc()
        def cerrar_dialogo(*args):
            self.bot._window_exists_visible.side_effect=lambda h:h!=30
        win.PostMessage.side_effect=cerrar_dialogo
        a=self.http('/solicitudes',alta('A'),1,201)
        dos,_=self.q.encolar_factura(factura(923),safe=False)
        self.assertTrue(self.q.ejecutar_una())
        win.PostMessage.assert_called_once_with(34,0xF5,0,0)
        ui.aceptar.assert_not_called()
        ui.cancelar_nuevo.assert_not_called()
        self.bot.cerrar_polaris_tras_solicitud.assert_called_once_with('RFC DUPLICADO',objetivo=(10,100))
        estado=self.http('/estado',{'seguimiento':a['seguimiento']})
        self.assertEqual(estado['estado'],'REVISION_REQUERIDA')
        self.assertIn('Ya existe',estado['mensaje'])
        self.assertNotIn(alta('A')['rfc'],estado['mensaje'])
        self.assertEqual(estado['codigo_cliente'],'RFC_YA_REGISTRADO')
        solicitud=next(j for j in self.q.store.list() if j['tipo']=='ALTA')
        self.assertIn('RFC ya registrado',solicitud['motivo'])
        self.assertFalse(self.q.store.status()['pausada'])
        self.assertNotEqual(self.q.store.meta('pendiente_comprobar_polaris'),'1')
        self.bot.pantalla_libre_para_nueva_solicitud.return_value=False
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.q.store.get(dos['id'])['estado'],'ENVIO_SOLICITADO')
        self.assertFalse(self.q.ejecutar_una())

    def test_duplicado_con_idcif_y_modal_que_no_desaparece_cierra_sin_repetir(self):
        win,_,ui=self.simular_aviso_rfc()
        sol=AltaCliente.crear('ARY IV','AAAA010101AAA','12345678901','','demo@example.com',
                               razon_social='DEMO',regimen_fiscal='626')
        a,_=self.q.encolar_alta(sol,safe=False)
        with patch('arybot.alta_clientes.time.sleep'):
            self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(ui.escribir.call_args.args[2],'idcif')
        win.PostMessage.assert_called_once_with(34,0xF5,0,0)
        self.bot.cerrar_polaris_tras_solicitud.assert_called_once_with('RFC DUPLICADO',objetivo=(10,100))
        self.assertEqual(self.q.store.get(a['id'])['estado'],'REVISION_REQUERIDA')
        ui.aceptar.assert_not_called()

    def test_no_responde_avisos_distintos_o_ajenos(self):
        win,textos,ui=self.simular_aviso_rfc()
        detectar=ui.rechazar_rfc_duplicado
        for h,cambio in [(20,'Otra pantalla'),(30,'Facturación'),(32,'¿Desea continuar?'),
                         (32,textos[32]+' Se guardarán los cambios.'),(34,'Cancelar'),(33,'No')]:
            with self.subTest(cambio=cambio),patch.dict(textos,{h:cambio}):
                self.assertFalse(detectar(10,20,'ARY IV',100))
        self.bot._pid.side_effect=lambda h:777 if h==30 else 100
        self.assertFalse(detectar(10,20,'ARY IV',100))
        self.bot._pid.side_effect=None
        self.bot._station_is_active.return_value=False
        self.assertFalse(detectar(10,20,'ARY IV',100))
        self.bot._station_is_active.return_value=True
        win.GetForegroundWindow.side_effect=[30,99]
        self.assertFalse(detectar(10,20,'ARY IV',100))
        win.PostMessage.assert_not_called()

    def test_cierre_duplicado_rechaza_pid_cambiado_sin_buscar_otra_instancia(self):
        bot=PolarisBot.__new__(PolarisBot)
        bot._pid_window=Mock(return_value=777)
        bot._find_title=Mock()
        with self.assertRaises(PolarisError):
            bot.cerrar_polaris_tras_solicitud('RFC DUPLICADO',objetivo=(10,100))
        bot._find_title.assert_not_called()

    def test_si_no_responde_el_aviso_termina_solo_el_polaris_del_borrador(self):
        win,_,ui=self.simular_aviso_rfc()
        win.PostMessage.side_effect=[OSError('No respondió el botón'),None]
        proceso=Mock()
        proceso.name.return_value='Polaris.exe'
        proceso.exe.return_value=''
        procesos=Mock()
        procesos.Process.return_value=proceso
        procesos.pid_exists.return_value=False
        self.bot._pid_window.return_value=100
        self.bot.cerrar_polaris_tras_solicitud=PolarisBot.cerrar_polaris_tras_solicitud.__get__(self.bot)
        a=self.http('/solicitudes',alta('A'),1,201)
        with patch.dict('sys.modules',psutil=procesos), \
             patch('arybot.polaris.win32con',Mock(WM_CLOSE=16),create=True), \
             patch('arybot.polaris.time.monotonic',side_effect=[1,5]), \
             patch('arybot.polaris.time.sleep'):
            self.assertTrue(self.q.ejecutar_una())
        self.assertEqual([c.args for c in win.PostMessage.call_args_list],[(34,0xF5,0,0),(10,16,0,0)])
        procesos.Process.assert_called_once_with(100)
        proceso.terminate.assert_called_once()
        proceso.kill.assert_not_called()
        ui.aceptar.assert_not_called()
        self.assertEqual(self.estado(a),'REVISION_REQUERIDA')
        self.assertFalse(self.q.store.status()['pausada'])

    def test_otro_aviso_no_se_clasifica_como_rfc_duplicado(self):
        win,textos,ui=self.simular_aviso_rfc()
        textos[32]='¿Desea guardar los cambios?'
        a=self.http('/solicitudes',alta('A'),1,201)
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.http('/estado',{'seguimiento':a['seguimiento']})['codigo_cliente'],'')
        win.PostMessage.assert_not_called()
        ui.aceptar.assert_not_called()
        self.bot.cerrar_polaris_tras_solicitud.assert_not_called()

    def test_cancelacion_de_borrador_propio_y_continuacion(self):
        ui=Mock()
        ui.snapshot.return_value=dict(rfc='',numero='',nombre='',idcif='',correo='')
        def escribir(main,form,key,value):
            ui.snapshot.return_value[key]=value
        ui.escribir.side_effect=escribir
        ui.seleccionar_regimen.side_effect=AltaClienteError('Fallo de selección')
        ui.cancelar_nuevo.return_value=True
        self.q.alta=AltaClientes(self.bot,ui=ui)
        a=self.http('/solicitudes',alta('A'),1,201)
        dos,_=self.q.encolar_factura(factura(923),safe=False)
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.estado(a),'REVISION_REQUERIDA')
        fila=next(j for j in self.q.store.list() if j['tipo']=='ALTA')
        self.assertIn('ALTA EFECTIVO 5/7',fila['motivo'])
        self.assertIn('régimen fiscal',fila['motivo'])
        ui.aceptar.assert_not_called()
        ui.cancelar_nuevo.assert_called_once()
        self.assertFalse(self.q.store.status()['pausada'])
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.q.store.get(dos['id'])['estado'],'ENVIO_SOLICITADO')

    def test_nunca_cancela_edicion_ajena(self):
        ui=Mock()
        ui.proteger_edicion_abierta.side_effect=AltaClienteError('Edición del operador')
        self.q.alta=AltaClientes(self.bot,ui=ui)
        self.http('/solicitudes',alta('A'),1,201)
        self.assertTrue(self.q.ejecutar_una())
        ui.nuevo.assert_not_called()
        ui.cancelar_nuevo.assert_not_called()
        self.bot.cerrar_polaris_tras_solicitud.assert_not_called()

    def test_aceptar_incierto_no_vuelve_a_guardar_y_pasa_a_la_siguiente(self):
        def fallo(*args,**kwargs):
            self.bot.etapa_alerta='ALTA: Aceptar solicitado / verificación de guardado'
            raise AltaClienteError('Número no confirmado')
        self.alta.registrar.side_effect=fallo
        self.http('/solicitudes',alta('A'),1,201)
        dos,_=self.q.encolar_factura(factura(124),safe=False)
        self.assertTrue(self.q.ejecutar_una())
        self.bot.cerrar_polaris_tras_solicitud.assert_not_called()
        self.alta.cancelar_borrador_fallido.assert_not_called()
        self.assertTrue(self.q.ejecutar_una())
        self.alta.registrar.assert_called_once()
        self.assertEqual(self.q.store.get(dos['id'])['estado'],'ENVIO_SOLICITADO')

    def test_alta_incierta_cierra_consulta_sin_esperar_otra_solicitud(self):
        def fallo(*args,**kwargs):
            self.bot.etapa_alerta='ALTA: Aceptar solicitado / verificación de guardado'
            raise AltaClienteError('Número no confirmado')
        self.alta.registrar.side_effect=fallo
        self.bot.pantalla_libre_para_nueva_solicitud.return_value=False
        a=self.http('/solicitudes',alta('A'),1,201)
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.estado(a),'REVISION_REQUERIDA')
        self.assertTrue(self.q.store.status()['pausada'])
        def cerrar_consulta():
            self.bot.pantalla_libre_para_nueva_solicitud.return_value=True
            return True
        self.bot.cerrar_consulta_clientes_si_segura.side_effect=cerrar_consulta
        self.assertFalse(self.q.ejecutar_una())  # Sin otra petición, también limpia.
        self.assertFalse(self.q.store.status()['pausada'])
        self.assertEqual(self.estado(a),'REVISION_REQUERIDA')
        dos,_=self.q.encolar_factura(factura(125),safe=False)
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.q.store.get(dos['id'])['estado'],'ENVIO_SOLICITADO')
        self.alta.registrar.assert_called_once()

    def test_reinicio_recupera_consulta_de_alta_anterior(self):
        def fallo(*args,**kwargs):
            self.bot.etapa_alerta='ALTA EFECTIVO 2/7: abriendo Clientes de Efectivo.'
            raise AltaClienteError('RFC ya visible')
        self.alta.registrar.side_effect=fallo
        self.bot.pantalla_libre_para_nueva_solicitud.return_value=False
        a=self.http('/solicitudes',alta('A'),1,201)
        self.assertTrue(self.q.ejecutar_una())
        self.assertEqual(self.estado(a),'REVISION_REQUERIDA')
        def cerrar_consulta():
            self.bot.pantalla_libre_para_nueva_solicitud.return_value=True
            return True
        self.bot.cerrar_consulta_clientes_si_segura.side_effect=cerrar_consulta
        reiniciada=ColaOperaciones(self.base,self.cfg,self.bot,Mock(),alta=self.alta,avisos=Mock())
        self.addCleanup(reiniciada.detener)
        self.assertFalse(reiniciada.ejecutar_una())
        self.assertFalse(reiniciada.store.status()['pausada'])
        self.assertEqual(self.estado(a),'REVISION_REQUERIDA')
        self.alta.registrar.assert_called_once()

    def test_error_fiscal_no_acciona_cierre_de_clientes(self):
        self.bot.invoice.side_effect=RuntimeError('Timbrado incierto')
        self.bot.etapa_alerta='TIMBRADO: comprobación'
        self.bot.pantalla_libre_para_nueva_solicitud.return_value=False
        uno,_=self.q.encolar_factura(factura(130),safe=False)
        dos,_=self.q.encolar_factura(factura(131),safe=False)
        self.assertTrue(self.q.ejecutar_una())
        self.assertFalse(self.q.ejecutar_una())
        self.bot.cerrar_consulta_clientes_si_segura.assert_not_called()
        self.assertEqual(self.q.store.get(uno['id'])['estado'],'REVISION_REQUERIDA')
        self.assertEqual(self.q.store.get(dos['id'])['estado'],'EN_COLA')


class CierreConsultaClientes(TestCase):
    def setUp(self):
        self.bot=Mock(pcfg={'ventana_principal_regex':'Polaris'},_lock=threading.Lock())
        self.bot._find_title.return_value=10
        self.bot._invoice_window.return_value=None
        self.bot._pid_window.return_value=100
        self.bot._has_unsaved_prompt.return_value=None
        self.bot._window_exists_visible.side_effect=lambda h:h in self.visible
        self.visible={10,20,21,22,23,24,25}
        self.popups=[(0,0,20,'Clientes de Efectivo','TForm',None)]
        self.bot._popup_candidates.side_effect=lambda main:list(self.popups)
        self.bot._cleanup_windows.side_effect=lambda main:list(self.visible)
        self.bot._cleanup_form_kind.side_effect=lambda main,h: (True,'Clientes de Efectivo','TForm',None,True,False) if h==20 else None
        self.bot.cerrar_polaris_tras_solicitud.return_value=True
        self.ui=Mock()
        self.ui._form.return_value=20
        self.ui._mode_text.return_value='BROWSERECORD'
        self.ui._find_button.side_effect=lambda form,name:{'Aceptar':21,'Cancelar':22,'Cerrar':23,'Nuevo':24,'Editar':25}[name]
        self.win=Mock()
        self.enabled={10,20,23,24,25}
        self.win.IsWindowEnabled.side_effect=lambda h:h in self.enabled
        def post(h,msg,*args):
            if h==23 and msg==0xF5:
                self.visible.discard(20)
                self.popups.clear()
        self.win.PostMessage.side_effect=post
        for target,value in [('arybot.alta_clientes.PantallaAlta',Mock(return_value=self.ui)),
                             ('arybot.polaris.win32gui',self.win)]:
            p=patch(target,value,create=True)
            p.start();self.addCleanup(p.stop)

    def cerrar(self):
        # Sin mecanismo de cierre, la consulta no se libera (regresión original).
        metodo=getattr(PolarisBot,'cerrar_consulta_clientes_si_segura',None)
        return metodo(self.bot) if metodo else False

    def test_consulta_cierra_boton_exacto_y_sesion_validada(self):
        self.assertTrue(self.cerrar())
        self.assertNotIn(20,self.visible)
        self.win.PostMessage.assert_called_once_with(23,0xF5,0,0)
        self.bot.cerrar_polaris_tras_solicitud.assert_called_once_with('CONSULTA DE CLIENTES',objetivo=(10,100))

    def test_consulta_sin_barra_legible_con_botones_de_consulta(self):
        self.ui._mode_text.return_value=''
        self.assertTrue(self.cerrar())
        self.win.PostMessage.assert_called_once_with(23,0xF5,0,0)

    def test_modo_ilegible_sin_nuevo_habilitado_no_se_cierra(self):
        self.ui._mode_text.return_value=''
        self.enabled.discard(24)
        self.assertFalse(self.cerrar())
        self.win.PostMessage.assert_not_called()

    def test_cerrar_boton_sin_respuesta_usa_cierre_normal_de_formulario(self):
        def post(h,msg,*args):
            if h==20 and msg==0x10:
                self.visible.discard(20)
                self.popups.clear()
        self.win.PostMessage.side_effect=post
        with patch('arybot.polaris.time.sleep'):
            self.assertTrue(self.cerrar())
        self.assertEqual([c.args for c in self.win.PostMessage.call_args_list],
                         [(23,0xF5,0,0),(20,0x10,0,0)])

    def test_edicion_no_se_cierra(self):
        self.ui._mode_text.return_value='EDITRECORD'
        self.enabled.add(21)
        self.assertFalse(self.cerrar())
        self.win.PostMessage.assert_not_called()
        self.bot.cerrar_polaris_tras_solicitud.assert_not_called()

    def test_consulta_con_aceptar_habilitado_no_se_cierra(self):
        self.enabled.add(21)
        self.assertFalse(self.cerrar())
        self.win.PostMessage.assert_not_called()

    def test_consulta_con_cancelar_habilitado_no_se_cierra(self):
        self.enabled.add(22)
        self.assertFalse(self.cerrar())
        self.win.PostMessage.assert_not_called()

    def test_consulta_con_aviso_no_se_cierra(self):
        self.bot._has_unsaved_prompt.return_value=30
        self.assertFalse(self.cerrar())
        self.win.PostMessage.assert_not_called()

    def test_consulta_con_factura_abierta_no_se_cierra(self):
        self.bot._invoice_window.return_value=30
        self.assertFalse(self.cerrar())
        self.win.PostMessage.assert_not_called()

    def test_consulta_de_otro_proceso_no_se_cierra(self):
        self.bot._pid_window.side_effect=lambda h:200 if h==20 else 100
        self.assertFalse(self.cerrar())
        self.win.PostMessage.assert_not_called()

    def test_no_cierra_polaris_si_aparece_un_aviso_al_cerrar_ficha(self):
        def post(*args):
            self.visible.discard(20)
            self.popups.clear()
            self.bot._has_unsaved_prompt.return_value=30
        self.win.PostMessage.side_effect=post
        self.assertFalse(self.cerrar())
        self.bot.cerrar_polaris_tras_solicitud.assert_not_called()
