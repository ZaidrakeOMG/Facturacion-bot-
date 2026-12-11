"""Secuencia privada de la ventana de Polaris (no vídeo del escritorio).
Se conserva sólo cuando falla una factura real; la publicación SQL no usa el consumidor.
"""
from collections import deque
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata

MAX_BYTES=8*1024*1024
MAX_FRAMES=20
KEEP_DAYS=30
KEEP_COUNT=100
_CAPTURE_LOCK=threading.Lock()

def ruta(base):
    return Path(base)/'data'/'evidencias_secuencia.sqlite3'

def _stage(bot):
    from .auditoria import etapa_segura
    return etapa_segura(getattr(bot,'etapa_alerta','') or '')

def _safe_stage(s):
    # Exclude preparation/login, unrelated windows and unknown operations.
    return s.startswith(('FACTURACION: buscar cliente','FACTURACION: forma de pago',
                         'FACTURACION: agregar folio','FACTURACION: fecha del ticket',
                         'TIMBRADO:', 'ENVIO_CORREO:'))

def _ascii(s):
    return unicodedata.normalize('NFKD',s).encode('ascii','ignore').decode('ascii')[:110]

def gif(frames):
    from PIL import Image, ImageDraw
    images=[]
    for seconds,stage,raw in frames:
        with Image.open(BytesIO(raw)) as source:
            img=source.convert('RGB')
        img.thumbnail((960,540))
        canvas=Image.new('RGB',(960,584),'#151515')
        canvas.paste(img,((960-img.width)//2,(540-img.height)//2))
        draw=ImageDraw.Draw(canvas)
        draw.text((10,546),_ascii(f'+{seconds:.1f}s | {stage}'),fill='white')
        draw.text((10,563),'ARY - secuencia de capturas, no grabacion continua',fill='#cccccc')
        images.append(canvas.convert('P',palette=Image.Palette.ADAPTIVE,colors=128))
    if not images:return None
    out=BytesIO()
    # The time printed on each frame is real elapsed time; playback is sampled.
    durations=[max(100,min(2500,round((frames[i+1][0]-frames[i][0])*1000))) for i in range(len(frames)-1)]+[1800]
    images[0].save(out,format='GIF',save_all=True,append_images=images[1:],duration=durations,loop=0,optimize=False,disposal=2)
    data=out.getvalue()
    return data if len(data)<=MAX_BYTES else None

def _db(base):
    p=ruta(base);p.parent.mkdir(parents=True,exist_ok=True)
    conn=sqlite3.connect(p,timeout=2)
    conn.execute('CREATE TABLE IF NOT EXISTS clips (id TEXT PRIMARY KEY, fecha TEXT NOT NULL, etapa TEXT NOT NULL, cuadros INTEGER NOT NULL, gif BLOB NOT NULL, enviado INTEGER NOT NULL DEFAULT 0)')
    return conn

def persistir(base,ident,etapa,frames):
    if not re.fullmatch('[a-fA-F0-9]{32}',str(ident)):return False
    data=gif(frames)
    if not data:return False
    with closing(_db(base)) as c,c:
        c.execute('INSERT OR IGNORE INTO clips(id,fecha,etapa,cuadros,gif) VALUES(?,?,?,?,?)',
                  (ident.lower(),datetime.now(timezone.utc).isoformat(),etapa,len(frames),data))
        c.execute("DELETE FROM clips WHERE julianday(fecha)<julianday('now','-30 days')")
        c.execute('DELETE FROM clips WHERE id IN (SELECT id FROM clips ORDER BY fecha DESC,id DESC LIMIT -1 OFFSET ?)',(KEEP_COUNT,))
    return True

class Secuencia:
    def __init__(self,bot,*,capture=None,clock=time.monotonic):
        from .evidencia_factura import captura_polaris
        self.bot=bot;self.capture=capture or captura_polaris;self.clock=clock
        self.start=clock();self.frames=deque(maxlen=MAX_FRAMES);self.stop_event=threading.Event()
        self.lock=threading.Lock();self.thread=None
    def iniciar(self):
        self.thread=threading.Thread(target=self._loop,name='ARY-evidencia-muestreo',daemon=True)
        self.thread.start()
        return self
    def muestra(self):
        if self.stop_event.is_set():return
        if not _CAPTURE_LOCK.acquire(blocking=False):return
        try:
            stage=_stage(self.bot)
            if not _safe_stage(stage):return
            raw=self.capture(self.bot)
            if not raw or len(raw)>MAX_BYTES or not raw.startswith(b'\x89PNG\r\n\x1a\n'):return
            if stage!=_stage(self.bot):return
            with self.lock:
                if not self.stop_event.is_set():
                    now=self.clock()-self.start
                    self.frames.append((now,stage,raw))
                    while self.frames and now-self.frames[0][0]>20:self.frames.popleft()
        except Exception:
            pass
        finally:
            _CAPTURE_LOCK.release()
    def _loop(self):
        while not self.stop_event.wait(1):
            self.muestra()
    def detener(self):
        self.stop_event.set()
        # No join: a blocked screenshot must never stall the billing queue.
        # In-flight captures cannot enter the sealed buffer after this point.
        with self.lock:
            now=self.clock()-self.start
            return [frame for frame in self.frames if now-frame[0]<=20]

def guardar_fallo(base,ident,etapa,frames,*,elapsed=0):
    # Reuse the existing final PNG when available, without another screen read.
    from .evidencia_factura import ruta as ruta_png
    from .auditoria import etapa_segura
    etapa=etapa_segura(etapa)
    p=ruta_png(base)
    if p.is_file():
        try:
            with closing(sqlite3.connect(p.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as c:
                row=c.execute('SELECT png FROM evidencia WHERE solicitud=?',(ident,)).fetchone()
            if row and row[0]:
                frames=list(frames)+[(max(elapsed,frames[-1][0]) if frames else elapsed,'FALLO: '+etapa,row[0])]
        except sqlite3.Error:
            pass
    return persistir(base,ident,etapa,frames[-MAX_FRAMES:])

def publicar_pendientes(base,stop,log):
    """Un publicador independiente, reintenta SQL sin repetir facturas."""
    from .evidencia_sql import guardar_secuencia_sql
    while not stop.is_set():
        try:
            if ruta(base).is_file():
                with closing(_db(base)) as c:
                    rows=c.execute("SELECT id,fecha,etapa,cuadros,gif FROM clips WHERE enviado=0 AND julianday(fecha)>=julianday('now','-30 days') ORDER BY fecha LIMIT 3").fetchall()
                for ident,fecha,etapa,n,data in rows:
                    if stop.is_set():return
                    guardar_secuencia_sql(ident,etapa,n,data,datetime.fromisoformat(fecha))
                    with closing(_db(base)) as c,c:
                        c.execute('UPDATE clips SET enviado=1 WHERE id=?',(ident,))
        except Exception:
            try:log('SQL ARY_SISTEMA: secuencia pendiente de sincronizar; la cola sigue independiente.')
            except Exception:pass
        stop.wait(15)
