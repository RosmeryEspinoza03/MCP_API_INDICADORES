"""Servidor MCP para la API de indicadores ENAHO (proyecto del Grupo 3, PEU-CD INEI).

Expone 7 herramientas, un recurso con el catálogo y un prompt. Toda cifra sale de
la API: este servidor solo traduce, valida y da formato.

El catálogo se entrega por capas (listar_temas -> buscar_indicadores ->
detalle_indicador) para que el costo en tokens no crezca con el número de
indicadores. Las salidas son JSON o texto compactos, sin sangría.
"""
from __future__ import annotations

import argparse
import functools
import os
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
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


# Campos del error de la API que se copian al bloque estructurado (valores válidos).
CAMPOS_ERROR = ("levels_allowed", "valid_levels", "years_available", "cross_values")


class FalloHerramienta(ToolError):
    """Error esperado de una herramienta, con datos legibles por máquina.

    El texto orienta al LLM; ``datos`` viaja en ``structuredContent`` para que un
    cliente (p. ej. el backend del portal) reaccione sin interpretar el texto:
    ``{"error": "level_not_allowed", "levels_allowed": [...]}``.
    """

    def __init__(self, mensaje: str, datos: dict[str, Any]):
        super().__init__(mensaje)
        self.datos = datos


def con_errores(fn):
    """Convierte FalloHerramienta en un CallToolResult con is_error y structuredContent."""
    @functools.wraps(fn)
    async def envoltura(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except FalloHerramienta as f:
            return CallToolResult(content=[TextContent(type="text", text=str(f))],
                                  structured_content=f.datos, is_error=True)
    return envoltura


def datos_error(e: EnahoAPIError) -> dict[str, Any]:
    datos: dict[str, Any] = {"error": e.code}
    if e.status:
        datos["estado_http"] = e.status
    datos.update({k: e.payload[k] for k in CAMPOS_ERROR if k in e.payload})
    return datos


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
            raise FalloHerramienta(error_hint(e), datos_error(e)) from e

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
            raise FalloHerramienta(f"No existe el indicador '{indicador}'.{pista} "
                                   "Usa buscar_indicadores para encontrar el identificador.",
                                   {"error": "unknown_indicator", "sugerencias": sug})

    async def anios_y_niveles() -> tuple[list[Any], list[Any]]:
        lv = await call("/levels", {})
        yr = await call("/years", {})
        return yr.get("data", []) or [], lv.get("data", []) or []

    @mcp.tool(annotations=ro, structured_output=False)
    @con_errores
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
    @con_errores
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
    @con_errores
    async def detalle_indicador(indicador: IndicadorArg) -> str:
        """Ficha de un indicador: definición, población de referencia, unidad, niveles
        permitidos, si admite cruce por pobreza o desglose por categorías, y fuente oficial."""
        await validar(indicador)
        idx = await indice()
        return dump(idx.ficha(indicador))

    @mcp.tool(annotations=ro, structured_output=False)
    @con_errores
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
    @con_errores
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
    @con_errores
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
    @con_errores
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
            raise FalloHerramienta("Para usar subambito indica un nivel distinto de nacional "
                                   "(area, region_natural o departamento).",
                                   {"error": "invalid_params", "campo": "subambito"})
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
    parser.add_argument("--transport", choices=["stdio", "streamable-http"],
                        default=os.environ.get("ENAHO_MCP_TRANSPORT", "stdio"))
    parser.add_argument("--host", default=os.environ.get("ENAHO_MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ENAHO_MCP_PORT", 8765)))
    args = parser.parse_args()
    server = create_server()
    if args.transport == "stdio":
        server.run("stdio")
        return
    # Hosts aceptados en la cabecera Host (protección contra DNS rebinding). En
    # 127.0.0.1 el SDK ya la activa solo; en Docker (0.0.0.0) se indican aquí,
    # p. ej. ENAHO_MCP_ALLOWED_HOSTS="mcp:*,localhost:*".
    hosts = [h.strip() for h in os.environ.get("ENAHO_MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    seguridad = TransportSecuritySettings(allowed_hosts=hosts) if hosts else None
    # Sin estado: cada petición es independiente (los datos no dependen de la sesión),
    # así el servicio se puede reiniciar o replicar sin cortar a los clientes.
    server.run("streamable-http", host=args.host, port=args.port, stateless_http=True,
               transport_security=seguridad)


if __name__ == "__main__":
    main()
