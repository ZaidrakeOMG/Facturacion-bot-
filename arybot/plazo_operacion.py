"""Plazo cooperativo; no mata hilos ni autoriza otro consumidor de pantalla."""
from contextvars import ContextVar
import time

plazo = ContextVar("ary_plazo_operacion", default=None)

class PlazoOperacionAgotado(RuntimeError):
    pass

def comprobar_plazo():
    deadline = plazo.get()
    if deadline is not None and time.monotonic() >= deadline:
        raise PlazoOperacionAgotado("Tiempo máximo de operación agotado. Se detiene la captura; no se repite el trámite.")
