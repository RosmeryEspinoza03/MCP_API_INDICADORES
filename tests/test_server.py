"""Pruebas del servidor enaho-mcp a través de un cliente MCP en memoria.

Los casos válidos e inválidos siguen la Tabla 4 del informe del Grupo 3.
"""
from __future__ import annotations

import json

import httpx
import pytest
from mcp.client.client import Client

from enaho_mcp.client import EnahoAPIError, EnahoClient
from enaho_mcp.config import Settings

from .conftest import handler


async def call(server, name, args):
    async with Client(server) as c:
        r = await c.call_tool(name, args)
    text = r.content[0].text
    is_error = getattr(r, "is_error", None)
    if is_error is None:
        is_error = getattr(r, "isError", False)
    return is_error, text


async def ok(server, name, args):
    is_error, text = await call(server, name, args)
    assert not is_error, text
    return json.loads(text)


async def test_lista_herramientas(server):
    async with Client(server) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert names == {"explorar_catalogo", "estimar_indicador", "cruzar_por_pobreza",
                     "serie_temporal", "distribucion_categorias"}


async def test_catalogo(server):
    out = await ok(server, "explorar_catalogo", {})
    ids = {i["id"] for i in out["indicadores"]}
    assert {"pobreza_total", "agua_red_publica"} <= ids
    assert [a["anio"] for a in out["anios"]] == [2021, 2022, 2023, 2024, 2025]


# --- Casos válidos (HTTP 200) -------------------------------------------------

async def test_pobreza_nacional_2024(server):
    out = await ok(server, "estimar_indicador",
                   {"indicador": "pobreza_total", "nivel": "nacional", "anio": 2024})
    r = out["resultados"][0]
    assert r["estimacion"] == 27.58 and r["ic95"][0] < r["estimacion"] < r["ic95"][1]
    assert {"error_estandar", "cv_pct", "n_muestral", "referencial"} <= r.keys()
    assert out["fuente"]["fuente"] == "INEI - ENAHO 2024"
    assert out["unidad"] == "%"


async def test_agua_por_departamento_25_filas(server):
    out = await ok(server, "estimar_indicador",
                   {"indicador": "agua_red_publica", "nivel": "departamento"})
    assert len(out["resultados"]) == 25


async def test_cruce_agua_por_area(server):
    out = await ok(server, "cruzar_por_pobreza",
                   {"indicador": "agua_red_publica", "nivel": "area", "anio": 2025})
    assert len(out["resultados"]) == 6


async def test_serie_pobreza_por_area(server):
    out = await ok(server, "serie_temporal",
                   {"indicador": "pobreza_total", "nivel": "area", "anios": [2025, 2024]})
    assert len(out["resultados"]) == 4
    assert {r["anio"] for r in out["resultados"]} == {2024, 2025}


async def test_distribucion_no_pobres_con_advertencia(server):
    out = await ok(server, "distribucion_categorias",
                   {"indicador": "agua_red_publica", "anio": 2025, "condicion_pobreza": "No pobre"})
    assert len(out["resultados"]) == 4
    assert "referenciales" in out["advertencia"]


# --- Casos inválidos: el error debe orientar al LLM -----------------------------

@pytest.mark.parametrize("name,args,esperado", [
    ("estimar_indicador", {"indicador": "xyz"}, "explorar_catalogo"),
    ("estimar_indicador", {"indicador": "pobreza_total", "anio": 1990}, "2021, 2022, 2023, 2024, 2025"),
    ("estimar_indicador", {"indicador": "pobreza_extrema", "nivel": "departamento"},
     "nacional, area, region_natural"),
    ("cruzar_por_pobreza", {"indicador": "pobreza_total"}, "no admite cruce"),
    ("distribucion_categorias", {"indicador": "gasto_pc"}, "no tiene desglose"),
    ("distribucion_categorias", {"indicador": "agua_red_publica", "subambito": "Urbano"},
     "distinto de nacional"),
])
async def test_errores_con_pista(server, name, args, esperado):
    is_error, text = await call(server, name, args)
    assert is_error
    assert esperado in text


async def test_nivel_distrito_rechazado_por_esquema(server):
    is_error, text = await call(server, "estimar_indicador",
                                {"indicador": "pobreza_total", "nivel": "distrito"})
    assert is_error and "departamento" in text


# --- Cliente HTTP: caché y reintentos --------------------------------------------

async def test_cache_evita_llamadas_repetidas(client, api_counter):
    params = {"indicator": "pobreza_total", "level": "nacional", "year": 2024}
    await client.get("/estimates", params)
    await client.get("/estimates", params)
    assert api_counter.calls == 1


async def test_reintenta_ante_504(monkeypatch):
    import enaho_mcp.client as mod

    async def no_sleep(_):
        return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)

    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(504, json={"detail": {"error": "engine_timeout", "message": "lento"}})
        return handler(request)

    c = EnahoClient(Settings(api_url="http://api.test", retries=2), transport=httpx.MockTransport(flaky))
    data = await c.get("/years")
    assert calls["n"] == 2 and data["data"]


async def test_no_reintenta_errores_de_cliente():
    calls = {"n": 0}

    def h(request):
        calls["n"] += 1
        return handler(request)

    c = EnahoClient(Settings(api_url="http://api.test", retries=3), transport=httpx.MockTransport(h))
    with pytest.raises(EnahoAPIError) as e:
        await c.get("/estimates", {"indicator": "xyz"})
    assert e.value.status == 404 and calls["n"] == 1
