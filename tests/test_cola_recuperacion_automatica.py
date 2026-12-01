"""Regresión: continuar tras error sin repetir un CFDI incierto."""
from unittest.mock import Mock
from arybot.cola_operaciones import ColaOperaciones
from arybot.cola_local import ColaLocal
from arybot.cola_modelo import SolicitudDuplicada
import pytest

def test_recuperacion_tras_cierre_fallido(tmp_path):
    bot=Mock()
    bot.polaris_cerrado_verificado.return_value=True
    q=ColaOperaciones(tmp_path, {'app':{'modo_prueba':False}}, bot, Mock(), avisos=Mock())
    store=q.store
    first,_=store.enqueue('FACTURA',{},source='Formulario',safe=False,clave='a')
    second,_=store.enqueue('FACTURA',{},source='Formulario',safe=False,clave='b')
    store.resume()
    assert store.claim()['id']==first['id']
    store.finish(first['id'],'REVISION_REQUERIDA',reason='Error previo a la emisión')
    store.reservar_recuperacion(first['id'])
    assert store.claim() is None
    assert q._recuperar_pantalla_automaticamente()
    assert store.get(first['id'])['estado']=='REVISION_REQUERIDA'
    assert store.claim()['id']==second['id']

def test_incierta_no_repite_y_no_cierra_proceso(tmp_path):
    bot=Mock()
    bot.polaris_cerrado_verificado.return_value=False
    q=ColaOperaciones(tmp_path, {'app':{'modo_prueba':False}}, bot, Mock(), avisos=Mock())
    store=q.store
    first,_=store.enqueue('FACTURA',{},source='Formulario',safe=False,clave='a')
    second,_=store.enqueue('FACTURA',{},source='Formulario',safe=False,clave='b')
    store.resume()
    assert store.claim()['id']==first['id']
    store.finish(first['id'],'REVISION_REQUERIDA',hold=True,riesgo=True,reason='Posible CFDI')
    store.reservar_recuperacion(first['id'],incierta=True)
    assert not q._recuperar_pantalla_automaticamente()
    assert store.claim() is None
    bot.cerrar_polaris_tras_solicitud.assert_not_called()
    bot.polaris_cerrado_verificado.return_value=True
    q._last_recovery_probe=-100
    assert q._recuperar_pantalla_automaticamente()
    assert store.get(first['id'])['riesgo_cfdi']==1
    with pytest.raises(SolicitudDuplicada):
        store.enqueue('FACTURA',{},source='Formulario',safe=False,clave='a')
    assert store.claim()['id']==second['id']
    bot.cerrar_polaris_tras_solicitud.assert_not_called()

def test_pausa_operador_no_se_salta(tmp_path):
    bot=Mock()
    q=ColaOperaciones(tmp_path,{'app':{}},bot,Mock(),avisos=Mock())
    q.store.reservar_recuperacion('a')
    q.pausar()
    assert not q._recuperar_pantalla_automaticamente()
    bot.polaris_cerrado_verificado.assert_not_called()


def test_plazo_cooperativo():
    from arybot.plazo_operacion import plazo, comprobar_plazo, PlazoOperacionAgotado
    token=plazo.set(0)
    try:
        with pytest.raises(PlazoOperacionAgotado):
            comprobar_plazo()
    finally:
        plazo.reset(token)
    comprobar_plazo()

def test_reinicio_protege_activa_sin_repetir(tmp_path):
    store=ColaLocal(tmp_path)
    first,_=store.enqueue('FACTURA',{},source='Formulario',safe=False,clave='a')
    store.resume()
    store.claim()
    store.recover()
    assert store.get(first['id'])['riesgo_cfdi']==1
    assert store.meta('recuperacion_automatica')=='incierta:'+first['id']
    assert store.claim() is None
