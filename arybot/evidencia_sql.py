"""Evidencias de facturación en ARY_SISTEMA; no accede a tablas comerciales Polaris."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
import os
import re
import sqlite3

SERVER = "10.20.20.155"
DATABASE = "ARY_SISTEMA"
SERVICE = "ARY-SISTEMA-Evidencias"
MAX_BYTES = 8 * 1024 * 1024
DDL = """
IF DB_NAME() <> N'ARY_SISTEMA' THROW 50001, 'Base incorrecta', 1;
IF OBJECT_ID(N'dbo.BotFacturacionEvidencias',N'U') IS NULL
BEGIN
 CREATE TABLE dbo.BotFacturacionEvidencias(
  SolicitudId varchar(80) NOT NULL PRIMARY KEY,
  FechaUtc datetime2(3) NOT NULL,
  Etapa nvarchar(120) NOT NULL,
  Estado varchar(24) NOT NULL,
  Png varbinary(max) NULL,
  CONSTRAINT CK_BotFacturacionEvidencias_Png CHECK (Png IS NULL OR DATALENGTH(Png)<=8388608)
 );
END;
IF OBJECT_ID(N'dbo.BotFacturacionSecuencias',N'U') IS NULL
BEGIN
 CREATE TABLE dbo.BotFacturacionSecuencias(
  SolicitudId varchar(80) NOT NULL PRIMARY KEY,
  FechaUtc datetime2(3) NOT NULL,
  Etapa nvarchar(120) NOT NULL,
  Cuadros int NOT NULL,
  Gif varbinary(max) NOT NULL,
  CONSTRAINT CK_BotFacturacionSecuencias_Gif CHECK (DATALENGTH(Gif)<=8388608 AND Cuadros BETWEEN 1 AND 20)
 );
END;
"""
def _vault():
    from keyring.backends.Windows import WinVaultKeyring
    return WinVaultKeyring()

def _password(user):
    value = os.environ.get("ARY_EVIDENCE_SQL_PASSWORD")
    if value:
        return value
    try:
        value = _vault().get_password(SERVICE,user)
        if value:
            return value
    except Exception:
        pass
    # Reuse existing Windows credential for the same SQL host and account.
    from .sql_central import Settings, get_password
    return get_password(Settings(SERVER,1433,user))

@contextmanager
def conectar(password=None):
    import pyodbc
    user = os.environ.get("ARY_EVIDENCE_SQL_USER","sa")
    if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,128}",user):
        raise RuntimeError("Usuario SQL inválido")
    password = password or _password(user)
    if not password or "\x00" in password:
        raise RuntimeError("Falta configurar la conexión SQL de evidencias")
    drivers = pyodbc.drivers()
    driver = next((x for x in ("ODBC Driver 18 for SQL Server","ODBC Driver 17 for SQL Server") if x in drivers),None)
    if not driver:
        raise RuntimeError("Falta controlador ODBC de SQL Server")
    pw = "{"+password.replace("}","}}")+"}"
    # LAN de ARY; no requiere un certificado nuevo ni otra cuenta web.
    cs = f"DRIVER={{{driver}}};SERVER=tcp:{SERVER},1433;DATABASE={DATABASE};UID={user};PWD={pw};Encrypt=yes;TrustServerCertificate=yes;"
    with closing(pyodbc.connect(cs,timeout=4,autocommit=False)) as conn:
        conn.timeout=8
        if str(conn.cursor().execute("SELECT DB_NAME()").fetchone()[0]).upper()!=DATABASE:
            raise RuntimeError("Base incorrecta")
        yield conn

def preparar(password=None):
    with conectar(password) as conn:
        cur=conn.cursor()
        cur.execute(DDL)
        conn.commit()

def guardar_sql(ident, etapa, raw, fecha=None):
    if not re.fullmatch(r"[A-Fa-f0-9]{32}",str(ident)):
        raise ValueError("Identificador de solicitud inválido")
    if raw is not None and (not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw)>MAX_BYTES):
        raise ValueError("PNG inválido")
    from .auditoria import etapa_segura
    stamp=fecha or datetime.now(timezone.utc)
    if stamp.tzinfo is not None:
        stamp=stamp.astimezone(timezone.utc).replace(tzinfo=None)
    import pyodbc
    binary=pyodbc.Binary(raw) if raw is not None else None
    with conectar() as conn:
        cur=conn.cursor()
        cur.execute("""
