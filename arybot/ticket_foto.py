"""Validación de fotos de tickets para el portal de facturación ARY.
No guarda imágenes y no confía en el folio recibido del navegador.
"""
from __future__ import annotations

import base64
import binascii
import io
import logging
import re
import unicodedata
from collections import Counter

MAX_FOTO_BYTES = 3 * 1024 * 1024
MAX_PIXELS = 16_000_000
MIN_WIDTH = 650
MIN_HEIGHT = 800
ERROR_SOLO_BARRAS = (
    'Esta estación requiere el código de barras. Toma una foto de frente con todas '
    'las barras y espacio a ambos lados. Solo ARY IV admite tickets sin barras.'
)


class FotoTicketError(ValueError):
    """Mensaje seguro para mostrar al cliente."""


def _normalizar(texto: str) -> str:
    out = unicodedata.normalize('NFKD', texto.upper())
    return ''.join(x for x in out if not unicodedata.combining(x))


def _es_reimpresion(texto: str) -> bool:
    # Incluir RE-IMPRESION, REIMPRESIÓN, REIMPRESO y REIMP.
    limpio = re.sub(r'[^A-Z0-9]', '', _normalizar(texto))
    return bool(re.search(r'REIMP(?:RES(?:ION|O|A)?|R(?:ES)?|$)', limpio))


def _folios_etiquetados(texto: str) -> list[str]:
    folios = []
    for linea in texto.splitlines():
        normal = _normalizar(linea)
        # Solo tras la etiqueta FOLIO: nunca el teléfono, importe ni RFC.
        m = re.search(r'\bF[O0]L[I1]O\b\s*(?:N[O0]\.?\s*)?[:#-]?\s*([0-9OIL|]{6,20})(?![0-9])', normal)
        if not m:
            continue
        numero = m.group(1).translate(str.maketrans({'O': '0', 'I': '1', 'L': '1', '|': '1'}))
        if numero.isdigit() and 6 <= len(numero) <= 20:
            folios.append(numero)
    return folios


def _numeros_independientes(texto: str) -> list[str]:
    """Números fuera de la línea FOLIO, p. ej. el impreso bajo el código de barras."""
    encontrados = []
    for linea in texto.splitlines():
        if re.search(r'F[O0]L[I1]O', _normalizar(linea)):
            continue
        encontrados.extend(re.findall(r'(?<!\d)\d{8,20}(?!\d)', linea))
    return encontrados



def _folios_codigo_barras(imagen, *, exigir_lector=False) -> list[str]:
    """Decodifica CODE39/CODE128 directamente del papel y de zonas cercanas.

    CODE39 es preferible a tratar de reconstruir 0/6/8 con OCR. No cambia
    ningun digito del dato decodificado y conserva ceros iniciales.
    """
    from PIL import ImageOps

    from .barras_code39 import leer_code39
    # Contrastar la lectura por filas con los motores nativos. No admitir
    # un número distinto sólo porque llegó primero.
    valores = leer_code39(imagen)

    def agregar(valor: str) -> None:
        if re.fullmatch(r'[0-9]{6,20}', valor) and valor not in valores:
            valores.append(valor)

    from PIL import Image

    log = logging.getLogger(__name__)
    gris = ImageOps.grayscale(imagen)
    alto = imagen.height
    recorte = gris.crop((0, round(alto * 0.42), imagen.width, alto))
    contraste = ImageOps.autocontrast(gris)
    variantes = [imagen, gris, recorte, contraste, ImageOps.autocontrast(recorte)]
    # Las capturas pequeñas pueden mejorar al ampliar y añadir zona blanca.
    # Limitar el tamaño para no aumentar demasiado el coste por solicitud.
    if max(gris.size) <= 1000:
        ampliada = contraste.resize(
            (gris.width * 2, gris.height * 2), Image.Resampling.LANCZOS)
        variantes.append(ImageOps.expand(ampliada, border=48, fill=255))

    if max(gris.size) <= 1800:
        variantes.append(ImageOps.expand(contraste, border=max(24, round(gris.width * .07)), fill=255))

    # En una foto tomada de lado, el fondo y la perspectiva de la mesa
    # pueden impedir que el lector encuentre las barras en la imagen completa.
    # Recortar el papel conserva más resolución horizontal y evita que el
    # código compita con objetos que estén alrededor del ticket.
    try:
        papel = _detectar_papel_por_luz(imagen)
    except Exception:
        papel = None
    if papel:
        px0, py0, px1, py1 = papel
        if px1 - px0 >= 120 and py1 - py0 >= 180:
            tira = imagen.crop(papel)
            tira_gris = ImageOps.grayscale(tira)
            tira_contraste = ImageOps.autocontrast(tira_gris)
            variantes.extend((tira, tira_gris, tira_contraste))
            if max(tira_contraste.size) <= 2200:
                for angulo in (-4, 4):
                    girada = tira_contraste.rotate(
                        angulo, resample=Image.Resampling.BICUBIC,
                        expand=True, fillcolor=255)
                    variantes.append(ImageOps.expand(girada, border=32, fill=255))

    lector_operativo = bool(valores)
    try:
        import zxingcpp
        for fuente in variantes:
            codigos = zxingcpp.read_barcodes(fuente)
            lector_operativo = True
            for codigo in codigos:
                formato = re.sub(r'[^A-Z0-9]', '', str(codigo.format).upper())
                if 'CODE39' in formato or 'CODE128' in formato:
                    agregar(str(codigo.text).strip())
        if not valores and max(gris.size) <= 1800:
            for angulo in (-4, 4, -8, 8):
                fuente = ImageOps.expand(contraste.rotate(
                    angulo, resample=Image.Resampling.BICUBIC,
                    expand=True, fillcolor=255), border=32, fill=255)
                for codigo in zxingcpp.read_barcodes(fuente):
                    formato = re.sub(r'[^A-Z0-9]', '', str(codigo.format).upper())
                    if 'CODE39' in formato or 'CODE128' in formato:
                        agregar(str(codigo.text).strip())
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError) as exc:
        log.debug('ZXing no pudo leer: %s', type(exc).__name__)

    try:
        from pyzbar.pyzbar import decode
        for fuente in variantes:
            codigos = decode(fuente)
            lector_operativo = True
            for codigo in codigos:
                if codigo.type not in ('CODE39', 'CODE128'):
                    continue
                try:
                    agregar(codigo.data.decode('ascii').strip())
                except (UnicodeDecodeError, AttributeError):
                    continue
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError) as exc:
        log.debug('PyZbar no pudo leer: %s', type(exc).__name__)

    if not lector_operativo:
        log.error('Ningun lector de barras operativo: comprobar zxingcpp y pyzbar en el Python del portal.')
        if exigir_lector:
            raise FotoTicketError(
                'El lector de codigo de barras no esta disponible temporalmente. '
                'Comunicate con facturacion; no es un problema de tu foto.')

    return valores



