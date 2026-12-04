"""Servidor MCP para la API de indicadores ENAHO (proyecto del Grupo 3, PEU-CD INEI).

Expone 7 herramientas, un recurso con el catálogo y un prompt. Toda cifra sale de
la API: este servidor solo traduce, valida y da formato.

El catálogo se entrega por capas (listar_temas -> buscar_indicadores ->
detalle_indicador) para que el costo en tokens no crezca con el número de
indicadores. Las salidas son JSON o texto compactos, sin sangría.
"""
from __future__ import annotations

import argparse
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .catalog import CatalogIndex, firma
from .client import EnahoAPIError, EnahoClient
from .formatting import dump, error_hint, format_result

Nivel = Literal["nacional", "area", "region_natural", "departamento"]
CondicionPobreza = Literal["Pobre extremo", "Pobre no extremo", "No pobre"]

# La descripción NO enumera los identificadores: se envía al modelo en cada turno y
# crecería con el catálogo. Para encontrarlos está buscar_indicadores.
IndicadorArg = Annotated[str, Field(
    description="Identificador del indicador (p. ej. pobreza_total). Si no lo conoces, "
                "usa buscar_indicadores.")]
NivelArg = Annotated[Nivel, Field(
    description="Nivel de inferencia: nacional, area (urbano/rural), region_natural o departamento.")]
AnioArg = Annotated[int | None, Field(
    description="Año de la ENAHO (2021-2025). Si se omite, se usa el más reciente.")]


INSTRUCCIONES = """\
Eres un asistente que consulta indicadores oficiales de la Encuesta Nacional de Hogares (ENAHO)
del INEI a través de la API del servicio estadístico ENAHO (PEU-CD, Grupo 3).

Reglas:
1. Nunca des una cifra que no provenga de una herramienta de este servidor. Si no puedes
   obtenerla, dilo.
2. Para encontrar indicadores no pidas el catálogo completo: usa buscar_indicadores con
   palabras clave (y listar_temas si necesitas orientarte). Antes de un cálculo, si no
   conoces los niveles permitidos o si admite cruce o desglose, usa detalle_indicador.
3. Acompaña cada estimación con su intervalo de confianza al 95 %. Si "referencial" es true
   (CV > 15 %), advierte que la estimación es referencial y debe usarse con cautela.
4. No afirmes que dos valores son diferentes (entre años, ámbitos o grupos) si sus intervalos
   de confianza se superponen; di que la diferencia no es concluyente.
5. Cita la fuente así: "INEI - ENAHO <año>, versión de datos <versión>", usando el bloque "fuente".
6. Los niveles de inferencia son: nacional, area (urbano/rural), region_natural y departamento.
   No hay datos por provincia ni distrito.
7. Si una herramienta devuelve un error con los valores válidos, corrige la consulta y reintenta.
"""


