"""Datos del alta: RFC, idCIF y correo; teléfono opcional + estación interna.

No consulta servicios web, no importa controladores SQL, no guarda datos personales.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import re
from .parser import normalize_station, STATIONS
from .regimen_fiscal import validar_regimen

CODIGO_RFC_DUPLICADO = 'RFC_YA_REGISTRADO'


class AltaClienteError(RuntimeError):
    """Validación o protección que impide continuar un alta."""


@dataclass(frozen=True)
class AltaCliente:
    estacion: str
    rfc: str
    idcif: str
    telefono: str
    correo: str
    razon_social: str = ''
    calle_constancia: str = ''
    regimen_fiscal: str = ''
    codigo_postal: str = ''

    @classmethod
    def crear(cls, estacion: str, rfc: str, idcif: str, telefono: str, correo: str, *,
              razon_social: str = '', calle_constancia: str = '', regimen_fiscal: str = '', codigo_postal: str = '') -> 'AltaCliente':
        # No transformar números a int: conserva ceros iniciales del idCIF/teléfono.
        vals=(estacion,rfc,idcif,telefono,correo)
        if any(not isinstance(x,str) for x in vals):
            raise AltaClienteError('Los cinco valores deben recibirse como texto.')
        if any(any(ord(ch)<32 for ch in x) for x in vals):
            raise AltaClienteError('No se permiten saltos de línea ni caracteres de control.')
        st=normalize_station(estacion)
        if st not in STATIONS:
            raise AltaClienteError('Selecciona la estación de trabajo; no es un dato fiscal adicional.')
        rf=rfc.strip().upper()
        if not re.fullmatch(r'[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}',rf):
            raise AltaClienteError('Revisa el RFC: debe tener 12 o 13 caracteres, sin espacios.')
        if rf in ('XAXX010101000','XEXX010101000'):
            raise AltaClienteError('El RFC genérico no se da de alta en este apartado.')
        ci=idcif.strip()
        if not isinstance(codigo_postal,str):
            raise AltaClienteError('El código postal debe recibirse como texto.')
        cp=codigo_postal
        if cp:
            if ci or not re.fullmatch(r'[0-9]{5}',cp):
                raise AltaClienteError('El alta manual requiere código postal de 5 dígitos y no usa idCIF.')
            if not isinstance(razon_social,str) or not razon_social.strip() or not any(c.isalpha() for c in razon_social):
                raise AltaClienteError('Captura tu nombre o razón social fiscal.')
        elif not re.fullmatch(r'[0-9]{11}',ci):
            raise AltaClienteError('Captura los 11 dígitos del idCIF o los datos fiscales manuales completos.')
        ph=telefono.strip()
        if ph and not re.fullmatch(r'\+?[0-9 ()-]{7,24}',ph):
            raise AltaClienteError('Revisa el teléfono; usa dígitos y, opcionalmente, +, espacios o guiones.')
        ph=re.sub(r'[ ()-]','',ph)
        if telefono.strip() and not 7<=len(ph.lstrip('+'))<=15:
            raise AltaClienteError('Revisa la longitud del teléfono (7 a 15 dígitos).')
        em=correo.strip()
        if len(em)>254 or not re.fullmatch(r'[A-Za-z0-9.!#$%&\x27*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}',em):
            raise AltaClienteError('Escribe un solo correo válido, por ejemplo cliente@empresa.com.')
        local,domain=em.rsplit('@',1)
        if local.startswith('.') or local.endswith('.') or '..' in em or len(local)>64:
            raise AltaClienteError('El correo tiene un formato inválido.')
        if any(not isinstance(x, str) or any(ord(c) < 32 or ord(c)==127 for c in x) or len(x) > 180
               for x in (razon_social, calle_constancia)):
            raise AltaClienteError('Los datos de la constancia fiscal no son válidos.')
        regimen=str(regimen_fiscal or '').strip()
        if regimen:
            try: regimen=validar_regimen(rf,regimen)
            except ValueError as exc: raise AltaClienteError(str(exc)) from exc
        if cp and not regimen:
            raise AltaClienteError('Selecciona el régimen fiscal del SAT.')
        return cls(st,rf,ci,ph,local+'@'+domain.lower(),razon_social.strip(),calle_constancia.strip(),regimen,cp)

    def validar(self) -> 'AltaCliente':
        """Revalida también instancias creadas sin pasar por crear()."""
        return self.crear(self.estacion,self.rfc,self.idcif,self.telefono,self.correo,
                          razon_social=self.razon_social, calle_constancia=self.calle_constancia,
                          regimen_fiscal=self.regimen_fiscal,codigo_postal=self.codigo_postal)

    def clave_local(self) -> str:
        # Huella del RFC/estación; no conserva los cuatro datos en claro.
        s=STATIONS[self.estacion]['numero']+'|'+self.rfc
        return hashlib.sha256(s.encode('utf-8')).hexdigest()

    def campos_cliente(self) -> dict:
        datos={'rfc':self.rfc,'idcif':self.idcif,'telefono':self.telefono,'correo':self.correo,
                'razon_social':self.razon_social,'calle_constancia':self.calle_constancia,
                'regimen_fiscal':self.regimen_fiscal}
        if self.codigo_postal: datos['codigo_postal']=self.codigo_postal
        return datos
