"""Regresiones de lectura segura de fecha para Polaris; no interactúan con Windows."""
from datetime import date

from arybot.factura_captura import coincide


def test_fecha_polaris_acepta_separadores_y_iso():
    assert coincide('fecha', '23/11/2026', '23/11/2026')
    assert coincide('fecha', '23-11-2026', '23/11/2026')
    assert coincide('fecha', '2026-11-23', '23/11/2026')
    assert coincide('fecha', '3/1/2026', '03/01/2026')


def test_fecha_polaris_no_valida_fecha_distinta_o_invalida():
    assert not coincide('fecha', '22/11/2026', '23/11/2026')
    assert not coincide('fecha', '', '23/11/2026')
    assert not coincide('fecha', '31/02/2026', '23/11/2026')
    assert not coincide('fecha', '11/23/2026', '23/11/2026')
    assert not coincide('fecha', 'Fecha', '23/11/2026')


def test_calendario_de_polaris_noviembre_2026_tiene_fila_previa():
    """Video real 23/11/2026: el 23 está en quinta fila, no cuarta."""
    from arybot.polaris import PolarisBot
    assert PolarisBot._calendar_day_cell(2026, 11, 23) == (1, 4)
    assert PolarisBot._calendar_day_cell(2026, 11, 16) == (1, 3)
    assert PolarisBot._calendar_day_cell(2026, 11, 1) == (0, 1)


def test_calendario_de_polaris_mes_que_no_empieza_en_domingo():
    """La semana adicional sólo debe aplicarse al comienzo en domingo."""
    from arybot.polaris import PolarisBot
    assert PolarisBot._calendar_day_cell(2026, 12, 1) == (2, 0)
    assert PolarisBot._calendar_day_cell(2026, 12, 23) == (3, 3)
    assert PolarisBot._calendar_day_cell(2022, 1, 1) == (6, 0)


def test_fecha_ticket_25_noviembre():
    from arybot.polaris import PolarisBot
    assert PolarisBot._calendar_day_cell(2026,11,25)==(3,4)


def test_plazo_por_fecha_incluye_el_tercer_dia_completo():
    import pytest
    from arybot.parser import fecha_facturable_portal
    hoy=date(2026,12,22)
    for d in ("2026-12-19", "2026-12-20", "2026-12-21", "2026-12-22"):
        assert fecha_facturable_portal(d,hoy=hoy)==d
    assert fecha_facturable_portal("19/12/2026", hoy=hoy) == "2026-12-19"
    for d in ("2026-12-18", "2026-12-23", "2026-12-32", ""):
        with pytest.raises(ValueError):
            fecha_facturable_portal(d,hoy=hoy)
    with pytest.raises(ValueError, match="72 horas"):
        fecha_facturable_portal("2026-12-19", hoy=date(2026,12,23))


def test_plazo_se_corta_al_cambiar_de_mes_o_anio():
    import pytest
    from arybot.parser import fecha_facturable_portal
    hoy=date(2026,11,2)
    assert fecha_facturable_portal("2026-11-01",hoy=hoy)=="2026-11-01"
    with pytest.raises(ValueError,match='mes actual'):
        fecha_facturable_portal("2026-10-31",hoy=hoy)
    assert fecha_facturable_portal("2027-01-01", hoy=date(2027,1,1))=="2027-01-01"
    with pytest.raises(ValueError,match='mes actual'):
        fecha_facturable_portal("2026-12-31", hoy=date(2027,1,1))
