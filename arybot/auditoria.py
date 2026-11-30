"""Bitácora operativa local, sin cuerpos HTTP, credenciales ni datos fiscales."""
from __future__ import annotations
import contextvars
import json
import logging
import re
import threading
from datetime import datetime
from pathlib import Path

trabajo_actual = contextvars.ContextVar("ary_trabajo", default="")
_lock = threading.RLock()
MAX_BYTES = 4 * 1024 * 1024

def categoria(text):
    from monitor_reportes import motivo_categorizado
    return motivo_categorizado("REVISION_REQUERIDA", str(text or ""))

def etapa_segura(value):
    s = str(value or "")
    # Exact stage labels are defined by the application, not HTTP parameters.
    if len(s) <= 120 and re.fullmatch(r"[A-Za-zÁÉÍÓÚáéíóúÑñ0-9 :_./()\-]+", s) and not re.search(r"\d{5,}", s):
        return s
    return "Operación técnica"

def registrar(base, etapa, estado="INFO", detalle="", datos=None, *, referencia="", error=""):
    """Best effort; never prevents the fiscal workflow. Keep four rotated files."""
    try:
        d = datos if isinstance(datos, dict) else {}
        ref = str(referencia or trabajo_actual.get())
        ref = ref[:12].upper() if re.fullmatch(r"[a-fA-F0-9]{12,32}", ref) else ""
        extras = {}
        for k in ("fecha_objetivo", "fecha_observada"):
            v = d.get(k)
            if isinstance(v,str) and re.fullmatch(r"\d{1,4}[-/]\d{1,2}[-/]\d{1,4}", v):
                extras[k] = v
        for k in ("coincide","vacio","habilitado","foco","controles_revisados","http"):
            v=d.get(k)
            if type(v) in (bool,int) and (type(v) is bool or 0<=v<=999):
                extras[k]=v
        row={"fecha":datetime.now().astimezone().isoformat(timespec="seconds"),
             "referencia":ref,"etapa":etapa_segura(etapa),"estado":etapa_segura(estado),
             "motivo":categoria(detalle) if detalle else "",
             "error":etapa_segura(error) if error else "", "datos":extras}
        # No free-form detail, raw UA, IP, RFC, images, passwords or payloads.
        path=Path(base)/"logs"/"auditoria_operativa.jsonl"
        with _lock:
            path.parent.mkdir(parents=True,exist_ok=True)
            if path.exists() and path.stat().st_size >= MAX_BYTES:
                for i in range(3,0,-1):
                    old=path.with_name(path.name+("."+str(i-1) if i>1 else ""))
                    if old.exists():old.replace(path.with_name(path.name+"."+str(i)))
            with path.open("a",encoding="utf-8") as f:
                f.write(json.dumps(row,ensure_ascii=False)+"\n")
    except Exception:
        pass

class AuditHandler(logging.Handler):
    def __init__(self,base):
        super().__init__(logging.INFO)
        self.base=base
    def emit(self,record):
        # Classify rather than copy arbitrary log messages or exception arguments.
        try:
            registrar(self.base,"PYTHON: "+record.name,record.levelname,
                      record.getMessage(),error=record.exc_info[0].__name__ if record.exc_info else "")
        except Exception:pass

def instalar_logging(base):
    logger=logging.getLogger("arybot")
    if not any(isinstance(h,AuditHandler) for h in logger.handlers):
        logger.addHandler(AuditHandler(base))
        logger.setLevel(logging.INFO)
