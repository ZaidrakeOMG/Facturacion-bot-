"""Simulación de la ventana VCL. No toca la VM ni registra clientes."""
from unittest import TestCase
from unittest.mock import Mock, patch

from arybot import alta_clientes as alta
from arybot.cliente_model import AltaClienteError
from arybot.polaris import Rect


class RegimenVCL(TestCase):
    def setUp(self):
        self.bot=Mock()
        self.ui=alta.PantallaAlta(self.bot,texto=Mock())
        self.ui._texto.leer.return_value=''
        self.ui.exigir_nuevo=Mock()
        self.ui._guard=Mock()
        self.ui._regimen_control=Mock(return_value=3)
        self.ui._focus_handle=Mock(return_value=3)
        self.ui._field=Mock(return_value=(4,0,0))
        self.ui._enfocar_campo=Mock()
        self.ui._diagnosticar_controles=Mock()
        self.ui._lista_combo_windows=Mock(return_value=None)
        self.api=Mock()
        self.keys=Mock()
        self.clase='TVclListaFiscal'
        self.abierta=False
        self.filas=['GENERAL DE LEY PERSONAS MORALES','ARRENDAMIENTO','REGIMEN SIMPLIFICADO DE CONFIANZA']
        self.actual=''
        self.indice=0
        self.bot._class_name.side_effect=lambda h: {3:'TDBLookupComboBox',20:self.clase}.get(h,'TForm')
        self.rects={3:Rect(803,607,1071,623),20:Rect(803,623,1071,748)}
        self.bot._rect.side_effect=lambda h:self.rects[h]
        self.bot._enum.side_effect=lambda:[1,20] if self.abierta else [1]
        self.bot._window_exists_visible.side_effect=lambda h:h!=20 or self.abierta
        self.bot._same_polaris_process.return_value=True
        self.bot._is_descendant_or_same.side_effect=lambda p,c:p==c or (p,c)==(2,3)
        self.api.GetWindowLong.return_value=0x80200000 # WS_POPUP | WS_VSCROLL
        self.api.GetParent.return_value=0
        self.api.GetForegroundWindow.return_value=1
        self.api.GetWindowText.side_effect=lambda h:self.actual if h==3 else ''
        self.api.WindowFromPoint.side_effect=self.punto
        self.api.IsWindowEnabled.return_value=True
        self.keys.click.side_effect=self.click
        self.keys.press.side_effect=self.tecla
        desktop=Mock()
        combo=desktop.window.return_value.wrapper_object.return_value
        combo.selected_text.return_value=''
        combo.item_texts.side_effect=AttributeError('sin CB_GETCOUNT')
        for ctx in (patch.object(alta.pmod,'win32gui',self.api,create=True),
                    patch.object(alta.pmod,'pyautogui',self.keys,create=True),
                    patch.object(alta.pmod,'Desktop',return_value=desktop,create=True),
                    patch.object(alta.time,'sleep'),
                    patch('arybot.factura_captura.LecturaCombo')):
            obj=ctx.start()
            self.addCleanup(ctx.stop)
        obj.return_value.opciones.side_effect=RuntimeError('no estándar')

    def punto(self,pt):
        x,y=pt
        if 607<=y<623:return 3
        if self.abierta and 623<=y<748:return 20
        return 2

    def click(self,x,y):
        self.assertEqual(self.punto((x,y)),3)
        self.abierta=not self.abierta

    def tecla(self,key):
        self.assertTrue(self.abierta,'tecla sobre el formulario')
        if key=='end': self.indice=len(self.filas)-1
        elif key=='home':self.indice=0
        elif key=='down':self.indice+=1
        elif key=='enter':
            self.actual=self.filas[self.indice]
            self.abierta=False
        else: self.fail('Ya se abrió la lista, no se debe alternar con '+key)

    def test_un_clic_abre_lista_sin_clase_estandar_y_confirma_antes_del_correo(self):
        self.ui.seleccionar_regimen(1,2,'626')
        self.assertEqual(self.actual,self.filas[-1])
        self.assertFalse(self.abierta)
        self.assertEqual(self.keys.click.call_count,1)
        self.keys.hotkey.assert_not_called()
        self.ui._enfocar_campo.assert_called_once_with(1,2,'correo',4)

    def test_ventana_de_otro_proceso_o_dialogo_no_es_lista(self):
        self.abierta=True
        self.bot._same_polaris_process.side_effect=lambda m,w:w!=20
        self.assertIsNone(self.ui._lista_regimen(1,2,3))
        self.bot._same_polaris_process.side_effect=None
        self.api.GetWindowLong.return_value=0x80C00000
        self.assertIsNone(self.ui._lista_regimen(1,2,3))

    def test_clave_con_descripcion_contradictoria_no_valida(self):
        self.actual='601 - REGIMEN SIMPLIFICADO DE CONFIANZA'
        with self.assertRaises(AltaClienteError):
            self.ui.verificar_regimen(1,2,'626')

    def test_ya_desplegada_no_se_alterna_ni_se_cambia_de_ventana(self):
        self.abierta=True
        self.clase='TPopupDataList'
        self.ui.seleccionar_regimen(1,2,'626')
        self.assertEqual(self.actual,self.filas[-1])
        self.keys.click.assert_not_called()
        self.keys.hotkey.assert_not_called()

    def test_si_desaparece_el_popup_no_pulsa_enter_ni_correo(self):
        def cerrar(tecla):
            self.assertEqual(tecla,'end')
            self.abierta=False
        self.keys.press.side_effect=cerrar
        with self.assertRaisesRegex(AltaClienteError,'se cerró'):
            self.ui.seleccionar_regimen(1,2,'626')
        self.keys.press.assert_called_once_with('end')
        self.ui._enfocar_campo.assert_not_called()

    def test_valor_vcl_dibujado_se_verifica_despues_de_confirmar_y_al_salir(self):
        from PIL import Image
        self.api.GetWindowText.side_effect=lambda h:''
        self.keys.screenshot.return_value=Image.new('RGB',(268,16),'white')
        def leer(imagen):
            self.assertFalse(self.abierta)
            return self.actual
        with patch('arybot.regimen_visual.leer_selector',side_effect=leer) as lectura:
            self.ui.seleccionar_regimen(1,2,'626')
        self.assertGreaterEqual(lectura.call_count,3)
        self.assertTrue(all(c.kwargs=={'region':(803,607,268,16)}
                            for c in self.keys.screenshot.call_args_list))
        self.ui._enfocar_campo.assert_called_once_with(1,2,'correo',4)

    def test_valor_largo_accesible_sin_ocr(self):
        from arybot.regimen_fiscal import texto_regimen
        uia=alta.pmod.Desktop().window().wrapper_object()
        uia.iface_value.CurrentValue=texto_regimen('612')
        self.assertTrue(self.ui.verificar_regimen(1,2,'612'))
        self.keys.screenshot.assert_not_called()

    def test_imagen_cambiante_no_se_acepta_aunque_ocr_coincida(self):
        from PIL import Image
        a,b=(Image.new('RGB',(268,16),c) for c in ['white','blue'])
        self.keys.screenshot.side_effect=[a,b,a,b]
        with patch('arybot.regimen_visual.leer_selector',return_value=self.filas[-1]), \
                self.assertRaisesRegex(AltaClienteError,'cambió'):
            self.ui.verificar_regimen(1,2,'626')
        self.keys.press.assert_not_called()

    def test_no_confirma_lectura_anterior_si_polaris_cambia_al_salir(self):
        def perder_regimen(*args):
            self.actual=self.filas[0]
        self.ui._enfocar_campo.side_effect=perder_regimen
        with self.assertRaisesRegex(AltaClienteError,'no coincide'):
            self.ui.seleccionar_regimen(1,2,'626')
        self.assertEqual(self.keys.click.call_count,1)

    def test_campos_vacios_azul_y_blanco_no_lanzan_ocr(self):
        from PIL import Image
        from arybot.regimen_visual import leer_selector
        with patch('arybot.regimen_visual.subprocess.run') as ejecutar:
            for color in ['#0078d7','white']:
                self.assertEqual(leer_selector(Image.new('RGB',(312,19),color)),'')
        ejecutar.assert_not_called()

    def test_regimen_intermedio_sin_suponer_el_ultimo(self):
        def navegar(key):
            if key=='f4':
                self.assertFalse(self.abierta)
                self.abierta=True
            else:
                self.tecla(key)
        self.keys.press.side_effect=navegar
        self.ui.seleccionar_regimen(1,2,'606')
        self.assertEqual(self.actual,'ARRENDAMIENTO')
        self.assertEqual(self.keys.click.call_count,1)
        self.assertFalse(self.abierta)

    def test_apertura_lenta_sin_doble_clic(self):
        espera=[False,False,True]
        def mostrar(segundos):
            if espera:
                self.abierta=espera.pop(0)
        alta.time.sleep.side_effect=mostrar
        self.ui.seleccionar_regimen(1,2,'626')
        self.assertEqual(self.actual,self.filas[-1])
        self.assertEqual(self.keys.click.call_count,1)
        self.keys.hotkey.assert_not_called()