SET XACT_ABORT ON;
IF EXISTS(SELECT 1 FROM dbo.BotFacturacionEvidencias WITH(UPDLOCK,HOLDLOCK) WHERE SolicitudId=?)
BEGIN
 IF ?=1 UPDATE dbo.BotFacturacionEvidencias SET FechaUtc=?,Etapa=?,Estado='CAPTURADA',Png=? WHERE SolicitudId=? AND Png IS NULL;
END
ELSE
 INSERT dbo.BotFacturacionEvidencias(SolicitudId,FechaUtc,Etapa,Estado,Png) VALUES(?,?,?,?,?);
""",ident.lower(),int(raw is not None),stamp,etapa_segura(etapa),binary,ident.lower(),
            ident.lower(),stamp,etapa_segura(etapa),"CAPTURADA" if raw is not None else "SIN_CAPTURA",binary)
        conn.commit()

def guardar_secuencia_sql(ident,etapa,cuadros,raw,fecha):
    if not re.fullmatch(r'[A-Fa-f0-9]{32}',str(ident)) or not 1<=cuadros<=20:
        raise ValueError('Secuencia inválida')
    if not raw.startswith((b'GIF87a',b'GIF89a')) or len(raw)>MAX_BYTES:
        raise ValueError('GIF inválido')
    from .auditoria import etapa_segura
    import pyodbc
    stamp=fecha.astimezone(timezone.utc).replace(tzinfo=None) if fecha.tzinfo else fecha
    with conectar() as conn:
        cur=conn.cursor()
        cur.execute("""
SET XACT_ABORT ON;
IF NOT EXISTS(SELECT 1 FROM dbo.BotFacturacionSecuencias WITH(UPDLOCK,HOLDLOCK) WHERE SolicitudId=?)
 INSERT dbo.BotFacturacionSecuencias(SolicitudId,FechaUtc,Etapa,Cuadros,Gif) VALUES(?,?,?,?,?);
DELETE FROM dbo.BotFacturacionSecuencias WHERE FechaUtc<DATEADD(day,-30,SYSUTCDATETIME());
WITH excedentes AS (SELECT SolicitudId,ROW_NUMBER() OVER(ORDER BY FechaUtc DESC,SolicitudId DESC) AS n FROM dbo.BotFacturacionSecuencias)
DELETE FROM excedentes WHERE n>100;
""",ident.lower(),ident.lower(),stamp,etapa_segura(etapa),cuadros,pyodbc.Binary(raw))
        conn.commit()

def publicar_solicitud(base,ident,etapa):
    path=Path(base)/"data"/"evidencias_facturacion.sqlite3"
    row=None
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as conn:
            row=conn.execute("SELECT fecha,etapa,png FROM evidencia WHERE solicitud=?",(ident,)).fetchone()
    if row:
        guardar_sql(ident,row[1],row[2],datetime.fromisoformat(row[0]))
    else:
        guardar_sql(ident,etapa,None)

def sincronizar_local(base):
    path=Path(base)/"data"/"evidencias_facturacion.sqlite3"
    if not path.is_file():
        return 0
    n=0
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        for ident,fecha,etapa,png in conn.execute("SELECT solicitud,fecha,etapa,png FROM evidencia"):
            guardar_sql(ident,etapa,png,datetime.fromisoformat(fecha))
            n+=1
    return n

def main():
    user=os.environ.get("ARY_EVIDENCE_SQL_USER","sa")
    password=getpass("Contraseña SQL (no se muestra): ")
    preparar(password)
    _vault().set_password(SERVICE,user,password)
    print("ARY_SISTEMA: tabla de evidencias preparada.")
    print("Capturas locales sincronizadas:",sincronizar_local(Path(__file__).resolve().parents[1]))

if __name__=="__main__":
    try:
        main()
    except Exception:
        raise SystemExit("No se completó la configuración SQL. Comprueba red, ODBC, credenciales y permisos.")
