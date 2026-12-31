"""Lectura local de CODE39 numérico ARY con variaciones de tinta y de luz."""
from collections import defaultdict

from PIL import Image, ImageOps


# CODE39: cinco barras y cuatro espacios por símbolo. Los números tienen
# dos barras anchas y el segundo espacio ancho. El asterisco abre y cierra.
_DIGITOS = {(2, 3): '0', (0, 4): '1', (1, 4): '2', (0, 1): '3', (2, 4): '4',
            (0, 2): '5', (1, 2): '6', (3, 4): '7', (0, 3): '8', (1, 3): '9'}


def _bordes(fila, contraste):
    # Mitad del contraste LOCAL en cada transición, sin binarizar todo
    # el papel con un mismo umbral. Ignorar pequeñas oscilaciones del JPEG.
    pico = fila[0]
    pos = 0
    oscuro = False
    extremos = []
    for j, valor in enumerate(fila):
        delta = (valor - pico) if oscuro else (pico - valor)
        if delta < 0:
            pico, pos = valor, j
        elif delta >= contraste:
            extremos.append((pico, pos))
            pico, pos = valor, j
            oscuro = not oscuro
    if not oscuro:
        extremos.append((pico, pos))
    bordes = []
    for (a, x), (b, y) in zip(extremos, extremos[1:]):
        mitad = (a + b) / 2
        for i in range(y, x, -1):
            anterior = fila[i-1]
            if (anterior <= mitad if b > a else anterior >= mitad):
                bordes.append(i - 1 + (mitad - anterior) / (fila[i] - anterior))
                break
    return bordes


def _simbolo(tramos):
    barras, espacios = tramos[::2], tramos[1::2]
    anchos = sorted(barras)
    if anchos[3] < anchos[2] * 1.32 or anchos[4] > anchos[0] * 4:
        return None
    grandes = tuple(j for j, ancho in enumerate(barras) if ancho >= anchos[3])
    claros = sorted(espacios)
    if claros[3] < claros[1] * 1.25 or claros[3] <= claros[2]:
        return None
    separador = espacios.index(claros[3])
    if separador == 0 and grandes == (2, 3):
        return '*'
    if separador == 1:
        return _DIGITOS.get(grandes)
    return None


def _codigos(bordes, ancho):
    # Diez dígitos impresos, con ambos delimitadores y 11 separaciones.
    # Exigir zonas libres para no leer una parte de otro código.
    for inicio in range(0, len(bordes) - 119, 2):
        fin = inicio + 119
        paso = (bordes[fin] - bordes[inicio]) / 12
        if paso < 16:
            continue
        izq = bordes[inicio-1] if inicio else 0
        der = bordes[fin+1] if fin+1 < len(bordes) else ancho
        if min(bordes[inicio] - izq, der - bordes[fin]) < .36 * paso:
            continue
        tramos = [bordes[j+1] - bordes[j] for j in range(inicio, fin)]
        if any(not .035 * paso <= t <= .26 * paso for t in tramos):
            continue
        if any(not .86 * paso <= sum(tramos[j:j+10]) <= 1.14 * paso
               or tramos[j+9] > .13 * paso for j in range(0, 110, 10)):
            continue
        if _simbolo(tramos[:9]) != '*' or _simbolo(tramos[-9:]) != '*':
            continue
        cifras = [_simbolo(tramos[j:j+9]) for j in range(10, 110, 10)]
        if all(c and c != '*' for c in cifras):
            yield ''.join(cifras)


def leer_code39(imagen):
    """Exigir la misma decodificación completa en varias alturas distintas."""
    gris = ImageOps.grayscale(imagen)
    gris.thumbnail((2800, 2800), Image.Resampling.LANCZOS)
    if gris.width < 192:
        return []
    paso = max(3, gris.height // 220)
    radio = min(4, paso // 2)
    filas = defaultdict(set)
    for y in range(radio, gris.height - radio, paso):
        tira = gris.crop((0, y-radio, gris.width, y+radio+1))
        fila = tira.resize((gris.width, 1), Image.Resampling.BOX).tobytes()
        for contraste in (38, 54, 64):
            bordes = _bordes(fila, contraste)
            if len(bordes) < 120:
                continue
            for codigo in _codigos(bordes, gris.width):
                filas[codigo].add(y)
    if len(filas) > 1:
        # Incluso una sola lectura completa contradictoria impide escoger
        # por mayoría entre dos tickets.
        return list(filas)
    return [codigo for codigo, alturas in filas.items()
            if len(alturas) >= 3 and max(alturas) - min(alturas) >= 3 * paso]
