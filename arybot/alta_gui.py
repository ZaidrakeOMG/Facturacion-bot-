"""Pestaña independiente del flujo de facturación existente."""
from __future__ import annotations
import queue
import threading
import tkinter as tk
from tkinter import ttk,messagebox,filedialog
from pathlib import Path
import base64
from .constancia_fiscal import leer_constancia_pdf_base64
from .cliente_model import AltaCliente,AltaClienteError
from .regimen_fiscal import opciones_regimen
from .alta_clientes import AltaClientes
from .parser import STATIONS


class AltaClientesTab(ttk.Frame):
    def __init__(self,parent,app):
        super().__init__(parent,padding=10)
        self.app=app
        self.busy=False;self.holding=False;self._events=queue.Queue();self._frozen=[]
        self.service=app.alta_service
        self.job_id=None;self._last_state=None
        self.station=tk.StringVar(value=app.test_station.get())
        self.rfc=tk.StringVar();self.idcif=tk.StringVar();self.pdf_path=tk.StringVar();self.phone=tk.StringVar();self.email=tk.StringVar()
        self.regimen=tk.StringVar(value=''); self.modo_identidad=tk.StringVar(value='PDF');self.rfc_confirm=tk.StringVar();self.nombre_manual=tk.StringVar();self.cp_manual=tk.StringVar()
        self.reviewed=tk.BooleanVar(value=False)
        self.status=tk.StringVar(value='Listo: Clientes de Efectivo. La prueba no pulsa Aceptar.')
        self.nombre=tk.StringVar();self.cp=tk.StringVar();self.numero=tk.StringVar()
        self._build()
        self._trace=app.mode_var.trace_add('write',lambda *_:self._sync_buttons())
        self._review_trace=self.reviewed.trace_add('write',lambda *_:self._sync_buttons())
        self._closed=False
        self._poll=self.after(100,self._drain)
        self.bind('<Destroy>',self._on_destroy,add='+')

    @property
    def bloquea_otros_flujos(self): return self.busy or self.holding

    def _build(self):
        self.canvas=tk.Canvas(self,highlightthickness=0,borderwidth=0)
        scroll=ttk.Scrollbar(self,orient='vertical',command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        self.canvas.pack(side='left',fill='both',expand=True)
        body=ttk.Frame(self.canvas,padding=(0,0,12,12))
        body.columnconfigure(1,weight=1)
        self.body=body
        item=self.canvas.create_window((0,0),window=body,anchor='nw')
        body.bind('<Configure>',lambda _e:self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        def resize(event):
            self.canvas.itemconfigure(item,width=event.width)
            for child in body.winfo_children():
                if isinstance(child,ttk.Label) and int(float(child.cget('wraplength') or 0))>0:
                    child.configure(wraplength=max(350,event.width-32))
        self.canvas.bind('<Configure>',resize)
        self.canvas.bind('<MouseWheel>',lambda e:self.canvas.yview_scroll(int(-e.delta/120),'units'))
        self.canvas.bind('<Button-4>',lambda e:self.canvas.yview_scroll(-2,'units'))
        self.canvas.bind('<Button-5>',lambda e:self.canvas.yview_scroll(2,'units'))
        ttk.Label(body,text='Alta de cliente de efectivo',font=('Segoe UI',13,'bold')).grid(row=0,column=0,columnspan=3,sticky='w')
        ttk.Label(body,text='Clientes de Efectivo → Nuevo → RFC / idCIF → lupa → Teléfono 1 / Correo Electrónico → Aceptar.',
                  wraplength=880).grid(row=1,column=0,columnspan=3,sticky='w',pady=(4,12))
        ttk.Label(body,text='Estación de trabajo').grid(row=2,column=0,sticky='e',padx=8,pady=4)
        self.context=ttk.Combobox(body,textvariable=self.station,values=list(STATIONS),state='readonly',width=35)
        self.context.grid(row=2,column=1,sticky='w')
        ttk.Label(body,text='Contexto del sistema; no es un quinto dato fiscal.',foreground='#526173').grid(row=3,column=1,sticky='w')
        ttk.Label(body,text='Datos fiscales (teléfono opcional)',font=('Segoe UI',10,'bold')).grid(row=4,column=0,columnspan=3,sticky='w',pady=(12,4))
        self.entries=[]
        for i,(name,var) in enumerate((('Constancia fiscal PDF',self.pdf_path),('Teléfono (opcional)',self.phone),('Correo electrónico',self.email)),5):
            ttk.Label(body,text=name).grid(row=i,column=0,sticky='e',padx=8,pady=5)
            ent=ttk.Entry(body,textvariable=var,width=54)
            ent.grid(row=i,column=1,sticky='ew',padx=(0,20));self.entries.append(ent)
            if i==5:
                ttk.Button(body,text='Seleccionar PDF…',
                           command=lambda:self.pdf_path.set(
                               filedialog.askopenfilename(title='Constancia de Situación Fiscal del SAT',
                                                          filetypes=[('Archivos PDF','*.pdf')])
                               or self.pdf_path.get())).grid(row=i,column=2,sticky='w')
        ttk.Label(body,text='Régimen fiscal del SAT').grid(row=8,column=0,sticky='e',padx=8,pady=5)
        self.regimen_combo=ttk.Combobox(body,textvariable=self.regimen,values=[
            item['texto'] for item in opciones_regimen()],state='readonly',width=65)
        self.regimen_combo.grid(row=8,column=1,columnspan=2,sticky='ew',padx=(0,20))
        ttk.Label(body,text='Elige PDF para consultar RFC/idCIF en Polaris, o captura manual de RFC, nombre y código postal fiscal.',
                  wraplength=880,foreground='#526173').grid(row=9,column=0,columnspan=3,sticky='w',pady=(6,9))
        bar=ttk.Frame(body);bar.grid(row=10,column=0,columnspan=3,sticky='w')
        self.btn_prepare=ttk.Button(bar,text='Preparar alta (SIN ACEPTAR)',command=self.prepare)
        self.btn_prepare.pack(side='left',padx=(0,10))
        self.btn_accept=ttk.Button(bar,text='Aceptar alta en Polaris',command=self.accept,state='disabled')
        self.btn_accept.pack(side='left',padx=(0,10))
        self.btn_release=ttk.Button(bar,text='Liberar revisión',command=self.release,state='disabled')
        self.btn_release.pack(side='left')
        self.chk=ttk.Checkbutton(body,text='Revisión del operador: confirmé en Polaris que este RFC no está registrado.',
                                variable=self.reviewed)
        self.chk.grid(row=11,column=0,columnspan=3,sticky='w',pady=(10,2))
        ttk.Label(body,text='En modo real se registra automáticamente tras validar la captura. Esta revisión manual se conserva para altas preparadas sin guardar; no hay búsqueda completa del catálogo por RFC.',
                  wraplength=880,foreground='#8a4c10').grid(row=12,column=0,columnspan=3,sticky='w')
        box=ttk.LabelFrame(body,text='Resultado de la preparación',padding=8)
        box.grid(row=13,column=0,columnspan=3,sticky='ew',pady=(10,6));box.columnconfigure(1,weight=1)
        for r,(label,var) in enumerate((('Nombre / razón social',self.nombre),('Código postal',self.cp),('Número de cliente',self.numero))):
            ttk.Label(box,text=label).grid(row=r,column=0,sticky='e',padx=(0,8),pady=2)
            ttk.Entry(box,textvariable=var,state='readonly').grid(row=r,column=1,sticky='ew')
        ttk.Label(body,textvariable=self.status,wraplength=880,justify='left').grid(row=14,column=0,columnspan=3,sticky='w',pady=(6,4))
        ttk.Label(body,text='MODO SEGURO: solo prepara. Aceptar sí registra al cliente mediante Polaris; no genera una factura.\n'
                            'En modo real, Registrar cliente y las solicitudes de Gmail/portal completan Aceptar una sola vez. Los avisos o guardados inciertos requieren revisión.',
                  wraplength=880,foreground='#526173').grid(row=15,column=0,columnspan=3,sticky='w',pady=(2,0))
        manual_box=ttk.LabelFrame(body,text='Forma de proporcionar datos fiscales',padding=8)
        for child in body.winfo_children():
            info=child.grid_info()
            if info and int(info['row'])>=5: child.grid_configure(row=int(info['row'])+1)
        manual_box.grid(row=5,column=0,columnspan=3,sticky='ew',pady=(8,4))
        manual_box.columnconfigure(1,weight=1)
        self.modo_combo=ttk.Combobox(manual_box,textvariable=self.modo_identidad,
            values=['PDF','Captura manual'],state='readonly')
        self.modo_combo.grid(row=0,column=0,columnspan=2,sticky='ew')
        self.manual_entries=[]
        for row,(label,var) in enumerate((('RFC',self.rfc),('Confirma RFC',self.rfc_confirm),('Nombre o razón social',self.nombre_manual),('Código postal fiscal',self.cp_manual)),1):
            ttk.Label(manual_box,text=label).grid(row=row,column=0,sticky='e',padx=8,pady=4)
            entry=ttk.Entry(manual_box,textvariable=var)
            entry.grid(row=row,column=1,sticky='ew');self.manual_entries.append(entry)
        self.modo_combo.bind('<<ComboboxSelected>>',lambda _e:self._sync_buttons())
        self._sync_buttons()

    def _sol(self):
        # Alta ya preparada desde el portal/Gmail: conservar su identidad validada
        # en la cola sin exigir recuperar el PDF original, que NO se almacena.
        if self.holding and self.job_id:
            job=self.app.cola.store.get(self.job_id)
            if job and job['tipo']=='ALTA' and job['estado']=='PREPARADA_ALTA':
                d=job['datos']
                return AltaCliente.crear(d['estacion'],d['rfc'],d['idcif'],
                    d.get('telefono',''),d['correo'],
                    razon_social=d.get('razon_social',''),
                    calle_constancia=d.get('calle_constancia',''),
                    regimen_fiscal=d.get('regimen_fiscal',''),codigo_postal=d.get('codigo_postal',''))
        if self.modo_identidad.get()=='Captura manual':
            codigo=self.regimen.get().split(' — ',1)[0].strip()
            if not codigo:
                raise AltaClienteError('Selecciona el régimen fiscal del SAT.')
            if self.rfc.get().strip().upper()!=self.rfc_confirm.get().strip().upper():
                raise AltaClienteError('Los dos RFC deben coincidir.')
            return AltaCliente.crear(self.station.get(),self.rfc.get(),'',
                self.phone.get(), self.email.get(), regimen_fiscal=codigo,
                razon_social=self.nombre_manual.get(),codigo_postal=self.cp_manual.get())
        path=Path(self.pdf_path.get().strip())
        if not path.is_file():
            raise AltaClienteError('Adjunta la Constancia de Situación Fiscal original del SAT en PDF.')
        identidad=leer_constancia_pdf_base64(
            base64.b64encode(path.read_bytes()).decode('ascii'),alta=True)
        self.rfc.set(identidad.rfc);self.idcif.set(identidad.idcif)
        codigo=self.regimen.get().split(' — ',1)[0].strip()
        if not codigo:
            raise AltaClienteError('Selecciona el régimen fiscal según la constancia del SAT.')
        return AltaCliente.crear(self.station.get(),identidad.rfc,identidad.idcif,
            self.phone.get(),self.email.get(),razon_social=identidad.razon_social,
            calle_constancia=identidad.calle, regimen_fiscal=codigo)

    def _freeze(self):
        # Solo se bloquean los campos de ESTA solicitud, nunca la recepción Gmail.
        pass

    def _thaw(self):
        self._frozen=[]

    def _sync_buttons(self):
        on=bool(self.service)
        self.btn_prepare.configure(text='Preparar alta (SIN ACEPTAR)' if self.app.mode_var.get() else 'Registrar cliente',
                                   state='normal' if on and not self.busy and not self.holding else 'disabled')
        can_accept=(on and not self.busy and self.holding and self.service.pendiente is not None
                    and self.reviewed.get() and not self.app.mode_var.get())
        self.btn_accept.configure(state='normal' if can_accept else 'disabled')
        revisable=self.holding or self._last_state=='REVISION_REQUERIDA'
        self.btn_release.configure(state='normal' if revisable and not self.busy else 'disabled')
        for entry in self.entries: entry.configure(state='disabled' if self.busy or self.holding else 'normal')
        self.context.configure(state='disabled' if self.busy or self.holding else 'readonly')
        self.regimen_combo.configure(state='disabled' if self.busy or self.holding else 'readonly')
        self.modo_combo.configure(state='disabled' if self.busy or self.holding else 'readonly')
        self.entries[0].configure(state='disabled' if self.busy or self.holding or self.modo_identidad.get()!='PDF' else 'normal')
        for entry in self.manual_entries:
            entry.configure(state='normal' if not self.busy and not self.holding and self.modo_identidad.get()=='Captura manual' else 'disabled')
        self.chk.configure(state='disabled' if self.busy else 'normal')

    def _ready(self):
        if not self.service:
            messagebox.showerror('Polaris','El control de Polaris no está disponible.',parent=self);return False
        return True

    def _run(self,kind,func,sol=None):
        raise RuntimeError('La pantalla se opera únicamente a través de la cola compartida.')

    def prepare(self):
        if not self._ready() or self.busy or self.holding:return
        try:
            sol=self._sol()
            job,_=self.app.cola.encolar_alta(sol,safe=bool(self.app.mode_var.get()))
        except Exception as exc:
            self.status.set(str(exc));return
        self.job_id=job['id'];self._last_state=None
        self.reviewed.set(False);self.nombre.set('');self.cp.set('');self.numero.set('')
        self.status.set('ALTA EN COLA. Modo seguro: se preparará sin guardar.' if job['seguro'] else
                        'ALTA EN COLA. Se validarán los datos y se pulsará Aceptar una sola vez en modo real.')
        self.busy=True;self._sync_buttons()

    def accept(self):
        if not self._ready() or self.busy:return
        if self.app.mode_var.get():
            self.status.set('MODO SEGURO: no se pulsa Aceptar.');return
        if not self.reviewed.get():
            self.status.set('Primero confirme que revisó en Polaris que el RFC no está registrado.');return
        if self.app.cola.ocupada:return
        try:sol=self._sol()
        except Exception as exc:self.status.set(str(exc));return
        if not messagebox.askyesno('Registrar cliente REAL',
            f'Se pulsará Aceptar UNA VEZ en Clientes de Efectivo.\n\nEstación: {sol.estacion}\nRFC: {sol.rfc}\n'
            f'Nombre: {self.nombre.get()}\n\nEsto guarda un cliente mediante Polaris; no factura. ¿Autorizas?',
            parent=self,default='no'):return
        try:
            self.app.cola.aceptar_alta(self.job_id,autorizado=True,inexistencia_revisada=True)
            self.busy=True;self.status.set('Aceptar autorizado para esta alta, una sola vez.');self._sync_buttons()
        except Exception as exc:self.status.set(str(exc))

    def release(self):
        if self.busy or self.app.cola.ocupada:return
        if not messagebox.askyesno('Liberar revisión',
            'Resuelve MANUALMENTE el formulario o aviso pendiente en Polaris antes de continuar. '
            'Este botón no guarda, no cancela ni cierra ventanas. ¿Ya lo revisaste?',parent=self,default='no'):return
        try:self.app.cola.liberar_revision(self.job_id,confirmado=True)
        except Exception as exc:self.status.set(str(exc));return
        self.holding=False;self.busy=False;self._last_state=None;self.reviewed.set(False);self._sync_buttons()
        self.status.set('Revisión liberada. Inicia/continúa la cola cuando Polaris esté listo.')

    def _estado_solicitud(self,state):
        self.busy=state in {'EN_COLA','EJECUTANDO','ACEPTAR_ALTA'}
        # Una incidencia queda en el historial. Sólo una preparación que aún
        # admite Aceptar reserva los campos. La cola controla el acceso a Polaris.
        self.holding=state=='PREPARADA_ALTA'

    def _drain(self):
        if self.job_id:
            try:
                job=self.app.cola.store.get(self.job_id)
                if job:
                    state=job['estado']
                    self._estado_solicitud(state)
                    if state!=self._last_state:
                        self._last_state=state;self.status.set(state+': '+job['motivo'])
                        data=job['resultado']
                        if state=='PREPARADA_ALTA':
                            self.nombre.set(data.get('nombre',''));self.cp.set(data.get('codigo_postal',''))
                            self.numero.set('Alta NO guardada')
                        elif state=='ALTA_CONFIRMADA':
                            self.nombre.set(data.get('nombre',''));self.cp.set(data.get('codigo_postal',''))
                            self.numero.set(data.get('numero_cliente',''));self.reviewed.set(False)
                        self._sync_buttons()
            except Exception:pass
        if not self._closed and self.winfo_exists():self._poll=self.after(300,self._drain)

    def load_job(self,job):
        if job['tipo']!='ALTA':return
        self.job_id=job['id'];self._last_state=None
        d=job['datos'];self.station.set(d.get('estacion',''));self.rfc.set(d.get('rfc',''))
        self.idcif.set(d.get('idcif',''));self.modo_identidad.set('Captura manual' if d.get('codigo_postal') else 'PDF');self.rfc_confirm.set(d.get('rfc',''));self.nombre_manual.set(d.get('razon_social',''));self.cp_manual.set(d.get('codigo_postal',''));self.pdf_path.set('');self.phone.set(d.get('telefono',''));self.email.set(d.get('correo',''))
        codigo=d.get('regimen_fiscal','')
        opciones=[v for v in self.regimen_combo['values'] if str(v).startswith(codigo+' — ')] if codigo else []
        self.regimen.set(opciones[0] if opciones else '')
        self.reviewed.set(False);self.nombre.set('');self.cp.set('');self.numero.set('')
        self._estado_solicitud(job['estado'])
        self._sync_buttons()

    def _on_destroy(self,event):
        if event.widget is not self:return
        self._closed=True
        try:self.after_cancel(self._poll)
        except tk.TclError:pass
        try:self.app.mode_var.trace_remove('write',self._trace)
        except tk.TclError:pass
        try:self.reviewed.trace_remove('write',self._review_trace)
        except tk.TclError:pass
