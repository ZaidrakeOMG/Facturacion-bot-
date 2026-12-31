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


def _angulo(gris):
    mini = gris.copy()
    mini.thumbnail((800, 800), Image.Resampling.LANCZOS)
    tinta = _binaria(mini, _otsu(mini))
    def puntaje(angulo):
        r = tinta.rotate(angulo, Image.Resampling.NEAREST, expand=True, fillcolor=255)
        return sum(((255 - p) * r.width / 255) ** 2
                   for p in r.resize((1, r.height), Image.Resampling.BOX).tobytes())
    return max(range(-12, 13), key=lambda a: (puntaje(a), -abs(a)))


def _alinear(imagen):
    gris = ImageOps.autocontrast(ImageOps.grayscale(imagen), cutoff=1)
    gris.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
    angulo = _angulo(gris)
    gris = gris.rotate(angulo, Image.Resampling.BICUBIC, expand=True, fillcolor=255)
    factor = 3 if max(gris.size) < 600 else 2 if max(gris.size) < 1000 else 1
    factor = min(factor, 2200 / max(gris.size))
    return gris.resize(tuple(round(x * factor) for x in gris.size), Image.Resampling.LANCZOS)


def _palabras(datos, es_reimpresion):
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
    return palabras


_ROTULO = re.compile(r'F[O0]L[I1][O0][:#-]?', re.I)
# Sólo sirven para BUSCAR una zona que se leerá otra vez. No sustituir cifras.
_PISTA = re.compile(r'F[OU0]L[ILT1][O0DGA][:#-]?', re.I)


def _rotulo(palabras, *, admitir_pista=False):
    candidatos = [p for p in palabras if _ROTULO.fullmatch(p[0])]
    if len(candidatos) > 1:
        raise FolioMatricialAmbiguo()
    if candidatos:
        return candidatos[0]
    if admitir_pista:
        pistas = [p for p in palabras if _PISTA.fullmatch(p[0].strip('-'))]
        if len(pistas) == 1:
            return pistas[0]
    return None


def _registrar(observados, lectura):
    # No perder una lectura completa al cambiar de encuadre o umbral.
    if observados is not None:
        observados.add(lectura)
        if len(observados) > 1:
            raise FolioMatricialAmbiguo()


def _zona_folio(imagen, datos, es_reimpresion, *, local=False, exigir_verificador=False,
                confirmar=None, observados=None):
    palabras = _palabras(datos, es_reimpresion)
    etiqueta = _rotulo(palabras)
    if local and confirmar and not etiqueta:
        pistas = [p for p in palabras if re.fullmatch(r'[FR][OU0]L[ILT1][O0DGA]', p[0], re.I)]
        if len(pistas) == 1:
            etiqueta = pistas[0]
            exigir_verificador = True
    if not etiqueta or etiqueta[6] < 35:
        return None
    _, x, y, w, h, linea, _ = etiqueta
    if local:
        # El nuevo encuadre debe contener el mismo rótulo cerca de la
        # izquierda. No saltar a otro folio visible en el borde.
        if x > imagen.width * .28 or y > imagen.height * .55:
            return None
        if exigir_verificador and not any(
                p[5] != linea and y + .65*h <= p[2] <= y + 2.8*h
                and x - .3*w <= p[1] <= x + 2*w
                and re.match(r'VER[I1]F|D[I1]G[I1]T', p[0], re.I)
                for p in palabras):
            return None
        if not _ROTULO.fullmatch(etiqueta[0]) and not confirmar(etiqueta):
            return None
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
    if local and nx + nw + .20 * nh >= imagen.width:
        return None  # No aceptar un número cortado por el recorte.
    if nw < 2.2 * nh or nx - (x + w) > 1.6 * h:
        return None
    if len(der) == 1 and re.fullmatch(r'[0-9]{6,20}', der[0][0]):
        _registrar(observados, der[0][0])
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
        return sum((255 - p) ** 2 for p in r.resize((r.width, 1), Image.Resampling.BOX).tobytes())
    k = max((i / 50 for i in range(-12, 13)), key=lambda k: (puntaje(k), -abs(k)))
    return _cizallar(plana, k), umbral


def _segmentos(binaria, altura):
    proyeccion = binaria.resize((binaria.width, 1), Image.Resampling.BOX)
    valores = [(255 - p) * binaria.height / 255 for p in proyeccion.tobytes()]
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


def _confirmar_rotulo(imagen, etiqueta, ocr, limite):
    """Verifica la palabra aislada. Una pista borrosa nunca autoriza el folio."""
    _, x, y, w, h, _, _ = etiqueta
    if not (20 <= h <= 200 and 1.2*h <= w <= 5.5*h) or time.monotonic() >= limite:
        return False
    recorte = ImageOps.expand(imagen.crop((x, y, x+w, y+h)), 25, fill=255)
    plana, t = _enderezar(recorte, h)
    palabra = _cerrar_tinta(_binaria(plana, t), round(.07*h), 2)
    restante = limite - time.monotonic()
    if restante <= .15:
        return False
    try:
        texto = ocr.image_to_string(palabra, lang='eng', config='--psm 7',
                                    timeout=min(2, restante))
        return bool(_ROTULO.fullmatch(texto.strip()))
    except Exception:
        return False


