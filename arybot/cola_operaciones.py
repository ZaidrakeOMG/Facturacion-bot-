"""Un consumidor para TODAS las acciones de pantalla; recepción/correos independientes.

Los trabajos son datos persistidos, no comandos ni SQL proporcionados por clientes.
No se reintenta automáticamente ninguna acción sobre Polaris después de un error.
"""
from __future__ import annotations
import threading
import time
from .cola_local import ColaLocal
from .cola_modelo import (ajustes_cola,datos_alta,factura_datos,como_solicitud,clave_trabajo,
                         ColaError,ESTADOS_REVISION)
from .cliente_model import AltaCliente, CODIGO_RFC_DUPLICADO
from .coincidencia_fiscal import CoincidenciaFiscalError, CODIGO_VERIFICACION_FISCAL
from .cliente_facturacion import (ClienteSinRegimenError, ClienteNoRegistradoError,
                                 CODIGO_SIN_REGIMEN, CODIGO_NO_REGISTRADO)
from .avisos_cliente import AvisosCliente
from .polaris import ReceptorNoVerificadoError
from .dialogos_cfdi import CODIGO_DATOS_TIMBRADO_RECHAZADOS

class ColaOperaciones:
    def __init__(self,base,cfg,polaris,log,*,alertas=None,alta=None,db=None,on_event=None,store=None,avisos=None):
        self.base=base;self.cfg=cfg;self.polaris=polaris;self.log=log;self.alertas=alertas;self.alta=alta;self.db=db
        self.on_event=on_event or (lambda *_:None)
        self.store=store or ColaLocal(base)
        recovered=self.store.recover()
        # Se prepara una nueva etapa sólo con una base real del bot.
        # Las pruebas que inyectan un almacén propio no alteran sus registros.
        inicio={'primera_vez':False,'archivadas':0,'requiere_reanudar':False}
        if store is None and cfg.get('app',{}).get('ary_nueva_etapa_magenta',False):
            inicio=self.store.archivar_solicitudes(
                confirmado=True,marca_inicio='ary_v2_nueva_etapa_magenta_20261127')
            if inicio['primera_vez']:
                log('Nueva etapa: se archivaron '+str(inicio['archivadas'])+
                    ' solicitudes antiguas; no se borró el historial SQLite.')
                recovered=[]  # No reenviar avisos de solicitudes archivadas
        self.avisos=avisos or AvisosCliente(base,cfg,self.store,log,on_event=self.on_event)
        self._stop=threading.Event();self._wake=threading.Event();self._consumer=threading.Lock()
        self._lifecycle=threading.RLock();self.thread=None;self._clip_publisher=None
        # La pausa manual pertenece únicamente a esta ejecución del programa.
        # No se hereda de cierres anteriores ni de cuadros de diálogo.
        self._manual_pause=bool(self.store.meta('pendiente_comprobar_polaris')=='1')
        self._operator_pause=False
        self._last_auto_probe=0.0
        self._auto_probe_reported=False
        for job in recovered:self._notice(job,'revision')
        # Recupera un acuse que no alcanzó a persistirse después de encolar; UNIQUE evita duplicarlo.
        for job in self.store.list(10000):
            if job['estado']=='EN_COLA':self._notice(job,'recibida')

    def _reactivar_automaticamente_tras_migracion(self):
        """Continuar automáticamente tras una incidencia, cierre o migración.

        Sólo limpiar Clientes de Efectivo si la incidencia corresponde a un
        alta y se demuestra que la ficha está en consulta, sin edición.
        No repetir el alta o CFDI, ni tocar capturas o avisos activos.
        """
        if self._operator_pause or self._stop.is_set() or not self._consumer.acquire(blocking=False):
            return False
        try:
            return self._comprobar_y_reactivar()
        finally:
            self._consumer.release()

    def _comprobar_y_reactivar(self):
        if self.store.meta('pendiente_comprobar_polaris')!='1':
            return False
        state=self.store.status()
        if state.get('bloqueo') or state.get('activa'):
            return False
        counts=state['conteos']
        if any(counts.get(k) for k in ('PREPARADA_ALTA','PREPARADA_FACTURA','PRUEBA_PENDIENTE','ACEPTAR_ALTA')):
            return False
        anterior=self.store.get(self.store.meta('comprobacion_id') or '')
        alta_anterior=bool(anterior and anterior['tipo']=='ALTA'
                           and anterior['estado'] in ('REVISION_REQUERIDA','REVISION_CERRADA','ALTA_CONFIRMADA'))
        if not counts.get('EN_COLA') and not alta_anterior:
            return False
        now=time.monotonic()
        if now-self._last_auto_probe<3.0:
            return False
        self._last_auto_probe=now
        libre=False
        consulta_cerrada=False
        if self.polaris is not None:
            try:
                libre=self.polaris.pantalla_libre_para_nueva_solicitud() is True
                if not libre and alta_anterior and not self._operator_pause and not self._stop.is_set():
                    consulta_cerrada=self.polaris.cerrar_consulta_clientes_si_segura() is True
                    if consulta_cerrada:
                        libre=self.polaris.pantalla_libre_para_nueva_solicitud() is True
            except Exception as exc:
                if not self._auto_probe_reported:
                    self.log('No se pudo comprobar Polaris automáticamente: '+str(exc))
        if not libre:
            if not self._auto_probe_reported:
                self.log('Polaris sigue ocupado. Continuación automática en cuanto quede libre. '
                         'No se repetirá la operación anterior.')
                self._auto_probe_reported=True
            return False
        try:
            if self._operator_pause or self._stop.is_set():return False
            if self.alta is not None and (consulta_cerrada or getattr(self.alta,'pendiente',None) is not None):
                self.alta.liberar()
            self.store.resume(polaris_comprobado=True)
        except ColaError as exc:
            if not self._auto_probe_reported:
                self.log('Polaris todavía no está disponible: '+str(exc))
                self._auto_probe_reported=True
            return False
        self._manual_pause=False
        self._auto_probe_reported=False
        self.log('Polaris libre. Se atiende la siguiente solicitud sin repetir la anterior.')
        try:self.on_event('cola','')
        except Exception:pass
        self._wake.set()
        return True

    def _notice(self,job,event,reason=''):
        if job and job.get('archivado'):return
        try:self.avisos.publicar(job,event,reason)
        except Exception:self.log('No pudo guardarse el aviso al cliente. Revise la cola de avisos; no repita Polaris.')

    def _changed(self,ident):
        try:
            from .auditoria import registrar
            job=self.store.get(ident)
            if job:registrar(self.base,'COLA: '+job['tipo'],job['estado'],job.get('motivo',''),referencia=ident)
        except Exception:pass
        try:self.on_event('trabajo',ident)
        except Exception:self.log('No se pudo actualizar la vista; el trabajo conserva su estado local.')
        if self.db:
            job=self.store.get(ident)
            source=job.get('fuente_id') or ''
            if source.startswith('gmail:'):
                mid=source[6:]
                try:self.db.actualizar(mid,estado=job['estado'],detalle=job['motivo'] or 'Seguimiento '+ident[:12])
                except Exception:self.log('No se actualizó el historial antiguo. Consulte Cola y avisos para el estado definitivo.')

    def _finalizar_prueba_sin_bloquear(self, ident, kind, result):
        """Una prueba NO timbra; cerrar su pantalla y atender la siguiente.

        Si Polaris no confirma el cierre, se detiene por seguridad para no
        escribir el siguiente cliente sobre una factura todavía abierta.
        """
        try:
            if self.polaris.cerrar_polaris_tras_solicitud('PRUEBA SIN EMISIÓN '+kind) is False:
                raise ColaError('No se confirmó el cierre de Polaris.')
            if kind == 'ALTA' and self.alta is not None:
                self.alta.liberar()
        except Exception as exc:
            motivo=('La prueba NO emitió CFDI, pero Polaris no confirmó que la pantalla '
                    'se cerró sin guardar: '+str(exc)+'. Comprueba la ventana antes de continuar.')
            self.store.finish(ident,'REVISION_REQUERIDA',result={'resultado':'PRUEBA_SIN_EMISION'},
                              comprobar_pantalla=True,reason=motivo)
            self.log('No se pasó al siguiente cliente porque no pudo cerrarse la pantalla de prueba: '+str(exc))
            self._notice(self.store.get(ident),'revision')
            return False
        self.store.finish(ident,'PRUEBA_CERRADA',result={'resultado':str(result)[:200]},
                          reason='Prueba terminada SIN emitir CFDI ni registrar cliente; continuando con la siguiente.')
        self._notice(self.store.get(ident),'completada')
        return True

    def _enqueue(self,kind,data,*,source='Formulario',source_id=None,safe=True,correo='',state='EN_COLA',reason=''):
        opts=ajustes_cola(self.cfg)
        minutes=opts['minutos_alta'] if kind=='ALTA' else opts['minutos_factura']
        job,new=self.store.enqueue(kind,data,source=source,source_id=source_id,safe=bool(safe),correo=correo,
                                   clave=clave_trabajo(kind,data) if state=='EN_COLA' else '',minutes=minutes,state=state,reason=reason)
        if new:
            self._notice(job,'recibida' if state=='EN_COLA' else ('faltantes' if state=='ESPERANDO_DATOS' else 'revision'),reason)
            self._changed(job['id'])
            # Toda solicitud EN_COLA despierta el consumidor.
            # Una pausa guardada por una ejecución anterior NO debe dejar trabajos
            # congelados. Solo se respeta la pausa que el operador hizo en ESTA sesión
            # y los bloqueos interactivos reales (alta/factura preparada en pantalla).
            if state=='EN_COLA':
                # El receptor web nunca debe esperar una consulta al escritorio.
                if self.thread is None:
                    self._reactivar_automaticamente_tras_migracion()
                st=self.store.status()
                if not self._manual_pause and not st.get('bloqueo'):
                    try:
                        self.store.resume()
                    except ColaError:
                        # Hay una captura interactiva legítima ocupando Polaris.
                        pass
            self._wake.set()
        return job,new

    def encolar_factura(self,sol,*,source='Formulario',source_id=None,safe=True,correo=None,dispositivo_origen=None):
        data=factura_datos(sol)
        if source == 'Portal web' and dispositivo_origen in ('telefono','computadora','tableta','no_identificado'):
            data['dispositivo_origen']=dispositivo_origen
        return self._enqueue('FACTURA',data,source=source,source_id=source_id,safe=safe,
                             correo=correo if correo is not None else data['correo_destino'])

    def encolar_alta(self,sol,*,source='Formulario',source_id=None,safe=True,correo=None,dispositivo_origen=None):
        data=datos_alta(sol)
        if source == 'Portal web' and dispositivo_origen in ('telefono','computadora','tableta','no_identificado'):
            data['dispositivo_origen']=dispositivo_origen
        return self._enqueue('ALTA',data,source=source,source_id=source_id,safe=safe,
                             correo=correo if correo is not None else data['correo'])

    def registrar_incompleta(self,kind,data,*,source_id,correo,reason,safe=True,duplicate=False):
        return self._enqueue(kind,data,source='Gmail',source_id=source_id,safe=safe,correo=correo,
                             state='DUPLICADA' if duplicate else 'ESPERANDO_DATOS',reason=reason)

    def registrar_revision_entrada(self,kind,*,source_id,correo,safe=True):
        return self._enqueue(kind,{},source='Gmail',source_id=source_id,safe=safe,correo=correo,
                             state='REVISION_ENTRADA',reason='La solicitud no pudo validarse; requiere atención del personal.')

    def encolar_prueba(self,kind,data):
        if kind not in {'ESTACION','PAGO','LIMPIEZA'}:raise ValueError('Prueba no admitida.')
        return self._enqueue(kind,data,safe=True)

    def iniciar_hilos(self):
        self.avisos.iniciar()
        if self.thread and self.thread.is_alive():return
        self._stop.clear()
        if self._clip_publisher is None or not self._clip_publisher.is_alive():
            from .evidencia_secuencia import publicar_pendientes
            self._clip_publisher=threading.Thread(target=publicar_pendientes,args=(self.base,self._stop,self.log),daemon=True,name='ARY-evidencia-SQL')
            self._clip_publisher.start()

        # Si quedaron solicitudes EN_COLA de una ejecución anterior, arrancan solas.
        st=self.store.status()
        if st.get('conteos',{}).get('EN_COLA',0) and not st.get('bloqueo') and not self._manual_pause:
            try:self.store.resume()
            except ColaError:pass

        def loop():
            while not self._stop.is_set():
                try:
                    if self.ejecutar_una():
                        continue
                except Exception as exc:
                    # Los errores propios de una solicitud se aíslan dentro de ejecutar_una.
                    # Un error del coordinador no debe dejar la cola pausada para siempre.
                    self.log('Error del coordinador de cola: '+str(exc)+'. Se volverá a comprobar automáticamente.')
                    self._wake.wait(1.0)
                    self._wake.clear()
                    continue
                self._wake.wait(.5);self._wake.clear()

        self.thread=threading.Thread(target=loop,daemon=True,name='ARY-Polaris-Cola-Unica')
        self.thread.start()
        self._wake.set()

    def despertar_solicitud_existente(self):
        """Un segundo envío idéntico NO crea otro trabajo ni repite su factura.

        Solo despierta al mismo consumidor del primer envío para que siga
        trabajando cuando Polaris esté libre.
        """
        if self._stop.is_set():
            return
        if self.thread is None or not self.thread.is_alive():
            self.iniciar_hilos()
        self._wake.set()

    def iniciar_cola(self, *, polaris_comprobado=False):
        self.store.resume(polaris_comprobado=polaris_comprobado)
        self._manual_pause=False
        self._operator_pause=False
        self._wake.set();self.on_event('cola','')

    def pausar(self):
        self._operator_pause=True
        self._manual_pause=True
        self.store.pause('Pausada por el operador en esta sesión; termina la operación actual. Gmail y correos siguen disponibles.')
        self.on_event('cola','')
    def detener(self):
        self._stop.set();self._wake.set();self.avisos.detener()
    @property
    def ocupada(self):return self._consumer.locked() or bool(self.store.status()['activa'])

    def expirar_espera_web(self):
        """Expirar esperas sin detener ni repetir una operación activa."""
        for job in self.store.expirar_espera_web():
            self._notice(job,'revision')
            self._changed(job['id'])
            self.log('Solicitud web ARY-'+job['id'][:12].upper()+
                     ' no atendida a tiempo. El cliente puede enviar un nuevo intento.')

    def ejecutar_una(self):
        self.expirar_espera_web()
        if self._operator_pause or self._stop.is_set():return False
        self._reactivar_automaticamente_tras_migracion()
        if not self._consumer.acquire(blocking=False):return False
        from .auditoria import trabajo_actual, registrar
        ctx=trabajo_actual.set('')
        job=None
        cerrar_sesion=False
        cierre_objetivo=None
        motivo_cierre=""
        secuencia=None
        try:
            job=self.store.claim(production_allowed=self.cfg.get('app',{}).get('modo_prueba',True) is False)
            if not job:return False
            ident=job['id'];safe=job['seguro'];kind=job['tipo'];data=job['datos']
            trabajo_actual.set(ident)
            cerrar_sesion=kind in {'FACTURA','ALTA'}
            motivo_cierre=kind
            self._changed(ident)
            if job['accion']!='aceptar':self._notice(self.store.get(ident),'procesando')
            try:
                if not self.polaris:raise ColaError('El control de Polaris no está disponible en este equipo.')
                if kind=='FACTURA':
                    if not safe:
                        try:
                            from .evidencia_secuencia import Secuencia
                            secuencia=Secuencia(self.polaris)
                            secuencia.iniciar()
                        except Exception:
                            self.log('No se pudo iniciar el muestreo privado de Polaris.')
                    result=self.polaris.invoice(como_solicitud(data),test_mode=safe)
                    if secuencia is not None:
                        try:secuencia.detener()
                        except Exception:self.log('No se pudo finalizar la evidencia. Se conserva el resultado de Polaris.')
                    if result=='PRUEBA_OK' and safe:
                        cerrar_sesion=False
                        self._finalizar_prueba_sin_bloquear(ident,'FACTURA',result)
                    elif result=='ENVIO_SOLICITADO' and not safe:
                        self.store.finish(ident,'ENVIO_SOLICITADO',result={'resultado':result},reason='Polaris solicitó el correo; recepción no verificada.')
                        self._notice(self.store.get(ident),'completada')
                    else:raise ColaError('Resultado de facturación no reconocido. No se repite el intento.')
                elif kind=='ALTA':
                    if self.polaris is not None:self.polaris.etapa_alerta='ALTA: validar datos antes de abrir Polaris'
                    if self.alta is None:raise ColaError('El módulo de alta no está disponible.')
                    sol=AltaCliente.crear(data['estacion'],data['rfc'],data['idcif'],data.get('telefono',''),data['correo'],
                                           razon_social=data.get('razon_social',''),
                                           calle_constancia=data.get('calle_constancia',''),
                                           regimen_fiscal=data.get('regimen_fiscal',''),
                                           codigo_postal=data.get('codigo_postal',''))
                    if job['accion']=='aceptar':
                        if self.cfg.get('app',{}).get('modo_prueba',True) is not False:raise ColaError('MODO SEGURO activo: no se pulsa Aceptar.')
                        result=self.alta.aceptar(sol,autorizado=True,inexistencia_revisada=True)
                        if not isinstance(result,dict) or not result.get('numero_cliente'):raise ColaError('No se confirmó el número de cliente. Revise Polaris; no se repite.')
                        self.store.finish(ident,'ALTA_CONFIRMADA',result=result,reason='Número de cliente confirmado en pantalla.')
                        self._notice(self.store.get(ident),'completada')
                    elif not safe:
                        result=self.alta.registrar(sol,autorizado=True)
                        if not isinstance(result,dict) or not result.get('numero_cliente'):
                            raise ColaError('No se confirmó el número de cliente. Revise Polaris; no se repite.')
                        self.store.finish(ident,'ALTA_CONFIRMADA',result=result,reason='Alta registrada y número de cliente confirmado en pantalla.')
                        self._notice(self.store.get(ident),'completada')
                    else:
                        cerrar_sesion=False
                        result=self.alta.preparar(sol)
                        self._finalizar_prueba_sin_bloquear(ident,'ALTA',result)
                else:
                    cerrar_sesion=False
                    if kind=='ESTACION':result=self.polaris.test_station_only(data['estacion'])
                    elif kind=='PAGO':result=self.polaris.test_payment_only(data['forma_pago'])
                    elif kind=='LIMPIEZA':result=self.polaris.test_cleanup_only()
                    else:raise ColaError('Tipo de operación no permitido.')
                    self._finalizar_prueba_sin_bloquear(ident,kind,result)
            except Exception as exc:
                cuadros=[]
                if secuencia is not None:
                    try:cuadros=secuencia.detener()
                    except Exception:pass
                diag=getattr(self.polaris,'diag',None) if self.polaris else None
                if diag:
                    try:diag.capturar(getattr(self.polaris,'etapa_alerta','COLA: error de operación'),exc,bot=self.polaris,
                                      contexto={'tipo':kind,'id_solicitud':ident,'origen':job.get('origen','')})
                    except Exception:pass
                from .factura_final import FacturaYaProcesada, DatosTimbradoRechazados
                if isinstance(exc, FacturaYaProcesada) and kind == 'FACTURA':
                    self.store.finish(ident,'YA_FACTURADO',result={'resultado':'YA_FACTURADO'},
                                      reason='El folio ya estaba procesado/facturado; no se volvió a timbrar.')
                    self._notice(self.store.get(ident),'ya_facturado')
                    self.log('Folio ya facturado/procesado. Se cerró la solicitud y se avisó al cliente; no se reintentó el timbrado.')
                    self._changed(ident)
                    return True
                if kind=='FACTURA' and not safe:
                    try:
                        from .evidencia_factura import guardar
                        if not guardar(self.base,ident,getattr(self.polaris,'etapa_alerta','FACTURACION'),self.polaris):
                            self.log('Evidencia privada no disponible: no se confirmó una ventana de Polaris capturable.')
                    except Exception:
                        self.log('No se pudo guardar la evidencia privada. La solicitud conserva su estado de revisión.')
                if kind=='FACTURA' and not safe:
                    try:
                        from .evidencia_secuencia import guardar_fallo
                        if not guardar_fallo(self.base,ident,getattr(self.polaris,'etapa_alerta','FACTURACION'),cuadros,elapsed=(secuencia.clock()-secuencia.start if secuencia else 0)):
                            self.log('No se obtuvo secuencia privada de Polaris; consulta el motivo registrado.')
                    except Exception:
                        self.log('No se pudo guardar la secuencia privada; el estado fiscal no cambia.')
                    try:
                        from .evidencia_sql import publicar_solicitud
                        publicar_solicitud(self.base,ident,getattr(self.polaris,'etapa_alerta','FACTURACION'))
                    except Exception:
                        self.log('SQL ARY_SISTEMA: evidencia no sincronizada; se conserva el registro local.')
                step=getattr(self.polaris,'etapa_alerta','Operación de pantalla')
                if not isinstance(step,str):step='Operación de pantalla'
                if (kind=='FACTURA' and not safe and step.startswith('TIMBRADO:')
                        and isinstance(exc, DatosTimbradoRechazados)):
                    # Rechazo explícito que solicita corregir datos. No dejar
                    # el trabajo activo ni esperar intervención para la cola.
                    # Se mantiene el historial y Polaris decidirá si el folio
                    # puede facturarse en un nuevo trámite iniciado por el cliente.
                    cierre_objetivo=exc.objetivo
                    cerrar_sesion=True
                    motivo_cierre='RECHAZO DATOS TIMBRADO'
                    self.store.finish(ident,'REVISION_CERRADA',reason=str(exc),
                                      result={'codigo_cliente':CODIGO_DATOS_TIMBRADO_RECHAZADOS})
                    self._notice(self.store.get(ident),'datos_timbrado_rechazados')
                    self.log('Rechazo de datos fiscales: solicitud finalizada con error. '
                             'Se cerrará Polaris sin guardar cambios ni reintentar.')
                    if self.alertas:
                        try:self.alertas.reportar('FACTURACION',step,exc,contexto={
                            'origen':job['origen'],'id_solicitud':ident,'estacion':data.get('estacion',''),
                            'rfc':data.get('rfc',''),'folio':data.get('ticket',''),'correo_cliente':job['correo']},
                            modo_seguro=safe,bot=self.polaris)
                        except Exception:self.log('No se pudo preparar la alerta interna; revise el historial.')
                    self._changed(ident)
                    return True
                sin_regimen=(kind=='FACTURA' and isinstance(exc,ClienteSinRegimenError)
                             and step.startswith('FACTURACION:'))
                no_registrado=(kind=='FACTURA' and isinstance(exc,ClienteNoRegistradoError)
                               and step.startswith('FACTURACION:'))
                verificacion_fiscal=(kind=='FACTURA' and isinstance(exc,CoincidenciaFiscalError)
                                     and step.startswith('FACTURACION:'))
                receptor_pendiente=(kind=='FACTURA' and isinstance(exc, ReceptorNoVerificadoError))
                alta_incierta=(kind=='ALTA' and step.startswith('ALTA: Aceptar solicitado'))
                # Sólo cancelar un borrador de esta misma ejecución. Nunca
                # adoptar una edición encontrada al entrar, ni tocar un guardado.
                alta_abierta=(kind=='ALTA' and step.startswith(('ALTA EFECTIVO','ALTA: validar autorización')))
                borrador_cancelado=False
                if alta_abierta and job['accion']!='aceptar' and self.alta is not None:
                    try:
                        objetivo=self.alta.rechazar_rfc_duplicado(ident)
                    except Exception:
                        objetivo=None
                        self.log('No se pudo identificar el aviso de RFC. Se comprobará el borrador.')
                    if isinstance(objetivo,tuple) and len(objetivo)==2:
                        cierre_objetivo=objetivo
                        cerrar_sesion=True
                        motivo_cierre='RFC DUPLICADO'
                        reason='RFC ya registrado en Polaris. Se omitió el alta sin guardar otro cliente.'
                        self.store.finish(ident,'REVISION_REQUERIDA',reason=reason,
                                          result={'codigo_cliente':CODIGO_RFC_DUPLICADO})
                        self.log(reason+' Se cerrará Polaris para atender la siguiente solicitud.')
                        self._notice(self.store.get(ident),'revision')
                        self._changed(ident)
                        return True
                    try:borrador_cancelado=self.alta.cancelar_borrador_fallido(ident) is True
                    except Exception:
                        self.log('No se pudo confirmar la cancelación del borrador. Se comprobará la pantalla.')
                # Después del Aceptar de TIMBRADO, un error puede significar
                # que el CFDI existe aunque todavía no se haya enviado correo.
                # NO cerrar/terminar Polaris ni abrir otro cliente sobre un envío vivo.
                fiscal_incierto=(kind=='FACTURA' and
                                 step.startswith(('TIMBRADO:', 'ENVIO_CORREO:')))
                if receptor_pendiente and not fiscal_incierto:
                    motivo_cierre='ERROR FACTURA'
                    reason=(str(exc)+' | Captura omitida por receptor no verificado. '
                            'Se limpiará Polaris antes de continuar; no se reintenta.')
                elif alta_incierta:
                    cerrar_sesion=False
                    reason=(str(exc)+' | Posible alta guardada. Verifica el número en Polaris antes de repetir el registro.')
                elif borrador_cancelado:
                    motivo_cierre='BORRADOR DE ALTA CANCELADO'
                    reason=str(exc)+' | Borrador de esta solicitud cancelado sin guardar.'
                elif alta_abierta:
                    cerrar_sesion=False
                    reason=(str(exc)+' | Alta sin confirmar. La siguiente solicitud avanzará cuando Polaris quede libre.')
                elif fiscal_incierto:
                    cerrar_sesion=False
                    reason=(str(exc)+' | Posible CFDI timbrado o correo pendiente. '
                            'Verifica el folio antes de volver a solicitarlo.')
                else:
                    motivo_cierre='ERROR '+kind
                    reason=str(exc)
                if kind=='ALTA':
                    from .auditoria import etapa_segura
                    reason=etapa_segura(step)+' | '+reason
                self.store.finish(ident,'REVISION_REQUERIDA',
                                  comprobar_pantalla=fiscal_incierto or alta_incierta or (alta_abierta and not borrador_cancelado),
                                  reason=reason,
                                  result={'codigo_cliente': (CODIGO_SIN_REGIMEN if sin_regimen
                                                            else CODIGO_NO_REGISTRADO if no_registrado
                                                            else CODIGO_VERIFICACION_FISCAL)}
                                  if (sin_regimen or no_registrado or verificacion_fiscal)
                                     and not (fiscal_incierto or alta_incierta) else {})
                self._notice(self.store.get(ident), 'cliente_sin_regimen' if sin_regimen
                             else 'cliente_no_registrado' if no_registrado
                             else 'verificacion_fiscal' if verificacion_fiscal else 'revision')
                self.log('Error en '+kind+' ARY-'+ident[:12].upper()+' ('+type(exc).__name__+'). Consulta Ver detalle.')
                if self.alertas:
                    category='ALTA_CLIENTE' if kind=='ALTA' else ('ENVIO_FACTURA' if step.startswith('ENVIO_CORREO') else 'FACTURACION')
                    context={'origen':job['origen'],'id_solicitud':ident,'estacion':data.get('estacion',''),
                             'rfc':data.get('rfc',''),'folio':data.get('ticket',''),'correo_cliente':job['correo']}
                    try:self.alertas.reportar(category,step,exc,contexto=context,modo_seguro=safe,bot=self.polaris)
                    except Exception:self.log('No se pudo preparar la alerta interna; revise la solicitud.')
                if receptor_pendiente and not fiscal_incierto:
                    self.log('RFC receptor sin confirmar: se omite esta solicitud y se limpia Polaris. No se pulsó Aceptar.')
                elif alta_incierta or alta_abierta or fiscal_incierto:
                    self.log('Incidencia registrada. Sigue la próxima solicitud en cuanto Polaris esté libre.')
                elif sin_regimen or no_registrado:
                    self.log(str(exc)+' Se avisó al cliente; las demás solicitudes pueden continuar.')
                else:
                    self.log('Error antes del timbrado: solicitud a revisión. '
                             'Las demás solicitudes pueden continuar tras limpiar Polaris.')
            self._changed(ident)
            return True
        except Exception as exc:
            # Una excepción en los avisos, el diagnóstico o el propio
            # coordinador no debe dejar EJECUTANDO sin un consumidor.
            if not job:raise
            cerrar_sesion=cierre_objetivo is not None
            registro=self.store.get(job['id'])
            if registro and registro['estado']=='EJECUTANDO':
                motivo='Error del coordinador. Resultado incierto. '+str(exc)
                self.store.finish(job['id'],'REVISION_REQUERIDA',reason=motivo,comprobar_pantalla=True)
                self._notice(self.store.get(job['id']),'revision')
            self.log('Incidencia de cola '+job['id'][:12]+' — '+str(exc))
            return True
        finally:
            if secuencia is not None:
                try:secuencia.detener()
                except Exception:pass
            try:
                if cerrar_sesion and self.polaris:
                    try:
                        destino={'objetivo':cierre_objetivo} if cierre_objetivo else {}
                        if self.polaris.cerrar_polaris_tras_solicitud(motivo_cierre,**destino) is False:
                            raise ColaError('No se confirmó el cierre de Polaris.')
                        if job and job['tipo']=='ALTA' and self.alta is not None:
                            self.alta.liberar()
                    except Exception as close_exc:
                        self.store.esperar_pantalla(job['id'] if job else '')
                        registrar(self.base,'POLARIS: cierre','ERROR',str(close_exc),error=type(close_exc).__name__)
                        self.log('No se pudo cerrar Polaris al terminar la solicitud: '+str(close_exc))
            finally:
                if job and job['tipo']=='ALTA' and self.alta is not None:
                    try:
                        actual=self.store.get(job['id'])
                        if actual and actual.get('archivado') and not cerrar_sesion:
                            self.alta.liberar()
                    except Exception:self.log('Revisa la preparación de alta retirada antes de reanudar.')
                trabajo_actual.reset(ctx)
                self._consumer.release()

    def aceptar_alta(self,ident,*,autorizado,inexistencia_revisada):
        if not autorizado or not inexistencia_revisada:raise ColaError('Falta autorización del operador y revisión de que el RFC no existe.')
        if self.cfg.get('app',{}).get('modo_prueba',True) is not False:raise ColaError('Desactive MODO SEGURO y confirme el alta real.')
        if self.ocupada:raise ColaError('Espere a que termine la operación actual.')
        if self.alta is None or self.alta.pendiente is None:raise ColaError('La preparación no está disponible. No se puede aceptar tras reiniciar el bot.')
        job=self.store.get(ident)
        if job is None:raise ColaError('Solicitud no localizada.')
        data=job['datos'];pending=self.alta.pendiente.solicitud
        if datos_alta(pending)!=data:raise ColaError('La preparación abierta pertenece a otra solicitud. No se pulsa Aceptar.')
        self.store.authorize_alta(ident);self._changed(ident);self._wake.set()

    def liberar_revision(self,ident,*,confirmado=False):
        if not confirmado:raise ColaError('Confirme que resolvió manualmente la captura/aviso de Polaris.')
        if self.ocupada:raise ColaError('No se libera una operación en curso.')
        job=self.store.get(ident)
        if not job or job['estado'] not in ESTADOS_REVISION:raise ColaError('La solicitud no está en revisión.')
        if job['tipo']=='ALTA' and self.alta is not None:self.alta.liberar()
        self.store.release(ident);self._changed(ident)

    def resumen_liberacion_masiva(self):
        return self.store.resumen_liberacion_masiva()

    def liberar_revisiones_masivas(self, *, confirmado=False):
        if confirmado is not True:
            raise ColaError('Confirme primero que revisó en Polaris las solicitudes que se cerrarán.')
        if self.ocupada:
            raise ColaError('Hay una operación en curso. Espere a que termine.')
        result = self.store.liberar_revisiones_masivas()
        self.log('Cierre masivo de revisiones: '
                 + str(result['liberables']) + ' cerrada(s), '
                 + str(result['protegidas']) + ' protegida(s). '
                 'No se volvió a facturar, registrar ni enviar correos.')
        try:
            self.on_event('cola', '')
        except Exception:
            self.log('No se pudo actualizar la vista; los cambios quedaron guardados.')
        self._wake.set()
        return result

    def archivar_solicitudes(self, ident=None, *, confirmado=False):
        """Siempre permite retirar una fila seleccionada, incluso en ejecución.

        No se suelta el candado de un consumidor ajeno ni se termina Polaris.
        SQLite conserva EJECUTANDO hasta que el trabajador confirme su resultado;
        una fila pendiente se cancela en la misma transacción que la oculta.
        """
        if confirmado is not True:
            raise ColaError('Confirma que deseas borrar la solicitud de la lista.')
        adquirido=self._consumer.acquire(blocking=False)
        if not adquirido and ident is None:
            # Borrado masivo conserva su confirmación y revisión anterior.
            raise ColaError('Polaris está trabajando. Puedes borrar una solicitud seleccionada, una por una.')
        try:
            resultado=self.store.archivar_solicitudes(ident,confirmado=True,consumidor_activo=not adquirido)
            if resultado['requiere_reanudar']:
                self._manual_pause=True
            if adquirido and self.alta is not None and (
                    resultado['atascadas'] or resultado['requiere_reanudar']):
                try:self.alta.liberar()
                except Exception:self.log('Una alta retirada podría conservar su ventana: revisa Polaris.')
            self.log('Historial oculto de la lista: '+str(resultado['archivadas'])+
                     ' solicitud(es); '+str(resultado['canceladas'])+' pendiente(s) cancelada(s).')
            if resultado['en_ejecucion']:
                self.log('Solicitud en ejecución retirada de la lista. Polaris conserva la operación hasta un resultado seguro; no se repite ni se fuerza el cierre.')
            try:self.on_event('cola','')
            except Exception:self.log('Se guardó la limpieza, pero no se actualizó la vista automáticamente.')
            self._wake.set()
            return resultado
        finally:
            if adquirido:self._consumer.release()

    def retomar_folio_sin_cfdi(self, estacion, ticket, *, confirmado=False):
        """Recupera solicitud web original después de comprobar NO timbrado.

        Nunca llama invoice(): solo cambia un trabajo anterior a EN_COLA y
        despierta al único consumidor. No interrumpe otra captura.
        """
        if confirmado is not True:
            raise ColaError('Antes de retomar confirma que consultaste Polaris y no existe CFDI.')
        if self.cfg.get('app',{}).get('modo_prueba',True) is not False:
            raise ColaError('Para retomar una factura real, desactiva MODO SEGURO.')
        if not self._consumer.acquire(blocking=False):
            raise ColaError('Polaris está trabajando. Inténtalo al terminar la operación.')
        try:
            st=self.store.status()
            if st.get('activa'):
                raise ColaError('Hay una factura en proceso. Espera que termine.')
            if self.polaris is None or self.polaris.pantalla_libre_para_nueva_solicitud() is not True:
                raise ColaError('Polaris tiene una pantalla abierta o no se pudo comprobar '
                                'que esté libre. No se reactivó el folio.')
            job=self.store.retomar_folio_sin_cfdi(estacion,ticket,confirmado=True)
            try:
                self.store.resume(polaris_comprobado=True)
                self._manual_pause=False
                self._operator_pause=False
            except ColaError as exc:
                self.log('La solicitud fue recuperada, pero la atención sigue detenida: '+str(exc))
            self.log('Se recuperó la solicitud original '+job['id']+
                     ' tras confirmar que el ticket no tiene CFDI en Polaris. '
                     'No se creó una segunda solicitud.')
            self._changed(job['id'])
            self._wake.set()
            return job
        finally:
            self._consumer.release()

    def cancelar_pendientes(self, *, confirmado=False):
        if confirmado is not True:
            raise ColaError('Confirma retirar las solicitudes pendientes.')
        ids=self.store.cancel_pending()
        for ident in ids:
            self._notice(self.store.get(ident),'cancelada')
            self._changed(ident)
        self._wake.set()
        self.log('Cola: '+str(len(ids))+' pendientes retiradas; historial conservado.')
        return len(ids)

    def cancelar(self,ident):
        self.store.cancel(ident);self._notice(self.store.get(ident),'cancelada');self._changed(ident)