def create_server(client: EnahoClient | None = None) -> MCPServer:
    api = client or EnahoClient()
    mcp = MCPServer(
        name="enaho-mcp",
        title="Indicadores ENAHO (INEI)",
        description="Consulta de indicadores de la ENAHO 2021-2025 con diseño muestral y medidas de precisión.",
        instructions=INSTRUCCIONES,
        version="0.1.0",
    )
    ro = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=True)

    async def call(path: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            return await api.get(path, params)
        except EnahoAPIError as e:
            raise ToolError(error_hint(e)) from e

    estado: dict[str, Any] = {"firma": None, "indice": None}

    async def indice() -> CatalogIndex:
        """Índice del catálogo; se reconstruye solo si la API devuelve otro catálogo."""
        ind = await call("/indicators", {})
        data = ind.get("data", []) or []
        f = firma(data)
        if estado["firma"] != f:
            estado["firma"], estado["indice"] = f, CatalogIndex(data)
        return estado["indice"]

    async def validar(indicador: str) -> None:
        """Rechaza IDs inexistentes antes de llamar a la API, con sugerencias."""
        try:
            idx = await indice()
        except ToolError:
            return  # si el catálogo no responde, que decida la API
        if len(idx) and indicador not in idx:
            sug = idx.sugerir(indicador)
            pista = f" ¿Quisiste decir: {', '.join(sug)}?" if sug else ""
            raise ToolError(f"No existe el indicador '{indicador}'.{pista} "
                            "Usa buscar_indicadores para encontrar el identificador.")

    async def anios_y_niveles() -> tuple[list[Any], list[Any]]:
        lv = await call("/levels", {})
        yr = await call("/years", {})
        return yr.get("data", []) or [], lv.get("data", []) or []

    @mcp.tool(annotations=ro, structured_output=False)
    async def listar_temas() -> str:
        """Punto de partida: temas del catálogo ENAHO con su número de indicadores, años con
        datos y niveles de inferencia. Respuesta corta; no lista indicadores."""
        idx = await indice()
        anios, niveles = await anios_y_niveles()
        lineas = [f"{len(idx)} indicadores en {len(idx.temas())} temas (tema|n):"]
        lineas += [f"{t}|{n}" for t, n in idx.temas()]
        lineas.append("anios: " + ", ".join(str(a.get("year")) for a in anios))
        lineas.append("niveles: " + ", ".join(str(n.get("level")) for n in niveles))
        lineas.append("condiciones_pobreza: Pobre extremo, Pobre no extremo, No pobre")
        lineas.append("Siguiente paso: buscar_indicadores(texto, tema).")
        return "\n".join(lineas)

    @mcp.tool(annotations=ro, structured_output=False)
    async def buscar_indicadores(
        texto: Annotated[str, Field(
            description="Palabras clave en lenguaje natural, p. ej. 'desempleo', 'agua potable', "
                        "'seguro de salud'. Tolera tildes, plurales, sinónimos y errores de tipeo. "
                        "Vacío para listar un tema completo.")] = "",
        tema: Annotated[str | None, Field(
            description="Filtra por tema (ver listar_temas), p. ej. 'Empleo'.")] = None,
        solo_cruzables: Annotated[bool, Field(
            description="true para devolver solo indicadores que admiten cruce por pobreza.")] = False,
        nivel: Annotated[Nivel | None, Field(
            description="Devuelve solo indicadores publicados a ese nivel.")] = None,
        limite: Annotated[int, Field(ge=1, le=25, description="Máximo de resultados (1-25).")] = 10,
        desde: Annotated[int, Field(ge=0, description="Desplazamiento para paginar.")] = 0,
    ) -> str:
        """Busca indicadores ENAHO y devuelve solo las mejores coincidencias en formato
        compacto (id|titulo|tema|niveles). Úsalo para obtener el identificador antes de
        consultar; no pidas el catálogo completo."""
        idx = await indice()
        r = idx.buscar(texto, tema=tema, solo_cruzables=solo_cruzables, nivel=nivel,
                       limite=limite, desde=desde)
        if not r.items:
            temas = ", ".join(t for t, _ in idx.temas())
            return (f"Sin resultados para '{texto}'"
                    f"{f' en el tema {tema}' if tema else ''}. "
                    f"Prueba otras palabras o un tema: {temas}.")
        lineas = [f"{len(r.items)} de {r.total} (id|titulo|tema|niveles):"]
        for it in r.items:
            niv = it["niveles"]
            niv_txt = "todos" if len(niv) >= 4 else ",".join(niv)
            lineas.append(f"{it['id']}|{it['titulo']}|{it['tema']}|{niv_txt}")
        if desde + len(r.items) < r.total:
            lineas.append(f"Hay más: usa desde={desde + len(r.items)}.")
        return "\n".join(lineas)

    @mcp.tool(annotations=ro, structured_output=False)
    async def detalle_indicador(indicador: IndicadorArg) -> str:
        """Ficha de un indicador: definición, población de referencia, unidad, niveles
        permitidos, si admite cruce por pobreza o desglose por categorías, y fuente oficial."""
        await validar(indicador)
        idx = await indice()
        return dump(idx.ficha(indicador))

    @mcp.tool(annotations=ro, structured_output=False)
    async def estimar_indicador(indicador: IndicadorArg, nivel: NivelArg = "nacional",
                                anio: AnioArg = None) -> str:
        """Calcula un indicador de la ENAHO para un año y nivel geográfico, con error estándar,
        coeficiente de variación, intervalo de confianza al 95 % y tamaño muestral. Con un
        nivel desagregado devuelve una fila por ámbito (p. ej., una por departamento).
        Ejemplo: incidencia de pobreza total nacional en 2024."""
        await validar(indicador)
        data = await call("/estimates", {"indicator": indicador, "level": nivel, "year": anio})
        return dump(format_result(data, indicador=indicador, nivel=nivel, anio=anio))

    @mcp.tool(annotations=ro, structured_output=False)
    async def cruzar_por_pobreza(indicador: IndicadorArg, nivel: NivelArg = "nacional",
                                 anio: AnioArg = None) -> str:
        """Calcula un indicador desagregado por condición de pobreza (pobre extremo, pobre no
        extremo, no pobre) y, si el nivel no es nacional, también por ámbito. Solo para
        indicadores con cruce_por_pobreza = true (no aplica a pobreza_total, pobreza_extrema
        ni gasto_pc). Ejemplo: hogares con agua por red pública según pobreza, por área."""
        await validar(indicador)
        data = await call("/crosstabs", {"indicator": indicador, "cross_by": "pobreza",
                                         "level": nivel, "year": anio})
        return dump(format_result(data, indicador=indicador, nivel=nivel, anio=anio,
                             cruce="condición de pobreza"))

    @mcp.tool(annotations=ro, structured_output=False)
    async def serie_temporal(
        indicador: IndicadorArg,
        anios: Annotated[list[int], Field(min_length=1, max_length=20,
                                          description="Años a consultar, p. ej. [2021, 2022, 2023, 2024, 2025].")],
        nivel: NivelArg = "nacional",
        cruzar_por_pobreza: Annotated[bool, Field(
            description="true para desagregar además por condición de pobreza (solo indicadores cruzables).")] = False,
    ) -> str:
        """Consulta un mismo indicador para varios años (misma metodología), con medidas de
        precisión por año. Útil para evolución y tendencias. Compara años solo si sus
        intervalos de confianza no se superponen."""
        await validar(indicador)
        params = {"indicator": indicador, "level": nivel,
                  "years": ",".join(str(a) for a in sorted(set(anios))),
                  "cross_by": "pobreza" if cruzar_por_pobreza else None}
        data = await call("/series", params)
        return dump(format_result(data, indicador=indicador, nivel=nivel, anios=sorted(set(anios)),
                             cruce="condición de pobreza" if cruzar_por_pobreza else None))

    @mcp.tool(annotations=ro, structured_output=False)
    async def distribucion_categorias(
        indicador: IndicadorArg,
        nivel: NivelArg = "nacional",
        anio: AnioArg = None,
        subambito: Annotated[str | None, Field(
            description="Ámbito específico dentro del nivel, p. ej. 'Urbano', 'Rural', 'Sierra' o 'Cusco'. Requiere un nivel distinto de nacional.")] = None,
        condicion_pobreza: Annotated[CondicionPobreza | None, Field(
            description="Restringe a una condición de pobreza (solo indicadores cruzables).")] = None,
    ) -> str:
        """Calcula la distribución porcentual por categorías de origen de un indicador (por
        ejemplo, las formas de abastecimiento de agua), con medidas de precisión. Solo para
        indicadores con desglose_por_categorias = true. Puede restringirse a un subámbito y a
        una condición de pobreza."""
        if subambito and nivel == "nacional":
            raise ToolError("Para usar subambito indica un nivel distinto de nacional "
                            "(area, region_natural o departamento).")
        await validar(indicador)
        data = await call("/distribution", {"indicator": indicador, "level": nivel, "year": anio,
                                            "subgroup": subambito, "cross_value": condicion_pobreza})
        return dump(format_result(data, indicador=indicador, nivel=nivel, anio=anio,
                             subambito=subambito, condicion_pobreza=condicion_pobreza))

    @mcp.resource("enaho://catalogo", name="catalogo_enaho", mime_type="application/json",
                  description="Catálogo completo (fichas de todos los indicadores). Para el LLM es preferible buscar_indicadores.")
    async def recurso_catalogo() -> str:
        idx = await indice()
        return dump([idx.ficha(i) for i in (d.get("id") for d in idx.indicadores) if i in idx])

    @mcp.prompt(name="ficha_indicador",
                description="Elabora una ficha breve de un indicador: definición, evolución 2021-2025, brechas y precisión.")
    def ficha_indicador(indicador: str, nivel: str = "area") -> str:
        return (
            f"Elabora una ficha del indicador '{indicador}' de la ENAHO.\n"
            "1. Usa detalle_indicador para obtener su definición, población de referencia y niveles permitidos.\n"
            "2. Usa serie_temporal a nivel nacional para 2021-2025.\n"
            f"3. Usa estimar_indicador con nivel '{nivel}' para el año más reciente "
            "(si el nivel no está permitido, usa el más desagregado que sí lo esté).\n"
            "4. Si el indicador admite cruce, usa cruzar_por_pobreza a nivel nacional.\n"
            "Redacta: definición, evolución (indicando si los cambios son concluyentes según los IC), "
            "brechas por ámbito y por pobreza, advertencias de precisión y la fuente."
        )

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor MCP para la API de indicadores ENAHO")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = create_server()
    if args.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
