"""Validación y respuestas del portal. No conecta a Polaris ni captura tarjetas."""
from __future__ import annotations
import re
from .cliente_model import AltaCliente, CODIGO_RFC_DUPLICADO
from .regimen_fiscal import opciones_regimen
from .coincidencia_fiscal import CODIGO_VERIFICACION_FISCAL, MENSAJE_VERIFICACION_FISCAL
from .dialogos_cfdi import CODIGO_DATOS_TIMBRADO_RECHAZADOS, MENSAJE_DATOS_TIMBRADO_RECHAZADOS
from .constancia_fiscal import leer_constancia_pdf_base64, ConstanciaError
from .cliente_facturacion import (CODIGO_SIN_REGIMEN, MENSAJE_SIN_REGIMEN,
                                 CODIGO_NO_REGISTRADO, MENSAJE_NO_REGISTRADO)
from .parser import STATIONS, USO_CFDI, Solicitud, fecha_facturable_portal
from .ticket_foto import (analizar_ticket_foto, analizar_codigo_barras_foto,
                          FotoTicketError, ERROR_SOLO_BARRAS)
from .cola_modelo import datos_alta, factura_datos, tracking
from .asistencia_whatsapp import datos_asistencia

PAGOS = {
    'EFECTIVO': 'Efectivo',
    'TARJETA DE CREDITO': 'Tarjeta de crédito',
    'TARJETA DE DEBITO': 'Tarjeta de débito',
    'TRANSFERENCIA ELECTRONICA DE FONDOS': 'Transferencia',
}

class EntradaPortalError(ValueError):
    pass


def texto(body, key, *, max_len=254, opcional=False):
    value = body.get(key, '' if opcional else None)
    if not isinstance(value, str):
        raise EntradaPortalError('Falta el campo ' + key + ' o su formato no es válido.')
    if len(value) > max_len or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise EntradaPortalError('Revisa el campo ' + key + ': tiene caracteres o una longitud no permitidos.')
    return value.strip()


def leer_foto_portal(foto, estacion, modo, *, vision=False, envio=False):
    """La misma regla rige la prelectura y la nueva lectura al enviar."""
    # La página anterior solo enviaba foto y modo al consultar. En esa
    # consulta se permite decodificar barras, sin inferir la estación.
    # El envío siempre requiere la estación real y vuelve a leer la foto.
    previa_anterior = estacion is None and not envio and modo == 'codigo_barras'
    if not previa_anterior and (not isinstance(estacion, str) or estacion not in STATIONS):
        raise FotoTicketError('Selecciona la estación antes de subir la foto.')
    solo_barras = estacion != 'ARY IV'
    if modo == 'ticket_completo':
        resultado = analizar_ticket_foto(foto, solo_barras=solo_barras)
    elif modo != 'codigo_barras':
        raise FotoTicketError('Modo de lectura de ticket no permitido.')
    elif solo_barras:
        resultado = analizar_codigo_barras_foto(foto, solo_barras=True)
    elif vision:
        resultado = analizar_codigo_barras_foto(foto, vision=True, confirmar_vision=envio)
    else:
        resultado = analizar_codigo_barras_foto(foto)
    if solo_barras and resultado.get('lectura'):
        raise FotoTicketError(ERROR_SOLO_BARRAS)
    if resultado.get('lectura') == 'groq_no_verificada':
        raise FotoTicketError('La segunda lectura del folio no se pudo confirmar. '
                              'Vuelve a fotografiar el ticket de frente.')
    return resultado


