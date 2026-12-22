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

    def test_combo_vcl_solo_flechas_en_foco_y_opcion_leida(self):
        import arybot.alta_clientes as m
        ui=PantallaAlta.__new__(PantallaAlta)
        ui._enfocar_regimen=Mock();ui._verificar_foco_regimen=Mock()
        ui._regimen_actual=Mock(side_effect=['ARR endamiento','REGIMEN SIMPLIFICADO DE CONFIANZA'])
        keys=Mock()
        with patch.object(m.pmod,'pyautogui',keys,create=True),patch('arybot.alta_clientes.time.sleep'):
            ui._regimen_por_teclado(1,2,3,'REGIMENSIMPLIFICADODECONFIANZA')
        self.assertEqual([c.args for c in keys.press.call_args_list],[('home',),('down',)])
        ui._enfocar_regimen.assert_called_once_with(1,2,3)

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
    def test_fallo_con_captura_abierta_no_cierra_y_bloquea_siguiente(self):
        with TemporaryDirectory() as folder:
            bot=Mock();alta=Mock();avisos=Mock();cfg={'app':{'modo_prueba':False}}
            def fail(*args,**kwargs):
                bot.etapa_alerta='ALTA EFECTIVO 5/7: validando el código postal'
                raise AltaClienteError('No se pudo validar el CP')
            alta.registrar.side_effect=fail
            q=ColaOperaciones(Path(folder),cfg,bot,Mock(),alta=alta,avisos=avisos)
            sol=AltaCliente.crear('ARY IV','AAAA010101AAA','','','demo@example.com',
                                 razon_social='CLIENTE DEMO',codigo_postal='01234',regimen_fiscal='626')
            row,_=q.encolar_alta(sol,safe=False)
            q.iniciar_cola()
            self.assertTrue(q.ejecutar_una())
            self.assertEqual(q.store.get(row['id'])['estado'],'REVISION_REQUERIDA')
            self.assertEqual(q.store.status()['bloqueo'],row['id'])
            bot.cerrar_polaris_tras_solicitud.assert_not_called()
            alta.liberar.assert_not_called()
            self.assertFalse(q.ejecutar_una())
            q.detener()

if __name__=='__main__':main()
