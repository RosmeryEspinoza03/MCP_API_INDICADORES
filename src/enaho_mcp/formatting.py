"""Convierte las respuestas de la API en salidas compactas para el LLM."""
from __future__ import annotations

import json
import math
from typing import Any

from .client import EnahoAPIError

UNIDADES = {"porcentaje": "%", "soles": "S/", "conteo": "unidades"}


def dump(obj: Any) -> str:
    """JSON compacto (sin sangría ni espacios): ~25-30 % menos tokens que indent=2."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _num(x: Any, nd: int = 2) -> float | None:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return round(v, nd)


def compact_row(row: dict[str, Any]) -> dict[str, Any]:
    """Una fila de estimación con sus medidas de precisión."""
    out: dict[str, Any] = {}
    if "year" in row:
        out["anio"] = row["year"]
    out["ambito"] = row.get("level")
    out["estimacion"] = _num(row.get("estimate"))
    out["error_estandar"] = _num(row.get("standard_error"), 3)
    out["cv_pct"] = _num(row.get("cv"), 2)
    out["ic95"] = [_num(row.get("ci_lower")), _num(row.get("ci_upper"))]
    out["n_muestral"] = row.get("sample_size")
    out["referencial"] = bool(row.get("unreliable", False))
    return out


def fuente(meta: dict[str, Any]) -> dict[str, Any]:
    """Bloque corto de trazabilidad para citar el resultado."""
    years = meta.get("years")
    data_versions = meta.get("data_versions")
    out = {
        "fuente": f"INEI - ENAHO {', '.join(map(str, years)) if years else meta.get('year')}",
        "version_datos": data_versions or meta.get("data_version"),
        "version_catalogo": meta.get("catalog_version"),
        "ponderador": meta.get("weight"),
        "poblacion_referencia": meta.get("universe"),
        "nivel_confianza": meta.get("confidence_level", 0.95),
        "umbral_cv_pct": meta.get("cv_threshold", 15),
        "calculo": "API ENAHO (motor R, paquete survey: estratos, conglomerados y factores de expansión)",
    }
    return {k: v for k, v in out.items() if v is not None}


def format_result(payload: dict[str, Any], **query: Any) -> dict[str, Any]:
    meta = payload.get("meta", {}) or {}
    rows = [compact_row(r) for r in payload.get("data", []) or []]
    unidad = meta.get("unit") or meta.get("format")
    referenciales = sum(1 for r in rows if r["referencial"])
    result: dict[str, Any] = {
        "indicador": meta.get("indicator"),
        "titulo": meta.get("title"),
        "unidad": UNIDADES.get(unidad, unidad),
        "consulta": {k: v for k, v in query.items() if v not in (None, "", [])},
        "resultados": rows,
        "fuente": fuente(meta),
    }
    if referenciales:
        result["advertencia"] = (
            f"{referenciales} de {len(rows)} estimaciones tienen CV > "
            f"{meta.get('cv_threshold', 15)} % y son referenciales: preséntalas con cautela.")
    return result


def error_hint(err: EnahoAPIError) -> str:
    """Mensaje accionable para que el LLM corrija la consulta."""
    p = err.payload
    if err.code == "unknown_indicator":
        return (f"{err.message}. Usa buscar_indicadores con palabras clave para encontrar "
                "el identificador correcto.")
    if err.code == "invalid_level":
        return f"{err.message}. Niveles válidos: {', '.join(p.get('valid_levels', []))}."
    if err.code == "level_not_allowed":
        return (f"El indicador no se publica a ese nivel porque su precisión (CV) no alcanza "
                f"el umbral. Niveles permitidos: {', '.join(p.get('levels_allowed', []))}.")
    if err.code == "year_unavailable":
        yrs = ", ".join(map(str, p.get("years_available", [])))
        return f"{err.message}. Años con datos preparados: {yrs}."
    if err.code == "indicator_not_crossable":
        return (f"{err.message}. Ese indicador no admite cruce por condición de pobreza; "
                "usa estimar_indicador o serie_temporal sin cruce.")
    if err.code == "indicator_not_breakdownable":
        return (f"{err.message}. Ese indicador no tiene desglose por categorías; "
                "usa estimar_indicador.")
    if err.code == "invalid_cross_value":
        return f"{err.message}. Valores válidos: {', '.join(p.get('cross_values', []))}."
    if err.code == "too_many_years":
        return f"{err.message}. Divide la serie en consultas más cortas."
    if err.code in ("timeout", "connection_error", "engine_timeout"):
        return f"{err.message} Intenta de nuevo en unos segundos."
    if err.code == "no_data":
        return f"{err.message}. Revisa el subámbito o la condición de pobreza indicada."
    return f"Error de la API ({err.status or 'sin respuesta'}, {err.code}): {err.message}"
