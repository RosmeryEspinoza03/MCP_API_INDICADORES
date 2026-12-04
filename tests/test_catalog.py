"""Pruebas del índice del catálogo, incluido un catálogo grande (2000 indicadores)."""
from __future__ import annotations

import random
import time

from enaho_mcp.catalog import CatalogIndex, normalizar, tema_de

TEMAS = ["pobreza", "empleo", "educacion", "salud", "agua", "electricidad", "internet"]
GRUPOS = ["mujeres", "jovenes", "adultos mayores", "rurales", "urbanos", "indigenas",
          "con discapacidad", "jefes de hogar", "ninos", "migrantes"]


def catalogo_grande(n: int = 2000) -> list[dict]:
    rnd = random.Random(7)
    out = []
    for k in range(n):
        tema = TEMAS[k % len(TEMAS)]
        grupo = GRUPOS[(k // len(TEMAS)) % len(GRUPOS)]
        out.append({
            "id": f"{tema}_{grupo.replace(' ', '_')}_{k}",
            "title": f"Indicador de {tema} en {grupo} variante {k}",
            "definition": f"Porcentaje de {grupo} con condicion de {tema} ({k})",
            "levels_allowed": ["nacional", "area"] if rnd.random() < 0.3 else None,
            "crossable": rnd.random() < 0.5,
        })
    out.append({"id": "tasa_desempleo", "title": "Tasa de desempleo (abierto)"})
    return out


def test_normalizar():
    assert normalizar("Educación_Secundaria (12-16 años)") == "educacion secundaria 12 16 anos"


def test_tema_inferido_y_explicito():
    assert tema_de({"id": "tasa_desempleo", "title": "Tasa de desempleo"}) == "Empleo"
    assert tema_de({"id": "x", "title": "y", "theme": "Demografía"}) == "Demografía"


def test_busqueda_en_catalogo_grande_es_rapida_y_corta():
    idx = CatalogIndex(catalogo_grande())
    assert len(idx) == 2001
    t0 = time.perf_counter()
    r = idx.buscar("paro", limite=10)
    dt = time.perf_counter() - t0
    assert r.items[0]["id"] == "tasa_desempleo"
    assert dt < 0.5, f"búsqueda lenta: {dt:.3f} s"
    r = idx.buscar("internet mujeres", limite=10)
    assert len(r.items) == 10 and r.total >= 10
    assert all("internet" in i["id"] and "mujeres" in i["id"] for i in r.items[:5])
    # La respuesta que ve el LLM no crece con el catálogo
    texto = "\n".join(f"{i['id']}|{i['titulo']}|{i['tema']}" for i in r.items)
    assert len(texto) < 1500


def test_sugerencias():
    idx = CatalogIndex(catalogo_grande(50))
    assert "tasa_desempleo" in idx.sugerir("tasa_desenpleo")
