"""Regresión de Polaris VCL: CP requiere salir del control; no cerrar Insert Record.
No realiza altas, operaciones de SQL ni llamadas a Windows.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch
from arybot.alta_clientes import PantallaAlta
from arybot.cliente_model import AltaCliente, AltaClienteError
from arybot.cola_operaciones import ColaOperaciones


class TransicionPostalTests(TestCase):
    def test_sale_a_idcif_sin_escribir_y_confirma_cp(self):
        ui=PantallaAlta.__new__(PantallaAlta)
        ui.bot=Mock()
        ui.exigir_nuevo=Mock()
        ui._guard=Mock()
        ui._field=Mock(side_effect=lambda main,form,name,**kw: (11 if name=='idcif' else 12,0,0))
        ui._enfocar_campo=Mock()
        ui._verificar_foco=Mock()
        ui._read=Mock(side_effect=lambda h: '' if h==11 else '01234')
        with patch('arybot.alta_clientes.time.sleep'):
            ui.validar_codigo_postal_manual(1,2,'01234')
        ui._enfocar_campo.assert_called_once_with(1,2,'idcif',11)
        self.assertEqual(ui._verificar_foco.call_count,2)
        self.assertEqual(ui._read.call_count,4)

    def test_idcif_inesperado_no_pasa(self):
        ui=PantallaAlta.__new__(PantallaAlta)
        ui.exigir_nuevo=Mock();ui._guard=Mock();ui._field=Mock(return_value=(11,0,0))
        ui._enfocar_campo=Mock();ui._verificar_foco=Mock();ui._read=Mock(return_value='12345678901')
        with patch('arybot.alta_clientes.time.sleep'), self.assertRaisesRegex(AltaClienteError,'idCIF'):
            ui.validar_codigo_postal_manual(1,2,'01234')

    def test_regimen_cerrado_end_confirma_opcion_sin_enter(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta);ui._verificar_foco_regimen=Mock()
        ui._lista_regimen=Mock(return_value=None)
        ui._regimen_actual=Mock(return_value='REGIMEN SIMPLIFICADO DE CONFIANZA')
        keys=Mock()
        with patch.object(m.pmod,'pyautogui',keys,create=True),patch('arybot.alta_clientes.time.sleep'):
            self.assertTrue(ui._seleccionar_regimen_cerrado(1,2,3,'REGIMENSIMPLIFICADODECONFIANZA'))
        keys.press.assert_called_once_with('end')

    def test_regimen_cerrado_busca_valor_intermedio_sin_guardar(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta);ui._verificar_foco_regimen=Mock();ui._lista_regimen=Mock(return_value=None)
        ui._regimen_actual=Mock(side_effect=['REGIMEN SIMPLIFICADO DE CONFIANZA','GENERAL DE LEY PERSONAS MORALES','ARRENDAMIENTO'])
        keys=Mock()
        with patch.object(m.pmod,'pyautogui',keys,create=True),patch('arybot.alta_clientes.time.sleep'):
            self.assertTrue(ui._seleccionar_regimen_cerrado(1,2,3,'ARRENDAMIENTO'))
        self.assertEqual([c.args for c in keys.press.call_args_list],[('end',),('home',),('down',)])

    def test_regimen_si_tecla_abre_lista_cede_a_verificacion_especializada(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta);ui._verificar_foco_regimen=Mock()
        ui._lista_regimen=Mock(side_effect=[None,None,20]);ui._regimen_actual=Mock();keys=Mock()
        with patch.object(m.pmod,'pyautogui',keys,create=True),patch('arybot.alta_clientes.time.sleep'):
            self.assertFalse(ui._seleccionar_regimen_cerrado(1,2,3,'REGIMENSIMPLIFICADODECONFIANZA'))
        keys.press.assert_called_once_with('end');ui._regimen_actual.assert_not_called()

    def test_regimen_apertura_alternativa_f4_si_no_hay_dropdown(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta);ui._verificar_foco_regimen=Mock()
        state={'open':False};ui._lista_regimen=Mock(side_effect=lambda *a:20 if state['open'] else None)
        keys=Mock();keys.press.side_effect=lambda key:state.update(open=key=='f4')
        with patch.object(m.pmod,'pyautogui',keys,create=True),patch('arybot.alta_clientes.time.sleep'):
            self.assertEqual(ui._abrir_lista_regimen(1,2,3),20)
        keys.press.assert_called_once_with('f4');keys.click.assert_not_called()

    def test_regimen_apertura_alt_abajo_si_f4_no_abre(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta);ui._verificar_foco_regimen=Mock();ui._ventanas_cerca_regimen=Mock(return_value=[])
        state={'open':False};ui._lista_regimen=Mock(side_effect=lambda *a:20 if state['open'] else None)
        keys=Mock();keys.hotkey.side_effect=lambda *keys:state.update(open=True)
        with patch.object(m.pmod,'pyautogui',keys,create=True),patch('arybot.alta_clientes.time.sleep'):
            self.assertEqual(ui._abrir_lista_regimen(1,2,3),20)
        keys.press.assert_called_once_with('f4');keys.hotkey.assert_called_once_with('alt','down');keys.click.assert_not_called()

    def test_combo_vcl_conserva_etiqueta_anterior_hasta_confirmar(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta)
        ui._verificar_foco_regimen=Mock()
        opciones=['GENERAL DE LEY PERSONAS MORALES','ARRENDAMIENTO','REGIMEN SIMPLIFICADO DE CONFIANZA']
        state={'open':True,'highlight':0,'selected':0}
        ui._lista_regimen=Mock(side_effect=lambda *args: 20 if state['open'] else None)
        def abrir(*args):
            state['open']=True;state['highlight']=state['selected'];return 20
        ui._abrir_lista_regimen=Mock(side_effect=abrir)
        ui._regimen_actual=Mock(side_effect=lambda h:opciones[state['selected']])
        def tecla(key):
            assert state['open'],'No se envían teclas a formulario cerrado'
            if key=='home':state['highlight']=0
            if key=='end':state['highlight']=len(opciones)-1
            if key=='down':state['highlight']=min(len(opciones)-1,state['highlight']+1)
            if key=='enter':state['selected']=state['highlight'];state['open']=False
        keys=Mock();keys.press.side_effect=tecla
        with patch.object(m.pmod,'pyautogui',keys,create=True),patch('arybot.alta_clientes.time.sleep'),patch('arybot.factura_captura.LecturaCombo') as combo:
            combo.return_value.opciones.side_effect=RuntimeError('VCL sin catálogo estándar')
            ui._regimen_por_teclado(1,2,3,'REGIMENSIMPLIFICADODECONFIANZA')
        self.assertEqual(state['selected'],2)
        self.assertFalse(state['open'])
        self.assertEqual([c.args for c in keys.press.call_args_list],[('end',),('enter',)])

    def test_combo_vcl_busca_un_regimen_intermedio_y_verifica_texto_real(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta);ui._verificar_foco_regimen=Mock()
        valores=['GENERAL DE LEY PERSONAS MORALES','ARRENDAMIENTO','REGIMEN SIMPLIFICADO DE CONFIANZA']
        state={'open':False,'index':0,'value':0}
        def abrir(*a):state.update(open=True,index=state['value']);return 20
        def tecla(key):
            assert state['open']
            if key=='end':state['index']=2
            elif key=='home':state['index']=0
            elif key=='down':state['index']=min(2,state['index']+1)
            elif key=='enter':state.update(open=False,value=state['index'])
        ui._abrir_lista_regimen=Mock(side_effect=abrir)
        ui._lista_regimen=Mock(side_effect=lambda *a:20 if state['open'] else None)
        ui._regimen_actual=Mock(side_effect=lambda h:valores[state['value']])
        keys=Mock();keys.press.side_effect=tecla
        with patch.object(m.pmod,'pyautogui',keys,create=True),patch('arybot.alta_clientes.time.sleep'),patch('arybot.factura_captura.LecturaCombo') as combo:
            combo.return_value.opciones.side_effect=RuntimeError('VCL')
            ui._regimen_por_teclado(1,2,3,'ARRENDAMIENTO')
        self.assertEqual(state['value'],1)
        self.assertFalse(state['open'])

    def test_no_envia_enter_si_lista_ya_no_esta_abierta(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta);ui._verificar_foco_regimen=Mock()
        ui._lista_regimen=Mock(return_value=None);keys=Mock()
        with patch.object(m.pmod,'pyautogui',keys,create=True),self.assertRaisesRegex(AltaClienteError,'se cerró'):
            ui._confirmar_lista_regimen(1,2,3,20)
        keys.press.assert_not_called()

    def test_no_envia_enter_si_lista_cambio(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta);ui._verificar_foco_regimen=Mock()
        ui._lista_regimen=Mock(return_value=21);keys=Mock()
        with patch.object(m.pmod,'pyautogui',keys,create=True),self.assertRaises(AltaClienteError):
            ui._confirmar_lista_regimen(1,2,3,20)
        keys.press.assert_not_called()

    def test_lista_vcl_anclada_y_visible_no_acepta_una_ventana_ajena(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta);ui.bot=Mock()
        def rect(l,t,r,b):return SimpleNamespace(left=l,top=t,right=r,bottom=b,width=r-l,height=b-t)
        rects={3:rect(100,100,400,120),20:rect(100,120,400,260),21:rect(100,120,400,260),22:rect(100,300,400,430)}
        ui.bot._rect.side_effect=lambda h:rects[h]
        ui.bot._enum.return_value=[20,21,22]
        ui.bot._window_exists_visible.return_value=True
        ui.bot._is_descendant_or_same.side_effect=lambda parent,child:parent==child
        ui.bot._same_polaris_process.side_effect=lambda main,h:h!=21
        ui.bot._class_name.side_effect=lambda h:'TPopupDataList' if h in (20,21,22) else 'TDBLookupComboBox'
        api=Mock();api.WindowFromPoint.side_effect=lambda pt:20 if 120<=pt[1]<=260 else 0
        api.GetParent.return_value=0;api.IsWindowEnabled.return_value=True
        with patch.object(m.pmod,'win32gui',api,create=True):
            self.assertEqual(ui._lista_regimen(1,2,3),20)
        ui.bot._enum.return_value=[21,22];api.WindowFromPoint.side_effect=None;api.WindowFromPoint.return_value=21
        with patch.object(m.pmod,'win32gui',api,create=True):
            self.assertIsNone(ui._lista_regimen(1,2,3))

    def test_lectura_regimen_no_usa_lista_completa(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta)
        ui._texto=Mock();ui._texto.leer.return_value=''
        wrapper=Mock();wrapper.selected_text.return_value='';wrapper.texts.return_value=['','REGIMEN SIMPLIFICADO DE CONFIANZA']
        desktop=Mock();desktop.window.return_value.wrapper_object.return_value=wrapper
        api=Mock();api.GetWindowText.return_value=''
        with patch.object(m.pmod,'Desktop',return_value=desktop,create=True),patch.object(m.pmod,'win32gui',api,create=True):
            self.assertEqual(ui._regimen_actual(3),'')
        wrapper.texts.assert_not_called()

    def test_selector_nativo_confirma_despues_de_salir(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta)
        ui.exigir_nuevo=Mock();ui._regimen_control=Mock(return_value=3)
        values=['ARRENDAMIENTO','REGIMEN SIMPLIFICADO DE CONFIANZA']
        ui._regimen_actual=Mock(return_value=values[0]);ui._enfocar_regimen=Mock();ui._verificar_foco_regimen=Mock()
        ui.verificar_regimen=Mock(return_value=True);ui._field=Mock(return_value=(4,0,0));ui._enfocar_campo=Mock()
        combo=Mock();combo.item_texts.return_value=values
        desktop=Mock();desktop.window.return_value.wrapper_object.return_value=combo
        with patch.object(m.pmod,'Desktop',return_value=desktop,create=True),patch('arybot.alta_clientes.time.sleep'):
            ui.seleccionar_regimen(1,2,'626')
        combo.select.assert_called_once_with(values[1]);ui._enfocar_campo.assert_called_once_with(1,2,'correo',4)
        self.assertEqual(ui.verificar_regimen.call_count,2)


class ColaAltaTests(TestCase):
    def test_fallo_con_captura_ajena_espera_solo_mientras_polaris_este_ocupado(self):
        with TemporaryDirectory() as folder:
            bot=Mock();alta=Mock();avisos=Mock();cfg={'app':{'modo_prueba':False}}
            def fail(*args,**kwargs):
                bot.etapa_alerta='ALTA EFECTIVO 5/7: validando el código postal'
                raise AltaClienteError('No se pudo validar el CP')
            alta.registrar.side_effect=fail
            bot.pantalla_libre_para_nueva_solicitud.return_value=False
            q=ColaOperaciones(Path(folder),cfg,bot,Mock(),alta=alta,avisos=avisos)
            sol=AltaCliente.crear('ARY IV','AAAA010101AAA','','','demo@example.com',
                                 razon_social='CLIENTE DEMO',codigo_postal='01234',regimen_fiscal='626')
            row,_=q.encolar_alta(sol,safe=False)
            q.iniciar_cola()
            self.assertTrue(q.ejecutar_una())
            self.assertEqual(q.store.get(row['id'])['estado'],'REVISION_REQUERIDA')
            self.assertFalse(q.store.status()['bloqueo'])
            self.assertEqual(q.store.meta('pendiente_comprobar_polaris'),'1')
            bot.cerrar_polaris_tras_solicitud.assert_not_called()
            alta.liberar.assert_not_called()
            nueva=AltaCliente.crear('ARY IV','BBBB010101BBB','','','demo@example.com',
                                   razon_social='OTRO DEMO',codigo_postal='01234',regimen_fiscal='626')
            otro,_=q.encolar_alta(nueva,safe=False)
            self.assertFalse(q.ejecutar_una())
            self.assertEqual(q.store.get(otro['id'])['estado'],'EN_COLA')
            bot.pantalla_libre_para_nueva_solicitud.return_value=True
            alta.registrar.side_effect=None
            alta.registrar.return_value={'numero_cliente':'12'}
            q._last_auto_probe=0
            self.assertTrue(q.ejecutar_una())
            self.assertEqual(q.store.get(otro['id'])['estado'],'ALTA_CONFIRMADA')
            self.assertEqual(q.store.get(row['id'])['estado'],'REVISION_REQUERIDA')
            self.assertEqual(alta.registrar.call_count,2)
            q.detener()

if __name__=='__main__':main()
