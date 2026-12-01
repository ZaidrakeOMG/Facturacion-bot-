"""Diagnóstico privado del monitor: evidencia local, Groq sólo con etiquetas seguras."""
from __future__ import annotations
import json
import re
import threading
import unicodedata
from pathlib import Path

from arybot.auditoria import detalle_seguro, categoria
from arybot.groq_service import ask

ID = re.compile(r"\d{8}_\d{6}_[0-9a-f]{8}\Z")
REF = re.compile(r"[0-9a-fA-F]{12,32}\Z")
MAX_JSON = 2 * 1024 * 1024
MAX_PNG = 12 * 1024 * 1024
_lock = threading.Lock()
_cache = {}

def normal(text):
    return "".join(c for c in unicodedata.normalize("NFKD", str(text or "").lower()) if not unicodedata.combining(c))

def es_foco(error):
    s = normal(error)
    return any(x in s for x in ("primer plano", "foreground", "escritorio interactivo", "sesion rdp", "escritorio remoto", "otra sesion de windows", "ventana en primer plano", "distinto nivel de permisos de windows", "foco"))

def carpeta(base, ident):
    if not ID.fullmatch(ident):
        raise ValueError("Identificador no válido")
    root = (Path(base) / "logs" / "diagnosticos").resolve()
    d = root / ident
    if d.resolve().parent != root or d.is_symlink():
        raise ValueError("Ruta no válida")
    return d

def archivo(d, name):
    p = d / name
    if p.is_symlink() or p.resolve().parent != d.resolve():
        raise ValueError("Archivo no válido")
    return p

def capturas_habilitadas(base):
    # Opt-in local: las imágenes originales podrían contener datos fiscales.
    return (Path(base) / "data" / "monitor_capturas_privadas.enabled").is_file()

def leer(base, ident):
    d = carpeta(base, ident)
    p = archivo(d, "diagnostico.json")
    if p.stat().st_size > MAX_JSON:
        raise ValueError("Diagnóstico demasiado grande")
    obj = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(obj, dict) or obj.get("id") != ident or obj.get("manual") or not obj.get("error"):
        raise ValueError("No es una incidencia")
    return obj

def resumen(base, ident):
    obj = leer(base, ident)
    raw = str(obj.get("error", ""))
    contexto = obj.get("contexto") or {}
    ref = str(contexto.get("id_solicitud", "")) if isinstance(contexto, dict) else ""
    etapa = normal(obj.get("etapa"))
    # Never forward free-form stage labels, exception strings, window titles or identifiers.
    fase = ("Facturación" if etapa.startswith("facturacion") else
            "Alta de cliente" if etapa.startswith("alta") else "Operación técnica")
    foco = es_foco(raw)
    motivo = "Pantalla / foco de Windows" if foco else categoria(raw)
    detalle = detalle_seguro(raw) or "La excepción no coincide con una causa técnica específica del catálogo."
    p = archivo(carpeta(base, ident), "pantalla.png")
    disponible = p.is_file() and 0 < p.stat().st_size <= MAX_PNG
    return {"id": ident, "fecha": f"{ident[6:8]}/{ident[4:6]}/{ident[:4]} {ident[9:11]}:{ident[11:13]}:{ident[13:15]}",
            "referencia": ref[:12].upper() if REF.fullmatch(ref) else "",
            "fase": fase, "motivo": motivo, "detalle": detalle,
            "foco": foco, "captura_existe": disponible,
            "captura": disponible and capturas_habilitadas(base)}

def listar(base, limit=60):
    root = Path(base) / "logs" / "diagnosticos"
    if not root.is_dir():
        return []
    result = []
    seen = set()
    for d in sorted(root.iterdir(), key=lambda p: p.name, reverse=True):
        if not ID.fullmatch(d.name):
            continue
        try:
            row = resumen(base, d.name)
        except (ValueError, OSError, TypeError, AttributeError):
            continue
        # Nested handlers can capture the same exception; prefer correlated records.
        if not row["referencia"]:
            continue
        key = (row["referencia"], row["motivo"], row["detalle"])
        if key in seen:
            continue
        seen.add(key)
        result.append(row)
        if len(result) >= limit:
            break
    return result

def detalle_privado(base, ident):
    if not capturas_habilitadas(base):
        raise ValueError("Evidencia privada deshabilitada")
    obj = leer(base, ident)
    return {"error": str(obj.get("error", ""))[:2000], "etapa": str(obj.get("etapa", ""))[:400]}

def imagen(base, ident):
    if not resumen(base, ident)["captura"]:
        raise ValueError("Captura no disponible")
    p = archivo(carpeta(base, ident), "pantalla.png")
    with p.open("rb") as f:
        data = f.read(MAX_PNG + 1)
    if len(data) > MAX_PNG or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Imagen no válida")
    return data

def explicar(base, ident):
    row = resumen(base, ident)
    if row["foco"]:
        return {"estado": "omitido", "resumen": "Incidencia de pantalla o foco; no se envía a Groq.", "siguiente_paso": "Revisar la sesión interactiva de Windows.", "requiere_revision": True}
    # All input values below are generated from fixed local categories, not raw logs.
    evidence = "Fase: " + row["fase"] + "\nCategoría: " + row["motivo"] + "\nObservación: " + row["detalle"] + "\nExplica solamente una hipótesis; no se conoce el resultado del CFDI. Indica qué verificar, sin afirmar hechos no observados."
    if not _lock.acquire(blocking=False):
        return {"estado": "ocupado", "resumen": "Hay otro análisis en curso."}
    try:
        if evidence in _cache:
            return _cache[evidence]
        try:
            result = ask("diagnostico", evidence).data
            out = {"estado": "groq", **result, "requiere_revision": True}
        except Exception:
            return {"estado": "no_disponible", "resumen": "Groq no está disponible en la cuenta de la tarea del monitor.", "siguiente_paso": "Consulta la evidencia técnica local.", "requiere_revision": True}
        if len(_cache) >= 128:
            _cache.clear()
        _cache[evidence] = out
        return out
    finally:
        _lock.release()
