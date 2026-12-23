"""Alta de Clientes de Efectivo: recorrido revisado en los dos videos
20260925-2137-54.6746743.mp4 y 20260925-2138-55.7918907.mp4.

v3.1.5 verifica los cuatro campos con lectura directa y espera acotada; si
la lectura VCL no refleja el texto, exige una copia NUEVA desde ese control.
Un solo reintento con teclado sustituye el contenido, nunca lo concatena.
Mantiene Número como dato de salida y Nuevo / Insert Record obligatorio.

Base de facturación intacta. Sin conexión SQL, sentencias de BD ni servicios SAT
externos. La lupa de Polaris obtiene los datos fiscales, como en el video.

Preparar NO pulsa Aceptar. Registrar termina con Aceptar en modo real y con
autorización explícita del coordinador. Conserva validación de captura, diario
local y bloqueo de edición visible; no afirma buscar todo el catálogo por RFC.
Las preparaciones manuales conservan su revisión previa del operador.
"""
from __future__ import annotations
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import json
import re
import time
import uuid

from .cliente_model import AltaCliente, AltaClienteError
from .regimen_fiscal import texto_regimen, normalizar_regimen
from . import polaris as pmod
from .alta_texto import TextoWindows, TextoControlError, normalizar_campo
from .dialogos_cfdi import normalizar


class ControlAltaNoIdentificado(AltaClienteError):
    """La geometría no resolvió un control admitido; no implica campo vacío."""


class LecturaControlAltaError(AltaClienteError):
    """El control no respondió a una lectura de Windows."""


@dataclass
class AltaPreparada:
    solicitud: AltaCliente
    formulario: int
    principal: int
    pid: int
    valores: dict
    creada: float
    identificador: str


class DiarioAltas:
    """Registro LOCAL de intentos; jamás escribe en Polaris ni guarda los 4 datos."""
    def __init__(self, base: Path):
        self.path=Path(base)/'data'/'altas_intentos_locales.json'

    def leer(self):
        if not self.path.exists(): return {}
        try:
            d=json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(d,dict): raise ValueError('Formato inválido')
            return d
        except Exception as e:
            raise AltaClienteError('No se pudo leer el registro LOCAL de altas. Revisa el archivo antes de continuar.') from e

    def revisar(self, solicitud):
        state=self.leer().get(solicitud.clave_local())
        if state:
            raise AltaClienteError('Ya hay un intento de alta guardado localmente para ese RFC y estación '
                                   '('+str(state.get('estado','REVISAR'))+'). Revisa Polaris; no se repite el alta.')

    def registrar(self, solicitud, estado, numero=''):
        data=self.leer()
        data[solicitud.clave_local()]={'estado':estado,'fecha_local':time.strftime('%Y-%m-%dT%H:%M:%S'),
                                      'numero_cliente':str(numero)}
        self.path.parent.mkdir(parents=True,exist_ok=True)
        tmp=self.path.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        tmp.replace(self.path)


class AltaClientes:
    def __init__(self, bot, *, ui=None, diario=None, reloj=time.monotonic, progreso=None):
        self.bot=bot
        self.ui=ui if ui is not None else PantallaAlta(bot)
        self.diario=diario if diario is not None else DiarioAltas(bot.base)
        self.reloj=reloj
        self.pendiente=None
        self._borrador_cola=None
        self.progreso=progreso

    def _paso(self,mensaje):
        self.bot.etapa_alerta=mensaje
        self.bot.log(mensaje)
        if self.progreso is not None:
            self.progreso(mensaje)

    @contextmanager
    def _exclusive(self):
        if not self.bot._lock.acquire(blocking=False):
            raise AltaClienteError('Polaris está ocupado. Espera a que termine la otra operación.')
        try: yield
        finally: self.bot._lock.release()

    def preparar(self, solicitud: AltaCliente):
        sol=solicitud.validar()
        if not sol.regimen_fiscal:
            raise AltaClienteError('Falta seleccionar el régimen fiscal de la Constancia SAT antes del alta.')
        with self._exclusive():
            if self.pendiente:
                raise AltaClienteError('Ya hay una preparación pendiente. Revísala antes de iniciar otra.')
            self._borrador_cola=None
            self.diario.revisar(sol)
            self._paso('ALTA EFECTIVO 1/7: preparando Polaris y verificando la estación. No se presionará Aceptar.')
            main=self.bot.ensure_ready()
            # Primero evita que la limpieza cierre una alta/edición sin guardar.
            self.ui.proteger_edicion_abierta(main)
            main=self.bot._change_station(main,sol.estacion)
            self._paso('ALTA EFECTIVO 2/7: abriendo Clientes de Efectivo.')
            form=self.ui.abrir(main)
            current=self.ui.snapshot(main,form)
            if current.get('rfc','').strip().upper()==sol.rfc:
                raise AltaClienteError('El RFC ya está visible como cliente registrado. No se presiona Nuevo ni se edita.')
            self._paso('ALTA EFECTIVO 3/7: pulsando Nuevo y verificando campos vacíos.')
            self.ui.nuevo(main,form)
            blank=self.ui.snapshot(main,form)
            if (any(blank.get(k,'').strip() for k in ('rfc','idcif','nombre'))
                    or (blank.get('numero') is not None and blank['numero'].strip())):
                raise AltaClienteError('Nuevo no dejó los campos vacíos; no se escribe encima de otro cliente.')
            self.ui.exigir_nuevo(main,form)
            # Registrar la propiedad del borrador sólo después de comprobar
            # Nuevo y el formulario en blanco. No adoptar capturas del operador.
            from .auditoria import trabajo_actual
            if trabajo_actual.get():
                self._borrador_cola=(trabajo_actual.get(),sol,main,form,self.bot._pid(main))
            self._paso('ALTA EFECTIVO 4/7: capturando RFC.')
            self.ui.escribir(main,form,'rfc',sol.rfc)
            if sol.codigo_postal:
                self._paso('ALTA EFECTIVO 4/7: capturando nombre o razón social.')
                self.ui.escribir(main,form,'nombre',sol.razon_social)
                self._paso('ALTA EFECTIVO 4/7: capturando código postal.')
                self.ui.escribir(main,form,'cp',sol.codigo_postal)
                self._paso('ALTA EFECTIVO 5/7: validando domicilio al salir del código postal.')
                self.ui.validar_codigo_postal_manual(main,form,sol.codigo_postal)
            else:
                self._paso('ALTA EFECTIVO 4/7: capturando idCIF de la constancia.')
                self.ui.escribir(main,form,'idcif',sol.idcif)
                self._paso('ALTA EFECTIVO 5/7: consultando idCIF con la lupa.')
                self.ui.consultar_idcif(main,form)
                self._paso('ALTA EFECTIVO 5/7: esperando nombre y C. P. de la lupa (C. P. debajo del RFC).')
                self.ui.esperar_fiscales(main,form,sol)
            self._paso('ALTA EFECTIVO 5/7: seleccionando y verificando el régimen fiscal.')
            self.ui.seleccionar_regimen(main,form,sol.regimen_fiscal)
            # Si se omite el teléfono, no se inventa ni se pega un sustituto.
            # _validar_captura exige que el campo de Polaris también esté vacío.
            if sol.telefono:
                self._paso('ALTA EFECTIVO 6/7: capturando teléfono.')
                self.ui.escribir(main,form,'telefono',sol.telefono)
            self._paso('ALTA EFECTIVO 6/7: capturando correo electrónico.')
            self.ui.escribir(main,form,'correo',sol.correo)
            self._paso('ALTA EFECTIVO 7/7: comparando los datos de Polaris con la solicitud.')
            vals=self.ui.snapshot(main,form)
            self.ui.verificar_regimen(main,form,sol.regimen_fiscal)
            self._validar_captura(sol,vals)
            self.ui.exigir_nuevo(main,form)
            self.pendiente=AltaPreparada(sol,form,main,self.bot._pid(main),vals,self.reloj(),uuid.uuid4().hex)
            self._paso('ALTA EFECTIVO 7/7: preparación verificada. Aceptar NO se pulsó.')
            return {'estado':'PREPARADA_SIN_GUARDAR','nombre':vals['nombre'],
                    'codigo_postal':vals['cp'],'numero_cliente':vals.get('numero') or '',
                    'numero_legible':vals.get('numero') is not None}

    @staticmethod
    def _validar_captura(sol,vals):
        if normalizar_campo('rfc',vals.get('rfc',''))!=sol.rfc or normalizar_campo('idcif',vals.get('idcif',''))!=sol.idcif:
            raise AltaClienteError('El RFC/idCIF en la pantalla no coincide con la solicitud. No se acepta.')
        if not vals.get('nombre','').strip() or not re.fullmatch(r'[0-9]{5}',vals.get('cp','').strip()):
            raise AltaClienteError('Polaris no muestra nombre y código postal válidos. No se acepta.')
        if sol.codigo_postal and vals.get('cp','').strip()!=sol.codigo_postal:
            raise AltaClienteError('El código postal de Polaris no coincide con el capturado. No se acepta.')
        if sol.razon_social:
            from .coincidencia_fiscal import _razon
            if _razon(vals.get('nombre','')) != _razon(sol.razon_social):
                origen='los datos manuales' if sol.codigo_postal else 'la constancia PDF'
                raise AltaClienteError(
                    'El nombre o razón social de Polaris no coincide exactamente con '+origen+'. '
                    'No se pulsará Aceptar para registrar al cliente.')
        phone=re.sub(r'[ ()-]','',vals.get('telefono','').strip())
        if phone!=sol.telefono or vals.get('correo','').strip()!=sol.correo:
            raise AltaClienteError('El teléfono/correo en Polaris no coincide con lo capturado. No se acepta.')
        if vals.get('numero') is not None and vals['numero'].strip():
            raise AltaClienteError('La pantalla ya tiene número de cliente. No se repetirá Aceptar.')

    def registrar(self, solicitud: AltaCliente, *, autorizado=False):
        """Alta completa solicitada en modo real, Aceptar una sola vez.

        No equivale a una revisión humana de todo el catálogo de clientes.
        Un intento incierto permanece en el diario local y no se reejecuta.
        """
        if autorizado is not True:
            raise AltaClienteError('Falta autorizar el registro automático del cliente.')
        if self.bot.cfg.get('app',{}).get('modo_prueba',True) is not False:
            raise AltaClienteError('MODO SEGURO activo: el registro automático no guarda clientes.')
        sol=solicitud.validar()
        preparada=self.preparar(sol)
        resultado=self.aceptar(sol,autorizado=True,registro_automatico=True)
        return dict(preparada,**resultado)

    def aceptar(self, solicitud: AltaCliente, *, autorizado=False, inexistencia_revisada=False,
                registro_automatico=False):
        self.bot.etapa_alerta="ALTA: validar autorización antes de Aceptar"
        sol=solicitud.validar()
        with self._exclusive():
            if autorizado is not True or not (inexistencia_revisada is True or registro_automatico is True):
                raise AltaClienteError('Hace falta autorizar el guardado y revisar que el RFC no esté registrado.')
            if self.bot.cfg.get('app',{}).get('modo_prueba',True):
                raise AltaClienteError('MODO SEGURO activo: Aceptar está bloqueado. La preparación no guarda clientes.')
            p=self.pendiente
            if not p: raise AltaClienteError('Primero prepara y revisa los datos del alta.')
            if p.solicitud!=sol: raise AltaClienteError('Los datos cambiaron desde la preparación. No se acepta.')
            if self.reloj()-p.creada>900:
                raise AltaClienteError('La preparación superó 15 minutos. Revisa/cancela manualmente y prepara otra vez.')
            self.diario.revisar(sol)
            self.ui.verificar_contexto(p.principal,p.formulario,sol.estacion,p.pid)
            # Esperar al botón antes de la última lectura. Los cambios que se
            # produzcan durante la espera también deben pasar la validación.
            self.ui.validar_aceptar(p.principal,p.formulario)
            vals=self.ui.snapshot(p.principal,p.formulario)
            self.ui.verificar_regimen(p.principal,p.formulario,sol.regimen_fiscal)
            self._validar_captura(sol,vals)
            # VCL puede convertir el nombre a mayúsculas al perder el foco.
            # Todos los demás campos siguen sujetos a la comparación exacta.
            def captura_comparable(campos):
                return dict(campos,nombre=normalizar_campo('nombre',campos['nombre']))
            if captura_comparable(vals)!=captura_comparable(p.valores):
                raise AltaClienteError('La pantalla cambió después de la preparación. No se presiona Aceptar.')
            self.ui.exigir_nuevo(p.principal,p.formulario)
            if self.bot.cfg.get('app',{}).get('modo_prueba',True):
                raise AltaClienteError('Se activó MODO SEGURO durante la revisión. No se pulsa Aceptar.')
            # Si falla la escritura LOCAL, no se pulsa Aceptar.
            self.diario.registrar(sol,'ACEPTAR_PENDIENTE_DE_VERIFICAR')
            self._borrador_cola=None
            self.pendiente=None   # nunca reintentar automáticamente tras el clic
            self.bot.log('ALTA REAL AUTORIZADA: pulsando Aceptar una sola vez en Clientes de Efectivo.')
            self.bot.etapa_alerta='ALTA: Aceptar solicitado / verificación de guardado'
            self.ui.aceptar(p.principal,p.formulario)
            number=self.ui.verificar_guardado(p.principal,p.formulario,sol)
            self.diario.registrar(sol,'ALTA_CONFIRMADA_EN_PANTALLA',number)
            self.bot.log('ALTA: Polaris muestra número de cliente y terminó la edición. No se abrió facturación.')
            return {'estado':'ALTA_CONFIRMADA_EN_PANTALLA','numero_cliente':number}

    def rechazar_rfc_duplicado(self,ident):
        """Devuelve la ventana y el PID a cerrar sólo para un alta propia sin guardar."""
        with self._exclusive():
            borrador=self._borrador_cola
            if not borrador or borrador[0]!=ident:return None
            _,sol,main,form,pid=borrador
            self.diario.revisar(sol)
            if self.ui.rechazar_rfc_duplicado(main,form,sol.estacion,pid) is not True:
                return None
            # No volver a leer ni editar el RFC. Polaris puede vaciarlo al elegir No.
            self._borrador_cola=None
            self.pendiente=None
            return main,pid

    def cancelar_borrador_fallido(self,ident):
        """Descartar exclusivamente un alta nueva de este trabajo, antes de Aceptar."""
        with self._exclusive():
            borrador=self._borrador_cola
            if not borrador or borrador[0]!=ident:return False
            _,sol,main,form,pid=borrador
            self._borrador_cola=None
            if not pid:return False
            self.diario.revisar(sol)
            self.ui.verificar_contexto(main,form,sol.estacion,pid)
            self.ui.exigir_nuevo(main,form)
            vals=self.ui.snapshot(main,form)
            if (normalizar_campo('rfc',vals.get('rfc',''))!=sol.rfc
                    or vals.get('numero') or vals.get('correo','').strip() not in ('',sol.correo)
                    or vals.get('idcif','').strip() not in ('',sol.idcif)):
                return False
            if self.ui.cancelar_nuevo(main,form) is not True:return False
            self.pendiente=None
            return True

    def liberar(self):
        # Solo descarta la autorización en memoria. No cancela/cierra ni responde diálogos de Polaris.
        with self._exclusive():
            self.pendiente=None
            self._borrador_cola=None


