"""OCR conservador para el FOLIO de tickets impresos por puntos."""
import logging
import re
import time
from collections import Counter

from PIL import Image, ImageChops, ImageFilter, ImageOps


class FolioMatricialAmbiguo(ValueError):
    """Dos lecturas completas del mismo rótulo dan números distintos."""


class ReimpresionMatricial(ValueError):
    """El OCR de localización encontró una marca de reimpresión."""


def _otsu(imagen):
    hist = imagen.histogram()
    total = sum(hist)
    suma = sum(i * n for i, n in enumerate(hist))
    peso = parcial = 0
    mejor, umbral = -1, 127
    for i, n in enumerate(hist):
        peso += n
        parcial += i * n
        if 0 < peso < total:
            valor = (parcial / peso - (suma - parcial) / (total - peso)) ** 2 * peso * (total - peso)
            if valor > mejor:
                mejor, umbral = valor, i
    return umbral


def _binaria(imagen, umbral):
    return imagen.point(lambda p: 0 if p <= umbral else 255)


def _alinear(imagen):
    gris = ImageOps.autocontrast(ImageOps.grayscale(imagen), cutoff=1)
    gris.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
    mini = gris.copy()
    mini.thumbnail((800, 800), Image.Resampling.LANCZOS)
    tinta = _binaria(mini, _otsu(mini))
    def puntaje(angulo):
        r = tinta.rotate(angulo, Image.Resampling.NEAREST, expand=True, fillcolor=255)
        return sum(((255 - p) * r.width / 255) ** 2
                   for p in r.resize((1, r.height), Image.Resampling.BOX).getdata())
    angulo = max(range(-12, 13), key=lambda a: (puntaje(a), -abs(a)))
    gris = gris.rotate(angulo, Image.Resampling.BICUBIC, expand=True, fillcolor=255)
    factor = 3 if max(gris.size) < 600 else 2 if max(gris.size) < 1000 else 1
    factor = min(factor, 2200 / max(gris.size))
    return gris.resize(tuple(round(x * factor) for x in gris.size), Image.Resampling.LANCZOS)


def _zona_folio(imagen, datos, es_reimpresion):
    palabras = []
    for i, texto in enumerate(datos['text']):
        texto = str(texto).strip()
        if not texto:
            continue
        try:
            x, y, w, h = (int(datos[k][i]) for k in ('left', 'top', 'width', 'height'))
            linea = tuple(datos[k][i] for k in ('block_num', 'par_num', 'line_num'))
            conf = float(datos['conf'][i])
        except (ValueError, TypeError, KeyError, IndexError):
            continue
        if w > 0 and h > 0:
            palabras.append((texto, x, y, w, h, linea, conf))
    if es_reimpresion(' '.join(p[0] for p in palabras)):
        raise ReimpresionMatricial()
    rotulos = [p for p in palabras
               if re.fullmatch(r'F[O0]L[I1][O0][:#-]?', p[0].upper()) and p[6] >= 35]
    # No usar el "folio fiscal", otros tickets o una segunda línea de números.
    if len(rotulos) != 1:
        return None
    _, x, y, w, h, linea, _ = rotulos[0]
    der = [p for p in palabras if p[5] == linea and p[1] >= x + w - 2
           and p[0] not in (':', '#', '-')]
    if not der or len(der) > 8:
        return None
    der.sort(key=lambda p: p[1])
    # Tesseract puede dividir un número punteado en palabras falsas.
    # Sólo agrupar cajas casi contiguas, de la misma altura y línea;
    # la proyección de píxeles comprobará luego el paso de los dígitos.
    if any(re.search(r'FISCAL|DIGITO|VERIFICADOR|TOTAL|FECHA|IMPORTE|HORA|TURNO|TEL', p[0], re.I)
           or not .55 * h <= p[4] <= 1.7 * h for p in der):
        return None
    if any(sig[1] - (ant[1] + ant[3]) > .32 * h
           for ant, sig in zip(der, der[1:])):
        return None
    nx, ny = der[0][1], min(p[2] for p in der)
    nw = max(p[1] + p[3] for p in der) - nx
    nh = max(p[2] + p[4] for p in der) - ny
    if nw < 2.2 * nh or nx - (x + w) > 1.6 * h:
        return None
    pad_x, pad_y = round(nh * .2), round(nh * .16)
    limite = min((p[2] for p in palabras if p[5] != linea and p[2] >= ny + nh),
                 default=imagen.height)
    return imagen.crop((max(x + w, nx - pad_x), max(0, ny - pad_y),
                        min(imagen.width, nx + nw + pad_x), min(limite, ny + nh + pad_y))), nh


