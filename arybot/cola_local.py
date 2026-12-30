"""Persistencia de trabajos y avisos en SQLite LOCAL. No abre SQL Server/Polaris."""
from __future__ import annotations
from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3
import time
import unicodedata
import uuid
from .cola_modelo import BLOQUEAN_CLAVE, BLOQUEAN_CLAVE_ALTA, ESTADOS_REVISION, SolicitudDuplicada, ColaError

MAX_ESPERA_WEB_SEGUNDOS = 10 * 60

SCHEMA = '''
CREATE TABLE IF NOT EXISTS trabajos (
 id TEXT PRIMARY KEY, fuente_id TEXT UNIQUE, clave TEXT, tipo TEXT NOT NULL,
 origen TEXT NOT NULL, seguro INTEGER NOT NULL, estado TEXT NOT NULL,
 datos TEXT NOT NULL, correo TEXT NOT NULL DEFAULT '', motivo TEXT NOT NULL DEFAULT '',
 creado REAL NOT NULL, actualizado REAL NOT NULL, iniciado REAL, terminado REAL,
 resultado TEXT NOT NULL DEFAULT '{}', minutos INTEGER NOT NULL DEFAULT 5,
 archivado INTEGER NOT NULL DEFAULT 0, riesgo_cfdi INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_cola_estado ON trabajos(estado,creado);
CREATE INDEX IF NOT EXISTS ix_cola_clave ON trabajos(clave);
CREATE TABLE IF NOT EXISTS ajustes (clave TEXT PRIMARY KEY, valor TEXT);
CREATE TABLE IF NOT EXISTS avisos (
 id TEXT PRIMARY KEY, trabajo TEXT NOT NULL, evento TEXT NOT NULL, correo TEXT NOT NULL,
 asunto TEXT NOT NULL, cuerpo TEXT NOT NULL, estado TEXT NOT NULL, creado REAL NOT NULL,
 actualizado REAL NOT NULL, gmail_id TEXT NOT NULL DEFAULT '', detalle TEXT NOT NULL DEFAULT '', not_before REAL NOT NULL DEFAULT 0,
 UNIQUE(trabajo,evento));
CREATE TABLE IF NOT EXISTS recuperaciones_folio (
 id TEXT PRIMARY KEY, trabajo TEXT NOT NULL, clave TEXT NOT NULL, fecha REAL NOT NULL,
 estado_anterior TEXT NOT NULL, motivo_anterior TEXT NOT NULL,
 resultado_anterior TEXT NOT NULL, accion TEXT NOT NULL);
'''