def _leer_zona(resultado, ocr, limite, observados=None):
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
                _registrar(observados, lectura)
                votos[lectura] += 1
                umbrales.setdefault(lectura, set()).add(t)
    if len(votos) > 1 or len(cantidades) > 1:
        raise FolioMatricialAmbiguo()
    if len(votos) == 1:
        candidato = next(iter(votos))
        if votos[candidato] >= 2 and len(umbrales[candidato]) >= 2:
            return candidato
    return None


def _recortes_locales(gris, etiqueta):
    """Busca el renglón a escala del texto, aunque haya dos papeles inclinados."""
    _, x, y, w, h, _, _ = etiqueta
    if w < 20 or h < 8 or not 1.2 <= w / h <= 5.5 or w > gris.width * .23:
        return
    caja = (max(0, x - round(.8*h)), max(0, y - round(.8*h)),
            min(gris.width, x + round(4.5*w)), min(gris.height, y + round(3.7*h)))
    zona = ImageOps.autocontrast(gris.crop(caja), cutoff=1)
    angulo = _angulo(zona)
    # Ampliar primero conserva el detalle cuando un punto mide sólo uno
    # o dos píxeles. En la segunda variante se corrige la inclinación antes.
    for ancho, primero in ((280, True), (340, False)):
        factor = min(9, max(1, round(ancho / w)), 1800 / max(zona.size))
        fuente = zona
        if not primero:
            fuente = fuente.rotate(angulo, Image.Resampling.BICUBIC, expand=True, fillcolor=255)
        fuente = fuente.resize(tuple(round(n*factor) for n in fuente.size), Image.Resampling.LANCZOS)
        if primero:
            fuente = fuente.rotate(angulo, Image.Resampling.BICUBIC, expand=True, fillcolor=255)
        yield fuente


def _datos_ocr(ocr, imagen, limite):
    restante = limite - time.monotonic()
    if restante <= .15:
        return None
    try:
        return ocr.image_to_data(imagen, lang='eng', config='--psm 6',
                                 output_type=ocr.Output.DICT, timeout=min(4, restante))
    except Exception as exc:
        logging.getLogger(__name__).debug('Localización de FOLIO: %s', type(exc).__name__)
        return None


def _localizar(gris, ocr, limite, es_reimpresion, datos, hay_banco, observados):
    # Si el OCR de la foto completa no ubicó FOLIO, buscarlo una vez
    # en la imagen con sombras atenuadas. Siempre recortar del original.
    for pasada in (0, 1):
        if pasada:
            fondo = gris.filter(ImageFilter.GaussianBlur(6))
            plana = ImageChops.subtract(gris, fondo, offset=180)
            datos = _datos_ocr(ocr, _binaria(plana, 134), limite)
        if not datos:
            continue
        palabras = _palabras(datos, es_reimpresion)
        etiqueta = _rotulo(palabras, admitir_pista=True)
        if not etiqueta:
            continue
        _, x, y, w, h, linea, _ = etiqueta
        if any(p[5] == linea and x+w-2 <= p[1] <= x+w+2*h
               and re.match(r'FISCAL', p[0], re.I) for p in palabras):
            raise FolioMatricialAmbiguo()
        for recorte in _recortes_locales(gris, etiqueta):
            if time.monotonic() >= limite:
                break
            local = _datos_ocr(ocr, recorte, limite)
            if not local:
                continue
            zona = _zona_folio(
                recorte, local, es_reimpresion, local=True, observados=observados,
                confirmar=lambda p: _confirmar_rotulo(recorte, p, ocr, limite),
                exigir_verificador=hay_banco or not _ROTULO.fullmatch(etiqueta[0]))
            if zona:
                numero = _leer_zona(zona, ocr, limite, observados)
                if numero:
                    return numero
        if _ROTULO.fullmatch(etiqueta[0]):
            break
    return None


def leer_folio_matricial(imagen, ocr, es_reimpresion, *, mapa=None, hay_banco=False):
    """No usa dígito verificador ni corrige números por conjetura.

    Exige segmentación coherente y concordancia en dos umbrales distintos.
    El tiempo de OCR sumado está acotado; falla sin bloquear la solicitud.
    """
    if not hasattr(ocr, 'image_to_data'):
        return None
    limite = time.monotonic() + 13
    observados = set()
    try:
        if min(imagen.size) >= 320 and max(imagen.size) >= 650:
            gris = ImageOps.grayscale(imagen)
            gris.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
            if mapa is None:
                mapa = _datos_ocr(ocr, gris, limite)
            candidato = _localizar(gris, ocr, limite, es_reimpresion, mapa, hay_banco, observados)
            if candidato or hay_banco:
                return candidato
        if hay_banco or time.monotonic() >= limite:
            return None
        alineada = _alinear(imagen)
        for variante in (0, 1):
            if time.monotonic() >= limite:
                break
            fuente = (alineada if not variante else
                      alineada.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5)))
            datos = _datos_ocr(ocr, fuente, limite)
            if datos:
                # El filtro de cierre aplicado a toda la imagen une trazos
                # vecinos. Usarlo sólo para localizar, nunca para votar cifras.
                resultado = _zona_folio(alineada, datos, es_reimpresion,
                                        observados=None if variante else observados)
                if resultado:
                    return _leer_zona(resultado, ocr, limite, observados)
        return None
    except (FolioMatricialAmbiguo, ReimpresionMatricial):
        raise
    except Exception as exc:
        logging.getLogger(__name__).debug("OCR matricial: %s", type(exc).__name__)
        # Foto/versión del OCR no compatible: mantener el rechazo normal.
        return None