def validar_entrada(body, *, vision=False):
    if not isinstance(body, dict):
        raise EntradaPortalError('La solicitud debe contener un formulario válido.')
    campos_portal = {
        'tipo', 'estacion', 'constancia_pdf', 'correo', 'correo_confirmacion',
        'confirmado', 'sitio_web', 'telefono', 'ticket', 'fecha_ticket', 'rfc', 'rfc_confirmacion',
        'forma_pago', 'uso_cfdi', 'foto_ticket', 'modo_ticket', 'regimen_fiscal', 'razon_social', 'codigo_postal'
    }
    if len(body) > len(campos_portal) or any(not isinstance(k, str) for k in body):
        raise EntradaPortalError('El formulario contiene una estructura no admitida.')
    if set(body) - campos_portal:
        raise EntradaPortalError('El formulario contiene campos no admitidos.')
    if body.get('confirmado') is not True:
        raise EntradaPortalError('Confirma que revisaste los datos antes de enviar.')
    if body.get('sitio_web', '') != '':
        raise EntradaPortalError('No se pudo validar el formulario. Recarga la página.')
    kind = body.get('tipo')
    if kind not in ('ALTA', 'FACTURA'):
        raise EntradaPortalError('Selecciona alta de cliente o facturar ticket.')
    if kind == 'FACTURA' and ({'razon_social','codigo_postal'} & body.keys()):
        raise EntradaPortalError('El formulario contiene campos no admitidos para facturación.')
    station = texto(body, 'estacion', max_len=50)
    if station not in STATIONS:
        raise EntradaPortalError('Selecciona la estación que corresponde a tu ticket.')
    # ALTA manual captura los datos completos sin consulta idCIF.
    # El modo documental conserva el lector original de la constancia.
    identidad = None
    manual = 'rfc' in body or 'rfc_confirmacion' in body
    if manual:
        rfc = texto(body, 'rfc', max_len=13).upper()
        confirmacion = texto(body, 'rfc_confirmacion', max_len=13).upper()
        if not re.fullmatch(r'[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}', rfc):
            raise EntradaPortalError('Revisa el RFC: debe tener 12 o 13 caracteres y formato válido.')
        if rfc != confirmacion:
            raise EntradaPortalError('Los dos RFC deben coincidir exactamente.')
    if kind == 'ALTA' and manual and 'constancia_pdf' in body:
        raise EntradaPortalError('Elige captura manual o constancia PDF, no ambas opciones.')
    if 'constancia_pdf' in body:
        try:
            identidad = leer_constancia_pdf_base64(body.get('constancia_pdf'), alta=kind == 'ALTA')
        except ConstanciaError as exc:
            raise EntradaPortalError(str(exc)) from exc
        if manual and rfc != identidad.rfc:
            raise EntradaPortalError('El RFC escrito no coincide con el de la constancia PDF.')
        rfc = identidad.rfc
    elif not manual:
        raise EntradaPortalError('Escribe y confirma tu RFC o adjunta la constancia fiscal.')
    email = texto(body, 'correo')
    confirmation = texto(body, 'correo_confirmacion')
    if email != confirmation:
        raise EntradaPortalError('Los dos correos deben coincidir exactamente.')
    allowed = {'tipo', 'estacion', 'constancia_pdf', 'correo', 'correo_confirmacion', 'confirmado', 'sitio_web'}
    try:
        if kind == 'ALTA':
            allowed |= {'telefono', 'regimen_fiscal', 'rfc', 'rfc_confirmacion', 'razon_social', 'codigo_postal'}
            if manual:
                razon = texto(body, 'razon_social', max_len=180)
                cp = texto(body, 'codigo_postal', max_len=5)
                if not re.fullmatch(r'[0-9]{5}',cp):
                    raise EntradaPortalError('Escribe el código postal fiscal de 5 dígitos.')
                idcif, calle = '', ''
            else:
                if 'razon_social' in body or 'codigo_postal' in body:
                    raise EntradaPortalError('El formulario contiene campos no admitidos en modo PDF.')
                razon, cp, idcif, calle = identidad.razon_social, '', identidad.idcif, identidad.calle
            if not body.get('regimen_fiscal'):
                raise EntradaPortalError('Selecciona el régimen fiscal del SAT.')
            regimen = texto(body, 'regimen_fiscal', max_len=3)
            sol = AltaCliente.crear(station, rfc, idcif,
                                    texto(body, 'telefono', max_len=24, opcional=True), email,
                                    razon_social=razon, calle_constancia=calle,
                                    regimen_fiscal=regimen, codigo_postal=cp)
            data = datos_alta(sol)
        else:
            allowed |= {'ticket', 'fecha_ticket', 'forma_pago', 'uso_cfdi', 'foto_ticket', 'modo_ticket', 'rfc', 'rfc_confirmacion'}
            payment = texto(body, 'forma_pago', max_len=50)
            if payment not in PAGOS:
                raise EntradaPortalError('Selecciona cómo pagaste: efectivo, crédito, débito o transferencia.')
            usage = texto(body, 'uso_cfdi', max_len=4)
            if usage not in USO_CFDI:
                raise EntradaPortalError('Selecciona un uso de CFDI del catálogo del bot.')
            try:
                fecha_ticket = fecha_facturable_portal(texto(body, 'fecha_ticket', max_len=10))
            except ValueError as exc:
                raise EntradaPortalError(str(exc)) from exc
            modo_ticket = body.get('modo_ticket', 'ticket_completo')
            if modo_ticket not in ('ticket_completo', 'codigo_barras'):
                raise EntradaPortalError('Modo de lectura de ticket no permitido.')
            try:
                ticket_verificado = leer_foto_portal(
                    body.get('foto_ticket'), station, modo_ticket, vision=vision, envio=True)['folio']
            except FotoTicketError as exc:
                raise EntradaPortalError(str(exc)) from exc
            if ticket_verificado != texto(body, 'ticket', max_len=20):
                raise EntradaPortalError('El folio no coincide con la foto. Sube nuevamente el ticket.')
            sol = Solicitud(estacion=station, rfc=rfc, ticket=ticket_verificado,
                            fecha_ticket=fecha_ticket,
                            forma_pago=payment, uso_cfdi=USO_CFDI[usage],
                            correo_destino=email, remitente=email,
                            razon_social=identidad.razon_social if identidad else '',
                            calle_constancia=identidad.calle if identidad else '')
            data = factura_datos(sol)
        if set(body) - allowed:
            raise EntradaPortalError('El formulario contiene campos no admitidos.')
    except EntradaPortalError:
        raise
    except Exception as exc:
        raise EntradaPortalError(str(exc)) from exc
    return kind, sol, data


