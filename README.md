# MCP_API_INDICADORES
MCP para la API desarrollada con indicadores de la ENAHO

Servidor **MCP** (Model Context Protocol) que permite a un LLM (Claude Desktop u otro cliente
compatible) consultar la API del servicio estadístico de indicadores de la ENAHO desarrollado
por el Grupo 3 del PEU-CD (INEI):

- API (backend): [INEI-Backend-main](https://github.com/RosmeryEspinoza03/INEI-Backend-main)
- Portal (frontend): [INEI-Frontend-main](https://github.com/RosmeryEspinoza03/INEI-Frontend-main)

Esos repositorios reemplazan a los de `JeanPBv/INEI-Backend` y `JeanPBv/INEI-Frontend`, con el mismo
código. El MCP no depende del repositorio, sino de la API desplegada (`ENAHO_API_URL`).

```
Usuario → LLM → enaho-mcp → API ENAHO (FastAPI) → motor R (survey) → bases .rds
```

El servidor **no calcula nada**: cada cifra sale de la API, igual que en el portal web
(https://indicadores-enaho.vercel.app/). Así, portal, API y LLM entregan los mismos resultados.

## Herramientas

| Herramienta | Endpoint | Uso |
|---|---|---|
| `listar_temas` | `/indicators`, `/levels`, `/years` | Temas con su número de indicadores, años y niveles (no lista indicadores) |
| `buscar_indicadores` | `/indicators` (en caché) | Búsqueda por texto: devuelve solo las N mejores coincidencias `id\|titulo\|tema\|niveles` |
| `detalle_indicador` | `/indicators` (en caché) | Ficha de un indicador: definición, población, niveles, cruce, desglose, fuente |
| `estimar_indicador` | `/estimates` | Un indicador por año y nivel geográfico |
| `cruzar_por_pobreza` | `/crosstabs` | Indicador según condición de pobreza (y ámbito) |
| `serie_temporal` | `/series` | Mismo indicador para varios años |
| `distribucion_categorias` | `/distribution` | Distribución por categorías (p. ej. fuentes de agua) |

### Catálogo por capas (ahorro de tokens)

El LLM nunca recibe el catálogo completo. Sigue tres pasos: `listar_temas` → `buscar_indicadores`
→ `detalle_indicador`, y luego hace el cálculo. Así, el costo en tokens no crece con el número
de indicadores.

#### Comparativa antes / después (tokens)

Medido con la versión anterior (`explorar_catalogo`) y la actual del servidor, con los campos
reales del catálogo (13 indicadores). Para 1 000 y 2 000 se usaron copias sintéticas de esos
mismos campos. Estimación de ~4 caracteres por token sobre una API simulada: el tokenizador real
puede variar entre 10 % y 20 %, pero las proporciones se mantienen.

**1. Encontrar un indicador** (ubicar el ID y sus restricciones)

| Indicadores | Antes: `explorar_catalogo` | Después: temas + búsqueda + ficha | Ahorro |
|---|---|---|---|
| 13 (hoy) | 3 862 | 219 | 94 % |
| 1 000 | 268 576 (supera el contexto) | 399 | 99,85 % |
| 2 000 | 537 910 (supera el contexto) | 404 | 99,92 % |

Con 2 000 indicadores, el "después" se reparte así: `listar_temas` 80, `buscar_indicadores` 204
y `detalle_indicador` 120. Si el modelo ya sabe qué busca, basta con la búsqueda (~200). Antes, el
catálogo completo superaba la ventana de contexto habitual (200 000 tokens) y, una vez obtenido,
se volvía a enviar en cada turno siguiente de la conversación.

**2. Resultados de estimación** (JSON compacto, sin copia en `structuredContent`)

| Consulta | Antes | Después | Ahorro |
|---|---|---|---|
| `estimar_indicador` nacional (1 fila) | 360 | 152 | 58 % |
| `estimar_indicador` por departamento (25 filas) | 2 630 | 968 | 63 % |

**3. Descripciones de las herramientas** (costo fijo que se envía en cada turno)

| Indicadores | Antes | Después |
|---|---|---|
| 13 (lista fija de 14 IDs) | 1 760 | 1 919 |
| 1 000 (si se mantenía la lista de IDs) | ≈ 18 700 | 1 919 |
| 2 000 (si se mantenía la lista de IDs) | ≈ 35 600 | 1 919 |

Hoy el "después" cuesta ~160 tokens más por turno, por las dos herramientas nuevas, pero ya no
crece. Antes, la lista de IDs aparecía en las 4 herramientas de cálculo y se habría multiplicado.

**4. Flujo típico** (encontrar el indicador y estimarlo a nivel nacional, sin descripciones)

| Indicadores | Antes | Después |
|---|---|---|
| 13 | 4 222 | 371 |
| 1 000 | ≈ 268 900 (no entra) | 551 |
| 2 000 | ≈ 538 300 (no entra) | 556 |

Detalles (`src/enaho_mcp/catalog.py`):

- La búsqueda se resuelve en el servidor y tolera tildes, mayúsculas, plurales, sinónimos
  (`paro` → desempleo, `luz` → eléctrico…) y errores de tipeo. Solo usa la biblioteca estándar:
  con 2 000 indicadores responde en milisegundos.
- El índice se reconstruye solo cuando la API devuelve un catálogo distinto.
- El tema se toma del campo `theme`/`category`/`module` si la API lo envía; si no, se infiere
  por palabras clave (`REGLAS_TEMA`). Al crecer el catálogo, conviene que INEI-Backend agregue
  ese campo, y idealmente `GET /indicators?q=&theme=&limit=&offset=`.
- Las descripciones de las herramientas **no enumeran los identificadores**: se envían al modelo
  en cada turno y crecerían con el catálogo.
- Si el LLM usa un ID inexistente, el servidor lo rechaza antes de llamar a la API y sugiere los
  más parecidos (`¿Quisiste decir: pobreza_total, pobreza_extrema?`).
- Todas las salidas son JSON compacto o texto, sin sangría y sin duplicarse en
  `structuredContent` (el SDK de MCP serializa los `dict` con `indent=2` y además los copia en
  `structuredContent`). Eso ahorra cerca de 60 % en cada resultado de cálculo (ver tabla 2).

Además:

- **Recurso** `enaho://catalogo`: fichas de todos los indicadores (para el cliente o el
  usuario; el LLM debe usar `buscar_indicadores`).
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

### Como servicio HTTP (lo usa el asistente del portal)

```powershell
enaho-mcp --transport streamable-http --host 127.0.0.1 --port 8765
```

El endpoint MCP queda en `http://127.0.0.1:8765/mcp`. Es el modo que usa el **asistente del
portal**: el backend ([INEI-Backend-main](https://github.com/RosmeryEspinoza03/INEI-Backend-main),
`POST /asistente`) se conecta aquí como cliente MCP y le pasa las herramientas a un modelo abierto
en Ollama. El servidor corre **sin estado** (`stateless_http`): cada petición es independiente, así
que se puede reiniciar o replicar sin cortar a los clientes.

Las mismas opciones se pueden dar por variables de entorno (útil en Docker): `ENAHO_MCP_TRANSPORT`,
`ENAHO_MCP_HOST`, `ENAHO_MCP_PORT`. En `127.0.0.1` la protección contra *DNS rebinding* se activa
sola; si lo expones en `0.0.0.0` (p. ej. en un contenedor), indica los hosts aceptados con
`ENAHO_MCP_ALLOWED_HOSTS` (p. ej. `mcp:*,localhost:*`).

### Errores estructurados

Cuando una herramienta falla de forma esperada, el resultado trae `isError: true`, un texto que
orienta al LLM y, además, un bloque `structuredContent` legible por máquina, para que un cliente
reaccione sin interpretar el texto:

```json
{"error": "level_not_allowed", "estado_http": 422, "levels_allowed": ["nacional", "area", "region_natural"]}
```

Códigos: los de la API (`level_not_allowed`, `year_unavailable`, `invalid_level`,
`indicator_not_crossable`, `timeout`…), más `unknown_indicator` (con `sugerencias`) e
`invalid_params`. Con los valores válidos vienen `levels_allowed`, `valid_levels`,
`years_available` o `cross_values`.

Para inspeccionarlo visualmente: `npx @modelcontextprotocol/inspector .venv\Scripts\enaho-mcp.exe`.

## Configuración

| Variable | Por defecto | Descripción |
|---|---|---|
| `ENAHO_API_URL` | `https://inei-backend.onrender.com` | URL base de la API |
| `ENAHO_API_TIMEOUT` | `90` | Segundos máximos por solicitud (motor R y arranque en frío de Render) |
| `ENAHO_API_RETRIES` | `2` | Reintentos ante 502/503/504 o fallos de conexión |
| `ENAHO_CACHE_TTL` | `3600` | Segundos que se conserva una respuesta en caché |
| `ENAHO_CACHE_MAX` | `512` | Máximo de respuestas en caché |
| `ENAHO_MCP_TRANSPORT` | `stdio` | `stdio` o `streamable-http` |
| `ENAHO_MCP_HOST` / `ENAHO_MCP_PORT` | `127.0.0.1` / `8765` | Dirección del modo HTTP |
| `ENAHO_MCP_ALLOWED_HOSTS` | (vacío) | Hosts aceptados en modo HTTP fuera de `127.0.0.1` |

## Estructura

```
src/enaho_mcp/
├── server.py      # herramientas, recurso, prompt e instrucciones (MCPServer, SDK mcp 2.x)
├── catalog.py     # índice del catálogo: temas, búsqueda, sugerencias y fichas compactas
├── client.py      # cliente HTTP: caché, timeouts, reintentos, errores tipados
├── formatting.py  # salida compacta y mensajes de error accionables
└── config.py      # variables de entorno
tests/             # casos válidos e inválidos de la Tabla 4 del informe
```

## Notas

- Niveles de inferencia: `nacional`, `area`, `region_natural`, `departamento`. No hay provincia ni distrito.
- El servidor lee el catálogo en vivo desde `/indicators`, así que muestra lo que tenga la API
  desplegada. Al 07/12/2026, la API de Render devolvía **13 indicadores**, mientras que el
  `catalog/indicators.yaml` del repositorio tiene **14** (incluye `total_hogares`). La versión
  desplegada no corresponde al código actual del repositorio.
- El repositorio del backend ya no versiona las bases `.rds` y su `Dockerfile` las copia dentro de
  la imagen. Si la API se vuelve a desplegar desde ese repositorio sin las bases, todas las
  herramientas de cálculo devolverán error, aunque `listar_temas` y `buscar_indicadores` funcionen.
- Para probar contra la API local: `ENAHO_API_URL=http://127.0.0.1:8000`. Si la API local usa otra
  versión de R, configura `RSCRIPT` en el backend (ver su README).
- Rama `diseño-asistente`: creada en GitHub; al 07/12/2026 apunta al mismo commit que `main`.
- En Render (plan gratuito) la primera consulta tras un período inactivo puede tardar cerca de un minuto.
