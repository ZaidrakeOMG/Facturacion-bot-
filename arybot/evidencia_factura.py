"""Evidencia privada de fallos de factura; nunca reintenta ni modifica Polaris."""
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import re
import sqlite3

MAX_BYTES = 8 * 1024 * 1024
KEEP_DAYS = 30
KEEP_COUNT = 100

def ruta(base):
    return Path(base) / 'data' / 'evidencias_facturacion.sqlite3'

def captura_polaris(bot):
    """Capturar sólo la ventana activa del proceso Polaris, no el escritorio completo."""
    if bot is None:
        return None
    from . import polaris
    win = polaris.win32gui
    main = bot._find_title(r'Polaris Facturaci')
    fg = win.GetForegroundWindow()
    if not main or not fg or not bot._same_polaris_process(main, fg):
        return None
    if not bot._window_exists_visible(fg):
        return None
    # No capturar pantallas de acceso ni ventanas que no sean de facturación.
    title = bot._norm(win.GetWindowText(fg) or '')
    conocido=any(x in title for x in ('FACTURACION','ENVIO','AVISO','ERROR','ADVERTENCIA','MENSAJE','CONFIRMACION','INFORMACION'))
    # Los MessageBox de Polaris pueden tener título vacío. Exigir propietario
    # del mismo proceso; descartar editores (p. ej. diálogos de contraseña).
    if not conocido:
        if bot._class_name(fg)!='#32770' or title:
            return None
        owner=win.GetWindow(fg,4)  # GW_OWNER
        if not owner or not bot._same_polaris_process(main,owner):
            return None
        children=[]
        win.EnumChildWindows(fg,lambda h,_:children.append(h) or True,None)
        if any(any(k in bot._class_name(h).upper() for k in ('EDIT','COMBO','MEMO')) for h in children):
            return None
        if not any('BUTTON' in bot._class_name(h).upper() for h in children):
            return None
    l,t,r,b = win.GetWindowRect(fg)
    sw,sh = polaris.pyautogui.size()
    if l < 0 or t < 0 or r > sw or b > sh or r <= l or b <= t:
        return None
    # Si alguna esquina o centro está cubierto por otro proceso, omitir.
    for point in ((l+2,t+2),(r-3,t+2),(l+2,b-3),(r-3,b-3),((l+r)//2,(t+b)//2)):
        h = win.WindowFromPoint(point)
        if not h or not bot._same_polaris_process(main,h):
            return None
    img = polaris.pyautogui.screenshot(region=(l,t,r-l,b-t))
    if win.GetForegroundWindow() != fg or win.GetWindowRect(fg) != (l,t,r,b):
        return None
    output = BytesIO()
    img.convert('RGB').save(output,format='PNG')
    raw = output.getvalue()
    return raw if len(raw) <= MAX_BYTES else None

def guardar(base, ident, etapa, bot):
    """Guarda BLOB en SQLite separado, con referencia de la solicitud y retención acotada."""
    ident = str(ident or '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{12,80}',ident):
        return False
    raw = captura_polaris(bot)
    if not raw or not raw.startswith(b'\x89PNG\r\n\x1a\n') or len(raw)>MAX_BYTES:
        return False
    path = ruta(base)
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=3)) as c, c:
        c.execute('CREATE TABLE IF NOT EXISTS evidencia (solicitud TEXT PRIMARY KEY, fecha TEXT NOT NULL, etapa TEXT NOT NULL, png BLOB NOT NULL)')
        from .auditoria import etapa_segura
        c.execute('INSERT OR IGNORE INTO evidencia VALUES (?,?,?,?)',
                  (ident,datetime.now(timezone.utc).isoformat(),etapa_segura(etapa),raw))
        c.execute("DELETE FROM evidencia WHERE julianday(fecha)<julianday('now',?)",('-'+str(KEEP_DAYS)+' days',))
        c.execute('DELETE FROM evidencia WHERE solicitud IN (SELECT solicitud FROM evidencia ORDER BY fecha DESC,solicitud DESC LIMIT -1 OFFSET ?)',(KEEP_COUNT,))
    return True

def _consulta(base, ref, incluir_png=False):
    ref = str(ref or '').upper()
    if not re.fullmatch(r'[A-Z0-9_-]{12}',ref):
        return None
    path = ruta(base)
    queue = Path(base) / 'data' / 'cola_operaciones.sqlite3'
    if not path.is_file() or not queue.is_file():
        return None
    # Resolve the short public reference against ALL real invoice jobs, not
    # only rows with evidence. A collision must never display another job.
    with closing(sqlite3.connect(queue.resolve().as_uri()+'?mode=ro',uri=True,timeout=3)) as c:
        jobs = c.execute("SELECT id FROM trabajos WHERE tipo='FACTURA' AND seguro=0 AND upper(substr(id,1,12))=? LIMIT 2",(ref,)).fetchall()
    if len(jobs)!=1:
        return None
    cols = 'solicitud,fecha,etapa'+(',png' if incluir_png else '')
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=3)) as c:
        c.execute('PRAGMA query_only=ON')
        rows = c.execute('SELECT '+cols+" FROM evidencia WHERE solicitud=? AND julianday(fecha)>=julianday('now',?) LIMIT 2",
                         (jobs[0][0],'-'+str(KEEP_DAYS)+' days')).fetchall()
    return rows[0] if len(rows)==1 else None

def leer(base, ref):
    row = _consulta(base,ref,True)
    return row[3] if row and len(row[3])<=MAX_BYTES and row[3].startswith(b'\x89PNG\r\n\x1a\n') else None

def disponible(base,ref):
    return _consulta(base,ref) is not None