def _cizallar(imagen, k):
    margen = round(abs(k) * imagen.height) + 5
    return imagen.transform((imagen.width + 2 * margen, imagen.height), Image.Transform.AFFINE,
                            (1, k, -margen - k * imagen.height / 2, 0, 1, 0),
                            resample=Image.Resampling.BICUBIC, fillcolor=255)


def _enderezar(zona, altura):
    # El papel puede tener sombras; estimar y quitar el fondo local.
    fondo = zona.filter(ImageFilter.GaussianBlur(max(4, round(altura * .22))))
    plana = ImageOps.autocontrast(ImageChops.subtract(zona, fondo, offset=128), cutoff=1)
    umbral = _otsu(plana)
    tinta = _binaria(plana, min(245, umbral + 4))
    def puntaje(k):
        r = _cizallar(tinta, k)
        return sum((255 - p) ** 2 for p in r.resize((r.width, 1), Image.Resampling.BOX).getdata())
    k = max((i / 50 for i in range(-12, 13)), key=lambda k: (puntaje(k), -abs(k)))
    return _cizallar(plana, k), umbral


def _segmentos(binaria, altura):
    proyeccion = binaria.resize((binaria.width, 1), Image.Resampling.BOX)
    valores = [(255 - p) * binaria.height / 255 for p in proyeccion.getdata()]
    grupos = []
    inicio = None
    for i, v in enumerate(valores + [0]):
        if v > max(2, round(.035 * altura)) and inicio is None:
            inicio = i
        elif v <= max(2, round(.035 * altura)) and inicio is not None:
            if i - inicio > max(3, round(.07 * altura)):
                grupos.append((inicio, i))
            inicio = None
    if not 6 <= len(grupos) <= 20:
        return []
    anchos = sorted(b - a for a, b in grupos)
    mediana = anchos[len(anchos) // 2]
    # Una fila de dígitos monoespaciados debe tener una separación regular.
    pasos = [b[0] - a[0] for a, b in zip(grupos, grupos[1:])]
    paso = sorted(pasos)[len(pasos) // 2]
    if any(not .50 * paso <= p <= 1.60 * paso for p in pasos):
        return []
    if any(not .20 * mediana <= b - a <= 1.8 * mediana for a, b in grupos):
        return []
    return grupos


def _trasladar(imagen, dx, dy, fondo):
    salida = Image.new('L', imagen.size, fondo)
    salida.paste(imagen, (dx, dy))
    return salida


def _cerrar_tinta(imagen, vertical, horizontal):
    # Cierre rectangular dentro de cada glifo; nunca conectar dos dígitos.
    d = imagen
    for j in range(-vertical, vertical + 1):
        d = ImageChops.darker(d, _trasladar(imagen, 0, j, 255))
    original = d
    for j in range(-horizontal, horizontal + 1):
        d = ImageChops.darker(d, _trasladar(original, j, 0, 255))
    e = d
    for j in range(-vertical, vertical + 1):
        e = ImageChops.lighter(e, _trasladar(d, 0, j, 0))
    original = e
    for j in range(-horizontal, horizontal + 1):
        e = ImageChops.lighter(e, _trasladar(original, j, 0, 0))
    return e


def _fila_normalizada(binaria, grupos, altura, fuerza):
    glifos = []
    vertical, horizontal = max(1, round(altura * fuerza)), max(1, round(altura * .018))
    for a, b in grupos:
        recorte = ImageOps.expand(binaria.crop((a, 0, b, binaria.height)),
                                  max(8, 2 * vertical + 5), fill=255)
        glifo = _cerrar_tinta(recorte, vertical, horizontal)
        caja = ImageOps.invert(glifo).getbbox()
        if not caja or not .50 * altura <= caja[3] - caja[1] <= 1.35 * altura:
            return None
        glifo = glifo.crop(caja)
        glifos.append(glifo.resize((max(1, round(glifo.width * 100 / glifo.height)), 100),
                                   Image.Resampling.LANCZOS))
    fila = Image.new('L', (sum(g.width + 14 for g in glifos) + 30, 150), 255)
    x = 15
    for g in glifos:
        fila.paste(g, (x, 25))
        x += g.width + 14
    return fila


def leer_folio_matricial(imagen, ocr, es_reimpresion):
    """No usa dígito verificador ni corrige números por conjetura.

    Exige segmentación coherente y concordancia en dos umbrales distintos.
    El tiempo de OCR sumado está acotado; falla sin bloquear la solicitud.
    """
    if not hasattr(ocr, 'image_to_data'):
        return None
    limite = time.monotonic() + 13
    try:
        alineada = _alinear(imagen)
        resultado = None
        for variante in (0, 1):
            restante = limite - time.monotonic()
            if restante <= .15:
                break
            # Si el segmentador no ve la línea, cerrar pequeños cortes
            # únicamente en la imagen que se usa para localizar FOLIO.
            fuente = (alineada if not variante else
                      alineada.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5)))
            try:
                datos = ocr.image_to_data(fuente, lang='eng', config='--psm 6',
                                         output_type=ocr.Output.DICT, timeout=min(4, restante))
            except Exception:
                continue
            resultado = _zona_folio(alineada, datos, es_reimpresion)
            if resultado:
                break
        if not resultado:
            return None
        zona, altura = resultado
        # Los ajustes morfológicos se calculan en una escala de referencia.
        if altura > 150:
            factor = 113 / altura
            zona = zona.resize(tuple(max(1, round(x * factor)) for x in zona.size),
                               Image.Resampling.LANCZOS)
            altura = 113
        plana, umbral = _enderezar(zona, altura)
        votos = Counter()
        umbrales = {}
        cantidades = set()
        for t in (max(5, umbral - 6), min(250, umbral + 9)):
            b = _binaria(plana, t)
            grupos = _segmentos(b, altura)
            if not grupos:
                continue
            cantidades.add(len(grupos))
            for fuerza in (.07, .09):
                fila = _fila_normalizada(b, grupos, altura, fuerza)
                restante = limite - time.monotonic()
                if fila is None or restante <= .15:
                    continue
                try:
                    lectura = ocr.image_to_string(
                        fila, lang='eng', config='--psm 7 -c tessedit_char_whitelist=0123456789',
                        timeout=min(3, restante)).strip()
                except Exception:
                    continue
                if re.fullmatch(r'[0-9]{6,20}', lectura) and len(lectura) == len(grupos):
                    votos[lectura] += 1
                    umbrales.setdefault(lectura, set()).add(t)
        if len(votos) > 1 or len(cantidades) > 1:
            raise FolioMatricialAmbiguo()
        if len(votos) == 1:
            candidato = next(iter(votos))
            if votos[candidato] >= 2 and len(umbrales[candidato]) >= 2:
                return candidato
        return None
    except (FolioMatricialAmbiguo, ReimpresionMatricial):
        raise
    except Exception as exc:
        logging.getLogger(__name__).debug("OCR matricial: %s", type(exc).__name__)
        # Foto/versión del OCR no compatible: mantener el rechazo normal.
        return None
