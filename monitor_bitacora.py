"""Read-only internal folio history and minimized structured operational events."""
from __future__ import annotations
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from monitor_reportes import clasificar, estacion_segura

def folios(path, *, buscar="", grupo="todos", offset=0, limit=100):
    offset=max(0,int(offset));limit=min(200,max(1,int(limit)))
    # Query all historical real invoices including archived; no raw RFC, email,
    # fiscal address or original data is returned. Use JSON parsing in Python.
    rows=[]; count=0
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as c:
        c.row_factory=sqlite3.Row
        c.execute("PRAGMA query_only=ON")
        cols={r[1] for r in c.execute("PRAGMA table_info(trabajos)")}
        risk="riesgo_cfdi" if "riesgo_cfdi" in cols else "0 AS riesgo_cfdi"
        archived="archivado" if "archivado" in cols else "0 AS archivado"
        for r in c.execute("SELECT id,origen,estado,datos,motivo,creado,actualizado,"+risk+","+archived+
                           " FROM trabajos WHERE tipo='FACTURA' AND seguro=0 ORDER BY creado DESC,id"):
            try:d=json.loads(r["datos"])
            except (TypeError,ValueError):continue
            if not isinstance(d,dict):continue
            folio=str(d.get("ticket") or "")
            if not re.fullmatch(r"[0-9]{1,20}",folio):continue
            station=estacion_segura(d.get("estacion"))
            ref=str(r["id"])[:12].upper()
            group,label,reason=clasificar("FACTURA",r["estado"],False,r["motivo"],r["riesgo_cfdi"])
            if grupo!="todos" and grupo!=group:continue
            if buscar and buscar.casefold() not in (folio+" "+station+" "+ref+" "+label).casefold():continue
            count+=1
            if count<=offset or len(rows)>=limit:continue
            dev=d.get("dispositivo_origen")
            if r["origen"]!="Portal web" or dev not in ("telefono","computadora","tableta"):dev="no_identificado"
            date=str(d.get("fecha_ticket") or "")
            rows.append({"id_solicitud":str(r["id"]).lower() if re.fullmatch(r"[A-Fa-f0-9]{32}",str(r["id"])) else "", "referencia":ref,"folio":folio,"estacion":station,"estado":label,
                         "grupo":group,"motivo":reason,"dispositivo":dev,
                         "fecha_ticket":date if re.fullmatch(r"\d{4}-\d{2}-\d{2}",date) else "",
                         "creado":r["creado"],"actualizado":r["actualizado"],"archivado":bool(r["archivado"])})
    return {"total":count,"filas":rows,"offset":offset,"limite":limit}

def eventos(base,limit=250):
    from arybot.auditoria import etapa_segura
    path=Path(base)/"logs"/"auditoria_operativa.jsonl"
    out=[]
    for p in [path,*[path.with_name(path.name+"."+str(i)) for i in range(1,4)]]:
        try:
            with p.open("rb") as f:
                f.seek(0,2); f.seek(max(0,f.tell()-1024*1024))
                lines=f.read().splitlines()
            for line in reversed(lines):
                try:r=json.loads(line)
                except (ValueError,UnicodeError):continue
                if not isinstance(r,dict):continue
                # Only fixed schema, never serve raw diagnostic files.
                ref=str(r.get("referencia",""))
                out.append({"fecha":str(r.get("fecha",""))[:35],
                            "referencia":ref if re.fullmatch(r"[A-F0-9]{12}",ref) else "",
                            "etapa":etapa_segura(r.get("etapa")),
                            "estado":etapa_segura(r.get("estado")),
                            "motivo":etapa_segura(r.get("motivo")) if r.get("motivo") else "",
                            "error":etapa_segura(r.get("error")) if r.get("error") else "",
                            "detalle":etapa_segura(r.get("detalle")) if r.get("detalle") else "",
                            "datos":{k:v for k,v in (r.get("datos") or {}).items()
                                     if k in ("fecha_objetivo","fecha_observada","coincide","vacio","habilitado","foco","controles_revisados","http")
                                     and (type(v) in (bool,int) or isinstance(v,str) and re.fullmatch(r"\d{1,4}[-/]\d{1,2}[-/]\d{1,4}",v))}})
                if len(out)>=limit:return out
        except (OSError,TypeError,AttributeError):continue
    return out
