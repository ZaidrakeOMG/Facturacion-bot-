/* ARY | Centro de Control - visualizacion segura, sin dependencias ni operaciones fiscales */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const q = s => document.querySelectorAll(s);
  const ns = "http://www.w3.org/2000/svg";
  const statusGlyphs = {"si":["M8 12l3 3 5-6","M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18"],"no":["M9 9l6 6m0-6-6 6","M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18"],"pendiente":["M12 7v5l3 2","M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18"],"revision":["M12 3 3 20h18L12 3Z","M12 9v4m0 3h.01"],"prueba":["M9 3h6m-5 0v7l-6 9a1 1 0 0 0 1 2h14a1 1 0 0 0 1-2l-6-9V3M8 15h8"],"fuel":["M4 21V5a2 2 0 0 1 2-2h7a2 2 0 0 1 2 2v16M2 21h15M4 12h11m0 3h2a2 2 0 0 1 2 2v1a1 1 0 0 0 2 0V9l-3-3"]};
  function localIcon(kind){
    const icon=document.createElementNS(ns,"svg");
    for(const [k,v] of Object.entries({class:"ui-icon",viewBox:"0 0 24 24",fill:"none",stroke:"currentColor","stroke-width":"1.7","stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":"true",focusable:"false"}))icon.setAttribute(k,v);
    for(const d of statusGlyphs[kind] || statusGlyphs.revision){
      const p=document.createElementNS(ns,"path");p.setAttribute("d",d);icon.appendChild(p);
    }
    return icon;
  }
  function decorateBadge(badge){
    const kind=["si","no","pendiente","revision","prueba"].find(k=>badge.classList.contains(k))||"revision";
    badge.prepend(localIcon(kind));badge.classList.add("has-icon");
  }

  const fmt = n => (Number(n) || 0).toLocaleString("es-MX");
  const numero = n => Math.max(0, Number(n) || 0);
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const state = { data: null, busy: false, filter: "todos", search: "", charts: "", currentView: "resumen" };
  const titleByView = {
    resumen: ["Dashboard", "Panel de resultados.", "Una lectura clara de las solicitudes que atiende ARY Facturación Bot."],
    solicitudes: ["Solicitudes", "Historial de solicitudes.", "Consulta el estado de cada trámite sin exponer los datos fiscales del cliente."],
    incidencias: ["Incidencias", "Análisis de motivos.", "Identifica por qué no se completaron trámites y cuáles requieren revisión."],
    operacion: ["Cola y sistema", "Operación en tiempo real.", "Cola, avisos y actividad persistida en la VM, sin controlar Polaris."],
    folios: ["Bitácora de folios", "Historial de tickets.", "Trazabilidad de cada intento de facturación."],
    logs: ["Logs técnicos", "Diagnóstico operativo.", "Identifica la etapa, el evento y la referencia de cada solicitud."]
  };

  function fecha(epoch, full=false) {
    const n = Number(epoch);
    if (!n || !Number.isFinite(n)) return "—";
    return new Date(n * 1000).toLocaleString("es-MX", {
      day: "2-digit", month: "short", year: full ? "numeric" : undefined,
      hour: "2-digit", minute: "2-digit", hour12: false
    });
  }
  function set(id, text) {
    const el = $(id);
    if (el) el.textContent = String(text ?? "—");
  }
  function error(text) {
    $("alerta").hidden = !text;
    $("alerta").textContent = text || "";
  }
  function animateNumber(id, target) {
    const el = $(id);
    if (!el) return;
    target = Math.max(0, Number(target) || 0);
    const prior = Number(el.dataset.current);
    if (Number.isFinite(prior) && prior === target) return;
    el.dataset.current = String(target);
    const start = Number.isFinite(prior) ? prior : 0;
    if (reducedMotion || Math.abs(target - start) > 10000) {
      el.textContent = fmt(target);
      return;
    }
    const started = performance.now();
    const duration = 700;
    const tick = now => {
      if (Number(el.dataset.current) !== target) return;
      const p = Math.min(1, (now - started) / duration);
      const ease = 1 - Math.pow(1 - p, 3);
      el.textContent = fmt(Math.round(start + (target - start) * ease));
      if (p < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }
  function openView(name) {
    if (!titleByView[name]) return;
    state.currentView = name;
    for (const section of q(".view")) {
      const active = section.id === "vista-" + name;
      section.hidden = !active;
      section.classList.toggle("active", active);
    }
    for (const button of q(".nav-link[data-view]")) {
      const active = button.dataset.view === name;
      button.classList.toggle("active", active);
      if (active) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
    const [crumb, title, sub] = titleByView[name];
    set("breadcrumb", crumb);
    const parts = title.endsWith(".") ? title.slice(0, -1).split(" ") : title.split(" ");
    const end = parts.pop();
    const h = $("vista-titulo");
    h.replaceChildren(document.createTextNode(parts.join(" ") + " "));
    const em = document.createElement("em");
    em.textContent = end + ".";
    h.appendChild(em);
    set("vista-subtitulo", sub);
    $("shell").classList.remove("menu-open");
    $("btn-menu").setAttribute("aria-expanded", "false");
    if (state.data && name === "solicitudes") renderTable();
    if(name==="folios") loadFolios();
    if(name==="logs") loadLogs();
    if(name==="incidencias") loadIncidents();
    window.scrollTo({top: 0, behavior: reducedMotion ? "auto" : "smooth"});
  }
  for (const button of q("[data-view]")) button.addEventListener("click", () => openView(button.dataset.view));
  for (const button of q("[data-goto]")) button.addEventListener("click", () => openView(button.dataset.goto));
  $("btn-collapse").addEventListener("click", () => {
    const compact = $("shell").classList.toggle("compact");
    $("btn-collapse").setAttribute("aria-label", compact ? "Expandir menú" : "Contraer menú");
    $("btn-collapse").title = compact ? "Expandir menú" : "Contraer menú";
  });
  $("btn-menu").addEventListener("click", () => {
    const open = $("shell").classList.toggle("menu-open");
    $("btn-menu").setAttribute("aria-expanded", String(open));
  });
  $("backdrop").addEventListener("click", () => {
    $("shell").classList.remove("menu-open");
    $("btn-menu").setAttribute("aria-expanded", "false");
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") {
      $("shell").classList.remove("menu-open");
      $("btn-menu").setAttribute("aria-expanded", "false");
    }
  });

  function drawDonut(stats) {
    const ids=[["si","donut-si","Con factura"],["no","donut-no","No completadas"],["pendiente","donut-pend","Pendientes"],["revision","donut-revision","Sin confirmar"]];
    const total=ids.reduce((s,[key])=>s+numero(stats[key]),0);
    const rate=total?numero(stats.si)/total*100:0;
    set("outcome-percent",total?rate.toLocaleString("es-MX",{maximumFractionDigits:1})+"%":"—");
    set("outcome-caption",total?fmt(stats.si)+" de "+fmt(total)+" solicitudes":"Todavía no hay solicitudes");
    set("donut-total",fmt(total));
    set("legend-si",fmt(stats.si));set("legend-no",fmt(stats.no));set("legend-pend",fmt(stats.pendiente));set("legend-revision",fmt(stats.revision));
    for(const [key,id,label] of ids){
      const el=$(id);const percent=total?numero(stats[key])/total*100:0;
      el.style.width=percent+"%";el.title=label+": "+fmt(stats[key]);
    }
    $("donut-access").setAttribute("aria-label",ids.map(([key,,label])=>label+": "+fmt(stats[key])).join(", "));
  }

  function svgElement(name, attrs={}, contents="") {
    const el = document.createElementNS(ns, name);
    for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, String(value));
    if (contents) el.textContent = String(contents);
    return el;
  }
  function drawTrend(days) {
    const svg=$("grafica-tendencia");svg.replaceChildren();
    const data=Array.isArray(days)?days.slice(-7):[];
    if(!data.length){svg.appendChild(svgElement("text",{x:310,y:95,"text-anchor":"middle",class:"chart-empty"},"Sin datos en este periodo"));return;}
    const top=17,bottom=161,left=40,right=610;
    const largest=Math.max(1,...data.map(d=>Math.max(numero(d.si),numero(d.no))));
    const step=Math.max(1,Math.ceil(largest/4)),max=step*Math.min(4,Math.ceil(largest/step));
    for(let value=0;value<=max;value+=step){
      const y=bottom-(bottom-top)*value/max;
      svg.appendChild(svgElement("line",{x1:left,x2:right,y1:y,y2:y,class:"chart-grid"}));
      svg.appendChild(svgElement("text",{x:left-8,y:y+4,"text-anchor":"end",class:"chart-tick"},fmt(value)));
    }
    const group=(right-left)/data.length,width=Math.min(23,group*.25);
    for(const [i,d] of data.entries()){
      const center=left+group*(i+.5),raw=String(d.fecha||"");
      const label=/^\d{4}-\d{2}-\d{2}$/.test(raw)?raw.slice(8)+"/"+raw.slice(5,7):"—";
      const g=svgElement("g",{class:"daily-group",tabindex:"0",role:"img","aria-label":label+": "+fmt(d.si)+" con factura, "+fmt(d.no)+" no completadas"});
      g.appendChild(svgElement("title",{},label+" · "+fmt(d.si)+" con factura · "+fmt(d.no)+" no completadas"));
      g.appendChild(svgElement("rect",{x:center-group*.47,y:top-4,width:group*.94,height:bottom-top+8,rx:7,class:"daily-hover"}));
      for(const [key,offset,cls] of [["si",-width-2,"yes"],["no",2,"no"]]){
        const count=numero(d[key]),height=count/max*(bottom-top),x=center+offset;
        if(count>0){
          g.appendChild(svgElement("rect",{x,y:bottom-height,width,height,rx:Math.min(4,height/2),class:"daily-bar "+cls}));
          g.appendChild(svgElement("text",{x:x+width/2,y:bottom-height-5,"text-anchor":"middle",class:"daily-value "+cls},fmt(count)));
        }else{
          g.appendChild(svgElement("line",{x1:x,x2:x+width,y1:bottom,y2:bottom,class:"daily-zero "+cls}));
        }
      }
      svg.appendChild(g);
      svg.appendChild(svgElement("text",{x:center,y:185,"text-anchor":"middle",class:"chart-tick"},label));
    }
    svg.setAttribute("aria-label","Resultados diarios. "+data.map(d=>d.fecha+": "+numero(d.si)+" con factura, "+numero(d.no)+" no completadas.").join(" "));
  }

  function drawReasons(target, reasons, type) {
    const root=$(target);
    root.replaceChildren();
    const rows=Array.isArray(reasons)?reasons:[];
    if (!rows.length) {
      const empty=document.createElement("div");empty.className="empty";
      empty.textContent=type==="review"?"Sin solicitudes que requieran revisión en este periodo.":"No se registran facturas no completadas en este periodo.";
      root.appendChild(empty);return;
    }
    const biggest=Math.max(1,...rows.map(row=>numero(row.cantidad)));
    for(const row of rows) {
      const wrap=document.createElement("div");wrap.className="bar-item";
      const head=document.createElement("div");head.className="bar-head";
      const title=document.createElement("span");title.textContent=String(row.motivo||"Sin categoría");
      const count=document.createElement("strong");count.textContent=fmt(row.cantidad);
      head.append(title,count);
      const track=document.createElement("div");track.className="bar-track";
      const fill=document.createElement("div");fill.className="bar-fill"+(type==="review"?" review":"");
      track.appendChild(fill);wrap.append(head,track);root.appendChild(wrap);
      requestAnimationFrame(()=>{fill.style.width=(numero(row.cantidad)/biggest*100).toFixed(2)+"%";});
    }
  }
  function drawStations(stations) {
    const root=$("grafica-estaciones");root.replaceChildren();
    const rows=Array.isArray(stations)?stations.slice(0,8):[];
    if(!rows.length){
      const empty=document.createElement("div");empty.className="empty";
      empty.textContent="Todavía no hay resultados reales de facturación por estación.";
      root.appendChild(empty);return;
    }
    const total = s => numero(s.si)+numero(s.no)+numero(s.pendiente)+numero(s.revision);
    const highest=Math.max(1,...rows.map(total));
    for(const item of rows){
      const wrap=document.createElement("div");wrap.className="station-line";
      const name=document.createElement("span");name.className="station-label";const stationText=document.createElement("span");stationText.textContent=item.nombre;name.append(localIcon("fuel"),stationText);
      name.title=item.nombre;
      const track=document.createElement("div");track.className="station-track";
      for(const [key,cls] of [["si","yes"],["no","no"],["pendiente","pending"],["revision","review"]]){
        const segment=document.createElement("div");segment.className="station-segment "+cls;
        segment.title=key+": "+fmt(item[key]);
        track.appendChild(segment);
        requestAnimationFrame(()=>{segment.style.width=(numero(item[key])/highest*100).toFixed(2)+"%";});
      }
      const n=document.createElement("span");n.className="station-total";n.textContent=fmt(total(item));
      const detail=document.createElement("span");detail.className="station-breakdown";detail.textContent=fmt(item.si)+" con factura · "+fmt(item.no)+" no · "+fmt(item.pendiente)+" pendientes · "+fmt(item.revision)+" revisión";wrap.append(name,track,n,detail);root.appendChild(wrap);
    }
    const legend=document.createElement("div");legend.className="station-legend";
    for(const [cls,label] of [["green","Con factura"],["red","No"],["yellow","Pendiente"],["lilac","Revisión"]]){
      const item=document.createElement("span"),dot=document.createElement("i");
      dot.className="legend-dot "+cls;item.append(dot,document.createTextNode(label));legend.appendChild(item);
    }
    root.appendChild(legend);
  }

  function cell(tr,val,cls=""){
    const td=document.createElement("td");
    if(cls) td.className=cls;
    td.textContent=String(val ?? "—");
    tr.appendChild(td);return td;
  }
  function tableMatches(row){
    const f=$("filtro-resultado").value;
    const grupo=String(row.grupo||"");
    if(f!=="todos" && (f==="alta"?!grupo.startsWith("alta"):f!==grupo)) return false;
    const search=state.search.trim().toLocaleLowerCase("es-MX");
    if(!search)return true;
    return [row.id,row.estacion,row.tipo,row.motivo,row.estado,row.resultado]
      .some(s=>String(s||"").toLocaleLowerCase("es-MX").includes(search));
  }
  function renderTable() {
    const body=$("filas");body.replaceChildren();
    const r=state.data?.reporte;
    const all=Array.isArray(r?.trabajos)?r.trabajos:[];
    const rows=all.filter(tableMatches);
    set("total-tabla",fmt(rows.length)+" visibles");
    if(!rows.length){
      const tr=document.createElement("tr");const td=cell(tr,"No hay solicitudes con estos filtros.","empty");
      td.colSpan=7;body.appendChild(tr);
    }
    for(const row of rows){
      const tr=document.createElement("tr");
      cell(tr,row.id);cell(tr,row.estacion);
      cell(tr,row.tipo==="FACTURA"?"Factura":row.tipo==="ALTA"?"Alta":row.tipo||"Otro");
      cell(tr,row.modo);
      const td=cell(tr,"");
      const badge=document.createElement("span");badge.className="badge "+(
        ["si","no","pendiente","revision","prueba"].includes(row.grupo)?row.grupo:
          row.grupo?.startsWith("alta_si")?"si":row.grupo?.startsWith("alta_no")?"no":
          row.grupo?.startsWith("alta_pendiente")?"pendiente":"revision");
      badge.textContent=row.resultado;decorateBadge(badge);td.appendChild(badge);
      cell(tr,row.motivo==="—"?"Sin incidencia registrada":row.motivo);
      cell(tr,fecha(row.actualizado,true));
      body.appendChild(tr);
    }
    const total=numero(r?.total_registros);
    set("tabla-nota",
      "De "+fmt(total)+" registros en el periodo; se muestran hasta 150."+
      " Los archivados quedan fuera de este monitor.");
  }
  $("busqueda").addEventListener("input",event=>{
    state.search=event.target.value; if(state.data)renderTable();
  });
  $("filtro-resultado").addEventListener("change",()=>{if(state.data)renderTable();});

  // Los cambios de dispositivo se visualizan sin recargar la página.
  let deviceMode = "si";
  function renderDevices() {
    const report=state.data?.reporte||{};
    const devices=report.dispositivos||{};
    const categories=[
      ["telefono","phone"],["computadora","computer"],
      ["tableta","tablet"],["no_identificado","unknown"]
    ];
    const value=key=>numero(devices[key]?.[deviceMode]);
    const total=categories.reduce((n,[key])=>n+value(key),0);
    const known=total-value("no_identificado");
    const label=deviceMode==="si"?"Con factura":"Todas las solicitudes";
    set("device-scope",deviceMode==="si"?"Distribución de facturas con resultado positivo":"Todas las solicitudes reales recibidas");
    animateNumber("device-total",total);
    animateNumber("device-phone",value("telefono"));
    animateNumber("device-computer",value("computadora"));
    set("device-phone-label",label);
    set("device-computer-label",label);
    for(const [key,id] of categories){
      const count=value(key);
      const percentage=total?count/total*100:0;
      set("device-bar-"+id,fmt(count)+" · "+percentage.toFixed(1)+"%");
      const bar=$("device-fill-"+id);
      const next=percentage.toFixed(2)+"%";
      if(bar.dataset.target!==next){
        bar.dataset.target=next;
        requestAnimationFrame(()=>{bar.style.width=next;});
      }
      bar.parentNode.setAttribute("aria-label",key.replaceAll("_"," ")+": "+fmt(count)+" de "+fmt(total));
      bar.parentNode.setAttribute("role","meter");
      bar.parentNode.setAttribute("aria-valuemin","0");
      bar.parentNode.setAttribute("aria-valuemax",String(total));
      bar.parentNode.setAttribute("aria-valuenow",String(count));
    }
    set("device-phone-percent",(total?value("telefono")/total*100:0).toFixed(1)+"%");
    set("device-pc-percent",(total?value("computadora")/total*100:0).toFixed(1)+"%");
    set("device-known-percent",(total?known/total*100:0).toFixed(1)+"%");
  }
  for(const button of q("[data-device-mode]")) {
    button.addEventListener("click",()=>{
      deviceMode=button.dataset.deviceMode==="total"?"total":"si";
      for(const b of q("[data-device-mode]")){
        const active=b.dataset.deviceMode===deviceMode;
        b.classList.toggle("active",active);
        b.setAttribute("aria-pressed",String(active));
      }
      if(state.data)renderDevices();
    });
  }
  // Entrada escalonada al hacer scroll, desactivada si se prefiere reducir movimiento.
  if(!reducedMotion && "IntersectionObserver" in window){
    const sections=[...q("#vista-resumen .metric, #vista-resumen .analytics-row .panel, #analitica-dispositivos")];
    for(const el of sections){el.classList.add("motion-reveal","waiting");}
    const reveal=new IntersectionObserver(entries=>{
      for(const item of entries){
        if(!item.isIntersecting)continue;
        item.target.classList.remove("waiting");
        reveal.unobserve(item.target);
      }
    },{threshold:0.07,rootMargin:"0px 0px -16px 0px"});
    sections.forEach(el=>reveal.observe(el));
  }

  function render(data) {
    state.data=data;
    if(!data.disponible){
      error(data.mensaje||"La base de datos de la cola no está disponible.");return;
    }
    error("");
    const r=data.reporte||{}, facts=r.facturas||{}, altas=r.altas||{};
    const total = numero(facts.si)+numero(facts.no)+numero(facts.pendiente)+numero(facts.revision);
    animateNumber("k-total",total);
    animateNumber("k-si",facts.si);
    animateNumber("k-no",facts.no);
    animateNumber("k-pend",facts.pendiente);
    animateNumber("k-revision",facts.revision);
    set("menu-incidencias",fmt(numero(facts.no)+numero(facts.revision)));
    set("fecha-resumen", $("selector-periodo").selectedOptions[0]?.textContent||"");
    drawDonut(facts);
    renderDevices();
    set("cola-global",fmt(data.conteos?.EN_COLA));
    set("ejecutando-global",fmt(data.conteos?.EJECUTANDO));
    set("altas-ok",fmt(altas.alta_si));
    set("pruebas-total",fmt(facts.prueba));
    set("estado-cola",data.pausada===null?"Sin información":data.pausada?"Pausada":"Habilitada");
    set("estado-bloqueo",data.bloqueada===null?"Sin información":data.bloqueada?"Con bloqueo":"Sin bloqueo");
    set("estado-activa",data.activa?String(data.activa).toUpperCase():"Ninguno registrado");
    set("estado-actividad",fecha(data.ultima_actividad,true));
    const avisos=data.avisos||{};
    set("aviso-pendiente",fmt(avisos.PENDIENTE));
    set("aviso-enviando",fmt(avisos.ENVIANDO));
    set("aviso-enviado",fmt(avisos.ENVIADO));
    set("aviso-error",fmt(numero(avisos.ERROR_ENVIO)+numero(avisos.ENVIO_INCIERTO)));
    set("ultima-lectura",fecha(data.actualizado,true));
    $("conexion").className="connection ok";
    set("conexion-texto","SQLite disponible");
    $("side-dot").className="status-light ok";
    const chartsKey=JSON.stringify([r.motivos_no,r.motivos_revision,r.estaciones,r.tendencia]);
    if(chartsKey!==state.charts){
      state.charts=chartsKey;
      drawReasons("motivos-no",r.motivos_no,"no");
      drawReasons("motivos-no-detalle",r.motivos_no,"no");
      drawReasons("motivos-revision",r.motivos_revision,"review");
      drawStations(r.estaciones);
      drawTrend(r.tendencia);
    }
    if(state.currentView==="solicitudes")renderTable();
  }

  async function actualizar(){
    if(state.busy)return;
    state.busy=true;$("btn-refresh").disabled=true;
    try{
      const periodo=$("selector-periodo").value;
      const response=await fetch("/api/estado?periodo="+encodeURIComponent(periodo),
        {cache:"no-store",credentials:"same-origin",headers:{"Accept":"application/json"}});
      if(!response.ok)throw new Error("Monitor no disponible (HTTP "+response.status+").");
      const data=await response.json();
      render(data);
    }catch(e){
      error("No se pudo actualizar el monitor. Revisa la tarea de Windows y la conexión con 10.20.20.182:8787.");
      $("conexion").className="connection off";
      set("conexion-texto","Sin conexión");
      $("side-dot").className="status-light off";
    }finally{
      state.busy=false;$("btn-refresh").disabled=false;
    }
  }
  const deviceLabel = d => ({telefono:"Teléfono",computadora:"Computadora",tableta:"Tableta",no_identificado:"No identificado"})[d] || "No identificado";
  let folioOffset=0, folioSeq=0, folioData=null, logsData=[];
  async function apiRead(url){
    const response=await fetch(url,{cache:"no-store",credentials:"same-origin",headers:{Accept:"application/json"}});
    if(!response.ok)throw Error("HTTP "+response.status);
    return response.json();
  }
  function emptyRow(body,text,n){const tr=document.createElement("tr");const td=cell(tr,text,"empty");td.colSpan=n;body.appendChild(tr);}
  function renderFolios(){
    const body=$("folios-filas");body.replaceChildren();
    if(!folioData){emptyRow(body,"Sin consulta disponible",8);return;}
    const group=$("folio-grupo").value;
    const rows=folioData.filas.filter(r=>group==="todos"||r.grupo===group);
    if(!rows.length)emptyRow(body,"Sin folios con estos filtros.",8);
    for(const r of rows){
      const tr=document.createElement("tr");
      cell(tr,r.folio,"mono");cell(tr,r.estacion);cell(tr,r.fecha_ticket||"—");
      const badge=document.createElement("span");badge.className="badge "+(["si","no","pendiente","revision"].includes(r.grupo)?r.grupo:"revision");badge.textContent=r.estado;decorateBadge(badge);
      cell(tr,"").appendChild(badge);cell(tr,deviceLabel(r.dispositivo));cell(tr,r.motivo);
      cell(tr,r.referencia,"mono");cell(tr,r.archivado?"Sí":"No");body.appendChild(tr);
    }
    set("folios-total",fmt(folioData.total)+" registros");
    set("folio-page","Página "+(Math.floor(folioOffset/100)+1)+" · "+fmt(folioData.total)+" intentos");
    $("folio-prev").disabled=folioOffset===0;$("folio-next").disabled=folioOffset+100>=folioData.total;
  }
  async function loadFolios(){
    const seq=++folioSeq;
    try{const data=await apiRead("/api/folios?buscar="+encodeURIComponent($("folio-buscar").value.trim())+"&offset="+folioOffset+"&grupo="+encodeURIComponent($("folio-grupo").value));
      if(seq!==folioSeq)return;folioData=data;$("folio-error").hidden=true;renderFolios();
    }catch(e){if(seq!==folioSeq)return;$("folio-error").hidden=false;set("folio-error","No fue posible consultar los folios. Revisa la conexión del monitor.");}
  }
  let searchTimer;
  $("folio-buscar").addEventListener("input",()=>{clearTimeout(searchTimer);folioOffset=0;searchTimer=setTimeout(loadFolios,300);});
  $("folio-grupo").addEventListener("change",()=>{folioOffset=0;loadFolios();});
  $("folio-prev").addEventListener("click",()=>{folioOffset=Math.max(0,folioOffset-100);loadFolios();});
  $("folio-next").addEventListener("click",()=>{folioOffset+=100;loadFolios();});
  function renderLogs(){
    const body=$("logs-filas");body.replaceChildren();const query=$("logs-buscar").value.trim().toLowerCase();const filter=$("logs-filtro").value;
    const rows=logsData.filter(r=>(!query||JSON.stringify(r).toLowerCase().includes(query))&&(filter==="todos"||(filter==="error"?/ERROR|EXCEPCION|CRITICAL/.test(r.estado):/AVISO|WARNING|REVISION/.test(r.estado))));
    if(!rows.length)emptyRow(body,"Sin eventos registrados para estos filtros.",6);
    for(const r of rows){
      const tr=document.createElement("tr");cell(tr,r.fecha,"mono");cell(tr,r.referencia||"—","mono");cell(tr,r.etapa);
      const tag=document.createElement("span");tag.className="badge "+(/ERROR|EXCEPCION|CRITICAL/.test(r.estado)?"no":/WARNING|REVISION|AVISO/.test(r.estado)?"revision":"si");tag.textContent=r.estado;decorateBadge(tag);
      cell(tr,"").appendChild(tag);cell(tr,[r.detalle||r.motivo,r.error].filter(Boolean).join(" · ")||"—");
      cell(tr,Object.entries(r.datos||{}).map(([k,v])=>k.replaceAll("_"," ")+": "+String(v)).join(" · ")||"—");body.appendChild(tr);
    }set("logs-total",fmt(rows.length)+" eventos");
  }
  let logsBusy=false;
  async function loadLogs(){if(logsBusy)return;logsBusy=true;try{const data=await apiRead("/api/logs");logsData=data.eventos||[];$("logs-error").hidden=true;renderLogs();}catch(e){$("logs-error").hidden=false;set("logs-error","No fue posible consultar los eventos.");}finally{logsBusy=false;}}
  $("logs-buscar").addEventListener("input",renderLogs);$("logs-filtro").addEventListener("change",renderLogs);
  $("selector-periodo").addEventListener("change",()=>{state.charts="";actualizar();});
  $("btn-refresh").addEventListener("click",()=>{actualizar();if(state.currentView==="folios")loadFolios();if(state.currentView==="logs")loadLogs();if(state.currentView==="incidencias")loadIncidents();});

  // Evidence panel shared by Astro and the fallback HTML.
  let incBusy=false;
  const incPanel=document.createElement("article");
  incPanel.className="panel incident-evidence";
  const incTitle=document.createElement("h2");incTitle.textContent="Evidencia de errores · Polaris";
  const incHelp=document.createElement("p");incHelp.className="panel-help";incHelp.textContent="Diagnósticos vinculados a una solicitud. Groq sólo analiza causas ajenas al foco/RDP y no recibe capturas ni datos fiscales.";
  const incRefresh=document.createElement("button");incRefresh.type="button";incRefresh.className="link-soft";incRefresh.textContent="Actualizar evidencia";
  const incList=document.createElement("div");incList.className="incident-list";
  incPanel.append(incTitle,incHelp,incRefresh,incList);
  $("vista-incidencias").appendChild(incPanel);
  function incText(tag,text,cls){const e=document.createElement(tag);e.textContent=text;if(cls)e.className=cls;return e;}
  function incButton(text){const b=document.createElement("button");b.type="button";b.className="link-soft";b.textContent=text;return b;}
  async function loadIncidents(){
    if(incBusy)return;incBusy=true;incRefresh.disabled=true;
    try{
      const data=await apiRead("/api/incidencias");
      incList.replaceChildren();
      const rows=data.incidencias||[];
      if(!rows.length)incList.appendChild(incText("p","Sin diagnósticos vinculados disponibles."));
      for(const r of rows){
        const item=document.createElement("section");item.className="incident-item";
        const heading=incText("h3",r.motivo+" · "+r.referencia);
        const meta=incText("p",r.fecha+" · "+r.fase,"panel-help");
        const description=incText("p",r.detalle);
        const result=document.createElement("div");result.className="incident-analysis";
        const actions=document.createElement("div");actions.className="incident-actions";
        if(r.foco){actions.appendChild(incText("span","Foco / escritorio: análisis Groq omitido.","panel-help"));}
        else{
          const analyze=incButton("Explicar con Groq");
          analyze.addEventListener("click",async()=>{
            analyze.disabled=true;result.textContent="Consultando Groq…";
            try{
              const a=await apiRead("/api/incidencia/explicar?id="+encodeURIComponent(r.id));
              result.replaceChildren(incText("strong",a.estado==="groq"?"Hipótesis de Groq (no confirmada)":"Análisis no disponible"),incText("p",a.resumen||"Sin respuesta"),incText("p",a.siguiente_paso||""));
            }catch(e){result.textContent="No fue posible consultar el análisis.";}finally{analyze.disabled=false;}
          });actions.appendChild(analyze);
        }
        if(r.captura || r.captura_existe){
          const exact=incButton("Ver excepción original");
          exact.addEventListener("click",async()=>{
            if(!confirm("El error original puede contener datos fiscales. ¿Mostrar sólo en este monitor privado?"))return;
            try{const d=await apiRead("/api/incidencia/detalle?id="+encodeURIComponent(r.id));item.appendChild(incText("p",d.etapa+" · "+d.error));exact.disabled=true;}
            catch(e){item.appendChild(incText("p","Detalle privado no habilitado o no disponible."));}
          });actions.appendChild(exact);
        }
        if(r.captura){
          const show=incButton("Ver captura privada");
          show.addEventListener("click",()=>{
            if(!confirm("La imagen original puede contener datos fiscales. ¿Mostrar sólo en este monitor privado?"))return;
            const img=document.createElement("img");img.alt="Captura de Polaris al registrar el diagnóstico";img.className="incident-image";
            img.src="/api/incidencia/captura?id="+encodeURIComponent(r.id);
            img.addEventListener("error",()=>img.replaceWith(incText("p","Captura no disponible.")));
            item.appendChild(img);show.disabled=true;
          });actions.appendChild(show);
        }else actions.appendChild(incText("span",r.captura_existe?"Captura local privada (visualización deshabilitada).":"No se guardó captura.","panel-help"));
        item.append(heading,meta,description,actions,result);incList.appendChild(item);
      }
    }catch(e){incList.textContent="No fue posible consultar las incidencias.";}finally{incBusy=false;incRefresh.disabled=false;}
  }
  incRefresh.addEventListener("click",loadIncidents);

  openView("resumen");
  actualizar();
  window.setInterval(()=>{if(!document.hidden){actualizar();if(state.currentView==="logs")loadLogs();if(state.currentView==="folios")loadFolios();}},10000);
})();