class PantallaAlta:
    """Adaptador Windows. Los puntos se refieren al formulario, no al escritorio."""
    TITULO=r'^\s*Clientes\s+de\s+Efectivo\s*$'
    # Mapa MEDIDO en Clientes de Efectivo (ventana restaurada de 704 x 566).
    # Se adapta a la posición/tamaño de ese formulario, no al tamaño del monitor.
    # Especialmente: C. P. está DEBAJO del RFC, no a la derecha de idCIF.
    CAMPOS={
        'numero':(45/704,107/566), 'nombre':(382/704,116/566),
        'rfc':(173/704,235/566), 'idcif':(342/704,235/566),
        'cp':(173/704,262/566), 'telefono':(190/704,394/566),
        'correo':(398/704,424/566),
    }
    NUEVO=(62/704,53/566)
    LUPA=(416/704,235/566)
    ACEPTAR=(462/704,520/566)

    def __init__(self,bot,*,texto=None):
        self.bot=bot
        self._texto=texto if texto is not None else TextoWindows()
        self._lectura_por_copia={}
        self._ultimo_error_lectura=None
        self._diagnosticos_emitidos=set()
        self._aviso_numero_formularios=set()
        self._uia_no_disponible={}

    @property
    def wg(self): return pmod.win32gui

    def rechazar_rfc_duplicado(self,main,form,station,pid):
        """Identifica el aviso antes de Aceptar, sin reactivar el formulario bloqueado."""
        wg=self.wg
        dlg=wg.GetForegroundWindow()
        if not pid or not dlg or dlg in (main,form):return False
        if any(not self.bot._window_exists_visible(h) or self.bot._pid(h)!=pid
               for h in (main,form,dlg)):return False
        if self.bot._class_name(dlg).upper() not in ('#32770','TMESSAGEFORM','TMSGDLG'):
            return False
        if not all(re.fullmatch(self.TITULO,wg.GetWindowText(h) or '',re.I) for h in (form,dlg)):
            return False
        if not wg.IsWindowEnabled(dlg) or not self.bot._station_is_active(main,station):
            return False
        # Windows puede asignar la ventana principal como propietario de un modal MDI.
        if (wg.IsWindowEnabled(main) and wg.IsWindowEnabled(form)
                and not {main,form}.intersection(self.bot._cleanup_chain(dlg))):
            return False
        hijos=[]
        def recoger(h,_):
            hijos.append(h)
            return True
        wg.EnumChildWindows(dlg,recoger,None)
        etiquetas=[]
        botones={}
        for h in hijos:
            if not self.bot._window_exists_visible(h):continue
            if self.bot._pid(h)!=pid:return False
            clase=self.bot._class_name(h).upper()
            if clase=='STATIC' and (wg.GetWindowLong(h,-16) & 0x1f)==3:
                continue  # SS_ICON: WM_GETTEXT puede devolver el identificador del icono.
            if clase not in ('STATIC','TSTATICTEXT','TLABEL','BUTTON','TBUTTON','TBITBTN'):
                return False
            texto=normalizar(self._texto.leer(h))
            if clase in ('BUTTON','TBUTTON','TBITBTN'):
                if not wg.IsWindowEnabled(h) or texto in botones:return False
                botones[texto]=h
            else:
                etiquetas.append(texto)
        if (''.join(etiquetas)!='EXISTEOTROCLIENTECONESERFCDESEACONTINUAR'
                or set(botones)!={'SI','NO'}):return False
        no=botones['NO']
        pmod.pyautogui.failSafeCheck()
        if (wg.GetForegroundWindow()!=dlg or self.bot._pid(main)!=pid or self.bot._pid(dlg)!=pid
                or not self.bot._is_descendant_or_same(dlg,no) or not wg.IsWindowEnabled(no)
                or normalizar(self._texto.leer(no))!='NO'):return False
        # Nunca Enter: el botón predeterminado es Sí. Si el aviso se atasca,
        # el cierre de la sesión validada se encarga de terminar ese Polaris.
        try:
            wg.PostMessage(no,0x00F5,0,0)  # BM_CLICK
        except Exception:  # PostMessage también puede lanzar pywintypes.error.
            self.bot.log('ALTA: no se pudo pulsar No. Se cerrará el Polaris de esta solicitud.')
        else:
            for _ in range(12):
                if not self.bot._window_exists_visible(dlg):break
                time.sleep(.1)
        return True

    def _form(self,main):
        candidates=[]
        for h in self.bot._cleanup_windows(main):
            title=self.wg.GetWindowText(h) or ''
            if re.fullmatch(self.TITULO,title,re.I):
                r=self.bot._rect(h)
                if r.width>=550 and r.height>=440: candidates.append(h)
        if len(candidates)>1:
            raise AltaClienteError('Hay más de una ventana de Clientes de Efectivo. Revisa Polaris.')
        return candidates[0] if candidates else None

    def _guard(self,main,form):
        if not self.bot._window_exists_visible(form) or not self.bot._same_polaris_process(main,form):
            raise AltaClienteError('La ventana de Clientes de Efectivo ya no está disponible.')
        if not re.fullmatch(self.TITULO,self.wg.GetWindowText(form) or '',re.I):
            raise AltaClienteError('El formulario activo no es Clientes de Efectivo.')
        r=self.bot._rect(form)
        ratio=r.width/r.height
        if r.width<550 or r.height<440 or not 1.19<=ratio<=1.31:
            raise AltaClienteError('El tamaño de Clientes de Efectivo no coincide con el video. '
                                   'Restaura esa ventana (no maximizada) antes de probar.')
        if not self.wg.IsWindowEnabled(form):
            raise AltaClienteError('Polaris abrió un aviso o bloqueó el formulario. Revísalo; no se responde automáticamente.')
        self.bot._check_cleanup_prompt(main)
        for row in self.bot._popup_candidates(main):
            h=row[2]
            if h!=form and self.wg.IsWindowEnabled(h):
                raise AltaClienteError('Apareció otra ventana de Polaris: '+row[3]+'. Revisión manual requerida.')
        self.bot._activate(form)
        fg=self.wg.GetForegroundWindow()
        if not fg or not self.bot._same_polaris_process(main,fg):
            try: pmod.Desktop(backend='win32').window(handle=form).set_focus()
            except Exception: pass
            fg=self.wg.GetForegroundWindow()
            if not fg or not self.bot._same_polaris_process(main,fg):
                raise AltaClienteError('Polaris no tiene el foco. No se enviaron teclas a otra aplicación.')
        pmod.pyautogui.failSafeCheck()

    def _point(self,form,rel):
        r=self.bot._rect(form)
        x=r.left+round(r.width*rel[0]);y=r.top+round(r.height*rel[1])
        h=self.wg.WindowFromPoint((x,y))
        if not h or not self.bot._is_descendant_or_same(form,h):
            raise AltaClienteError('Otro programa tapa el punto de captura. No se hará clic.')
        return x,y,h

    def _field(self,main,form,name,*,verify=True):
        if name not in self.CAMPOS:
            raise AltaClienteError('Campo de alta desconocido.')
        if verify: self._guard(main,form)
        x,y,h=self._point(form,self.CAMPOS[name])
        # El control debe ser un edit/memo, nunca un botón, combobox o una ventana externa.
        cur=h
        while cur and cur!=form:
            cls=self.bot._class_name(cur).upper()
            if self._clase_de_lectura(name,cls):
                return cur,x,y
            cur=self.wg.GetParent(cur)
        # WindowFromPoint puede omitir controles deshabilitados (por ejemplo
        # Número después de guardar). Para lecturas, resolver por rectángulo
        # únicamente dentro del mismo formulario; jamás aceptar controles ajenos.
        candidates=[]
        def consider(ch,_):
            if not self.bot._window_exists_visible(ch): return
            cls=self.bot._class_name(ch).upper()
            if self._clase_de_lectura(name,cls):
                r=self.bot._rect(ch)
                if r.left<=x<r.right and r.top<=y<r.bottom:
                    candidates.append((r.width*r.height,ch))
        self.wg.EnumChildWindows(form,consider,None)
        if candidates:
            candidates.sort()
            return candidates[0][1],x,y
        self._diagnosticar_controles(form,name)
        raise ControlAltaNoIdentificado('No pude identificar el campo '+name+
            ' en Clientes de Efectivo. No se continúa a Aceptar. '
            'Diagnóstico local: logs/diagnostico_alta_controles.json.')

    def _read(self,h):
        # No depende de WM_GETTEXTLENGTH ni transforma un timeout en vacío.
        self._ultimo_error_lectura=None
        try:
            return self._texto.leer(h).strip()
        except TextoControlError as exc:
            self._ultimo_error_lectura={'codigo':exc.codigo,'winerror':exc.winerror}
            if exc.winerror==5:
                raise LecturaControlAltaError('Windows negó acceso a la lectura del control. '
                    'Revisa que Polaris y el bot tengan el mismo nivel de permisos. No se pulsa Aceptar.') from exc
            raise LecturaControlAltaError('No se pudo leer el control de Clientes de Efectivo. '
                                          'No se interpreta como vacío.') from exc

    @staticmethod
    def _clase_de_lectura(name,cls):
        """Nunca usar etiquetas/paneles como destino de pegado.

        Número NO es capturado por el usuario. Algunas versiones de VCL lo
        exponen como Static/Label/DBText en vez de Edit (o no exponen un HWND).
        No se amplía esta excepción a RFC, idCIF, teléfono ni correo.
        """
        cls=cls.upper()
        if any(k in cls for k in ('COMBO','BUTTON','BITBTN','SPEEDBUTTON','GRID')):
            return False
        if 'EDIT' in cls or 'MEMO' in cls:
            return True
        return name=='numero' and (cls=='STATIC' or 'STATICTEXT' in cls
                                   or 'DBTEXT' in cls or 'LABEL' in cls)

    def _diagnosticar_controles(self,form,campo):
        """Solo geometría/clases de Windows. Sin textos, datos fiscales ni SQL.

        Ayuda a diagnosticar versiones VCL que no publican todos sus controles.
        No cambia el foco, no captura pantalla ni envía teclas o clics.
        """
        key=(form,campo)
        if key in self._diagnosticos_emitidos:
            return
        self._diagnosticos_emitidos.add(key)
        try:
            frame=self.bot._rect(form)
            rows=[]
            def cb(h,_):
                if len(rows)>=300 or not self.bot._window_exists_visible(h):
                    return
                if not self.bot._is_descendant_or_same(form,h) or h==form:
                    return
                rect=self.bot._rect(h)
                rows.append({'clase':self.bot._class_name(h),
                             'habilitado':bool(self.wg.IsWindowEnabled(h)),
                             'rect_relativo':[rect.left-frame.left,rect.top-frame.top,
                                              rect.right-frame.left,rect.bottom-frame.top]})
            self.wg.EnumChildWindows(form,cb,None)
            data={'version':'3.1.5','campo_no_identificado':campo,
                  'formulario':'Clientes de Efectivo',
                  'tamano_formulario':[frame.width,frame.height],
                  'controles':rows,
                  'nota':'Sin valores de campos; solo clases y geometría. No prueba guardado.'}
            path=Path(self.bot.base)/'logs'/'diagnostico_alta_controles.json'
            path.parent.mkdir(parents=True,exist_ok=True)
            temp=path.with_suffix('.json.tmp')
            temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
            temp.replace(path)
            self.bot.log('ALTA: diagnóstico de controles guardado localmente en logs/diagnostico_alta_controles.json (sin datos del cliente).')
        except Exception:
            self.bot.log('ALTA: no fue posible guardar el diagnóstico local de controles. No se cambia la decisión de seguridad.')

    def _numero_uia(self,form):
        """Fallback de SOLO LECTURA, acotado al rectángulo del Número.

        No invoca botones ni usa OCR. Nunca usa todo el texto de la ventana
        para extraer un número: podría tomar un RFC, CP o teléfono por error.
        Devuelve None si UI Automation no puede distinguir el valor.
        """
        if time.monotonic()<self._uia_no_disponible.get(form,0):
            return None
        coinit=False
        try:
            # El bot corre este módulo en un hilo de trabajo de Tk.
            # COM se inicializa en este hilo solo para la lectura opcional.
            import pythoncom
            pythoncom.CoInitialize()
            coinit=True
            root=pmod.Desktop(backend='uia').window(handle=form).wrapper_object()
            if root.element_info.process_id!=self.bot._pid(form):
                return None
            rect=self.bot._rect(form)
            left=rect.left+round(rect.width*10/704)
            top=rect.top+round(rect.height*96/566)
            right=rect.left+round(rect.width*82/704)
            bottom=rect.top+round(rect.height*122/566)
            candidates=[]
            for c in root.descendants():
                info=c.element_info
                if info.control_type not in ('Text','Edit'):
                    continue
                if info.process_id!=self.bot._pid(form) or not c.is_visible():
                    continue
                r=c.rectangle()
                if not (left<=r.left<r.right<=right and top<=r.top<r.bottom<=bottom):
                    continue
                # Edit requiere el valor, no el nombre accesible de su etiqueta.
                if info.control_type=='Edit':
                    try: value=c.get_value()
                    except Exception: continue
                else:
                    value=c.window_text()
                if value is None:
                    continue
                value=str(value).strip()
                # Un Text vacío podría ser un dibujo/proveedor incompleto.
                # No certifica que el campo Número esté vacío.
                if re.fullmatch(r'[0-9]+',value):
                    candidates.append(value)
            distinct=set(candidates)
            if len(distinct)>1:
                raise AltaClienteError('Lectura ambigua de Número. No se considera vacío ni se continúa a Aceptar.')
            return next(iter(distinct)) if distinct else None
        except AltaClienteError:
            raise
        except Exception:
            # La ausencia de UIA NO equivale a un Número vacío.
            self._uia_no_disponible[form]=time.monotonic()+3.0
            return None
        finally:
            if coinit:
                pythoncom.CoUninitialize()

    def snapshot(self,main,form):
        self._guard(main,form)
        result={};seen=set()
        for name in self.CAMPOS:
            try:
                h,_,_=self._field(main,form,name,verify=False)
            except ControlAltaNoIdentificado:
                if name!='numero':
                    raise
                result[name]=self._numero_uia(form)
                continue
            if h in seen:
                raise AltaClienteError('Dos campos apuntan al mismo control. '
                                       'El diseño no coincide con Clientes de Efectivo; no se continúa.')
            seen.add(h)
            try:
                if (form,name) in self._lectura_por_copia:
                    # Releer siempre; JAMÁS reutilizar el valor enviado o una copia anterior.
                    saved_h=self._lectura_por_copia[(form,name)]
                    if saved_h!=h:
                        raise AltaClienteError('Cambió el control de '+name+'. No se acepta el alta.')
                    self._enfocar_campo(main,form,name,h)
                    value=self._texto.copiar(h,lambda:self._verificar_foco(main,form,name,h))
                else:
                    value=self._read(h)
                if name in ('rfc','idcif','telefono','correo'):
                    value=normalizar_campo(name,value)
            except TextoControlError as exc:
                raise LecturaControlAltaError('No se confirmó una lectura nueva de '+name+
                    '. Revisa Polaris; no se acepta el alta.') from exc
            except LecturaControlAltaError:
                if name!='numero':
                    raise
                value=None
            if name=='numero':
                # Static vacío no acredita un campo vacío: puede ser un dibujo.
                cls=self.bot._class_name(h).upper()
                editable_class='EDIT' in cls or 'MEMO' in cls
                if (value is None or not re.fullmatch(r'[0-9]*',value)
                        or (value=='' and not editable_class)):
                    value=self._numero_uia(form)
            result[name]=value
        if result.get('numero') is None:
            self._diagnosticar_controles(form,'numero')
            if form not in self._aviso_numero_formularios:
                self._aviso_numero_formularios.add(form)
                self.bot.log('ALTA: Número no legible en Windows; NO se considera vacío. '
                             'Para preparar se exigirá Nuevo / Insert Record explícito. '
                             'Nunca se escribe en Número.')
        return result

    def _focus_handle(self,form):
        try:
            obj=pmod.Desktop(backend='win32').window(handle=form).get_focus()
            return obj.handle
        except Exception:
            # Alternativa Win32 documentada; no usa GetFocus() del hilo Python.
            import ctypes
            from ctypes import wintypes as wt
            class GUIINFO(ctypes.Structure):
                _fields_=[('cbSize',wt.DWORD),('flags',wt.DWORD),
                          ('hwndActive',wt.HWND),('hwndFocus',wt.HWND),
                          ('hwndCapture',wt.HWND),('hwndMenuOwner',wt.HWND),
                          ('hwndMoveSize',wt.HWND),('hwndCaret',wt.HWND),('rcCaret',wt.RECT)]
            fn=ctypes.WinDLL('user32',use_last_error=True).GetGUIThreadInfo
            fn.argtypes=[wt.DWORD,ctypes.POINTER(GUIINFO)];fn.restype=wt.BOOL
            g=GUIINFO();g.cbSize=ctypes.sizeof(GUIINFO)
            tid=pmod.win32process.GetWindowThreadProcessId(form)[0]
            return g.hwndFocus if fn(tid,ctypes.byref(g)) else None

    def _verificar_foco(self,main,form,name,h):
        """Validación sin activar ventanas: detenerse si el operador/aviso robó foco."""
        pmod.pyautogui.failSafeCheck()
        if (not self.bot._window_exists_visible(form) or not self.wg.IsWindowEnabled(form)
                or not self.bot._window_exists_visible(h) or not self.wg.IsWindowEnabled(h)):
            raise AltaClienteError('Se cerró o bloqueó el campo '+name+'. No se envían más datos.')
        if not self.bot._is_descendant_or_same(form,h):
            raise AltaClienteError('El control ya no pertenece al alta. No se continúa.')
        foreground=self.wg.GetForegroundWindow()
        focus=self._focus_handle(form)
        if (not foreground or not self.bot._same_polaris_process(main,foreground)
                or (focus!=h and not (focus and self.bot._is_descendant_or_same(h,focus)))):
            raise AltaClienteError('Se perdió el foco de '+name+'. No se envían más datos.')
        _,_,under=self._point(form,self.CAMPOS[name])
        if under!=h and not self.bot._is_descendant_or_same(h,under):
            raise AltaClienteError('Cambió el control situado en '+name+'. No se continúa.')

    def _enfocar_campo(self,main,form,name,h):
        found,x,y=self._field(main,form,name)
        if found!=h:
            raise AltaClienteError('Cambió el control '+name+'. No se escribirá en otro campo.')
        if not self.wg.IsWindowEnabled(h):
            raise AltaClienteError('El campo '+name+' no está habilitado.')
        pmod.pyautogui.click(x,y)
        end=time.monotonic()+1.2
        while True:
            focus=self._focus_handle(form)
            if focus==h or (focus and self.bot._is_descendant_or_same(h,focus)):
                self._verificar_foco(main,form,name,h)
                return
            if time.monotonic()>=end:
                raise AltaClienteError('El foco no quedó en '+name+'. No se capturaron datos.')
            time.sleep(.08)

    def _confirmar_campo(self,main,form,name,h,value,lecturas):
        expected=normalizar_campo(name,value)
        end=time.monotonic()+2.4
        stable=0
        # Dos lecturas consecutivas, no una lectura inmediata tras pegar.
        while True:
            self._verificar_foco(main,form,name,h)
            try:
                actual=self._read(h)
                matches=normalizar_campo(name,actual)==expected
                item={'canal':'WM_GETTEXT','longitud':len(actual),'coincide':matches}
                stable=stable+1 if matches else 0
            except LecturaControlAltaError:
                stable=0
                item={'canal':'WM_GETTEXT','disponible':False,
                      'error':self._ultimo_error_lectura}
            lecturas.append(item)
            if stable>=2:
                self._lectura_por_copia.pop((form,name),None)
                return 'WM_GETTEXT'
            if time.monotonic()>=end:
                break
            time.sleep(.15)
        # Una lectura VCL vacía/distinta no certifica un pegado fallido.
        # Copiar de nuevo, con secuencia y propietario, prueba qué hay en el Edit.
        try:
            actual=self._texto.copiar(h,lambda:self._verificar_foco(main,form,name,h))
            matches=normalizar_campo(name,actual)==expected
            lecturas.append({'canal':'COPIA_NUEVA','longitud':len(actual),'coincide':matches})
            if matches:
                self._lectura_por_copia[(form,name)]=h
                return 'COPIA_NUEVA'
        except TextoControlError as exc:
            lecturas.append({'canal':'COPIA_NUEVA','disponible':False,
                              'error':{'codigo':exc.codigo,'winerror':exc.winerror}})
            if exc.codigo in ('COPIA_DE_OTRA_APLICACION','COPIA_CAMBIO_DURANTE_LECTURA'):
                raise AltaClienteError('Otra aplicación cambió el portapapeles durante la verificación. '
                                       'Se detiene el alta sin Aceptar.') from exc
        return None

    def _diagnostico_captura(self,form,name,h,value,lecturas,resultado):
        """Solo metadatos, sin texto del control ni RFC/correo/teléfono/idCIF."""
        try:
            self._diagnosticar_controles(form,name)
            data={'version':'3.1.5','campo':name,'resultado':resultado,
                  'clase_control':self.bot._class_name(h),'longitud_esperada':len(str(value)),
                  'lecturas':lecturas[-12:],
                  'nota':'Sin valores ni hashes de datos del cliente. No prueba alta guardada.'}
            path=Path(self.bot.base)/'logs'/'diagnostico_alta_captura.json'
            path.parent.mkdir(parents=True,exist_ok=True)
            tmp=path.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
            tmp.replace(path)
        except Exception:
            self.bot.log('ALTA: no se pudo guardar el diagnóstico local de captura.')

    def escribir(self,main,form,name,value):
        if name not in ('rfc','idcif','telefono','correo','nombre','cp'):
            raise AltaClienteError('Campo no admitido para captura de alta.')
        self.exigir_nuevo(main,form)
        h,_,_=self._field(main,form,name)
        self._enfocar_campo(main,form,name,h)
        guard=lambda:self._verificar_foco(main,form,name,h)
        lecturas=[]
        try:
            for intento in (0,1):
                if intento:
                    self.bot.log('ALTA: reintento único de '+name+' con teclado y foco verificado.')
                    self.exigir_nuevo(main,form)
                    self._enfocar_campo(main,form,name,h)
                try:
                    if not intento:
                        self._texto.pegar(h,str(value),guard)
                    else:
                        self._texto.teclear(h,str(value),guard)
                except TextoControlError as exc:
                    lecturas.append({'canal':'PEGADO' if not intento else 'TECLADO',
                                      'error':{'codigo':exc.codigo,'winerror':exc.winerror}})
                    if exc.winerror==5:
                        raise AltaClienteError('Windows negó acceso al control. Revisa que Polaris y el bot '
                            'se ejecuten con el mismo nivel de permisos. No se pulsa Aceptar.') from exc
                canal=self._confirmar_campo(main,form,name,h,value,lecturas)
                if canal:
                    self._diagnostico_captura(form,name,h,value,lecturas,'CONFIRMADA_'+canal)
                    self.bot.log('ALTA: '+name+' confirmado mediante '+canal+'. No se pulsó Aceptar.')
                    return
            raise AltaClienteError('No se confirmó el texto de '+name+' después del pegado y el reintento. '
                'No se continúa a Aceptar. Diagnóstico: logs/diagnostico_alta_captura.json. '
                'Revisa el contenido visible en Polaris antes de repetir.')
        except Exception:
            self._diagnostico_captura(form,name,h,value,lecturas,'DETENIDA_SIN_ACEPTAR')
            raise

    def _find_button(self,root,wanted):
        target=self.bot._norm(wanted.replace('&',''))
        found=[]
        def cb(h,_):
            if not self.bot._window_exists_visible(h): return
            cls=self.bot._class_name(h).upper()
            if not any(k in cls for k in ('BUTTON','BITBTN','SPEEDBUTTON')): return
            caption=(self.wg.GetWindowText(h) or '').strip()
            if not caption:
                # Algunos TBitBtn de otro proceso sólo devuelven el texto
                # por WM_GETTEXT. TextoWindows acota la espera por control.
                try:caption=self._texto.leer(h).strip()
                except TextoControlError:return
            if self.bot._norm(caption.replace('&',''))!=target: return
            r=self.bot._rect(h)
            if r.width>12 and r.height>12: found.append(h)
        self.wg.EnumChildWindows(root,cb,None)
        if len(found)>1:
            raise AltaClienteError('Hay más de un botón '+wanted+' en el formulario. Revisión requerida.')
        return found[0] if found else None

    def _button(self,main,form,text,rel,*,critical=False):
        self._guard(main,form)
        h=self._find_button(form,text)
        if h and self.wg.IsWindowEnabled(h):
            cls=self.bot._class_name(h).upper()
            if any(k in cls for k in ('BUTTON','BITBTN','SPEEDBUTTON')):
                r=self.bot._rect(h);xy=((r.left+r.right)//2,(r.top+r.bottom)//2)
                under=self.wg.WindowFromPoint(xy)
                if under==h or self.bot._is_descendant_or_same(h,under): return xy
        if h and not self.wg.IsWindowEnabled(h):
            raise AltaClienteError('El botón '+text+' está deshabilitado. No se hará clic.')
        if critical:
            raise AltaClienteError('No se identificó el botón '+text+' habilitado. No se hará clic a ciegas.')
        x,y,_=self._point(form,rel)
        return x,y

    def _mode_text(self,main,form):
        self._guard(main,form)
        # El estado se toma SOLO de la barra de estado. Un Nombre/Comentario
        # que diga "Insert Record" no acredita que se haya pulsado Nuevo.
        texts=[]
        try:
            obj=pmod.Desktop(backend='win32').window(handle=form).wrapper_object()
            for c in obj.descendants():
                if 'STATUSBAR' in c.class_name().upper():
                    texts.extend(c.texts())
        except Exception:
            pass
        return self.bot._norm(' '.join(str(x) for x in texts))

    def _new_enabled(self,form):
        h=self._find_button(form,'Nuevo')
        return bool(h and self.wg.IsWindowEnabled(h))

    def exigir_nuevo(self,main,form):
        self._guard(main,form)
        m=self._mode_text(main,form)
        vals=self.snapshot(main,form)
        if 'EDITRECORD' in m or 'BROWSERECORD' in m or vals['numero']:
            raise AltaClienteError('La pantalla no está en un alta nueva sin guardar. No se toca el registro.')
        if vals['numero'] is None and 'INSERTRECORD' not in m:
            raise AltaClienteError('Número no es legible y no se confirmó Nuevo / Insert Record. '
                                   'No se captura ni se acepta el alta.')
        if 'INSERTRECORD' not in m:
            # Con VCL sin statusbar legible, exige campos vacíos de número,
            # Cancelar/Aceptar habilitados y Nuevo deshabilitado identificable.
            nh=self._find_button(form,'Nuevo')
            ah=self._find_button(form,'Aceptar')
            ch=self._find_button(form,'Cancelar')
            if not (nh and not self.wg.IsWindowEnabled(nh) and ah and ch
                    and self.wg.IsWindowEnabled(ah) and self.wg.IsWindowEnabled(ch)):
                raise AltaClienteError('No se pudo confirmar el modo Nuevo/Insert Record. No se acepta.')

    def proteger_edicion_abierta(self,main):
        # Proteger también un cliente de crédito abierto por el operador antes
        # de ejecutar la limpieza común. NO usarlo como formulario de alta.
        for h in self.bot._cleanup_windows(main):
            title=self.wg.GetWindowText(h) or ''
            if not re.fullmatch(r'\s*Clientes de (?:Efectivo|Cr[eé]dito)\s*',title,re.I):
                continue
            texts=[self.bot._window_tree_text(h)]
            try:
                obj=pmod.Desktop(backend='win32').window(handle=h).wrapper_object()
                for c in obj.descendants():
                    if 'STATUS' in c.class_name().upper(): texts.extend(c.texts())
            except Exception: pass
            mode=self.bot._norm(' '.join(str(x) for x in texts))
            ah=self._find_button(h,'Aceptar')
            if ('INSERTRECORD' in mode or 'EDITRECORD' in mode
                    or (ah and self.wg.IsWindowEnabled(ah))):
                raise AltaClienteError('Hay un cliente en captura/edición. Guarda o cancela manualmente '
                                       'antes de preparar otra alta; el bot no descarta sus datos.')

    def _scale(self,main):
        try:
            import ctypes
            from ctypes import wintypes as wt
            fn=ctypes.windll.user32.GetDpiForWindow
            fn.argtypes=[wt.HWND];fn.restype=wt.UINT
            return (fn(main) or 96)/96.0
        except Exception: return 1.0

    def _acceso_efectivo(self,main):
        # Preferir el nombre exacto si el botón expone un HWND/texto.
        h=self._find_button(main,'Clientes de Efectivo')
        if h:
            if not self.wg.IsWindowEnabled(h):
                raise AltaClienteError('El acceso a Clientes de Efectivo está deshabilitado.')
            r=self.bot._rect(h)
            return (r.left+r.right)//2,(r.top+r.bottom)//2
        # Video 21:37, segundo 0.9: PRIMER icono (hoja), no el segundo
        # (dos personas). Medir la barra permite mover/escalar la ventana.
        mainrect=self.bot._rect(main)
        bars=[]
        def cb(ch,_):
            if not self.bot._window_exists_visible(ch): return
            if 'TOOLBAR' not in self.bot._class_name(ch).upper(): return
            r=self.bot._rect(ch)
            if (r.width>250 and 20<=r.height<=120 and
                    mainrect.top<=r.top<mainrect.top+190 and
                    mainrect.left<=r.left<mainrect.left+50):
                bars.append((r.top,r.height,ch,r))
        self.wg.EnumChildWindows(main,cb,None)
        if bars:
            bars.sort(key=lambda item:(item[0],item[1]))
            r=bars[0][3]
            return r.left+round(r.height/2),(r.top+r.bottom)//2
        # VCL puede dibujar los iconos dentro de un panel sin toolbar nativa.
        # GetClientRect/ClientToScreen EXCLUYEN título/menú: centro del primer
        # icono a (20,22) lógicos dentro del cliente de la principal (video).
        scale=self._scale(main)
        w=self.wg.GetClientRect(main)[2]
        if w<400:
            raise AltaClienteError('Polaris no tiene tamaño suficiente para localizar Clientes de Efectivo.')
        return self.wg.ClientToScreen(main,(round(20*scale),round(22*scale)))

    def abrir(self,main):
        h=self._form(main)
        if h:
            self._guard(main,h)
            self.bot.log('ALTA: se reconoció la ventana Clientes de Efectivo ya abierta.')
            return h
        self.bot._activate(main,maximize=True)
        self.bot._check_cleanup_prompt(main)
        if self.bot._popup_candidates(main):
            raise AltaClienteError('Hay otra ventana de Polaris abierta. No se pulsa la barra de Clientes.')
        fg=self.wg.GetForegroundWindow()
        if not self.bot._same_polaris_process(main,fg):
            raise AltaClienteError('No se pudo activar Polaris para abrir Clientes de Efectivo.')
        x,y=self._acceso_efectivo(main)
        under=self.wg.WindowFromPoint((x,y))
        if not under or not self.bot._is_descendant_or_same(main,under):
            raise AltaClienteError('Otro programa tapa el acceso a Clientes de Efectivo. No se hará clic.')
        cls=self.bot._class_name(under).upper()
        if any(k in cls for k in ('EDIT','MEMO','COMBO','GRID')):
            raise AltaClienteError('El acceso calculado cayó en un campo de datos, no en la barra. No se hará clic.')
        self.bot.log('ALTA: abriendo Clientes de Efectivo con el primer icono de la barra.')
        pmod.pyautogui.click(x,y)
        end=time.monotonic()+12
        while time.monotonic()<end:
            h=self._form(main)
            if h:
                self._guard(main,h)
                self.bot.log('ALTA: Clientes de Efectivo reconocido; se continúa a Nuevo.')
                return h
            # No continuar en crédito ni en cualquier otro catálogo por parecido.
            for row in self.bot._popup_candidates(main):
                if 'CLIENTESDECREDITO' in self.bot._norm(row[3]):
                    raise AltaClienteError('Se abrió Clientes de Crédito, no Clientes de Efectivo. '
                                           'No se presionó Nuevo ni se capturaron datos.')
            self.bot._check_cleanup_prompt(main)
            time.sleep(.25)
        raise AltaClienteError('No se reconoció Clientes de Efectivo después de abrirlo. '
                               'No se presionó Nuevo ni se capturaron datos.')

    def nuevo(self,main,form):
        self._guard(main,form)
        mode=self._mode_text(main,form)
        if 'INSERTRECORD' in mode or 'EDITRECORD' in mode:
            raise AltaClienteError('Ya hay una captura/edición en curso. No se vuelve a presionar Nuevo.')
        if 'BROWSERECORD' not in mode and not self._new_enabled(form):
            raise AltaClienteError('No se confirmó que el formulario permita Nuevo. No se hace clic.')
        self._lectura_por_copia={k:v for k,v in self._lectura_por_copia.items() if k[0]!=form}
        xy=self._button(main,form,'Nuevo',self.NUEVO)
        pmod.pyautogui.click(*xy)
        # Se espera el CAMBIO DE MODO, no solamente una pausa fija.
        end=time.monotonic()+6
        while time.monotonic()<end:
            mode=self._mode_text(main,form)
            if 'INSERTRECORD' in mode:
                self.exigir_nuevo(main,form)
                return
            if 'EDITRECORD' in mode:
                raise AltaClienteError('Polaris entró en Editar en vez de Nuevo. No se capturan datos.')
            if 'BROWSERECORD' not in mode and not self._new_enabled(form):
                self.exigir_nuevo(main,form)
                return
            time.sleep(.2)
        raise AltaClienteError('Nuevo no cambió el formulario a Insert Record. No se sobrescribió ningún cliente.')

    def validar_codigo_postal_manual(self,main,form,cp):
        """La validación de CP de VCL ocurre al perder el foco (OnExit).

        En la captura humana se hace clic en idCIF sin escribir ni pulsar la
        lupa; entonces Polaris completa municipio, localidad, país y estado.
        No basta con comprobar el texto mientras sigue enfocado el CP.
        """
        self.exigir_nuevo(main,form)
        h,_,_=self._field(main,form,'idcif')
        self._enfocar_campo(main,form,'idcif',h)
        # Dar tiempo al catálogo de CP de Polaris, manteniendo el formulario
        # a salvo de avisos/modales. El idCIF permanece vacío.
        time.sleep(.8)
        end=time.monotonic()+6
        stable=0
        while time.monotonic()<end:
            self._guard(main,form)
            self._verificar_foco(main,form,'idcif',h)
            cp_h,_,_=self._field(main,form,'cp',verify=False)
            if self._read(h).strip():
                raise AltaClienteError('Polaris modificó el idCIF durante el alta manual. No se acepta.')
            actual=self._read(cp_h).strip()
            stable=stable+1 if actual==cp else 0
            if stable>=2:
                self.bot.log('ALTA: se salió del C. P. y se confirmó el valor tras la validación de Polaris.')
                return
            time.sleep(.2)
        raise AltaClienteError('Polaris no conservó el código postal al salir del campo. No se acepta el alta.')

    def _regimen_control(self,main,form,*,para_captura=True):
        """Identificar el ComboBox fiscal en la franja inferior derecha del alta.

        Se selecciona por clase de control y posición; nunca se hace clic
        sobre coordenadas estimadas si no se puede verificar el control.
        """
        self._guard(main,form)
        rect=self.bot._rect(form)
        candidates=[]
        def inspect(h,_):
            try:
                if (not self.bot._window_exists_visible(h)
                        or (para_captura and not self.wg.IsWindowEnabled(h))):
                    return
                cls=self.bot._class_name(h).upper()
                if 'COMBO' not in cls and 'LOOKUP' not in cls:
                    return
                r=self.bot._rect(h)
                x=(r.left+r.right-2*rect.left)/(2*rect.width)
                y=(r.top+r.bottom-2*rect.top)/(2*rect.height)
                if .48<=x<=.96 and .70<=y<=.92 and r.width>=140 and 15<=r.height<=55:
                    candidates.append((h,r))
            except Exception:
                pass
        self.wg.EnumChildWindows(form,inspect,None)
        if len(candidates)!=1:
            self._diagnosticar_controles(form,'regimen')
            raise ControlAltaNoIdentificado(
                'No se identificó de forma única el selector Régimen Fiscal en Polaris. '
                'Revisa la pantalla; no se guardará un régimen incorrecto.')
        return candidates[0][0]

    def _regimen_actual(self,h):
        # WM_GETTEXT directo a VCL o el elemento SELECCIONADO del combo.
        # wrapper.texts() puede incluir todo el catálogo: nunca confundir una
        # opción disponible con el valor seleccionado.
        try:
            value=self._texto.leer(h).strip()
            if value: return value
        except Exception: pass
        try:
            wrapper=pmod.Desktop(backend='win32').window(handle=h).wrapper_object()
            value=wrapper.selected_text()
            if value: return str(value).strip()
        except Exception: pass
        try:
            value=(self.wg.GetWindowText(h) or '').strip()
            if value:return value
        except Exception:pass
        # Algunos controles pintan sólo parte de una descripción larga.
        # Leer exclusivamente Value del selector, nunca Name ni sus hijos.
        try:
            uia=pmod.Desktop(backend='uia').window(handle=h).wrapper_object()
            for consulta in (lambda:uia.iface_value.CurrentValue,
                             lambda:uia.legacy_properties().get('Value')):
                try:value=consulta()
                except Exception:continue
                if isinstance(value,str) and value.strip():return value.strip()
        except Exception:pass
        return ''

    def _leer_regimen_cerrado(self,main,form,h):
        """VCL puede pintar el valor sin publicarlo por WM_GETTEXT."""
        valor=self._regimen_actual(h)
        if valor:return valor
        from .regimen_visual import leer_selector

        def capturar():
            r=self.bot._rect(h)
            if (not self.bot._window_exists_visible(h)
                    or not self.bot._is_descendant_or_same(form,h)
                    or not self.bot._same_polaris_process(main,self.wg.GetForegroundWindow())
                    or self._lista_regimen(main,form,h)):
                raise AltaClienteError('No se puede leer el campo fiscal cerrado en Polaris.')
            for x in (r.left+5,r.left+r.width//2,r.right-5):
                under=self.wg.WindowFromPoint((x,r.top+r.height//2))
                # WindowFromPoint omite los controles inhabilitados en Browse Record.
                if not (self.bot._is_descendant_or_same(h,under) or
                        (not self.wg.IsWindowEnabled(h) and self.bot._is_descendant_or_same(under,h))):
                    raise AltaClienteError('Otra ventana tapa el campo fiscal de Polaris.')
            return pmod.pyautogui.screenshot(region=(r.left,r.top,r.width,r.height))

        # Volver a observar los píxeles después del OCR, que puede tardar
        # en una VM. Nunca reutilizar la lectura de una captura anterior.
        for _ in range(2):
            imagen=capturar()
            try:valor=leer_selector(imagen)
            except (RuntimeError,ValueError) as exc:raise AltaClienteError(str(exc)) from exc
            if imagen==capturar():return valor
            time.sleep(.12)
        raise AltaClienteError('El valor fiscal cambió durante la lectura. No se confirma la selección.')

    def _verificar_foco_regimen(self,main,form,h):
        pmod.pyautogui.failSafeCheck()
        if (not self.bot._window_exists_visible(form) or not self.wg.IsWindowEnabled(form)
                or not self.bot._window_exists_visible(h) or not self.wg.IsWindowEnabled(h)
                or not self.bot._is_descendant_or_same(form,h)):
            raise AltaClienteError('El selector Régimen Fiscal cambió o se bloqueó.')
        focus=self._focus_handle(form)
        fg=self.wg.GetForegroundWindow()
        en_selector=bool(focus and (focus==h or self.bot._is_descendant_or_same(h,focus)))
        if not en_selector and focus:
            # Algunos combos entregan el foco a su ventana de lista.
            lista=self._lista_regimen(main,form,h)
            en_selector=bool(lista and (focus==lista or self.bot._is_descendant_or_same(lista,focus)))
        if not fg or not self.bot._same_polaris_process(main,fg) or not en_selector:
            raise AltaClienteError('El selector Régimen Fiscal perdió el foco. No se envían teclas.')

    def _enfocar_regimen(self,main,form,h):
        if self._regimen_control(main,form)!=h:
            raise AltaClienteError('El selector Régimen Fiscal cambió. No se selecciona otro control.')
        lista=self._lista_regimen(main,form,h)
        if lista:
            self._verificar_foco_regimen(main,form,h)
            return lista
        r=self.bot._rect(h)
        x=r.left+r.width//2; y=r.top+r.height//2
        under=self.wg.WindowFromPoint((x,y))
        if under!=h and not self.bot._is_descendant_or_same(h,under):
            raise AltaClienteError('No se puede hacer clic en el selector Régimen Fiscal.')
        pmod.pyautogui.click(x,y)
        # En TDBLookupComboBox el primer clic ya despliega el catálogo.
        # Esperar a que se pinte en la VM antes de probar cualquier tecla.
        for _ in range(8):
            time.sleep(.12)
            self._verificar_foco_regimen(main,form,h)
            lista=self._lista_regimen(main,form,h)
            if lista:return lista
        return None

    @staticmethod
    def _lista_combo_windows(h):
        """GetComboBoxInfo vincula la lista real al HWND, sin suponer clases VCL."""
        try:
            import ctypes
            from ctypes import wintypes as wt
            class INFO(ctypes.Structure):
                _fields_=[('cbSize',wt.DWORD),('rcItem',wt.RECT),('rcButton',wt.RECT),
                          ('stateButton',wt.DWORD),('hwndCombo',wt.HWND),
                          ('hwndItem',wt.HWND),('hwndList',wt.HWND)]
            api=ctypes.WinDLL('user32',use_last_error=True).GetComboBoxInfo
            api.argtypes=[wt.HWND,ctypes.POINTER(INFO)];api.restype=wt.BOOL
            info=INFO();info.cbSize=ctypes.sizeof(info)
            if api(h,ctypes.byref(info)) and info.hwndCombo==h:
                return info.hwndList or None
        except Exception:pass
        return None

    def _lista_regimen(self,main,form,h):
        """Devuelve SOLO un popup de lista visible asociado al combo fiscal.

        TDBLookupComboBox de VCL puede mostrar TPopupDataList en una ventana
        independiente; CB_GETDROPPEDSTATE y el texto del combo no lo acreditan.
        Se exige PID, geometría anclada, ventana visible y puntos no cubiertos.
        Para los controles personalizados se verifica también el estilo Win32.
        """
        r=self.bot._rect(h)
        candidatos=set(self.bot._enum())
        nativa=self._lista_combo_windows(h)
        if nativa: candidatos.add(nativa)
        # También detecta listas hijas que EnumWindows no devuelve.
        x=r.left+r.width//2
        for dy in (3,8,16):
            for y in (r.bottom+dy,r.top-dy):
                cur=self.wg.WindowFromPoint((x,y))
                for _ in range(5):
                    if not cur: break
                    candidatos.add(cur)
                    cur=self.wg.GetParent(cur)
        validos=[]
        for lista in candidatos:
            if lista in (h,main,form): continue
            if not self.bot._window_exists_visible(lista) or not self.bot._same_polaris_process(main,lista):
                continue
            cls=self.bot._class_name(lista).upper()
            z=self.bot._rect(lista)
            # Un dropdown puede desplegarse arriba o abajo; no es una lista
            # ajena dentro del formulario ni un diálogo de confirmación.
            tol=max(8,r.height)
            if (abs(z.left-r.left)>tol or not r.width*.75<=z.width<=r.width*2.5
                    or not r.height*1.5<=z.height<=600
                    or min(abs(z.top-r.bottom),abs(z.bottom-r.top))>tol):
                continue
            conocida=(lista==nativa or cls in ('COMBOLBOX','LISTBOX','TLISTBOX')
                      or 'POPUPLIST' in cls or 'POPUPDATALIST' in cls or 'LOOKUPLIST' in cls)
            if not conocida:
                # Algunas versiones VCL crean una ventana auxiliar con una
                # clase propia. Nunca aceptar un diálogo ni sólo la posición.
                if not cls.startswith('T'):continue
                try: estilo=self.wg.GetWindowLong(lista,-16)  # GWL_STYLE
                except Exception:continue
                if (not (estilo & 0x80000000) or (estilo & 0x00C00000)==0x00C00000
                        or not ('LIST' in cls or (estilo & 0x00200000))
                        or abs(z.left-r.left)>4 or abs(z.right-r.right)>4
                        or min(abs(z.top-r.bottom),abs(z.bottom-r.top))>4
                        or not 2*r.height<=z.height<=20*r.height):
                    continue
                if not all(self.bot._is_descendant_or_same(lista,self.wg.WindowFromPoint(
                        (z.left+z.width//4,y))) for y in (z.top+5,z.bottom-5)):
                    continue
            if not self.wg.IsWindowEnabled(lista): continue
            punto=(z.left+min(z.width//2,r.width//2),z.top+z.height//2)
            under=self.wg.WindowFromPoint(punto)
            if under==lista or self.bot._is_descendant_or_same(lista,under):
                validos.append(lista)
        if len(validos)>1:
            raise AltaClienteError('Hay más de una lista fiscal visible. No se confirma una opción.')
        return validos[0] if validos else None

    def _ventanas_cerca_regimen(self,main,h):
        """Metadatos de ventanas cercanas, incluso cuando no son listas reconocidas."""
        try:
            r=self.bot._rect(h);rows=[];hs=set(self.bot._enum())
            for dy in (4,10,20):
                for y in (r.bottom+dy,r.top-dy):
                    popup=self.wg.WindowFromPoint((r.left+r.width//2,y))
                    if popup:hs.add(popup)
            for ventana in hs:
                if not self.bot._window_exists_visible(ventana) or not self.bot._same_polaris_process(main,ventana):continue
                z=self.bot._rect(ventana)
                if z.right<r.left or z.left>r.right or z.top>r.bottom+600 or z.bottom<r.top-600:continue
                rows.append({'clase':self.bot._class_name(ventana),'habilitado':bool(self.wg.IsWindowEnabled(ventana)),
                             'rect_relativo_combo':[z.left-r.left,z.top-r.top,z.right-r.left,z.bottom-r.top]})
            return rows
        except Exception:return []

    def _diagnosticar_popup_regimen(self,main,form,h,intentos):
        """Clases y geometría únicamente, incluso ventanas popup fuera del MDI."""
        try:
            r=self.bot._rect(h)
            data={'selector':self.bot._class_name(h),'tamano':[r.width,r.height],
                  'intentos':intentos,'ventanas':self._ventanas_cerca_regimen(main,h),
                  'nota':'Sin textos de controles ni datos fiscales.'}
            path=Path(self.bot.base)/'logs'/'diagnostico_regimen_popup.json'
            path.parent.mkdir(parents=True,exist_ok=True)
            temp=path.with_suffix('.json.tmp');temp.write_text(json.dumps(data,indent=2,ensure_ascii=False),encoding='utf-8');temp.replace(path)
            self.bot.log('ALTA: diagnóstico de apertura en logs/diagnostico_regimen_popup.json (sin datos fiscales).')
        except Exception:pass

    def _abrir_lista_regimen(self,main,form,h):
        self._verificar_foco_regimen(main,form,h)
        lista=self._lista_regimen(main,form,h)
        if lista:return lista
        intentos=[]
        # Nunca hacer un segundo clic en la flecha. Volvería a cerrar el
        # catálogo que acaba de abrir el clic en el cuerpo del control.
        for accion in ('f4','alt+down'):
            self._verificar_foco_regimen(main,form,h)
            lista=self._lista_regimen(main,form,h)
            if lista:return lista
            if accion=='alt+down':
                pmod.pyautogui.hotkey('alt','down')
            else:pmod.pyautogui.press(accion)
            for _ in range(5):
                time.sleep(.15)
                self._verificar_foco_regimen(main,form,h)
                lista=self._lista_regimen(main,form,h)
                if lista:return lista
            intentos.append({'accion':accion,'ventanas':self._ventanas_cerca_regimen(main,h)})
        self._diagnosticar_popup_regimen(main,form,h,intentos)
        raise AltaClienteError('No se confirmó una lista desplegada de Régimen Fiscal. No se pulsa Enter. Revisa logs/diagnostico_regimen_popup.json.')

    def _seleccionar_regimen_cerrado(self,main,form,h,objetivo):
        """Primero intentar las teclas directas del combo sin abrirlo a ciegas.

        Home/End/Down solo cambian la selección; jamás se usa Enter aquí.
        Si VCL abre el popup, el flujo especializado confirmará la lista.
        """
        self._verificar_foco_regimen(main,form,h)
        if self._lista_regimen(main,form,h):return False
        vistos=set()
        for tecla in ('end','home',*('down' for _ in range(38))):
            self._verificar_foco_regimen(main,form,h)
            if self._lista_regimen(main,form,h):return False
            pmod.pyautogui.press(tecla);time.sleep(.2)
            self._verificar_foco_regimen(main,form,h)
            if self._lista_regimen(main,form,h):return False
            actual=normalizar_regimen(self._leer_regimen_cerrado(main,form,h))
            if self._coincide_regimen(actual,objetivo):return True
            if tecla=='home':vistos={actual}
            elif tecla=='down':
                if not actual or actual in vistos:return False
                vistos.add(actual)
        return False

    def _tecla_lista_regimen(self,main,form,h,lista,tecla):
        if tecla not in ('home','end','down','enter'):
            raise AltaClienteError('Tecla no admitida para lista fiscal.')
        self._verificar_foco_regimen(main,form,h)
        if self._lista_regimen(main,form,h)!=lista or not lista:
            raise AltaClienteError('La lista fiscal se cerró o cambió. No se envían teclas ni Enter.')
        pmod.pyautogui.press(tecla)
        time.sleep(.16)

    def _confirmar_lista_regimen(self,main,form,h,lista):
        # Enter confirma únicamente una opción de un popup identificado y
        # realmente abierto. Nunca se envía a un combo cerrado o al formulario.
        self._tecla_lista_regimen(main,form,h,lista,'enter')
        end=time.monotonic()+2
        while time.monotonic()<end:
            self._verificar_foco_regimen(main,form,h)
            if self._lista_regimen(main,form,h) is None:
                time.sleep(.18)
                return normalizar_regimen(self._leer_regimen_cerrado(main,form,h))
            time.sleep(.12)
        raise AltaClienteError('Polaris no cerró la lista fiscal al confirmar. No se pulsa Aceptar.')

    @staticmethod
    def _coincide_regimen(actual,objetivo):
        if actual==objetivo and objetivo:return True
        from .regimen_fiscal import REGIMENES
        return (actual[:3] in REGIMENES and actual[3:]==objetivo
                and normalizar_regimen(texto_regimen(actual[:3]))==objetivo)

    def _regimen_por_teclado(self,main,form,h,objetivo):
        """VCL conserva el texto ANTERIOR mientras se navega el desplegable.

        Confirmar una opción del combo no guarda el cliente. Si no podemos
        leer el catálogo nativo, se prueban opciones acotadas y se lee el
        valor real DESPUÉS de cerrar cada lista. Sólo el exacto permite seguir
        al correo; no hay índices preasignados ni un clic en Aceptar aquí.
        """
        # Ya lo enfocó seleccionar_regimen. No dar otro clic en el cuerpo:
        # en VCL ese clic puede abrir/cerrar la lista y cambiar el resaltado.
        self._verificar_foco_regimen(main,form,h)
        lista=self._abrir_lista_regimen(main,form,h)
        self._seleccionar_lista_abierta(main,form,h,lista,objetivo)

    def _seleccionar_lista_abierta(self,main,form,h,lista,objetivo):
        # Conservar el mismo HWND hasta confirmar. Si se cierra antes
        # de tiempo, _tecla_lista_regimen impide enviar Enter al formulario.
        try:
            from .factura_captura import LecturaCombo
            items=LecturaCombo().opciones(h)
            indices=[i for i,v in enumerate(items) if self._coincide_regimen(normalizar_regimen(v),objetivo)]
        except Exception:
            indices=[]
        if len(indices)==1 and indices[0]<40:
            self._tecla_lista_regimen(main,form,h,lista,'home')
            for _ in range(indices[0]):
                self._tecla_lista_regimen(main,form,h,lista,'down')
            actual=self._confirmar_lista_regimen(main,form,h,lista)
            if self._coincide_regimen(actual,objetivo): return
            lista=self._abrir_lista_regimen(main,form,h)
        # El último elemento del catálogo puede elegirse rápido con End; el
        # texto confirmado se compara siempre (no se presupone qué régimen es).
        self._tecla_lista_regimen(main,form,h,lista,'end')
        actual=self._confirmar_lista_regimen(main,form,h,lista)
        if self._coincide_regimen(actual,objetivo): return
        vistos=set()
        for i in range(40):
            lista=self._abrir_lista_regimen(main,form,h)
            self._tecla_lista_regimen(main,form,h,lista,'home' if i==0 else 'down')
            actual=self._confirmar_lista_regimen(main,form,h,lista)
            if self._coincide_regimen(actual,objetivo): return
            if not actual or actual in vistos:
                # Algunos controles VCL reabren siempre desde el inicio.
                # Reproducir la navegación desde Home para comprobar el elemento.
                if i==0: break
                lista=self._abrir_lista_regimen(main,form,h)
                self._tecla_lista_regimen(main,form,h,lista,'home')
                for _ in range(i):
                    self._tecla_lista_regimen(main,form,h,lista,'down')
                actual=self._confirmar_lista_regimen(main,form,h,lista)
                if self._coincide_regimen(actual,objetivo): return
                if not actual or actual in vistos: break
            vistos.add(actual)
        raise AltaClienteError('No se encontró y confirmó el Régimen Fiscal solicitado después de cerrar la lista.')

    def verificar_regimen(self,main,form,clave):
        # En Browse Record el control puede estar deshabilitado, pero es
        # verificable en modo lectura después del guardado del cliente.
        h=self._regimen_control(main,form,para_captura=False)
        if self._lista_regimen(main,form,h):
            raise AltaClienteError('El Régimen Fiscal sigue desplegado: no se confirmó su selección.')
        actual=self._leer_regimen_cerrado(main,form,h)
        expected=normalizar_regimen(texto_regimen(clave))
        normal=normalizar_regimen(actual)
        if not self._coincide_regimen(normal,expected):
            raise AltaClienteError(
                'El Régimen Fiscal de Polaris no coincide con el seleccionado en la solicitud. '
                'No se pulsará Aceptar. Verifica el valor en la pantalla.')
        return True

    def seleccionar_regimen(self,main,form,clave):
        """Seleccionar un valor real del combo y confirmar su texto visible."""
        from .regimen_fiscal import REGIMENES
        if clave not in REGIMENES:
            raise AltaClienteError('Régimen fiscal no válido.')
        self.exigir_nuevo(main,form)
        h=self._regimen_control(main,form)
        objetivo=normalizar_regimen(texto_regimen(clave))
        actual=normalizar_regimen(self._regimen_actual(h))
        if self._coincide_regimen(actual,objetivo):
            return self.verificar_regimen(main,form,clave)
        lista=None
        try:
            lista=self._enfocar_regimen(main,form,h)
            if isinstance(lista,int) and lista:
                # No tocar la interfaz estándar mientras la lista está
                # abierta: algunos wrappers vuelven a activar el formulario.
                self._seleccionar_lista_abierta(main,form,h,lista,objetivo)
            else:
                self._seleccionar_combo_cerrado(main,form,h,objetivo)
            self.verificar_regimen(main,form,clave)
        except Exception as exc:
            self._diagnosticar_controles(form,'regimen')
            if 'diagnostico_regimen_popup.json' not in str(exc):
                self._diagnosticar_popup_regimen(main,form,h,[{'accion':'seleccionar','lista_detectada':bool(lista)}])
            raise AltaClienteError(
                'No se pudo seleccionar automáticamente el Régimen Fiscal '+clave+
                ' en Polaris. Revísalo manualmente; NO se guardó el alta. '+str(exc)) from exc
        # La salida del combo puede disparar una nueva validación en Polaris.
        correo,_,_=self._field(main,form,'correo')
        self._enfocar_campo(main,form,'correo',correo)
        time.sleep(.2)
        self.verificar_regimen(main,form,clave)
        self.exigir_nuevo(main,form)

    def _seleccionar_combo_cerrado(self,main,form,h,objetivo):
        try:
            w=pmod.Desktop(backend='win32').window(handle=h).wrapper_object()
            opciones=list(w.item_texts())
        except Exception:
            opciones=[]
        similares=[i for i in opciones if self._coincide_regimen(normalizar_regimen(i),objetivo)]
        if len(similares)==1:
            self._verificar_foco_regimen(main,form,h)
            try:w.select(similares[0])
            except Exception:
                self.bot.log('ALTA: el selector no admite selección nativa. Se comprobará el foco antes de navegar.')
            else:
                time.sleep(.2)
                return
        if not self._seleccionar_regimen_cerrado(main,form,h,objetivo):
            self._regimen_por_teclado(main,form,h,objetivo)

    def consultar_idcif(self,main,form):
        self._guard(main,form)
        x,y,_=self._point(form,self.LUPA)
        pmod.pyautogui.click(x,y);time.sleep(.35)

    def esperar_fiscales(self,main,form,sol):
        end=time.monotonic()+40
        previous=None;stable=0
        while time.monotonic()<end:
            vals=self.snapshot(main,form)
            if vals['rfc'].strip().upper()!=sol.rfc or vals['idcif'].strip()!=sol.idcif:
                raise AltaClienteError('Polaris cambió el RFC/idCIF al consultar. Revisa los datos; no se guarda.')
            if vals['nombre'].strip() and re.fullmatch(r'[0-9]{5}',vals['cp']):
                key=(vals['nombre'],vals['cp'])
                stable=stable+1 if previous==key else 1;previous=key
                if stable>=2: return vals
            time.sleep(.6)
        raise AltaClienteError('La lupa de idCIF no completó nombre y CP dentro del tiempo de espera. '
                               'Revisa RFC/idCIF y cualquier aviso de Polaris. No se presionó Aceptar.')

    def verificar_contexto(self,main,form,station,pid):
        if self.bot._pid(main)!=pid or not self.bot._station_is_active(main,station):
            raise AltaClienteError('Cambió el proceso o la estación de Polaris. No se acepta el alta.')
        self._guard(main,form)

    def validar_aceptar(self,main,form):
        # Espera limitada y sin clics. Un diálogo o un cambio de formulario
        # interrumpen la espera. No se reintenta el guardado.
        for _ in range(5):
            self._guard(main,form)
            h=self._find_button(form,'Aceptar')
            if h and self.wg.IsWindowEnabled(h):break
            time.sleep(.2)
        self._button(main,form,'Aceptar',self.ACEPTAR,critical=True)

    def cancelar_nuevo(self,main,form):
        # No responder diálogos ni enviar Escape al formulario. Sólo el
        # botón identificado por nombre y con la edición nueva comprobada.
        if self._form(main)!=form:return False
        self.exigir_nuevo(main,form)
        xy=self._button(main,form,'Cancelar',None,critical=True)
        pmod.pyautogui.click(*xy)
        for _ in range(8):
            time.sleep(.2)
            if not self.bot._window_exists_visible(form):
                return self.bot.pantalla_libre_para_nueva_solicitud() is True
            modo=self._mode_text(main,form)
            aceptar=self._find_button(form,'Aceptar')
            if ('BROWSERECORD' in modo or self._new_enabled(form)) and (
                    aceptar and not self.wg.IsWindowEnabled(aceptar)):
                return True
        return False

    def aceptar(self,main,form):
        xy=self._button(main,form,'Aceptar',self.ACEPTAR,critical=True)
        pmod.pyautogui.click(*xy)  # Único clic que solicita guardar el cliente; no timbra.
        time.sleep(.6)

    def verificar_guardado(self,main,form,sol):
        end=time.monotonic()+15
        while time.monotonic()<end:
            self._guard(main,form)
            vals=self.snapshot(main,form)
            mode=self._mode_text(main,form)
            ah=self._find_button(form,'Aceptar')
            if (vals['rfc'].strip().upper()==sol.rfc and vals['nombre'].strip()
                    and vals.get('numero') is not None
                    and vals['numero'].isdigit() and int(vals['numero'])>0
                    and 'BROWSERECORD' in mode and ah and not self.wg.IsWindowEnabled(ah)):
                if sol.codigo_postal:
                    from .coincidencia_fiscal import _razon
                    if (vals.get('cp','').strip()!=sol.codigo_postal or
                            _razon(vals.get('nombre',''))!=_razon(sol.razon_social)):
                        raise AltaClienteError('Se mostró un número de cliente, pero los datos manuales cambiaron después de guardar. Revisar sin reintentar.')
                    self.verificar_regimen(main,form,sol.regimen_fiscal)
                return vals['numero']
            time.sleep(.5)
        raise AltaClienteError('Se solicitó Aceptar, pero no se confirmó el número de cliente guardado. '
                               'Revisa Polaris antes de reintentar. El bot NO repetirá el clic.')