def catalogos():
    return {
        'estaciones': [{'valor': name, 'texto': name + ' · Est. ' + info['numero']}
                       for name, info in STATIONS.items()],
        'formas_pago': [{'valor': key, 'texto': label} for key, label in PAGOS.items()],
        'usos_cfdi': [{'valor': key, 'texto': key + ' — ' + desc} for key, desc in USO_CFDI.items()],
        'regimenes_fiscales': opciones_regimen(),
        'alta_rfc_manual': True,
    }


def estado_publico(job):
    """Estado para rutas autenticadas con sesión/seguimiento firmado.

    En errores de FACTURA web incluye una lista mínima de la captura original
    para que el usuario continúe por WhatsApp. Nunca PDF, idCIF ni errores internos.
    """
    state = job['estado']
    resultado = job.get('resultado') or {}
    codigo = resultado.get('codigo_cliente', '')
    no_atendida = state == 'REVISION_REQUERIDA' and resultado.get('resultado') == 'NO_ATENDIDA'
    es_revision_cliente = (job['tipo'] == 'FACTURA' and state in ('REVISION_REQUERIDA', 'REVISION_CERRADA'))
    sin_regimen = es_revision_cliente and codigo == CODIGO_SIN_REGIMEN
    no_registrado = es_revision_cliente and codigo == CODIGO_NO_REGISTRADO
    verificacion = es_revision_cliente and codigo == CODIGO_VERIFICACION_FISCAL
    datos_rechazados = es_revision_cliente and codigo == CODIGO_DATOS_TIMBRADO_RECHAZADOS
    rfc_duplicado = job['tipo']=='ALTA' and state=='REVISION_REQUERIDA' and codigo==CODIGO_RFC_DUPLICADO
    messages = {
        'EN_COLA': 'Solicitud recibida. Se atenderá automáticamente cuando esté disponible el sistema.',
        'EJECUTANDO': 'El bot está atendiendo tu solicitud.',
        'PREPARADA_FACTURA': 'Prueba preparada sin emitir factura. Requiere revisión del operador.',
        'PREPARADA_ALTA': 'Datos preparados. El personal debe revisar y confirmar el alta.',
        'ACEPTAR_ALTA': 'El personal autorizó el registro; se está confirmando.',
        'ALTA_CONFIRMADA': 'Alta confirmada en el sistema. Este trámite no genera una factura.',
        'ENVIO_SOLICITADO': 'Se solicitó el envío de XML y PDF al correo indicado. No se ha verificado su recepción.',
        'YA_FACTURADO': 'El folio ya aparece procesado/facturado. No se volvió a timbrar; se envió un aviso al correo indicado.',
        'REVISION_REQUERIDA': 'No se completó la solicitud. Puedes revisar tus datos y realizar otro intento desde el portal; Polaris verificará el folio.',
        'REVISION_CERRADA': 'La revisión quedó cerrada. Puedes realizar un nuevo intento desde el portal; Polaris verificará el folio.',
        'CANCELADA': 'Solicitud retirada de la cola por el personal.',
        'PRUEBA_CERRADA': 'Prueba cerrada. No se emitió una factura por este trámite.',
        'ESPERANDO_DATOS': 'El personal necesita revisar o completar los datos. Continúa por WhatsApp con tu solicitud.',
    }
    if es_revision_cliente and job.get('riesgo_cfdi'):
        messages[state] = ('No se confirmó el resultado de este intento. Puedes volver a presentar '
                           'el ticket desde el portal; Polaris comprobará si ya fue facturado. '
                           'Si necesitas el CFDI anterior, consulta a ARY.')
    if job['tipo']=='ALTA':
        messages['REVISION_REQUERIDA']='No se confirmó el alta. Revisa tus datos y vuelve a intentarlo; Polaris comprobará el registro.'
        if rfc_duplicado:
            messages['REVISION_REQUERIDA']='Ya existe un cliente con ese RFC en la estación seleccionada. No se creó otro registro. Si necesitas actualizar tus datos, consulta a ARY.'
        messages['REVISION_CERRADA']='La revisión de tu alta terminó. Consulta el resultado con ARY usando tu referencia.'
    respuesta = {
        'referencia': tracking(job['id']), 'tipo': job['tipo'], 'estado': state,
        'modo_seguro': bool(job['seguro']),
        'mensaje': ('No se pudo iniciar esta solicitud dentro del tiempo de espera. '
                    'Puedes volver a enviarla; esta solicitud no realizó ninguna operación en Polaris.'
                    if no_atendida else MENSAJE_SIN_REGIMEN if sin_regimen else
                    MENSAJE_NO_REGISTRADO if no_registrado else
                    MENSAJE_VERIFICACION_FISCAL if verificacion else
                    MENSAJE_DATOS_TIMBRADO_RECHAZADOS if datos_rechazados else
                    messages.get(state, 'Consulta el resultado con el área de facturación.')),
        'codigo_cliente': ('SOLICITUD_NO_ATENDIDA' if no_atendida else CODIGO_RFC_DUPLICADO if rfc_duplicado else
                           CODIGO_SIN_REGIMEN if sin_regimen else
                           CODIGO_NO_REGISTRADO if no_registrado else
                           CODIGO_VERIFICACION_FISCAL if verificacion else
                           CODIGO_DATOS_TIMBRADO_RECHAZADOS if datos_rechazados else ''),
    }
    asistencia = datos_asistencia(job)
    if asistencia:
        respuesta['asistencia'] = asistencia
    return respuesta
