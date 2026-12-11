import sqlite3
from arybot import evidencia_factura as ev

def test_evidencia_vinculada_a_solicitud_y_no_a_ruta(tmp_path, monkeypatch):
    ident='abcdef1234567890'
    png=b'\x89PNG\r\n\x1a\n' + b'fixture'
    monkeypatch.setattr(ev,'captura_polaris',lambda bot:png)
    assert ev.guardar(tmp_path,ident,'FACTURACION: agregar folio',None)
    assert ev.leer(tmp_path,ident[:12]) is None
    with sqlite3.connect(tmp_path/'data'/'cola_operaciones.sqlite3') as c:
        c.execute('CREATE TABLE trabajos(id TEXT,tipo TEXT,seguro INT)')
        c.execute('INSERT INTO trabajos VALUES (?,?,?)',(ident,'FACTURA',0))
    assert ev.leer(tmp_path,ident[:12])==png
    assert ev.leer(tmp_path,'../../secreto') is None
    with sqlite3.connect(tmp_path/'data'/'cola_operaciones.sqlite3') as c:
        c.execute('INSERT INTO trabajos VALUES (?,?,?)',(ident[:12]+'otro','FACTURA',0))
    assert ev.leer(tmp_path,ident[:12]) is None

def test_sin_imagen_no_inventa_evidencia(tmp_path,monkeypatch):
    monkeypatch.setattr(ev,'captura_polaris',lambda bot:None)
    assert not ev.guardar(tmp_path,'abcdef1234567890','ERROR',None)
    assert not ev.ruta(tmp_path).exists()
