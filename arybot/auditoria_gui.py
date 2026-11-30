"""Local searchable operation log and folio history. No actions on Polaris."""
import tkinter as tk
from tkinter import ttk
from datetime import datetime
from pathlib import Path

class AuditoriaTab(ttk.Frame):
    def __init__(self,parent,app):
        super().__init__(parent,padding=10)
        self.app=app
        self.query=tk.StringVar()
        self.kind=tk.StringVar(value="Todos")
        self.page=0
        self.status=tk.StringVar()
        ttk.Label(self,text="Bitácora operativa",font=("Segoe UI",19,"bold")).pack(anchor="w")
        ttk.Label(self,text="Historial de solo lectura · folios archivados incluidos · no confirma UUID SAT").pack(anchor="w")
        bar=ttk.Frame(self);bar.pack(fill="x",pady=8)
        ttk.Entry(bar,textvariable=self.query,width=35).pack(side="left",padx=5)
        ttk.Button(bar,text="Buscar / actualizar",command=self.reset).pack(side="left")
        ttk.Button(bar,text="Anterior",command=lambda:self.move(-1)).pack(side="left",padx=5)
        ttk.Button(bar,text="Siguiente",command=lambda:self.move(1)).pack(side="left")
        self.tabs=ttk.Notebook(self);self.tabs.pack(fill="both",expand=True)
        self.logs=self.table("Eventos",("Fecha","Referencia","Etapa","Estado","Motivo","Excepción","Datos"),(150,100,220,90,210,130,230))
        self.folios=self.table("Historial de folios",("Folio","Estación","Fecha ticket","Estado","Dispositivo","Referencia","Motivo","Archivado"),(110,80,90,155,110,100,215,75))
        ttk.Label(self,textvariable=self.status).pack(anchor="w",pady=6)
        self.after(100,self.refresh)
        self.after(5000,self.tick)
    def table(self,title,cols,widths):
        box=ttk.Frame(self.tabs);self.tabs.add(box,text=title)
        tree=ttk.Treeview(box,columns=cols,show="headings")
        sy=ttk.Scrollbar(box,orient="vertical",command=tree.yview)
        sx=ttk.Scrollbar(box,orient="horizontal",command=tree.xview)
        tree.configure(yscrollcommand=sy.set,xscrollcommand=sx.set)
        tree.grid(row=0,column=0,sticky="nsew");sy.grid(row=0,column=1,sticky="ns");sx.grid(row=1,column=0,sticky="ew")
        box.rowconfigure(0,weight=1);box.columnconfigure(0,weight=1)
        for k,w in zip(cols,widths):tree.heading(k,text=k);tree.column(k,width=w)
        return tree
    def reset(self):self.page=0;self.refresh()
    def move(self,n):self.page=max(0,self.page+n);self.refresh()
    def refresh(self):
        from monitor_bitacora import eventos,folios
        import json
        try:
            base=self.app.cola.store.path.parent.parent
            q=self.query.get().strip()
            data=folios(self.app.cola.store.path,buscar=q,offset=self.page*100)
            ev=[e for e in eventos(base,limit=500) if not q or q.casefold() in json.dumps(e,ensure_ascii=False).casefold()]
            for tree,rows in ((self.logs,[(e["fecha"],e["referencia"],e["etapa"],e["estado"],e.get("detalle") or e["motivo"],e["error"],str(e["datos"])) for e in ev]),
                              (self.folios,[(r["folio"],r["estacion"],r["fecha_ticket"],r["estado"],r["dispositivo"],r["referencia"],r["motivo"],"Sí" if r["archivado"] else "No") for r in data["filas"]])):
                tree.delete(*tree.get_children())
                for row in rows:tree.insert("","end",values=row)
            self.status.set(f"{data['total']} folios · página {self.page+1} · {len(ev)} eventos recientes")
        except Exception:self.status.set("No se pudo consultar la bitácora; reintenta.")
    def tick(self):
        if self.app.nb.select()==str(self):self.refresh()
        self.after(5000,self.tick)
