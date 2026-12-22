"""Lectura local del valor pintado por TDBLookupComboBox.

Sólo recibe el control cerrado. Nunca se consulta una captura del catálogo
para dar por seleccionada una opción. La imagen se procesa en memoria.
"""
from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import subprocess

from .ocr_ticket import find_tesseract
from .regimen_fiscal import normalizar_regimen


def _linea(imagen):
    from PIL import Image, ImageOps, ImageStat
    ancho, alto = imagen.size
    if not (140 <= ancho <= 1200 and 15 <= alto <= 55):
        raise ValueError('Tamaño inesperado del campo fiscal.')
    # Excluir el marco, el rectángulo punteado del foco y la flecha.
    borde = max(2, round(alto * .17))
    recorte = imagen.crop((2, borde, ancho - alto - 3, alto - borde)).convert('RGB')
    rojo, verde, azul = ImageStat.Stat(recorte).median
    seleccionado = azul > rojo + 45 and azul > verde
    if seleccionado:
        # Letras blancas sobre el azul de selección de Windows.
        gris = ImageOps.invert(recorte.getchannel('G'))
    else:
        gris = ImageOps.grayscale(recorte)
    interior = gris.crop((3, 0, gris.width - 3, gris.height))
    fondo = ImageStat.Stat(interior).median[0]
    if sum(interior.histogram()[:max(0, fondo - 38)]) < 15:
        return None
    escala = 3.6 if seleccionado else 4
    gris = gris.resize((int(gris.width * escala), gris.height * 4), resample=Image.Resampling.LANCZOS)
    return ImageOps.expand(ImageOps.autocontrast(gris), border=16, fill=255)


# Respaldo de Windows 10/11 si la VM no tiene Tesseract. El comando es
# fijo: la imagen PNG se pasa por stdin, nunca en argumentos ni en disco.
_OCR_WINDOWS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$async = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Wait-Result($op, [Type]$type) {
    $task = $async.MakeGenericMethod($type).Invoke($null, @($op))
    $task.GetAwaiter().GetResult()
}
$stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
$buffer = [IO.MemoryStream]::new()
[Console]::OpenStandardInput().CopyTo($buffer)
$writer = [Windows.Storage.Streams.DataWriter]::new($stream)
$writer.WriteBytes($buffer.ToArray())
$null = Wait-Result ($writer.StoreAsync()) ([uint32])
$null = $writer.DetachStream()
$stream.Seek(0)
$decoder = Wait-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Wait-Result ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$result = Wait-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
[Console]::Write($result.Text)
"""


def leer_selector(imagen):
    linea = _linea(imagen)
    if linea is None:
        return ''
    datos = BytesIO()
    linea.save(datos, format='PNG')
    comandos = []
    motor = find_tesseract()
    if motor:
        comandos.append([motor, 'stdin', 'stdout', '--psm', '7', '-l', 'eng'])
    if os.name == 'nt':
        ps = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        comandos.append([str(ps), '-NoProfile', '-NonInteractive', '-Command', _OCR_WINDOWS])
    for comando in comandos:
        try:
            proceso = subprocess.run(comando, input=datos.getvalue(), capture_output=True,
                                     timeout=8, check=True,
                                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.SubprocessError):
            continue
        valor = proceso.stdout.decode('utf-8-sig', errors='replace').strip()
        if normalizar_regimen(valor):
            return valor
    raise RuntimeError('No se pudo leer la selección fiscal con el OCR local. Comprueba Tesseract o el OCR de Windows.')