def _coincide_codigo_y_ocr(codigo: str, lectura: str) -> bool:
    """Permite hasta dos errores de OCR, nunca elimina los ceros iniciales."""
    return (len(codigo) == len(lectura)
            and sum(a != b for a, b in zip(codigo, lectura)) <= 2)



def _folios_en_zona_folio(im, pytesseract) -> list[str]:
    """Lee SOLO la linea FOLIO, incluso cuando falla el OCR de toda la foto.

    Localiza el rotulo en la imagen original, recorta a su derecha,
    agranda y analiza con dos modos de Tesseract. Un unico resultado
    dudoso nunca autoriza un folio.
    """
    from PIL import Image, ImageOps

    try:
        datos = pytesseract.image_to_data(
            im, lang='spa+eng', config='--psm 6',
            output_type=pytesseract.Output.DICT, timeout=7,
        )
    except Exception:
        return []
    lecturas: list[str] = []
    for i, palabra in enumerate(datos.get('text', [])):
        if not re.fullmatch(r'F[O0]L[I1]O', str(palabra).strip().upper()):
            continue
        try:
            x = int(datos['left'][i])
            y = int(datos['top'][i])
            w = int(datos['width'][i])
            h = int(datos['height'][i])
        except (KeyError, ValueError, TypeError, IndexError):
            continue
        if w < 15 or h < 8:
            continue
        # El numero impreso tiene aproximadamente el doble de anchura
        # que FOLIO; el margen adicional evita cortar ceros del borde.
        zona = (
            max(0, x - round(w * 0.17)),
            max(0, y - round(h * 0.125)),
            min(im.width, x + round(w * 3.6)),
            min(im.height, y + round(h * 1.5)),
        )
        if zona[2] <= zona[0] or zona[3] <= zona[1]:
            continue
        recorte = ImageOps.autocontrast(ImageOps.grayscale(im.crop(zona)))
        recorte = recorte.resize(
            (recorte.width * 2, recorte.height * 2),
            Image.Resampling.LANCZOS,
        )
        for psm in (6, 7):
            try:
                lectura = pytesseract.image_to_string(
                    recorte, lang='spa+eng',
                    config=f'--psm {psm}', timeout=6,
                )
                lecturas.extend(_folios_etiquetados(lectura))
            except Exception:
                continue
        if len(lecturas) >= 2:
            break  # una sola linea FOLIO por ticket
    votos = Counter(lecturas)
    return [n for n, veces in votos.items() if veces >= 2]




def _rescate_compra_y_folio(im, pytesseract) -> tuple[list[str], bool]:
    """OCR localizado para fotos tomadas con el celular.

    En una foto con fondo oscuro, el OCR de la foto completa suele leer
    solamente FOLIO y omitir TOTAL, LITROS y DISPENSARIO. A partir del
    rotulo FOLIO se recortan la linea numerica y los datos de compra.
    Nunca se acepta el numero con una sola lectura, ni se salta la
    prohibicion de reimpresiones.
    """
    from PIL import Image, ImageOps, ImageFilter

    contraste = ImageOps.autocontrast(ImageOps.grayscale(im)).filter(ImageFilter.SHARPEN)
    try:
        datos = pytesseract.image_to_data(
            contraste, lang='spa+eng', config='--psm 6',
            output_type=pytesseract.Output.DICT, timeout=9,
        )
    except Exception:
        return [], False

    for i, palabra in enumerate(datos.get('text', [])):
        if not re.fullmatch(r'F[O0]L[I1]O', str(palabra).strip().upper()):
            continue
        try:
            x = int(datos['left'][i])
            y = int(datos['top'][i])
            w = int(datos['width'][i])
            h = int(datos['height'][i])
        except (KeyError, ValueError, TypeError, IndexError):
            continue
        if w < 15 or h < 8:
            continue

        # Margen vertical generoso: recortar demasiado pegado a la linea
        # impresa hace que Tesseract lea mal los ceros iniciales.
        folio_box = (
            max(0, x - round(w * 0.15)),
            max(0, y - h + 1),
            min(im.width, x + round(w * 3.72)),
            min(im.height, y + round(h * 2.375)),
        )
        if folio_box[2] <= folio_box[0] or folio_box[3] <= folio_box[1]:
            continue
        recorte = im.crop(folio_box)
        folios = []
        for zona in (recorte, recorte.resize(
                (recorte.width * 2, recorte.height * 2), Image.Resampling.LANCZOS)):
            try:
                texto = pytesseract.image_to_string(
                    zona, lang='spa+eng', config='--psm 6', timeout=8)
                folios.extend(_folios_etiquetados(texto))
            except Exception:
                continue
        votos = Counter(folios)
        confirmados = [numero for numero, cuenta in votos.items() if cuenta >= 2]

        # La zona inferior conserva datos de compra que se pierden cuando
        # se reconoce todo el fondo, la interfaz de la camara y el ticket.
        compra_box = (
            max(0, x - round(w * 0.8)),
            min(im.height, y + 3 * h),
            min(im.width, x + round(w * 5.1)),
            min(im.height, y + 23 * h),
        )
        compra_valida = False
        if compra_box[2] > compra_box[0] and compra_box[3] > compra_box[1]:
            compra = ImageOps.autocontrast(ImageOps.grayscale(im.crop(compra_box)))
            compra = compra.filter(ImageFilter.UnsharpMask(
                radius=1.5, percent=180, threshold=1))
            try:
                texto_compra = _normalizar(pytesseract.image_to_string(
                    compra, lang='spa+eng', config='--psm 6', timeout=9))
                # En la zona localizada exigir al menos un concepto de
                # compra Y un importe legible, no solo la palabra FOLIO.
                compra_valida = bool(
                    re.search(r'\b(?:TOTAL|DISPENSARIO|PRODUCTO|LITROS|OPERACION)\b', texto_compra)
                    and re.search(r'\$?\s*\d{1,6}[.,]\d{2}\b', texto_compra)
                )
            except Exception:
                pass
        return confirmados, compra_valida
    return [], False




