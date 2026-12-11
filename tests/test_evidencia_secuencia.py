from io import BytesIO
from types import SimpleNamespace
from PIL import Image
from arybot import evidencia_secuencia as ev
import sqlite3

def png(color):
    out=BytesIO()
    Image.new('RGB',(200,100),color).save(out,format='PNG')
    return out.getvalue()

def test_buffer_only_verified_stage_and_sealed():
    bot=SimpleNamespace(etapa_alerta='FACTURACION: comprobaciones previas')
    time=[0]
    recorder=ev.Secuencia(bot,capture=lambda _:png('red'),clock=lambda:time[0])
    recorder.muestra()
    assert not recorder.frames
    bot.etapa_alerta='FACTURACION: agregar folio'
    for n in range(30):
        time[0]=n
        recorder.muestra()
    frames=recorder.detener()
    assert len(frames)==20 and frames[0][0]==10
    recorder.muestra()
    assert list(recorder.frames)==frames

def test_gif_persisted_by_exact_job(tmp_path):
    frames=[(0,'FACTURACION: agregar folio',png('red')),(1,'FALLO: ENVIO_CORREO: Aceptar envío',png('blue'))]
    assert ev.persistir(tmp_path,'a'*32,'ENVIO_CORREO: Aceptar envío',frames)
    with sqlite3.connect(ev.ruta(tmp_path)) as c:
        row=c.execute('SELECT id,cuadros,gif,enviado FROM clips').fetchone()
    assert row[0]=='a'*32 and row[1]==2 and row[3]==0
    with Image.open(BytesIO(row[2])) as img:
        assert img.format=='GIF' and img.n_frames==2
    assert not ev.persistir(tmp_path,'bad','FALLO',frames)

def test_no_capture_no_fake_clip(tmp_path):
    assert not ev.guardar_fallo(tmp_path,'a'*32,'FACTURACION: agregar folio',[])
    assert not ev.ruta(tmp_path).exists()
