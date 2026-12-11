from datetime import datetime
import sqlite3
from arybot import evidencia_sql as ev

def test_publicar_sin_captura(tmp_path,monkeypatch):
    calls=[]
    monkeypatch.setattr(ev,'guardar_sql',lambda *a:calls.append(a))
    ev.publicar_solicitud(tmp_path,'a'*32,'FACTURACION: fecha')
    assert calls==[('a'*32,'FACTURACION: fecha',None)]

def test_publicar_solo_captura_de_la_solicitud(tmp_path,monkeypatch):
    (tmp_path/'data').mkdir()
    p=tmp_path/'data'/'evidencias_facturacion.sqlite3'
    png=b'\x89PNG\r\n\x1a\nfixture'
    with sqlite3.connect(p) as c:
        c.execute('CREATE TABLE evidencia(solicitud,fecha,etapa,png)')
        c.execute('INSERT INTO evidencia VALUES(?,?,?,?)',('a'*32,'2026-12-11T12:00:00+00:00','FACTURACION: folio',png))
        c.execute('INSERT INTO evidencia VALUES(?,?,?,?)',('b'*32,'2026-12-11T12:00:00+00:00','OTRA',b'wrong'))
    calls=[]
    monkeypatch.setattr(ev,'guardar_sql',lambda *a:calls.append(a))
    ev.publicar_solicitud(tmp_path,'a'*32,'OTRA')
    assert calls==[('a'*32,'FACTURACION: folio',png,datetime.fromisoformat('2026-12-11T12:00:00+00:00'))]
