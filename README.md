# MCP_API_INDICADORES
MCP para la API desarrollada con indicadores de la ENAHO

Servidor **MCP** (Model Context Protocol) que permite a un LLM (Claude Desktop u otro cliente
compatible) consultar la API del servicio estadístico de indicadores de la ENAHO desarrollado
por el Grupo 3 del PEU-CD (INEI): [INEI-Backend](https://github.com/JeanPBv/INEI-Backend).

```
Usuario → LLM → enaho-mcp → API ENAHO (FastAPI) → motor R (survey) → bases .rds
```

El servidor **no calcula nada**: cada cifra sale de la API, igual que en el portal web
(https://indicadores-enaho.vercel.app/). Así, portal, API y LLM entregan los mismos resultados.

## Herramientas

| Herramienta | Endpoint | Uso |
|---|---|---|
| `explorar_catalogo` | `/indicators`, `/levels`, `/years` | Indicadores, niveles permitidos, años disponibles |
| `estimar_indicador` | `/estimates` | Un indicador por año y nivel geográfico |
| `cruzar_por_pobreza` | `/crosstabs` | Indicador según condición de pobreza (y ámbito) |
| `serie_temporal` | `/series` | Mismo indicador para varios años |
| `distribucion_categorias` | `/distribution` | Distribución por categorías (p. ej. fuentes de agua) |

Además:

- **Recurso** `enaho://catalogo`: catálogo completo en JSON.
- **Prompt** `ficha_indicador`: guía al LLM para elaborar una ficha (definición, evolución, brechas, precisión).
- **Instrucciones del servidor**: no inventar cifras, informar el IC al 95 %, advertir las
  estimaciones referenciales (CV > 15 %), no afirmar diferencias si los IC se superponen y citar
  la fuente (INEI - ENAHO, año y versión de datos).

Cada resultado incluye: estimación, error estándar, CV, IC 95 %, tamaño muestral, marca
`referencial` y un bloque `fuente`. Los errores de la API (400/404/422) se devuelven como
mensajes con los valores válidos, para que el LLM corrija la consulta por sí mismo.

## Instalación (Windows)

Requiere Python 3.10 o superior. Desde la carpeta del proyecto:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

Pruebas (usan una API simulada, no requieren red ni R):

```powershell
pytest
```

## Uso con Claude Desktop

Edita `%APPDATA%\Claude\claude_desktop_config.json` y agrega el servidor (ajusta la ruta):

```json
{
  "mcpServers": {
    "enaho": {
      "command": "C:\\Users\\pchacon\\Proyectos\\MCP_API_INDICADORES\\.venv\\Scripts\\enaho-mcp.exe",
      "env": {
        "ENAHO_API_URL": "https://inei-backend.onrender.com"
      }
    }
  }
}
```

Reinicia Claude Desktop y prueba, por ejemplo:

- "¿Cuál fue la incidencia de pobreza monetaria en 2024 a nivel nacional?"
- "¿Cómo evolucionó la pobreza en el área rural entre 2021 y 2025? ¿Los cambios son significativos?"
- "Compara el acceso a agua por red pública entre pobres y no pobres, por área, en 2025."

Para probar con la API corriendo en tu máquina, usa `ENAHO_API_URL=http://127.0.0.1:8000`.

### Como servicio HTTP (opcional)

```powershell
enaho-mcp --transport streamable-http --host 127.0.0.1 --port 8765
```

El endpoint MCP queda en `http://127.0.0.1:8765/mcp`.

Para inspeccionarlo visualmente: `npx @modelcontextprotocol/inspector .venv\Scripts\enaho-mcp.exe`.

## Configuración

| Variable | Por defecto | Descripción |
|---|---|---|
| `ENAHO_API_URL` | `https://inei-backend.onrender.com` | URL base de la API |
| `ENAHO_API_TIMEOUT` | `90` | Segundos máximos por solicitud (motor R y arranque en frío de Render) |
| `ENAHO_API_RETRIES` | `2` | Reintentos ante 502/503/504 o fallos de conexión |
| `ENAHO_CACHE_TTL` | `3600` | Segundos que se conserva una respuesta en caché |
| `ENAHO_CACHE_MAX` | `512` | Máximo de respuestas en caché |

## Estructura

```
src/enaho_mcp/
├── server.py      # herramientas, recurso, prompt e instrucciones (MCPServer, SDK mcp 2.x)
├── client.py      # cliente HTTP: caché, timeouts, reintentos, errores tipados
├── formatting.py  # salida compacta y mensajes de error accionables
└── config.py      # variables de entorno
tests/             # casos válidos e inválidos de la Tabla 4 del informe
```

## Notas

- Niveles de inferencia: `nacional`, `area`, `region_natural`, `departamento`. No hay provincia ni distrito.
- El catálogo de la API tiene 14 indicadores (incluye `total_hogares`); el servidor los lee en vivo.
- En Render (plan gratuito) la primera consulta tras un período inactivo puede tardar cerca de un minuto.