def _detectar_papel_por_luz(im):
    """Detecta la tira blanca dentro de fotos con fondo oscuro o interfaz de cámara.

    Todo es Pillow (sin NumPy, OpenCV ni conexiones externas). Si el contraste
    no permite localizar el papel, las otras vías de OCR siguen funcionando.
    """
    import statistics
    from PIL import Image, ImageOps, ImageFilter

    mini = ImageOps.grayscale(im)
    mini.thumbnail((420, 800), Image.Resampling.LANCZOS)
    mini = mini.filter(ImageFilter.GaussianBlur(3))
    w, h = mini.size
    if w < 40 or h < 40:
        return None
    pixels = mini.load()
    muestras = sorted(pixels[w // 2, yy] for yy in range(h))
    umbral = max(95, min(179, round(muestras[int((h - 1) * 0.72)] * 0.76)))

    def racha_mayor(banderas, hueco):
        mejor = (0, 0)
        inicio = None
        perdidos = 0
        for pos, activo in enumerate(banderas + [False] * (hueco + 1)):
            if activo:
                if inicio is None:
                    inicio = pos
                perdidos = 0
            elif inicio is not None:
                perdidos += 1
                if perdidos > hueco:
                    fin = pos - perdidos + 1
                    if fin - inicio > mejor[1] - mejor[0]:
                        mejor = (inicio, fin)
                    inicio = None
                    perdidos = 0
        return mejor

    candidatos = []
    for fraccion in (0.4, 0.5, 0.6):
        x = int(w * fraccion)
        izq, der = max(0, x - 3), min(w, x + 4)
        franja = [
            sum(pixels[col, yy] for col in range(izq, der)) / (der - izq) > umbral
            for yy in range(h)
        ]
        inicio, fin = racha_mayor(franja, max(4, h // 120))
        candidatos.append((fin - inicio, inicio, fin, x))
    largo, arriba, abajo, centro = max(candidatos)
    if largo < 0.27 * h:
        return None

    limites = []
    for altura in (0.24, 0.43, 0.62):
        yy = min(h - 1, arriba + int((abajo - arriba) * altura))
        izq = der = centro
        while izq > 3 and pixels[izq, yy] > umbral:
            izq -= 1
        while der < w - 4 and pixels[der, yy] > umbral:
            der += 1
        limites.append((izq, der))
    izq = int(statistics.median(a for a, _ in limites))
    der = int(statistics.median(b for _, b in limites))
    if der - izq < 0.27 * w:
        return None

    return (
        max(0, round(izq * im.width / w)),
        max(0, round(arriba * im.height / h)),
        min(im.width, round(der * im.width / w)),
        min(im.height, round(abajo * im.height / h)),
    )


def _ocr_tira_mejorado(im, pytesseract):
    """Lee folio DOS veces en recortes independientes y valida datos de compra.

    No inventa ceros ni depende de encontrar el rótulo FOLIO con image_to_data.
    El ticket puede ocupar una fracción de la foto original.
    """
    from PIL import ImageOps

    bounds = _detectar_papel_por_luz(im)
    if bounds is None:
        bounds = (0, 0, im.width, im.height)
    x0, y0, x1, y1 = bounds
    w, h = x1 - x0, y1 - y0
    if w < 150 or h < 300:
        return [], False, False

    regiones = [
        (
            max(0, x0 - round(w * 0.07)),
            max(0, y0 + round(h * 0.06)),
            min(im.width, x1 + round(w * 0.05)),
            min(im.height, y0 + round(h * 0.63)),
        ),
        (
            max(0, x0 - round(w * 0.055)),
            max(0, y0 + round(h * 0.11)),
            min(im.width, x1 + round(w * 0.035)),
            min(im.height, y0 + round(h * 0.57)),
        ),
        (
            max(0, x0 + round(w * 0.025)),
            max(0, y0 + round(h * 0.30)),
            min(im.width, x1 - round(w * 0.065)),
            min(im.height, y0 + round(h * 0.88)),
        ),
    ]
    textos = []
    for indice, caja in enumerate(regiones):
        if caja[2] <= caja[0] or caja[3] <= caja[1]:
            return [], False, False
        recorte = im.crop(caja)
        if indice == 2:
            recorte = ImageOps.autocontrast(ImageOps.grayscale(recorte))
        try:
            textos.append(pytesseract.image_to_string(
                recorte, lang='spa+eng', config='--psm 6', timeout=10,
            ))
        except Exception:
            return [], False, False

    # Una etiqueta FOLIO legible en dos recortes diferentes es obligatoria.
    primero = set(_folios_etiquetados(textos[0]))
    segundo = set(_folios_etiquetados(textos[1]))
    repetidos = sorted(primero & segundo)
    compra = _normalizar(textos[2])
    tiene_concepto = bool(re.search(
        r'\b(?:TOTAL|SUBTOTAL|DISPENSARIO|LITROS|PRODUCTO|PRECIO|OPERACION|IMPORTE)\b',
        compra,
    ))
    tiene_importe = bool(re.search(
        r'(?:[$S]\s*)?\d{1,7}[.,]\s*\d{2}\b',
        compra,
    ))
    # Si detecta REIMPRESION en cualquier recorte, debe bloquearse.
    reimpresion = any(_es_reimpresion(t) for t in textos)
    return repetidos, tiene_concepto and tiene_importe, reimpresion




def _leer_numeros_por_rotulo(im, pytesseract) -> list[str]:
    """Busca FOLIO y verifica solo los digitos a su derecha.

    El OCR de la linea completa suele leer 0 como 6/8. Dos recortes, dos
    escalas y dos PSM con whitelist numerica permiten exigir al menos
    cinco votos identicos sin inventar ni quitar ceros iniciales.
    """
    from PIL import Image, ImageOps

    papel = _detectar_papel_por_luz(im)
    regiones = []
    if papel:
        x0, y0, x1, y1 = papel
        if x1 > x0 and y1 > y0:
            tira = im.crop(papel)
            altura = max(1, round((y1 - y0) * 0.68))
            superior = im.crop((x0, y0, x1, y0 + altura))
            regiones.extend([
                (tira, x0, y0),
                (ImageOps.autocontrast(ImageOps.grayscale(tira)), x0, y0),
                (superior, x0, y0),
                (ImageOps.autocontrast(ImageOps.grayscale(superior)), x0, y0),
            ])
    regiones.append((im, 0, 0))

    for region, dx, dy in regiones:
        for psm in (6, 11):
            try:
                datos = pytesseract.image_to_data(
                    region, lang='spa+eng', config=f'--psm {psm}',
                    output_type=pytesseract.Output.DICT, timeout=9)
            except Exception:
                continue
            for i, palabra in enumerate(datos.get('text', [])):
                if not re.fullmatch(r'F[O0]L[I1]O', str(palabra).strip().upper()):
                    continue
                try:
                    x = dx + int(datos['left'][i])
                    y = dy + int(datos['top'][i])
                    ancho = int(datos['width'][i])
                    alto = int(datos['height'][i])
                except (KeyError, IndexError, TypeError, ValueError):
                    continue
                if ancho < 20 or alto < 10:
                    continue
                izquierda = max(0, x + ancho + round(ancho * 0.08))
                arriba = max(0, y + round(alto * 0.08))
                derecha = min(im.width, x + ancho + round(ancho * 2.50))
                abajo = min(im.height, y + round(alto * 1.34))
                if derecha - izquierda < 70 or abajo - arriba < 15:
                    continue
                digitos = im.crop((izquierda, arriba, derecha, abajo))
                lecturas = []
                for escala in (1, 2):
                    ampliada = digitos.resize(
                        (digitos.width * escala, digitos.height * escala),
                        Image.Resampling.LANCZOS)
                    for variante in (
                        ampliada, ImageOps.autocontrast(ImageOps.grayscale(ampliada))
                    ):
                        for modo in (7, 8):
                            try:
                                valor = pytesseract.image_to_string(
                                    variante, lang='eng',
                                    config=f'--psm {modo} -c tessedit_char_whitelist=0123456789',
                                    timeout=7).strip()
                            except Exception:
                                continue
                            if re.fullmatch(r'[0-9]{6,20}', valor):
                                lecturas.append(valor)
                votos = Counter(lecturas).most_common(2)
                if votos:
                    mejor, n = votos[0]
                    segundo = votos[1][1] if len(votos) > 1 else 0
                    if n >= 5 and n >= segundo + 3:
                        return [mejor]
    return []




def _validar_compra_en_papel(im, pytesseract) -> tuple[bool, bool]:
    """Verifica la compra en el papel, no en la captura completa del celular.

    El OCR de toda la fotografia (con fondo oscuro y controles de la camara)
    puede omitir TOTAL, LITROS y DISPENSARIO aunque sean claramente visibles.
    Detectar y recortar el papel permite leer esas palabras y el importe.
    El primer booleano indica que hay datos de compra, el segundo si el
    recibo indica REIMPRESION. No guarda fotos ni altera importes.
    """
    from PIL import ImageOps

    caja = _detectar_papel_por_luz(im)
    if caja is None:
        return False, False
    x0, y0, x1, y1 = caja
    if x1 - x0 < 200 or y1 - y0 < 300:
        return False, False

    papel = ImageOps.autocontrast(ImageOps.grayscale(im.crop(caja)))
    for modo in (6, 11):
        try:
            texto = pytesseract.image_to_string(
                papel, lang='spa+eng', config=f'--psm {modo}', timeout=12)
        except Exception:
            continue
        if _es_reimpresion(texto):
            return False, True
        lectura = _normalizar(texto)
        tiene_total = bool(re.search(r'\bTOTAL\b', lectura))
        otro_dato = bool(re.search(
            r'\b(?:DISPENSARIO|LITROS|PRODUCTO|PRECIO|OPERACION|'
            r'SUBTOTAL|MAGNA|DIESEL|PREMIUM)\b', lectura))
        tiene_importe = bool(re.search(
            r'(?:[$S]\s*)?\d{1,7}[.,]\s*\d{2}\b', lectura))
        if tiene_total and otro_dato and tiene_importe:
            return True, False
    return False, False



def _evidencia_folio_y_compra(im, pytesseract) -> tuple[bool, bool, bool]:
    """Busca la ETIQUETA FOLIO y TOTAL en el papel recortado.

    A diferencia del OCR numerico, aqui no reconstruimos el folio:
    solo confirmamos que la barra decodificada pertenece a un ticket
    de compra. Reconoce variantes OCR FULIO/FULTO.
    """
    from PIL import ImageOps

    caja = _detectar_papel_por_luz(im)
    if caja is None:
        papel = im
    else:
        papel = im.crop(caja)
    papel = ImageOps.autocontrast(ImageOps.grayscale(papel))
    tiene_rotulo = False
    tiene_compra = False
    for psm in (6, 11):
        try:
            texto = pytesseract.image_to_string(
                papel, lang='spa+eng', config=f'--psm {psm}', timeout=12,
            )
        except Exception:
            continue
        if _es_reimpresion(texto):
            return False, False, True
        normal = _normalizar(texto)
        tiene_rotulo |= bool(re.search(r'\bF[O0U]L[I1T]O\b', normal))
        tiene_total = bool(re.search(r'\bT[O0]TAL\b', normal))
        otro_concepto = bool(re.search(
            r'\b(?:DISPENSARIO|L[I1]TROS|PRODUCTO|PRECIO|'
            r'OPERACION|SUBTOTAL|MAGNA|DIESEL|PREMIUM)\b',
            normal,
        ))
        tiene_importe = bool(re.search(
            r'(?:[$S]\s*)?\d{1,7}[.,]\s*\d{2}\b', normal))
        tiene_compra |= tiene_total and otro_concepto and tiene_importe
        if tiene_rotulo and tiene_compra:
            break
    return tiene_rotulo, tiene_compra, False



def _zona_numero_bajo_barras(imagen):
    """Localiza una banda de barras aunque no se pueda decodificar."""
    from PIL import ImageOps
    mini = ImageOps.autocontrast(ImageOps.grayscale(imagen))
    mini.thumbnail((1000, 1000))
    w, h = mini.size
    pix = mini.load()
    bandas = []
    inicio = None
    for y in range(h + 1):
        activo = False
        if y < h:
            fila = [pix[x, y] < 110 for x in range(w)]
            cambios = sum(a != b for a, b in zip(fila, fila[1:]))
            activo = cambios >= 24 and 0.10 < sum(fila) / w < 0.85
        if activo and inicio is None:
            inicio = y
        elif not activo and inicio is not None:
            if y - inicio >= max(12, round(h * 0.035)):
                bandas.append((inicio, y))
            inicio = None
    # Una línea de texto por puntos también presenta muchos cambios
    # blanco/negro. Las barras conservan su patrón vertical entre filas.
    def banda_consistente(banda):
        a, b = banda
        centro = (a + b) // 2
        referencia = {x for x in range(w) if pix[x, centro] < 110}
        concordantes = 0
        for fraccion in (.15, .30, .70, .85):
            y = a + round((b - a - 1) * fraccion)
            fila = {x for x in range(w) if pix[x, y] < 110}
            margen = min(45, round(abs(y - centro) * .3) + 2)
            for delta in range(-margen, margen + 1):
                movida = {x + delta for x in fila}
                union = len(referencia | movida)
                if union and len(referencia & movida) / union >= .60:
                    concordantes += 1
                    break
        return concordantes >= 3
    bandas = [banda for banda in bandas if banda_consistente(banda)]
    if not bandas:
        return None
    a, b = max(bandas, key=lambda z: z[1] - z[0])
    altura = b - a
    if any(z != (a, b) and z[1] - z[0] >= altura * 0.6 for z in bandas):
        return None
    # El número legible queda pegado al borde inferior de las barras. Antes
    # empezábamos después de la banda completa y terminábamos leyendo el
    # teléfono de WhatsApp que aparece más abajo en algunos tickets. Incluye
    # el último tramo de las barras y sólo la franja inmediata inferior.
    arriba = max(0, a + round(altura * 0.82))
    abajo = min(h, b + max(18, round(altura * 0.18), round(h * 0.02)))
    if abajo - arriba < 10:
        return None
    xs = [x for x in range(w) if pix[x, (a + b) // 2] < 110]
    izq = max(0, min(xs) - round(w * 0.025))
    der = min(w, max(xs) + round(w * 0.025) + 1)
    return imagen.crop((
        round(izq * imagen.width / w), round(arriba * imagen.height / h),
        round(der * imagen.width / w), round(abajo * imagen.height / h)))


def _votos_ocr_bajo_barras(zona):
    """Respaldo: diez digitos impresos, dos lecturas iguales, sin inventar ceros."""
    from PIL import Image, ImageOps
    if zona is None:
        return Counter()
    try:
        import pytesseract
        from .ocr_ticket import find_tesseract
        exe = find_tesseract()
        if not exe:
            logging.getLogger(__name__).warning('Respaldo OCR: Tesseract no instalado.')
            return Counter()
        pytesseract.pytesseract.tesseract_cmd = exe
    except (ImportError, OSError):
        return Counter()
    gris = ImageOps.autocontrast(ImageOps.grayscale(zona))
    gris.thumbnail((1600, 900), Image.Resampling.LANCZOS)
    if gris.width < 1200 and gris.height < 450:
        gris = gris.resize((gris.width * 2, gris.height * 2), Image.Resampling.LANCZOS)
    gris = ImageOps.expand(gris, border=20, fill=255)
    variantes = (
        (gris, 7),
        (gris.point(lambda v: 0 if v < 130 else 255), 6),
        (gris.point(lambda v: 0 if v < 150 else 255), 11),
    )
    votos = Counter()
    for fuente, modo in variantes:
        try:
            texto = pytesseract.image_to_string(
                fuente, lang='eng', config=f'--psm {modo}', timeout=4)
        except Exception as exc:
            logging.getLogger(__name__).debug('Respaldo OCR: %s', type(exc).__name__)
            continue
        # No eliminar signos ni juntar fragmentos de numeros.
        candidatos = set(re.findall(r'(?m)^[ \t]*([0-9]{10})[ \t]*$', texto))
        votos.update(candidatos)
    return votos


def _folio_ocr_bajo_barras(imagen) -> str | None:
    votos = _votos_ocr_bajo_barras(_zona_numero_bajo_barras(imagen))
    if len(votos) == 1 and max(votos.values()) >= 2:
        return next(iter(votos))
    return None


def _folios_impresos_estrictos(texto: str) -> set[str]:
    """Sólo números enteros junto al rótulo FOLIO del ticket.

    No reconstruir cifras confundidas con letras, unir fragmentos,
    tomar otros números del recibo ni truncar un folio demasiado largo.
    """
    rotulo = (r'F[O0]L[I1][O0](?:[ \t]+DEL[ \t]+TICKET)?'
              r'(?:[ \t]+(?:N[O0°]\.?|NUM(?:ERO)?\.?))?[ \t]*[:#-]?[ \t]*')
    lineas = [linea.strip() for linea in _normalizar(texto).splitlines() if linea.strip()]
    folios = set()
    for i, linea in enumerate(lineas):
        m = re.fullmatch(rotulo + r'([0-9]{6,20})(?:[ \t]+(?:FECHA|HORA|TURNO|'
                         r'ESTACION|BOMBA|DISPENSARIO)\b.*)?', linea)
        if m:
            folios.add(m.group(1))
        elif (re.fullmatch(rotulo, linea) and i + 1 < len(lineas)
              and re.fullmatch(r'[0-9]{6,20}', lineas[i + 1])):
            folios.add(lineas[i + 1])
    return folios


def _folio_impreso_en_zona(imagen, pytesseract) -> str | None:
    """Lee los dígitos inmediatamente a la derecha de FOLIO.

    En tickets matriciales Tesseract puede devolver nueve dígitos, perder
    ceros iniciales o confundirlos con 9 cuando analiza toda la fotografía.
    Primero localizamos el rótulo en una zona pequeña del papel y después
    leemos sólo el recorte numérico con escala y whitelist de dígitos. Así no
    puede convertir el teléfono de WhatsApp, un importe o un folio fiscal en
    el folio del ticket.
    """
    if not hasattr(pytesseract, 'image_to_data'):
        return None
    try:
        # La detección del papel reduce el fondo y hace que image_to_data
        # termine dentro del límite incluso en fotos de 1200 x 1600.
        papel = _detectar_papel_por_luz(imagen)
        if papel:
            x0, y0, x1, y1 = papel
            base = imagen.crop((x0, y0, x1,
                                min(y1, y0 + round((y1 - y0) * .62))))
            offset_x, offset_y = x0, y0
        else:
            base = imagen.crop((0, 0, imagen.width,
                                round(imagen.height * .62)))
            offset_x = offset_y = 0
        if base.width < 240 or base.height < 180:
            return None
        mapa = pytesseract.image_to_data(
            base, lang='eng', config='--psm 6',
            output_type=pytesseract.Output.DICT, timeout=5)
    except Exception:
        return None

    etiquetas = []
    for i, palabra in enumerate(mapa.get('text', [])):
        limpio = _normalizar(str(palabra).strip())
        if not re.fullmatch(r'F[O0U]L[I1][O0GQ]', limpio):
            continue
        try:
            x = offset_x + int(mapa['left'][i])
            y = offset_y + int(mapa['top'][i])
            w = int(mapa['width'][i])
            h = int(mapa['height'][i])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if w >= 35 and h >= 15:
            etiquetas.append((x, y, w, h))
    if not etiquetas:
        return None
    if len(etiquetas) > 1:
        raise FotoTicketError('Se detectaron varios folios. Toma una foto de un solo ticket.')

    texto_mapa = ' '.join(str(palabra) for palabra in mapa.get('text', [])
                          if str(palabra).strip())
    if _es_reimpresion(texto_mapa):
        raise FotoTicketError('Este ticket indica REIMPRESIÓN. Envía el ticket original.')
    if re.search(r'\b(?:BANORTE|BBVA|SANTANDER|BANAMEX|ARQC|VOUCHER|AID|MASTERCARD)\b'
                 r'|COPIA\s+CLIENTE|NUMERO\s+DE\s+TARJETA',
                 _normalizar(texto_mapa)):
        # Deja que la pasada completa confirme el comprobante bancario. No
        # aceptamos un folio aislado cuando la foto mezcla ambos recibos.
        return None

    x, y, w, h = etiquetas[0]
    # El número comienza apenas después de FOLIO. El margen superior e
    # inferior admite la inclinación del papel sin incluir DIGITO VERIFICADOR.
    cajas = (
        (x + round(w * 1.00), y - round(h * .10),
         x + round(w * 4.15), y + round(h * 1.40)),
        (x + round(w * 1.05), y - round(h * .04),
         x + round(w * 4.00), y + round(h * 1.32)),
    )
    lecturas = []
    votos = Counter()
    from PIL import Image, ImageOps, ImageFilter
    for caja in reversed(cajas):
        izquierda, arriba, derecha, abajo = caja
        recorte = imagen.crop((max(0, izquierda), max(0, arriba),
                               min(imagen.width, derecha), min(imagen.height, abajo)))
        if recorte.width < 120 or recorte.height < 25:
            continue
        for escala in (4, 3, 2):
            ampliada = recorte.resize(
                (recorte.width * escala, recorte.height * escala),
                Image.Resampling.LANCZOS)
            fuentes = (
                ImageOps.autocontrast(ImageOps.grayscale(ampliada)).filter(ImageFilter.SHARPEN),
                ImageOps.autocontrast(ImageOps.grayscale(ampliada)),
            )
            for fuente in fuentes:
                for psm in (6, 7):
                    try:
                        texto = pytesseract.image_to_string(
                            fuente, lang='eng',
                            config=f'--psm {psm} -c tessedit_char_whitelist=0123456789',
                            timeout=4)
                    except Exception:
                        continue
                    valor = re.sub(r'[^0-9]', '', texto)
                    if re.fullmatch(r'[0-9]{6,20}', valor):
                        lecturas.append(valor)
                        votos[valor] += 1
                        # Dos modos de segmentación coincidentes en el recorte
                        # del rótulo dan una confirmación rápida y evitan que
                        # el flujo espere las demás variantes de Tesseract.
                        if len(valor) == 10 and votos[valor] >= 2:
                            return valor
    if not lecturas:
        return None

    # Variantes que pierden ceros suelen conservar el sufijo real. Dentro del
    # grupo dominante elegimos la lectura más larga y con más ceros iniciales.
    grupos = {}
    for valor, cuenta in votos.items():
        grupos.setdefault(valor[-7:], []).append((valor, cuenta))
    grupo = max(grupos.values(), key=lambda filas: sum(cuenta for _, cuenta in filas))
    valor, _ = max(
        grupo,
        key=lambda fila: (len(fila[0]), len(fila[0]) - len(fila[0].lstrip('0')),
                          fila[1]),
    )
    return valor


def _folio_ocr_impreso(imagen) -> str | None:
    """Respaldo local para tickets sin barras: dos lecturas concordantes
    del folio etiquetado, sin ninguna lectura numérica contradictoria.
    """
    from PIL import Image, ImageFilter, ImageOps
    log = logging.getLogger(__name__)
    try:
        import pytesseract
        from .ocr_ticket import find_tesseract
        exe = find_tesseract()
        if not exe:
            return None
        pytesseract.pytesseract.tesseract_cmd = exe
    except (ImportError, OSError):
        return None

    # La etiqueta grande es la lectura principal. Resolverla antes de las
    # pasadas OCR de la foto completa evita que el texto de WhatsApp, importes
    # y fechas compitan con el folio del ticket.
    localizado = _folio_impreso_en_zona(imagen, pytesseract)
    if localizado:
        return localizado

    gris = ImageOps.grayscale(imagen)
    gris.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
    original = gris
    if max(gris.size) < 1000:
        gris = gris.resize((gris.width * 2, gris.height * 2), Image.Resampling.LANCZOS)
    contraste = ImageOps.autocontrast(gris).filter(ImageFilter.SHARPEN)
    variantes = (
        (gris, 6),
        (contraste, 11),
        (contraste.point(lambda v: 0 if v < 155 else 255), 6),
    )
    votos = Counter()
    mapa = None
    hay_banco = False
    for i, (fuente, modo) in enumerate(variantes):
        try:
            # FOLIO y los dígitos son legibles con el paquete inglés de
            # Tesseract, que también se usa para leer debajo de las barras.
            if (i == 0 and min(original.size) >= 320 and max(original.size) >= 650
                    and hasattr(pytesseract, 'image_to_data')):
                # Una misma pasada da el texto y las coordenadas en la foto.
                mapa = pytesseract.image_to_data(original, lang='eng', config='--psm 6',
                                                  output_type=pytesseract.Output.DICT, timeout=5)
                lineas = {}
                for j, palabra in enumerate(mapa['text']):
                    if str(palabra).strip():
                        clave = tuple(mapa[k][j] for k in ('block_num', 'par_num', 'line_num'))
                        lineas.setdefault(clave, []).append(str(palabra))
                texto = '\n'.join(' '.join(fila) for fila in lineas.values())
            else:
                texto = pytesseract.image_to_string(
                    fuente, lang='eng', config=f'--psm {modo}', timeout=5)
        except Exception as exc:
            log.debug('OCR de folio impreso: %s', type(exc).__name__)
            continue
        if _es_reimpresion(texto):
            raise FotoTicketError('Este ticket indica REIMPRESIÓN. Envía el ticket original.')
        normal = _normalizar(texto)
        if len(re.findall(r'\bF[O0]L[I1][O0]\b', normal)) > 1:
            raise FotoTicketError('Se detectaron varios folios. Toma una foto de un solo ticket.')
        if re.search(r'\b(?:BANORTE|BBVA|SANTANDER|BANAMEX|ARQC|VOUCHER|AID|MASTERCARD)\b'
                     r'|COPIA\s+CLIENTE|NUMERO\s+DE\s+TARJETA', normal):
            hay_banco = True
        votos.update(_folios_impresos_estrictos(texto))
    if len(votos) > 1:
        raise FotoTicketError('Se leyeron folios distintos. Toma otra foto de un solo ticket, enfocando FOLIO.')
    if not hay_banco and len(votos) == 1 and max(votos.values()) >= 2:
        return next(iter(votos))
    # La impresión por puntos puede romper cada cifra en pequeños trazos.
    from .ocr_folio_matricial import (leer_folio_matricial, FolioMatricialAmbiguo,
                                      ReimpresionMatricial)
    try:
        candidato = leer_folio_matricial(imagen, pytesseract, _es_reimpresion,
                                           mapa=mapa, hay_banco=hay_banco)
    except ReimpresionMatricial:
        raise FotoTicketError('Este ticket indica REIMPRESIÓN. Envía el ticket original.') from None
    except FolioMatricialAmbiguo:
        raise FotoTicketError('No se confirmó el folio. Toma otra foto nítida de FOLIO.') from None
    if candidato and votos and candidato not in votos:
        raise FotoTicketError('Se leyeron folios distintos. Toma otra foto de un solo ticket, enfocando FOLIO.')
    if hay_banco and not candidato:
        raise FotoTicketError('No se confirmó el folio del ticket de combustible. '
                              'Fotografía sólo el ticket de la estación, sin el comprobante bancario.')
    return candidato


def _folio_vision_bajo_barras(imagen):
    """Return candidate and independent local corroboration separately."""
    zona = _zona_numero_bajo_barras(imagen)
    if zona is None:
        return None, False
    from .ticket_vision import leer_numero_recortado
    log = logging.getLogger(__name__)
    # Call vision even if local OCR returned nothing or contradictory digits.
    candidato = leer_numero_recortado(zona)
    if not isinstance(candidato, str) or not re.fullmatch(r"[0-9]{10}", candidato):
        log.info("GROQ VISION: sin candidato válido.")
        return None, False
    votos = _votos_ocr_bajo_barras(zona)
    corroborado = len(votos) == 1 and candidato in votos
    log.warning("GROQ VISION: %s.", "lectura corroborada por OCR local" if corroborado
                else "candidato sin corroboración local")
    return candidato, corroborado


def _confirmar_vision(imagen, candidato):
    """Repite la lectura visual sin revelar el primer folio al modelo.
    Es concordancia entre lecturas, NO evidencia independiente de la venta.
    """
    zona = _zona_numero_bajo_barras(imagen)
    if zona is None:
        return False
    from .ticket_vision import leer_numero_recortado
    segundo = leer_numero_recortado(zona, variante=True)
    coincide = isinstance(segundo, str) and segundo == candidato
    logging.getLogger(__name__).warning("GROQ VISION: segunda lectura %s.",
                                        "coincidente" if coincide else
                                        ("sin respuesta válida" if segundo is None else "discrepante"))
    return coincide


def analizar_codigo_barras_foto(foto_base64: str, *, solo_barras=False, vision=False, confirmar_vision=False) -> dict[str, str]:
    """Lee CODE39/CODE128, los números bajo las barras o el FOLIO impreso.

    Se conserva el modo codigo_barras del contrato web por compatibilidad.
    La foto puede ser un recorte de barras o del rótulo FOLIO; conserva
    los ceros iniciales. La lectura NO acredita por sí
    solo fecha, compra original ni ausencia de reimpresiones. Esos datos
    deben verificarse en el flujo de facturacion.
    """
    if (not isinstance(foto_base64, str) or not foto_base64
            or len(foto_base64) > MAX_FOTO_BYTES * 4 // 3 + 16):
        raise FotoTicketError(
            'Toma una foto JPG, PNG o WEBP del código de barras o del FOLIO (máximo 3 MB).')
    try:
        datos = base64.b64decode(foto_base64, validate=True)
    except (ValueError, binascii.Error):
        raise FotoTicketError('No se pudo abrir la foto del ticket.') from None
    if not 1000 <= len(datos) <= MAX_FOTO_BYTES:
        raise FotoTicketError('La foto del ticket debe pesar menos de 3 MB.')
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(datos)) as imagen:
            if imagen.format not in {'JPEG', 'PNG', 'WEBP'}:
                raise FotoTicketError('Usa una imagen JPG, PNG o WEBP.')
            if imagen.width * imagen.height > MAX_PIXELS:
                raise FotoTicketError('La imagen es demasiado grande.')
            imagen.load()
            foto = ImageOps.exif_transpose(imagen).convert('RGB')
    except FotoTicketError:
        raise
    except Exception:
        raise FotoTicketError('La foto del ticket no se pudo abrir.') from None
    # Una foto de solo barras puede medir 350 x 140: no exigir la
    # resolucion minima de un ticket fotografiado completo.
    if min(foto.size) < 90 or max(foto.size) < 260:
        raise FotoTicketError(
            'Acércate al código de barras o a la palabra FOLIO y su número para que ocupen la foto.')

    error_lector = None
    try:
        codigos = _folios_codigo_barras(foto, exigir_lector=True)
    except FotoTicketError as exc:
        codigos = []
        error_lector = exc
    if len(codigos) > 1:
        raise FotoTicketError(
            'Se detectaron codigos distintos. Toma una foto de un solo codigo de barras.')
    if codigos:
        return {'folio': codigos[0]}
    if solo_barras:
        if error_lector is not None:
            raise error_lector
        raise FotoTicketError(ERROR_SOLO_BARRAS)
    # El FOLIO grande y etiquetado es la referencia principal cuando el
    # lector no pudo decodificar las barras. El texto pequeño bajo las barras
    # se imprime con menos contraste y puede repetir el mismo error de OCR.
    # Se mantiene como respaldo para recortes que sólo contienen esa zona.
    folio_impreso = _folio_ocr_impreso(foto)
    if folio_impreso:
        return {'folio': folio_impreso, 'lectura': 'folio_impreso'}
    folio_ocr = _folio_ocr_bajo_barras(foto)
    if folio_ocr:
        return {'folio': folio_ocr}
    if vision:
        # Vision works in production. At submission a non-corroborated
        # candidate requires a second matching visual reading.
        from .ticket_vision import piloto_habilitado
        if piloto_habilitado():
            folio_vision, corroborado = _folio_vision_bajo_barras(foto)
            if folio_vision:
                metodo = 'groq_corroborada' if corroborado else 'groq_no_verificada'
                if not corroborado and confirmar_vision and _confirmar_vision(foto, folio_vision):
                    metodo = 'groq_doble_lectura'
                return {'folio': folio_vision, 'lectura': metodo}
    if error_lector is not None:
        raise error_lector
    raise FotoTicketError(
        'No se pudo decodificar el codigo de barras ni confirmar el numero impreso. '
        'Enfoca todas las barras o la palabra FOLIO y todos los dígitos que aparecen junto a ella.')



def analizar_ticket_foto(foto_base64: str, *, solo_barras=False) -> dict[str, str]:
    """Extrae el folio como cadena y rechaza tickets ilegibles/reimpresiones."""
    if (not isinstance(foto_base64, str) or not foto_base64
            or len(foto_base64) > MAX_FOTO_BYTES * 4 // 3 + 16):
        raise FotoTicketError('Sube una foto JPG, PNG o WEBP del ticket (máximo 3 MB).')
    try:
        foto = base64.b64decode(foto_base64, validate=True)
    except (ValueError, binascii.Error):
        raise FotoTicketError('La fotografía no se pudo leer. Toma otra foto del ticket.') from None
    if not 1000 <= len(foto) <= MAX_FOTO_BYTES:
        raise FotoTicketError('La foto debe ser legible y no superar 3 MB.')
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(foto)) as loaded:
            if loaded.format not in {'JPEG', 'PNG', 'WEBP'}:
                raise FotoTicketError('Usa una foto JPG, PNG o WEBP.')
            if loaded.width * loaded.height > MAX_PIXELS:
                raise FotoTicketError('La foto es demasiado grande. Reduce su tamaño e inténtalo.')
            loaded.load()
            im = ImageOps.exif_transpose(loaded).convert('RGB')
    except FotoTicketError:
        raise
    except Exception:
        raise FotoTicketError('No se pudo abrir la foto. Vuelve a tomarla, por favor.') from None
    if min(im.width, im.height) < MIN_WIDTH or max(im.width, im.height) < MIN_HEIGHT:
        raise FotoTicketError('La foto tiene poca resolución. Acércate al ticket e inténtalo otra vez.')
    try:
        import pytesseract
        from PIL import ImageOps, ImageFilter
        from .ocr_ticket import find_tesseract
        exe = find_tesseract()
        if not exe:
            raise FotoTicketError('La lectura del ticket no está disponible. Comunícate con facturación.')
        pytesseract.pytesseract.tesseract_cmd = exe
        original = pytesseract.image_to_string(im, lang='spa+eng', config='--psm 6', timeout=12)
        contrastada = ImageOps.autocontrast(ImageOps.grayscale(im)).filter(ImageFilter.SHARPEN)
        alternativa = pytesseract.image_to_string(contrastada, lang='spa+eng', config='--psm 6', timeout=12)
    except FotoTicketError:
        raise
    except Exception:
        raise FotoTicketError('No se pudo leer el ticket. Intenta otra foto más nítida.') from None

    if _es_reimpresion(original) or _es_reimpresion(alternativa):
        raise FotoTicketError('Este ticket indica REIMPRESIÓN. No se puede facturar desde el portal.')

    # Un OCR que repite 8 veces un digito equivocado NO confirma el folio.
    # Decodificar CODE39/CODE128 proporciona el numero sin sustituir cifras.
    barras = _folios_codigo_barras(im)
    if len(barras) > 1:
        raise FotoTicketError(
            'Se encontraron codigos de barras contradictorios en la foto. '
            'No se acepto ningun folio.')

    rotulo_papel, compra_papel, reimp_papel = _evidencia_folio_y_compra(
        im, pytesseract)
    if reimp_papel:
        raise FotoTicketError(
            'Este ticket indica REIMPRESIÓN. No se puede facturar desde el portal.')

    comprobante = _normalizar(original + '\n' + alternativa)
    rotulo_global = bool(re.search(r'\bF[O0U]L[I1T]O\b', comprobante))
    compra_global = bool(
        re.search(r'\bTOTAL\b', comprobante)
        and re.search(
            r'\b(?:DISPENSARIO|LITROS|PRODUCTO|PRECIO|OPERACION)\b',
            comprobante)
        and re.search(r'(?:[$S]\s*)?\d{1,7}[.,]\s*\d{2}\b',
                      comprobante))

    if barras:
        # Un barcode es mas preciso que los digitos OCR; sin embargo,
        # una lectura etiquetada claramente contradictoria impide
        # confundir un codigo de otro ticket. FULIO/FULTO no generan
        # una lectura numerica etiquetada y no bloquean el barcode.
        impresos = set(_folios_etiquetados(original) +
                       _folios_etiquetados(alternativa))
        if impresos and not any(
            _coincide_codigo_y_ocr(barras[0], impreso)
            for impreso in impresos
        ):
            raise FotoTicketError(
                'El folio impreso no coincide con el codigo de barras. '
                'No se acepto ningun numero.')

        # No exigir que Tesseract lea bien TODOS los digitos: el
        # codigo de barras ya contiene el folio exacto. El OCR solo
        # debe confirmar la etiqueta FOLIO y los datos de una compra.
        if not (rotulo_papel or rotulo_global):
            raise FotoTicketError(
                'El codigo de barras se leyo, pero el OCR no detecto '
                'la palabra FOLIO en el papel.')
        if not (compra_papel or compra_global):
            raise FotoTicketError(
                'El codigo de barras se leyo, pero no se confirmaron '
                'TOTAL y datos de la compra.')
        return {'folio': barras[0]}

    if solo_barras:
        raise FotoTicketError(ERROR_SOLO_BARRAS)
    # Sin codigo decodificable NO usar mayoria de 5/8 pasadas. Requerir
    # dos impresiones diferentes de exactamente el mismo folio: la linea
    # FOLIO y los numeros que aparecen debajo del codigo de barras.
    etiquetados = set(
        _folios_etiquetados(original) + _folios_etiquetados(alternativa))
    independientes = set(
        _numeros_independientes(original) + _numeros_independientes(alternativa))
    coincidentes = etiquetados & independientes
    if len(coincidentes) != 1:
        raise FotoTicketError(
            'No se pudo confirmar el folio exacto: no se decodifica el codigo de barras ni se obtienen '
            'dos impresiones identicas del folio. No se acepto ningun numero.')

    if not (compra_papel or compra_global):
        raise FotoTicketError(
            'Se leyo el folio, pero no se confirmaron TOTAL y los '
            'datos de compra.')
    return {'folio': next(iter(coincidentes))}