class ColaLocal:
    def __init__(self, base):
        self.path = Path(base)/'data'/'cola_operaciones.sqlite3'
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            cols={r[1] for r in conn.execute('PRAGMA table_info(avisos)')}
            if 'not_before' not in cols:
                conn.execute('ALTER TABLE avisos ADD COLUMN not_before REAL NOT NULL DEFAULT 0')
            trabajos={r[1] for r in conn.execute('PRAGMA table_info(trabajos)')}
            if 'archivado' not in trabajos:
                conn.execute('ALTER TABLE trabajos ADD COLUMN archivado INTEGER NOT NULL DEFAULT 0')
            if 'riesgo_cfdi' not in trabajos:
                conn.execute('ALTER TABLE trabajos ADD COLUMN riesgo_cfdi INTEGER NOT NULL DEFAULT 0')

    @contextmanager
    def connect(self, write=False):
        c=sqlite3.connect(self.path,timeout=15)
        c.row_factory=sqlite3.Row
        try:
            if write: c.execute('BEGIN IMMEDIATE')
            yield c
            c.commit()
        except Exception:
            c.rollback(); raise
        finally: c.close()

    @staticmethod
    def unpack(row):
        if row is None:return None
        d=dict(row); d['datos']=json.loads(d['datos']);d['resultado']=json.loads(d['resultado'])
        d['seguro']=bool(d['seguro']);return d

    def get(self, ident):
        with self.connect() as c:return self.unpack(c.execute('SELECT * FROM trabajos WHERE id=?',(ident,)).fetchone())

    def source(self, source_id):
        with self.connect() as c:return self.unpack(c.execute('SELECT * FROM trabajos WHERE fuente_id=?',(source_id,)).fetchone())

    def solicitud_activa_identica(self, kind, data, *, safe):
        """Encuentra SOLO un envío idéntico todavía en proceso.

        No acepta coincidencias basadas únicamente en un folio: exige la misma
        estación, RFC, correo, fecha, forma de pago y datos normalizados que
        se validaron nuevamente desde la constancia y foto originales.
        Nunca reabre un trabajo archivado ni una operación incierta.
        """
        from .cola_modelo import clave_trabajo, BLOQUEAN_CLAVE, BLOQUEAN_CLAVE_ALTA
        clave=clave_trabajo(kind,data)
        blockers=BLOQUEAN_CLAVE_ALTA if kind=='ALTA' else BLOQUEAN_CLAVE
        marks=','.join('?' for _ in blockers)
        with self.connect() as c:
            rows=c.execute(
                f"""SELECT * FROM trabajos WHERE clave=? AND tipo=?
                    AND origen='Portal web' AND archivado=0 AND seguro=?
                    AND estado IN ({marks}) ORDER BY creado DESC""",
                (clave,kind,int(bool(safe)),*sorted(blockers)))
            for row in rows:
                original=self.unpack(row)
                from .dispositivo_origen import datos_equivalentes
                if datos_equivalentes(original['datos'],data):
                    return original
        return None

    def list(self, limit=200, *, incluir_archivadas=False):
        """La tabla normal es limpia; los registros archivados siguen para auditoría."""
        where="1=1" if incluir_archivadas else "archivado=0"
        with self.connect() as c:return [self.unpack(r) for r in c.execute(f"""SELECT * FROM trabajos
            WHERE {where}
            ORDER BY CASE WHEN estado='EJECUTANDO' THEN 0
                          WHEN estado IN ('PREPARADA_ALTA','PREPARADA_FACTURA','PRUEBA_PENDIENTE','ACEPTAR_ALTA') THEN 1
                          WHEN estado='EN_COLA' THEN 2 WHEN estado='REVISION_REQUERIDA' THEN 3 ELSE 4 END,
                     CASE WHEN estado='EN_COLA' THEN creado ELSE -creado END, id
            LIMIT ?""",(limit,))]

    def meta(self,key,default=''):
        with self.connect() as c:
            r=c.execute('SELECT valor FROM ajustes WHERE clave=?',(key,)).fetchone()
            return r[0] if r else default

    @staticmethod
    def _set(c,key,val):
        c.execute('INSERT INTO ajustes(clave,valor) VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor',(key,str(val)))

    def pause(self, reason='Pausada por el operador'):
        with self.connect(True) as c:self._set(c,'pausada','1');self._set(c,'motivo_pausa',reason)

    @classmethod
    def _esperar_pantalla(cls,c,ident=''):
        # La comprobación pertenece al escritorio, nunca a la vida de una
        # revisión. No hay que cerrar la incidencia para atender otro folio.
        cls._set(c,'pendiente_comprobar_polaris','1')
        cls._set(c,'comprobacion_id',ident)
        cls._set(c,'pausada','1')
        cls._set(c,'motivo_pausa','Esperando que Polaris quede libre. Continuación automática.')

    def esperar_pantalla(self,ident=''):
        with self.connect(True) as c:self._esperar_pantalla(c,ident)

    def pause_if_idle(self):
        """Reserva la pantalla para un diálogo local sin carrera contra claim()."""
        with self.connect(True) as c:
            if c.execute("SELECT 1 FROM trabajos WHERE estado='EJECUTANDO' LIMIT 1").fetchone():return False
            self._set(c,'pausada','1')
            self._set(c,'motivo_pausa','Pausada para revisión/confirmación del operador. Continúe la cola al terminar.')
            return True

    def status(self):
        with self.connect() as c:
            meta=dict(c.execute('SELECT clave,valor FROM ajustes'))
            counts={r['estado']:r['n'] for r in c.execute('SELECT estado,COUNT(*) AS n FROM trabajos GROUP BY estado')}
            active=c.execute("SELECT id,archivado FROM trabajos WHERE estado='EJECUTANDO' ORDER BY creado LIMIT 1").fetchone()
        return {'pausada':meta.get('pausada','1')=='1','motivo':meta.get('motivo_pausa','Cola detenida al iniciar'),
                'bloqueo':meta.get('bloqueo',''),'activa':active[0] if active else '',
                'activa_archivada':bool(active and active['archivado']), 'conteos':counts}

    def recover(self):
        """Nunca reintenta una operación que pudo haber guardado/timbrado antes del cierre."""
        now=time.time()
        with self.connect(True) as c:
            rows=c.execute("SELECT * FROM trabajos WHERE estado IN ('EJECUTANDO','ACEPTAR_ALTA','PREPARADA_ALTA','PREPARADA_FACTURA','PRUEBA_PENDIENTE')").fetchall()
            for r in rows:
                if r['archivado']:
                    # Al borrar la fila durante la ejecución NO se retiró su
                    # reserva hasta terminar. Si el bot se cerró antes, el
                    # resultado es incierto: mantenerla oculta y exigir una
                    # comprobación real de la pantalla antes de reanudar.
                    result=json.loads(r['resultado'] or '{}')
                    archivo=result.setdefault('archivo_operador',{})
                    archivo.update(estado_final='REVISION_CERRADA',resultado_no_verificado=True)
                    riesgo=int(bool(r['riesgo_cfdi']) or (r['tipo']=='FACTURA' and not r['seguro']))
                    motivo=('La aplicación se cerró con una solicitud retirada aún en ejecución. '
                            + ('Posible CFDI timbrado o correo pendiente. ' if riesgo else 'Resultado incierto. ')
                            + 'Comprueba Polaris. No se reintenta.')
                    c.execute("UPDATE trabajos SET estado='REVISION_CERRADA',motivo=?,resultado=?,riesgo_cfdi=?,actualizado=?,terminado=? WHERE id=?",
                              (motivo,
                               json.dumps(result,ensure_ascii=False),riesgo,now,now,r['id']))
                    self._esperar_pantalla(c,r['id'])
                    block=c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
                    if block and block[0]==r['id']: self._set(c,'bloqueo','')
                else:
                    riesgo=int(bool(r['riesgo_cfdi']) or
                               (r['estado']=='EJECUTANDO' and r['tipo']=='FACTURA' and not r['seguro']))
                    c.execute("UPDATE trabajos SET estado='REVISION_REQUERIDA',motivo=?,riesgo_cfdi=?,actualizado=?,terminado=? WHERE id=?",
                              ('La aplicación se cerró con una operación o captura pendiente. Verifique Polaris; no se reintenta.',riesgo,now,now,r['id']))
                    self._esperar_pantalla(c,r['id'])
            c.execute("UPDATE avisos SET estado='ENVIO_INCIERTO',detalle=?,actualizado=? WHERE estado='ENVIANDO'",
                      ('El programa se cerró durante un envío. Revisar Enviados antes de reenviar.',now))
            # Migrar los bloqueos permanentes de versiones anteriores. La
            # referencia sigue en revisión y sólo se protege el mismo folio.
            old=c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
            reserved = old[0] if old else ''
            pending = c.execute("SELECT 1 FROM trabajos WHERE id=? AND estado='REVISION_REQUERIDA'",
                                (reserved,)).fetchone() if reserved else None
            comprobar = c.execute(
                "SELECT valor FROM ajustes WHERE clave='pendiente_comprobar_polaris'").fetchone()
            self._set(c,'bloqueo','')
            if pending:
                c.execute("UPDATE trabajos SET riesgo_cfdi=1 WHERE id=? AND tipo='FACTURA' AND seguro=0",
                          (reserved,))
            if pending or (comprobar and comprobar[0]=='1'):
                anterior=c.execute("SELECT valor FROM ajustes WHERE clave='comprobacion_id'").fetchone()
                self._esperar_pantalla(c,reserved if pending else (anterior[0] if anterior else ''))
            else:
                self._set(c,'pausada','0')
                self._set(c,'motivo_pausa','')
        return [self.get(r['id']) for r in rows]

    def enqueue(self,kind,data,*,source,source_id=None,safe=True,correo='',clave='',minutes=5,state='EN_COLA',reason=''):
        now=time.time();ident=uuid.uuid4().hex
        with self.connect(True) as c:
            if source_id:
                old=c.execute('SELECT * FROM trabajos WHERE fuente_id=?',(source_id,)).fetchone()
                if old:return self.unpack(old),False
            # El portal puede presentar un intento NUEVO aunque el folio tenga
            # antecedentes locales. La exclusión de claim() y el control de
            # Polaris al agregar el folio siguen intactos. fuente_id conserva
            # la idempotencia HTTP; no se reactiva ni borra el intento anterior.
            intento_web = (source == 'Portal web' and isinstance(source_id, str)
                           and source_id.startswith('web:'))
            if clave and not intento_web:
                # Una revisión ARCHIVADA es historial, no una solicitud activa.
                # No retener indefinidamente una factura nueva por riesgo_cfdi
                # de un trabajo anterior ya retirado de la pantalla. Polaris
                # sigue comprobando el ticket antes de emitir su CFDI.
                # Las incidencias NO archivadas conservan la protección.
                if kind == 'FACTURA' and c.execute(
                        'SELECT 1 FROM trabajos WHERE clave=? AND riesgo_cfdi=1 AND archivado=0 LIMIT 1',
                        (clave,)).fetchone():
                    raise SolicitudDuplicada(
                        'Este ticket tiene una operación ACTIVA cuyo timbrado no se confirmó. '
                        'Revisa Polaris antes de intentar otra factura.')
                # Si el mismo ticket quedó a mitad de un envío, debe revisarse
                # antes de permitir otra solicitud con el mismo folio.
                if kind == 'FACTURA':
                    uncertain=c.execute(
                        "SELECT t.clave FROM trabajos t JOIN ajustes a "
                        "ON a.clave='bloqueo' AND a.valor=t.id "
                        "WHERE t.estado='REVISION_REQUERIDA' LIMIT 1").fetchone()
                    if uncertain and uncertain[0] == clave:
                        raise SolicitudDuplicada(
                            'Ese folio tiene timbrado o envío pendiente de revisión. '
                            'Confirma en Polaris antes de intentar otra factura.')
                # Fuera del bloqueo incierto se permiten nuevas consultas históricas
                # a Polaris (que determina si el ticket ya fue procesado).
                blockers = BLOQUEAN_CLAVE_ALTA if kind == 'ALTA' else BLOQUEAN_CLAVE
                marks=','.join('?' for _ in blockers)
                old=c.execute(f'SELECT id FROM trabajos WHERE clave=? AND estado IN ({marks}) LIMIT 1',
                              (clave,*sorted(blockers))).fetchone()
                if old:raise SolicitudDuplicada('Ya existe una solicitud ACTIVA para ese folio/RFC y estación. Espera a que termine antes de enviar otra.')
            c.execute('INSERT INTO trabajos(id,fuente_id,clave,tipo,origen,seguro,estado,datos,correo,motivo,creado,actualizado,minutos) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (ident,source_id,clave,kind,source,int(safe),state,json.dumps(data,ensure_ascii=False),correo,reason,now,now,int(minutes)))
        return self.get(ident),True

    def expirar_espera_web(self, *, now=None):
        """Cerrar sólo solicitudes web que nunca empezaron y agotaron su espera.

        La transición y claim() usan BEGIN IMMEDIATE; una operación en ejecución
        nunca es cancelada ni convertida en un falso fallo de timbrado.
        """
        now = time.time() if now is None else now
        reason = ('No se inició en el tiempo máximo de espera. No se realizó '
                  'ninguna operación en Polaris para esta solicitud.')
        result = json.dumps({'resultado': 'NO_ATENDIDA'}, ensure_ascii=False)
        with self.connect(True) as c:
            ids = [row[0] for row in c.execute(
                """SELECT id FROM trabajos WHERE origen='Portal web'
                   AND estado='EN_COLA' AND archivado=0 AND iniciado IS NULL
                   AND creado<=? ORDER BY creado,id""", (now-MAX_ESPERA_WEB_SEGUNDOS,))]
            for ident in ids:
                c.execute("""UPDATE trabajos SET estado='REVISION_REQUERIDA',
                             motivo=?,resultado=?,actualizado=?,terminado=?
                             WHERE id=?""", (reason,result,now,now,ident))
        return [self.get(ident) for ident in ids]

    def resume(self, *, polaris_comprobado=False):
        with self.connect(True) as c:
            comprobar = c.execute("SELECT valor FROM ajustes WHERE clave='pendiente_comprobar_polaris'").fetchone()
            if comprobar and comprobar[0]=='1':
                if not polaris_comprobado:
                    raise ColaError('Confirma que no hay ninguna factura o envío anterior abierto en Polaris.')
            # Un cierre incierto del envío deja Polaris reservado hasta que
            # el operador revise el CFDI y LIBERE ese trabajo explícitamente.
            block=c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
            if block and block[0] and c.execute(
                    "SELECT 1 FROM trabajos WHERE id=? AND estado='REVISION_REQUERIDA' LIMIT 1",
                    (block[0],)).fetchone():
                raise ColaError('Revisa la factura o envío incierto y libera la revisión '
                                'antes de continuar con otro cliente.')
            if c.execute("SELECT 1 FROM trabajos WHERE estado IN ('PREPARADA_ALTA','PREPARADA_FACTURA','PRUEBA_PENDIENTE','ACEPTAR_ALTA') LIMIT 1").fetchone():
                raise ColaError('Hay una captura interactiva pendiente en Polaris. Resuélvala antes de continuar.')
            if comprobar and comprobar[0]=='1':
                self._set(c,'pendiente_comprobar_polaris','0')
                self._set(c,'comprobacion_id','')
            self._set(c,'pausada','0');self._set(c,'motivo_pausa','');self._set(c,'bloqueo','')

    def claim(self, production_allowed=True):
        with self.connect(True) as c:
            # Exclusión adicional incluso si accidentalmente se llama dos veces al consumidor.
            if c.execute("SELECT 1 FROM trabajos WHERE estado='EJECUTANDO' LIMIT 1").fetchone():return None
            meta=dict(c.execute('SELECT clave,valor FROM ajustes'))
            if meta.get('pendiente_comprobar_polaris')=='1':return None
            block=meta.get('bloqueo','')
            if block:
                r=c.execute("SELECT * FROM trabajos WHERE id=? AND estado='ACEPTAR_ALTA'",(block,)).fetchone()
                if not r:return None
            else:
                if meta.get('pausada','1')=='1':return None
                # MODO SEGURO jamás convierte una solicitud de emisión a prueba
                # ni pausa las demás. Las emisiones esperan a que el operador
                # autorice facturación; las solicitudes seguras pueden avanzar.
                if production_allowed:
                    r=c.execute("SELECT * FROM trabajos WHERE estado='EN_COLA' ORDER BY creado,id LIMIT 1").fetchone()
                else:
                    r=c.execute("SELECT * FROM trabajos WHERE estado='EN_COLA' AND seguro=1 ORDER BY creado,id LIMIT 1").fetchone()
                if not r:return None
            if not r['seguro'] and not production_allowed:
                return None
            previous=r['estado']
            c.execute("UPDATE trabajos SET estado='EJECUTANDO',iniciado=?,actualizado=? WHERE id=?",(time.time(),time.time(),r['id']))
            job=self.unpack(r);job['accion']='aceptar' if previous=='ACEPTAR_ALTA' else 'preparar'
            job['estado']='EJECUTANDO'; return job

    def finish(self,ident,state,*,result=None,reason='',hold=False,comprobar_pantalla=False):
        now=time.time()
        with self.connect(True) as c:
            row=c.execute('SELECT * FROM trabajos WHERE id=?',(ident,)).fetchone()
            result=dict(result or {})
            riesgo=int(row['riesgo_cfdi']) if row else 0
            if comprobar_pantalla and row and row['tipo']=='FACTURA' and not row['seguro']:
                riesgo=1
            archived_hold=bool(row and row['archivado'] and (hold or comprobar_pantalla))
            if row and row['archivado']:
                previous=json.loads(row['resultado'] or '{}')
                archivo=previous.get('archivo_operador',{})
                archivo.update(estado_final=state,fecha_final=now,
                               resultado_no_verificado=bool(hold or comprobar_pantalla or state=='REVISION_REQUERIDA'))
                result['archivo_operador']=archivo
                if archived_hold:
                    # La fila ya no está disponible para «Resolver bloqueo».
                    # Mantener la protección de Polaris sin un bloqueo oculto
                    # imposible de liberar: solo reanudar tras comprobar pantalla.
                    if row['tipo']=='FACTURA' and not row['seguro']: riesgo=1
                    state='REVISION_CERRADA'
                    reason=(reason+' | Solicitud retirada mientras se ejecutaba. '
                            'Comprueba Polaris antes de reanudar; no se reintentará automáticamente.')
            c.execute('UPDATE trabajos SET estado=?,resultado=?,motivo=?,riesgo_cfdi=?,actualizado=?,terminado=? WHERE id=?',
                      (state,json.dumps(result,ensure_ascii=False),reason,riesgo,now,now,ident))
            if archived_hold or comprobar_pantalla:
                old=c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
                if old and old[0]==ident: self._set(c,'bloqueo','')
                self._esperar_pantalla(c,ident)
            elif hold:
                # hold=True sólo se usa si hay una ventana todavía comprometida:
                # preparación interactiva o CFDI/envío posiblemente en proceso.
                # No dejar que el siguiente cliente herede esa pantalla.
                self._set(c,'bloqueo',ident)
                self._set(c,'pausada','1')
                self._set(c,'motivo_pausa',reason or 'Captura o envío pendiente de revisión en Polaris.')
            else:
                old=c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
                if old and old[0]==ident:
                    self._set(c,'bloqueo','')
                    # Al resolver el bloqueo, continuar automáticamente si no queda otra revisión.
                    pending=c.execute("SELECT 1 FROM trabajos WHERE estado IN ('PREPARADA_ALTA','PREPARADA_FACTURA','PRUEBA_PENDIENTE','ACEPTAR_ALTA') LIMIT 1").fetchone()
                    if not pending:
                        self._set(c,'pausada','0')
                        self._set(c,'motivo_pausa','')

    @staticmethod
    def _revision_protegida_en_lote(row, bloqueo):
        """Nunca cerrar en lote un resultado fiscal/alta incierto o recuperado de un cierre."""
        if row['id'] == bloqueo or row['tipo'] not in ('FACTURA', 'ALTA'):
            return True
        motivo = row['motivo'] or ''
        if not motivo.strip():
            return True
        normal = unicodedata.normalize('NFKD', motivo)
        normal = ''.join(ch for ch in normal if not unicodedata.combining(ch)).casefold()
        # Defensa adicional para registros antiguos, incluso si falta el bloqueo persistido.
        señales = ('inciert', 'posible cfdi', 'posible alta', 'posible factura',
                   'timbrad', 'aceptar solicitado', 'guardado sin confirmar',
                   'no se confirmo el numero de cliente', 'correo pendiente',
                   'la aplicacion se cerro', 'operacion o captura pendiente',
                   'verifique polaris antes de reintentar', 'revisar enviados')
        return any(señal in normal for señal in señales)

    @classmethod
    def _contar_revisiones_en_lote(cls, rows, bloqueo):
        protegidas = sum(cls._revision_protegida_en_lote(r, bloqueo) for r in rows)
        return {'liberables': len(rows)-protegidas, 'protegidas': protegidas,
                'total_revision': len(rows)}

    def resumen_liberacion_masiva(self):
        """Solo lectura; ninguna interacción con Polaris ni con la cola de avisos."""
        with self.connect() as c:
            bloqueo = c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
            rows = c.execute("SELECT id,tipo,motivo FROM trabajos WHERE estado='REVISION_REQUERIDA'").fetchall()
            result = self._contar_revisiones_en_lote(rows, bloqueo[0] if bloqueo else '')
            result['ejecutando'] = bool(c.execute("SELECT 1 FROM trabajos WHERE estado='EJECUTANDO' LIMIT 1").fetchone())
            return result

    def liberar_revisiones_masivas(self):
        """Cierre transaccional de revisiones no bloqueadas. Nunca reenvía ni factura.

        No libera PREPARADA_ALTA/PREPARADA_FACTURA, ACEPTAR_ALTA ni un resultado
        incierto. No cambia la pausa manual ni retira trabajos EN_COLA.
        """
        with self.connect(True) as c:
            if c.execute("SELECT 1 FROM trabajos WHERE estado='EJECUTANDO' LIMIT 1").fetchone():
                raise ColaError('Hay una operación ejecutándose. Espere a que termine antes de liberar revisiones.')
            bloqueo = c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
            bloqueo = bloqueo[0] if bloqueo else ''
            rows = c.execute("SELECT id,tipo,motivo FROM trabajos WHERE estado='REVISION_REQUERIDA'").fetchall()
            result = self._contar_revisiones_en_lote(rows, bloqueo)
            now = time.time()
            for row in rows:
                if self._revision_protegida_en_lote(row, bloqueo):
                    continue
                c.execute(
                    "UPDATE trabajos SET estado='REVISION_CERRADA', actualizado=?, "
                    "motivo=? WHERE id=? AND estado='REVISION_REQUERIDA'",
                    (now, row['motivo'] + ' | Revisión cerrada en lote con confirmación del operador.',
                     row['id']))
            return result

    def authorize_alta(self,ident):
        with self.connect(True) as c:
            r=c.execute('SELECT * FROM trabajos WHERE id=?',(ident,)).fetchone()
            block=c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
            if not r or r['tipo']!='ALTA' or r['estado']!='PREPARADA_ALTA' or not block or block[0]!=ident:
                raise ColaError('No hay una preparación de alta válida reservada para esta solicitud.')
            c.execute("UPDATE trabajos SET estado='ACEPTAR_ALTA',seguro=0,actualizado=? WHERE id=?",(time.time(),ident))

    def release(self,ident):
        with self.connect(True) as c:
            r=c.execute('SELECT estado FROM trabajos WHERE id=?',(ident,)).fetchone()
            if not r or r[0] not in ESTADOS_REVISION:raise ColaError('La solicitud no está en revisión o todavía se está ejecutando.')
            state='PRUEBA_CERRADA' if r[0] in {'PREPARADA_ALTA','PREPARADA_FACTURA','PRUEBA_PENDIENTE'} else 'REVISION_CERRADA'
            c.execute('UPDATE trabajos SET estado=?,actualizado=? WHERE id=?',(state,time.time(),ident))
            ajustes=dict(c.execute('SELECT clave,valor FROM ajustes'))
            if ajustes.get('pendiente_comprobar_polaris')=='1':
                if ajustes.get('comprobacion_id')!=ident:return
                self._set(c,'pendiente_comprobar_polaris','0')
                self._set(c,'comprobacion_id','')
            if ajustes.get('bloqueo') and ajustes['bloqueo']!=ident:return
            # Al cerrar una revisión, reanuda automáticamente si no queda otra
            # preparación interactiva ocupando Polaris. REVISION_REQUERIDA no bloquea.
            nextrow=c.execute("SELECT id FROM trabajos WHERE estado IN ('PREPARADA_ALTA','PREPARADA_FACTURA','PRUEBA_PENDIENTE','ACEPTAR_ALTA') ORDER BY creado LIMIT 1").fetchone()
            self._set(c,'bloqueo',nextrow[0] if nextrow else '')
            if nextrow:
                self._set(c,'pausada','1')
                self._set(c,'motivo_pausa','Hay una captura interactiva pendiente en Polaris.')
            else:
                self._set(c,'pausada','0')
                self._set(c,'motivo_pausa','')

    def archivar_solicitudes(self, ident=None, *, confirmado=False, marca_inicio=None, consumidor_activo=False):
        """Quita solicitudes de la vista de forma transaccional y SIN borrar historia.

        ident=None archiva todo lo visible; de otro modo solo el ID seleccionado.
        Las EN_COLA se cancelan antes de ocultarlas. Si el consumidor está
        ejecutando, la solicitud seleccionada se archiva SIN cambiar EJECUTANDO,
        su bloqueo o su resultado. Solo el trabajador puede terminarla. Las
        EJECUTANDO huérfanas se tratan como antes, con resultado incierto.
        """
        if confirmado is not True:
            raise ColaError('Confirma primero que verificaste Polaris y que puedes retirar la solicitud.')
        with self.connect(True) as c:
            if marca_inicio and c.execute(
                    "SELECT 1 FROM ajustes WHERE clave=? AND valor='1'",
                    (marca_inicio,)).fetchone():
                return {'archivadas':0,'canceladas':0,'atascadas':0,
                        'riesgos_protegidos':0,'requiere_reanudar':False,'en_ejecucion':0,
                        'primera_vez':False}
            if ident is None:
                rows=c.execute("SELECT * FROM trabajos WHERE archivado=0 ORDER BY creado,id").fetchall()
            else:
                rows=c.execute("SELECT * FROM trabajos WHERE id=? AND archivado=0",(ident,)).fetchall()
                if not rows:
                    raise ColaError('La solicitud ya no aparece en la lista o no existe.')
            block=c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
            block=block[0] if block else ''
            count=0; stale=0; canceladas=0; riesgos=0; en_ejecucion=0; erased_block=False; cualquier_riesgo=False
            now=time.time()
            for row in rows:
                previous=row['estado']
                reason=row['motivo'] or ''
                if consumidor_activo and previous=='EJECUTANDO':
                    # Ocultar de inmediato, conservando absolutamente la
                    # ejecución y la exclusión de nuevas solicitudes iguales.
                    result=json.loads(row['resultado'] or '{}')
                    result['archivo_operador']={'estado_anterior':previous,
                        'motivo_anterior':reason,'fecha':now,'ocultada_en_ejecucion':True,
                        'resultado_no_verificado':True}
                    c.execute("UPDATE trabajos SET archivado=1,resultado=?,actualizado=? WHERE id=? AND archivado=0",
                              (json.dumps(result,ensure_ascii=False),now,row['id']))
                    c.execute("UPDATE avisos SET estado='SUPERADA',detalle=?,actualizado=? WHERE trabajo=? AND estado='PENDIENTE'",
                              ('Solicitud retirada de la pantalla por el operador.',now,row['id']))
                    en_ejecucion+=1;count+=1
                    continue
                norm=unicodedata.normalize('NFKD',reason).casefold()
                norm=''.join(x for x in norm if not unicodedata.combining(x))
                uncertain=bool(row['tipo']=='FACTURA' and not row['seguro'] and (
                    row['id']==block or previous=='EJECUTANDO' or
                    any(token in norm for token in (
                        'posible cfdi','timbrado inciert','envio inciert',
                        'no se confirmo el timbrado','timbrado no confirmado',
                        'aceptar solicitado','resultado fiscal incierto',
                        'no se confirmo el cierre','correo pendiente',
                        'operacion o captura pendiente'))
                ))
                result=json.loads(row['resultado'] or '{}')
                if not isinstance(result,dict):result={}
                result['archivo_operador']={
                    'estado_anterior':previous,
                    'motivo_anterior':reason,
                    'fecha':now,
                    'resultado_no_verificado':uncertain,
                }
                new_state=previous
                new_reason=reason
                terminado=None
                if previous=='EN_COLA':
                    new_state='CANCELADA'
                    new_reason='Retirada por el operador ANTES de comenzar; no se emitió CFDI.'
                    terminado=now
                    canceladas+=1
                elif previous in ('EJECUTANDO','PREPARADA_FACTURA','PREPARADA_ALTA',
                                  'PRUEBA_PENDIENTE','ACEPTAR_ALTA'):
                    # Al salir de una ejecución interrumpida NO convertirla
                    # erróneamente en éxito ni reintentarla.
                    new_state='REVISION_CERRADA'
                    new_reason=('Posible CFDI timbrado o alta guardada. ' if uncertain else
                                'Captura retirada sin aceptar. ') + (
                                'Operador archivó la solicitud tras revisar Polaris. '
                                'No se reintentará automáticamente.')
                    terminado=now
                    stale+=1
                risk=int(bool(row['riesgo_cfdi']) or uncertain)
                cualquier_riesgo = cualquier_riesgo or bool(risk)
                risks_delta=risk and not row['riesgo_cfdi']
                if risks_delta:riesgos+=1
                c.execute(
                    """UPDATE trabajos SET estado=?, motivo=?, resultado=?, archivado=1,
                       riesgo_cfdi=?, actualizado=?, terminado=COALESCE(?,terminado)
                       WHERE id=? AND archivado=0""",
                    (new_state,new_reason,json.dumps(result,ensure_ascii=False),
                     risk,now,terminado,row['id']))
                # La solicitud retirada no debe disparar avisos futuros.
                # Los ENVÍOS ENVIANDO/ENVIADOS se conservan porque pudieron
                # salir de Gmail y no deben alterarse ni repetirse.
                c.execute(
                    """UPDATE avisos SET estado='SUPERADA',detalle=?,actualizado=?
                       WHERE trabajo=? AND estado='PENDIENTE'""",
                    ('Solicitud retirada de la pantalla por el operador.',now,row['id']))
                if row['id']==block:erased_block=True
                count+=1
            requiere_reanudar=bool(erased_block or stale or cualquier_riesgo)
            if erased_block:
                self._set(c,'bloqueo','')
            if requiere_reanudar:
                self._set(c,'pausada','1')
                self._set(c,'pendiente_comprobar_polaris','1')
                self._set(c,'motivo_pausa',
                          'Había una operación sin confirmar. Comprueba que Polaris está libre y reanuda.')
            if marca_inicio:
                # Un arranque nuevo limpia el historial UNA vez, en la
                # misma transacción que marca la nueva etapa.
                self._set(c,marca_inicio,'1')
            return {'archivadas':count,'canceladas':canceladas,
                    'atascadas':stale,'riesgos_protegidos':riesgos,'en_ejecucion':en_ejecucion,
                    'requiere_reanudar':requiere_reanudar,
                    'primera_vez':bool(marca_inicio)}

    def retomar_folio_sin_cfdi(self, estacion, ticket, *, confirmado=False):
        """Reabrir EXACTAMENTE una solicitud anterior, sin emitir aquí un CFDI.

        Únicamente tras comprobación explícita de que Polaris NO contiene
        una factura emitida para ese ticket. La transacción conserva la
        identidad original de seguimiento e inserta auditoría inmutable.
        """
        if confirmado is not True:
            raise ColaError('Debes confirmar que verificaste el folio en Polaris y NO existe CFDI.')
        import re
        from .parser import STATIONS, fecha_facturable_portal
        from .cola_modelo import clave_trabajo
        estacion=str(estacion or '').strip().upper()
        ticket=str(ticket or '').strip()
        if estacion not in STATIONS or not re.fullmatch(r'\d{1,20}',ticket) or not int(ticket):
            raise ColaError('Selecciona una estación ARY válida y un folio numérico.')
        clave=clave_trabajo('FACTURA', {'estacion':estacion,'ticket':ticket})
        now=time.time()
        with self.connect(True) as c:
            executing=c.execute("SELECT id FROM trabajos WHERE estado='EJECUTANDO' LIMIT 1").fetchone()
            if executing:
                raise ColaError('El bot está procesando una solicitud. Espera a que termine.')
            rows=c.execute(
                """SELECT * FROM trabajos WHERE clave=? AND tipo='FACTURA'
                   ORDER BY creado DESC,id""",(clave,)).fetchall()
            if not rows:
                raise ColaError('Ese folio no aparece en el historial de esta VM. No se creó otra solicitud.')
            if any(r['estado'] in ('ENVIO_SOLICITADO','YA_FACTURADO') for r in rows):
                raise ColaError('Hay un resultado previo de factura confirmada para ese folio. '
                                'Comprueba el CFDI en Polaris; no se permite reemitirlo.')
            if any(r['estado'] in ('EN_COLA','EJECUTANDO','PREPARADA_FACTURA') for r in rows
                   if not r['archivado']):
                raise ColaError('El folio tiene una solicitud activa. El bot debe procesar esa misma.')
            if any(r['tipo']=='FACTURA' and r['seguro'] and not r['archivado']
                   and r['estado'] not in ('PRUEBA_CERRADA',) for r in rows):
                raise ColaError('Hay una prueba abierta de este folio. Ciérrala primero.')
            # Las consultas antiguas se conservan: solo una puede reactivarse.
            candidates=[r for r in rows if r['origen']=='Portal web' and not r['seguro']
                        and r['estado'] in ('CANCELADA','REVISION_CERRADA',
                                           'REVISION_REQUERIDA','ESPERANDO_DATOS')]
            if not candidates:
                raise ColaError('No hay una solicitud web anterior recuperable para ese folio.')
            selected=candidates[0]
            data=json.loads(selected['datos'])
            if not isinstance(data,dict):
                raise ColaError('La solicitud no contiene datos fiscales recuperables.')
            try:
                fecha_facturable_portal(data.get('fecha_ticket',''))
            except ValueError as exc:
                raise ColaError('El ticket ya no puede facturarse automáticamente: '+str(exc)) from exc
            if any(r['id']!=selected['id'] and not r['archivado']
                   and r['estado'] not in ('REVISION_REQUERIDA','REVISION_CERRADA',
                                           'CANCELADA','ESPERANDO_DATOS','PRUEBA_CERRADA')
                   for r in rows):
                raise ColaError('Existe otra operación abierta para ese folio. Revísala primero.')
            block=c.execute("SELECT valor FROM ajustes WHERE clave='bloqueo'").fetchone()
            block=block[0] if block else ''
            if block and not any(r['id']==block for r in rows):
                raise ColaError('Polaris tiene reservada otra operación. No se puede retomar este folio.')
            for row in rows:
                if row['riesgo_cfdi'] or row['id']==selected['id']:
                    c.execute(
                        """INSERT INTO recuperaciones_folio
                           (id,trabajo,clave,fecha,estado_anterior,motivo_anterior,
                            resultado_anterior,accion) VALUES(?,?,?,?,?,?,?,?)""",
                        (uuid.uuid4().hex,row['id'],clave,now,row['estado'],
                         row['motivo'] or '',row['resultado'] or '{}',
                         'OPERADOR_VERIFICO_POLARIS_SIN_CFDI'))
            # Limpiar la protección de las operaciones anteriores del mismo
            # ticket SOLO después de la verificación del operador.
            c.execute("UPDATE trabajos SET riesgo_cfdi=0 WHERE clave=? AND tipo='FACTURA'",(clave,))
            if block:
                self._set(c,'bloqueo','')
            c.execute(
                """UPDATE trabajos SET estado='EN_COLA',archivado=0,riesgo_cfdi=0,
                   motivo=?,resultado='{}',creado=?,actualizado=?,iniciado=NULL,
                   terminado=NULL WHERE id=?""",
                ('Reactivada tras verificar en Polaris que el ticket no tiene CFDI.',now,now,selected['id']))
        return self.get(selected['id'])

    def cancel_pending(self):
        """Withdraw waiting jobs atomically, preserving history and active work."""
        with self.connect(True) as c:
            ids=[r[0] for r in c.execute("SELECT id FROM trabajos WHERE estado='EN_COLA'")]
            now=time.time()
            c.execute("UPDATE trabajos SET estado='CANCELADA',motivo=?,actualizado=?,terminado=? WHERE estado='EN_COLA'",
                      ('Retirada en lote antes de iniciar.',now,now))
            return ids

    def cancel(self,ident):
        with self.connect(True) as c:
            row=c.execute('SELECT estado FROM trabajos WHERE id=?',(ident,)).fetchone()
            if not row or row[0]!='EN_COLA':raise ColaError('Solo se puede retirar una solicitud que no ha empezado.')
            c.execute("UPDATE trabajos SET estado='CANCELADA',actualizado=?,terminado=? WHERE id=?",(time.time(),time.time(),ident))

    def eta(self,ident,margin):
        state=self.status()
        if state['pausada'] or state['bloqueo']:return None
        with self.connect() as c:
            target=c.execute('SELECT * FROM trabajos WHERE id=?',(ident,)).fetchone()
            if not target or target['estado'] not in {'EN_COLA','EJECUTANDO'}:return None
            rows=c.execute("SELECT * FROM trabajos WHERE estado IN ('EN_COLA','EJECUTANDO') AND creado<=? ORDER BY creado",(target['creado'],)).fetchall()
        # Un alta anterior requiere aprobación humana, sin ETA fiable para las demás.
        if any(r['tipo']=='ALTA' and r['id']!=ident for r in rows):return None
        low=0
        for r in rows:
            remaining=r['minutos']
            if r['estado']=='EJECUTANDO' and r['iniciado']:
                remaining=max(1, remaining-int(max(0,time.time()-r['iniciado'])//60))
            low+=remaining
        return max(1,low),max(1,low)+margin

    def notice(self,job,event,subject,body,*,send):
        now=time.time();ident=uuid.uuid4().hex
        with self.connect(True) as c:
            # La retirada puede coincidir con finish() o con un productor de
            # avisos que aún tenía una copia anterior de la solicitud.
            r=c.execute('SELECT archivado FROM trabajos WHERE id=?',(job['id'],)).fetchone()
            if r and r['archivado']:return
            # Un estado terminal hace obsoletos los avisos de avance aún sin enviar.
            if event in {'completada','revision','cancelada'}:
                c.execute("UPDATE avisos SET estado='SUPERADA',actualizado=? WHERE trabajo=? AND evento IN ('recibida','procesando') AND estado='PENDIENTE'",(now,job['id']))
            c.execute('INSERT OR IGNORE INTO avisos(id,trabajo,evento,correo,asunto,cuerpo,estado,creado,actualizado) VALUES(?,?,?,?,?,?,?,?,?)',
                      (ident,job['id'],event,job['correo'],subject,body,'PENDIENTE' if send else 'SIMULADA',now,now))

    def notices(self,limit=200,*,only_visible=False):
        if only_visible:
            with self.connect() as c:
                return [dict(r) for r in c.execute(
                    """SELECT a.* FROM avisos a
                       JOIN trabajos t ON t.id=a.trabajo AND t.archivado=0
                       ORDER BY a.creado DESC LIMIT ?""",(limit,))]
        with self.connect() as c:
            return [dict(r) for r in c.execute(
                'SELECT * FROM avisos ORDER BY creado DESC LIMIT ?',(limit,))]

    def claim_notice(self):
        with self.connect(True) as c:
            # Conserva el orden por solicitud si hay más de un consumidor por accidente.
            if c.execute("SELECT 1 FROM avisos WHERE estado='ENVIANDO' LIMIT 1").fetchone():return None
            r=c.execute("SELECT a.* FROM avisos a JOIN trabajos t ON t.id=a.trabajo WHERE t.archivado=0 AND a.estado='PENDIENTE' AND a.not_before<=? ORDER BY a.creado,a.id LIMIT 1",(time.time(),)).fetchone()
            if not r:return None
            c.execute("UPDATE avisos SET estado='ENVIANDO',actualizado=? WHERE id=?",(time.time(),r['id']))
            return dict(r)

    def notice_state(self,ident,state,detail='',gmail_id=''):
        with self.connect(True) as c:
            c.execute('UPDATE avisos SET estado=?,detalle=?,gmail_id=?,actualizado=? WHERE id=?',(state,detail,gmail_id,time.time(),ident))


    def defer_notice(self,ident,seconds,detail=''):
        delay=max(5,min(900,int(seconds)))
        with self.connect(True) as c:
            c.execute("UPDATE avisos SET estado='PENDIENTE',detalle=?,not_before=?,actualizado=? WHERE id=?",
                      (detail,time.time()+delay,time.time(),ident))

    def retry_notice(self,ident):
        with self.connect(True) as c:
            r=c.execute('SELECT * FROM avisos WHERE id=?',(ident,)).fetchone()
            if not r or r['estado'] not in {'ERROR_ENVIO','ENVIO_INCIERTO'}:raise ColaError('Solo se reenvían avisos fallidos o inciertos tras revisar Enviados.')
            c.execute("UPDATE avisos SET estado='PENDIENTE',detalle='',not_before=0,actualizado=? WHERE id=?",(time.time(),ident))
