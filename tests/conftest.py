"""API ENAHO simulada para las pruebas (sin red ni motor R).

Replica las respuestas y los códigos de error de los endpoints del backend
(INEI-Backend/app/routers) para los casos de la Tabla 4 del informe.
"""
from __future__ import annotations

import httpx
import pytest

from enaho_mcp.client import EnahoClient
from enaho_mcp.config import Settings
from enaho_mcp.server import create_server

YEARS = [2021, 2022, 2023, 2024, 2025]
LEVELS = {"nacional": ["Nacional"], "area": ["Urbano", "Rural"],
          "region_natural": ["Costa", "Sierra", "Selva"],
          "departamento": [f"Dpto {i:02d}" for i in range(1, 26)]}
CATALOG = {
    "pobreza_total": {"title": "Incidencia de pobreza monetaria total", "unit": "porcentaje",
                      "crossable": False, "has_breakdown": True,
                      "levels_allowed": ["nacional", "area", "region_natural", "departamento"]},
    "pobreza_extrema": {"title": "Incidencia de pobreza monetaria extrema", "unit": "porcentaje",
                        "crossable": False, "has_breakdown": True,
                        "levels_allowed": ["nacional", "area", "region_natural"]},
    "gasto_pc": {"title": "Gasto per capita mensual promedio", "unit": "soles",
                 "crossable": False, "has_breakdown": False,
                 "levels_allowed": ["nacional", "area", "region_natural", "departamento"]},
    "agua_red_publica": {"title": "Hogares con agua por red publica", "unit": "porcentaje",
                         "crossable": True, "has_breakdown": True,
                         "levels_allowed": ["nacional", "area", "region_natural", "departamento"]},
}
POVERTY = ["Pobre extremo", "Pobre no extremo", "No pobre"]


def _row(level, est=27.5795, se=0.41, unreliable=False):
    return {"level": level, "estimate": est, "standard_error": se, "cv": se / est * 100,
            "ci_lower": est - 1.96 * se, "ci_upper": est + 1.96 * se,
            "unreliable": unreliable, "sample_size": 34000, "population": None}


def _err(status, **detail):
    return httpx.Response(status, json={"detail": detail})


def _meta(ind, year, **extra):
    m = {"source": "ENAHO", "year": year, "data_version": f"{year}.1", "catalog_version": "1.0",
         "indicator": ind, "title": CATALOG[ind]["title"], "unit": CATALOG[ind]["unit"],
         "weight": "w_per", "universe": "Personas (población total)",
         "confidence_level": 0.95, "cv_threshold": 15}
    m.update(extra)
    return m


def _validate(ind, level, year, need_year=True):
    if ind not in CATALOG:
        return _err(404, error="unknown_indicator", message=f"Indicator '{ind}' is not in the catalog")
    if need_year and year is not None and int(year) not in YEARS:
        return _err(404, error="year_unavailable", message=f"No prepared data for year {year}",
                    years_available=YEARS)
    if level not in LEVELS:
        return _err(400, error="invalid_level", message=f"Level '{level}' is not a valid inference level",
                    valid_levels=list(LEVELS))
    if level not in CATALOG[ind]["levels_allowed"]:
        return _err(422, error="level_not_allowed", message="not published",
                    levels_allowed=CATALOG[ind]["levels_allowed"])
    return None


def handler(request: httpx.Request) -> httpx.Response:
    q = request.url.params
    path = request.url.path
    ind, level = q.get("indicator", ""), q.get("level", "nacional")
    year = q.get("year")
    y = int(year) if year else YEARS[-1]

    if path == "/indicators":
        data = [{"id": k, "title": v["title"], "unit": v["unit"], "crossable": v["crossable"],
                 "has_breakdown": v["has_breakdown"], "levels_allowed": v["levels_allowed"]}
                for k, v in CATALOG.items()]
        return httpx.Response(200, json={"meta": {}, "data": data})
    if path == "/levels":
        return httpx.Response(200, json={"meta": {}, "data": [{"level": k, "label": k} for k in LEVELS]})
    if path == "/years":
        return httpx.Response(200, json={"meta": {}, "data": [{"year": y, "version": f"{y}.1"} for y in YEARS]})

    if path == "/estimates":
        if (e := _validate(ind, level, year)):
            return e
        return httpx.Response(200, json={"meta": _meta(ind, y, level=level),
                                         "data": [_row(lv) for lv in LEVELS[level]]})
    if path == "/crosstabs":
        if ind in CATALOG and not CATALOG[ind]["crossable"]:
            return _err(400, error="indicator_not_crossable", message="does not support crosstabs")
        if (e := _validate(ind, level, year)):
            return e
        rows = [_row(f"{p} / {lv}", 60.0, 1.0) for p in POVERTY for lv in LEVELS[level]]
        return httpx.Response(200, json={"meta": _meta(ind, y, cross="pobreza"), "data": rows})
    if path == "/series":
        if (e := _validate(ind, level, None, need_year=False)):
            return e
        years = [int(t) for t in q.get("years", "").split(",") if t]
        for yy in years:
            if yy not in YEARS:
                return _err(404, error="year_unavailable", message=f"No prepared data for year {yy}",
                            years_available=YEARS)
        rows = [{"year": yy, **_row(lv)} for yy in years for lv in LEVELS[level]]
        return httpx.Response(200, json={"meta": _meta(ind, years[-1], years=years), "data": rows})
    if path == "/distribution":
        if (e := _validate(ind, level, year)):
            return e
        if not CATALOG[ind]["has_breakdown"]:
            return _err(400, error="indicator_not_breakdownable", message="has no category breakdown")
        rows = [_row("Red pública", 88.0, 0.5), _row("Pozo", 2.0, 0.6, unreliable=True),
                _row("Camión cisterna", 1.5, 0.2), _row("Otro", 8.5, 0.4)]
        return httpx.Response(200, json={"meta": _meta(ind, y), "data": rows})
    return httpx.Response(404, json={"detail": "Not Found"})


class Counter:
    def __init__(self, inner):
        self.inner = inner
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        return self.inner(request)


@pytest.fixture
def api_counter():
    return Counter(handler)


@pytest.fixture
def client(api_counter):
    return EnahoClient(Settings(api_url="http://api.test", retries=0),
                       transport=httpx.MockTransport(api_counter))


@pytest.fixture
def server(client):
    return create_server(client)
