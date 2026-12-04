"""Índice del catálogo de indicadores: temas, búsqueda por texto y sugerencias.

Objetivo: que el LLM nunca reciba el catálogo completo. Con 14 indicadores o con
2000, el modelo solo ve los temas, las N mejores coincidencias de una búsqueda o
la ficha de un indicador. La búsqueda se resuelve aquí, en el servidor.

Solo usa la biblioteca estándar (sin dependencias nuevas). Para que siga siendo
rápida con miles de indicadores, la comparación aproximada (difflib) se hace
contra el vocabulario del catálogo, no contra cada indicador.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable

TODOS_LOS_NIVELES = ("nacional", "area", "region_natural", "departamento")

STOPWORDS = {
    "a", "al", "con", "de", "del", "el", "en", "la", "las", "lo", "los", "o", "para",
    "por", "que", "se", "su", "sus", "un", "una", "y", "e", "mas", "segun", "sobre",
    "tasa", "porcentaje", "indicador", "indicadores", "cual", "cuanto", "cuantos",
}

# Variante que escribe el usuario -> término que aparece en el catálogo.
# Ampliar según los nombres de los nuevos indicadores.
SINONIMOS = {
    "paro": "desempleo", "desocupacion": "desempleo", "desocupados": "desempleo",
    "desempleados": "desempleo", "pobres": "pobreza", "indigencia": "extrema",
    "consumo": "gasto", "abastecimiento": "agua", "potable": "agua",
    "alcantarillado": "desague", "saneamiento": "desague", "luz": "electrico",
    "energia": "electrico", "electricidad": "electrico", "alumbrado": "electrico",
    "alfabetizacion": "analfabetismo", "leer": "analfabetismo", "escribir": "analfabetismo",
    "sis": "seguro", "essalud": "seguro", "afiliacion": "seguro", "afiliados": "seguro",
    "informalidad": "informal", "trabajo": "ocupacion", "empleo": "ocupacion",
    "ocupados": "ocupacion", "colegio": "secundaria", "escolar": "asistencia",
    "enfermedad": "cronico", "enfermedades": "cronico", "viviendas": "hogares",
}

# Tema por palabras clave (se usa solo si la API no envía un campo de tema).
# El orden importa: gana la primera regla que coincide.
REGLAS_TEMA: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Pobreza y gasto", ("pobreza", "gasto", "ingreso", "desigualdad", "gini")),
    ("Empleo", ("empleo", "ocupacion", "desempleo", "informal", "pea", "trabajo", "salario")),
    ("Educación", ("educacion", "analfabetismo", "asistencia", "escolar", "secundaria",
                   "primaria", "matricula")),
    ("Salud", ("salud", "seguro", "cronico", "enfermedad", "discapacidad")),
    ("Vivienda y servicios", ("agua", "desague", "electric", "alumbrado", "vivienda",
                              "hogares", "internet", "telefon", "combustible")),
)


def normalizar(texto: str) -> str:
    """Minúsculas, sin tildes y con '_' como espacio."""
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", t.lower().replace("_", " ")).strip()


def tokens(texto: str) -> list[str]:
    out = []
    for tok in normalizar(texto).split():
        tok = SINONIMOS.get(tok, tok)
        if tok not in STOPWORDS and len(tok) > 1:
            out.append(tok)
    return out


def tema_de(ind: dict[str, Any]) -> str:
    for clave in ("theme", "topic", "category", "module", "tema"):
        if ind.get(clave):
            return str(ind[clave])
    texto = normalizar(" ".join(str(ind.get(k) or "") for k in ("id", "title", "official_source")))
    for tema, claves in REGLAS_TEMA:
        if any(c in texto for c in claves):
            return tema
    return "Otros"


@dataclass
class Resultado:
    total: int
    items: list[dict[str, Any]]


@dataclass
class CatalogIndex:
    indicadores: list[dict[str, Any]]
    _por_id: dict[str, dict[str, Any]] = field(init=False, repr=False)
    _tema: dict[str, str] = field(init=False, repr=False)
    _pesos: dict[str, dict[str, float]] = field(init=False, repr=False)
    _vocab: list[str] = field(init=False, repr=False)
    _invertido: dict[str, set[str]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._por_id = {str(d.get("id")): d for d in self.indicadores if d.get("id")}
        self._tema = {i: tema_de(d) for i, d in self._por_id.items()}
        self._pesos = {}
        self._invertido = defaultdict(set)
        for i, d in self._por_id.items():
            pesos: dict[str, float] = {}
            campos = ((i, 3.0), (d.get("title"), 3.0), (self._tema[i], 1.5),
                      (d.get("definition"), 1.0), (d.get("universe"), 0.5))
            for texto, peso in campos:
                for tok in tokens(texto or ""):
                    pesos[tok] = max(pesos.get(tok, 0.0), peso)
            self._pesos[i] = pesos
            for tok in pesos:
                self._invertido[tok].add(i)
        self._vocab = sorted(self._invertido)

    # --- consultas básicas -------------------------------------------------------

    def __len__(self) -> int:
        return len(self._por_id)

    def __contains__(self, indicador: str) -> bool:
        return indicador in self._por_id

    def get(self, indicador: str) -> dict[str, Any] | None:
        return self._por_id.get(indicador)

    def tema(self, indicador: str) -> str:
        return self._tema.get(indicador, "Otros")

    def temas(self) -> list[tuple[str, int]]:
        conteo = Counter(self._tema.values())
        return sorted(conteo.items(), key=lambda kv: (-kv[1], kv[0]))

    # --- búsqueda ------------------------------------------------------------------

    def _coincidencias(self, tok: str) -> dict[str, float]:
        """Términos del vocabulario parecidos a `tok`, con su grado de parecido."""
        out: dict[str, float] = {}
        if tok in self._invertido:
            out[tok] = 1.0
        if len(tok) >= 4:
            for v in self._vocab:
                if v != tok and (v.startswith(tok) or tok.startswith(v)) and len(v) >= 4:
                    out[v] = max(out.get(v, 0.0), 0.8)
        for v in difflib.get_close_matches(tok, self._vocab, n=5, cutoff=0.8):
            r = difflib.SequenceMatcher(None, tok, v).ratio()
            out[v] = max(out.get(v, 0.0), 0.7 * r)
        return out

    def buscar(self, texto: str = "", tema: str | None = None, solo_cruzables: bool = False,
               nivel: str | None = None, limite: int = 10, desde: int = 0) -> Resultado:
        candidatos: Iterable[str] = self._por_id
        if tema:
            t = normalizar(tema)
            candidatos = [i for i in candidatos if t in normalizar(self._tema[i])]
        if solo_cruzables:
            candidatos = [i for i in candidatos if self._por_id[i].get("crossable")]
        if nivel:
            candidatos = [i for i in candidatos if nivel in self.niveles(i)]
        candidatos = list(candidatos)

        q = tokens(texto)
        if not q:
            orden = sorted(candidatos, key=lambda i: (self._tema[i], i))
        else:
            puntaje: dict[str, float] = defaultdict(float)
            permitidos = set(candidatos)
            frase = normalizar(texto)
            for tok in q:
                mejor: dict[str, float] = {}
                for termino, parecido in self._coincidencias(tok).items():
                    for i in self._invertido[termino] & permitidos:
                        mejor[i] = max(mejor.get(i, 0.0), parecido * self._pesos[i][termino])
                for i, p in mejor.items():
                    puntaje[i] += p
            for i in list(puntaje):
                if frase and frase in normalizar(self._por_id[i].get("title", "")):
                    puntaje[i] += 2.0
            orden = sorted(puntaje, key=lambda i: (-puntaje[i], i))

        total = len(orden)
        items = [self.resumen(i) for i in orden[desde:desde + limite]]
        return Resultado(total=total, items=items)

    def sugerir(self, indicador: str, n: int = 5) -> list[str]:
        """IDs parecidos a uno inexistente (por nombre y por texto)."""
        ids = list(self._por_id)
        cerca = difflib.get_close_matches(indicador, ids, n=n, cutoff=0.5)
        for item in self.buscar(indicador, limite=n).items:
            if item["id"] not in cerca:
                cerca.append(item["id"])
        return cerca[:n]

    # --- formatos compactos -------------------------------------------------------

    def niveles(self, indicador: str) -> list[str]:
        d = self._por_id.get(indicador, {})
        return list(d.get("levels_allowed") or TODOS_LOS_NIVELES)

    def resumen(self, indicador: str) -> dict[str, Any]:
        d = self._por_id[indicador]
        return {"id": indicador, "titulo": d.get("title"), "tema": self._tema[indicador],
                "niveles": self.niveles(indicador)}

    def ficha(self, indicador: str) -> dict[str, Any]:
        """Ficha completa, omitiendo valores vacíos y los niveles cuando son todos."""
        d = self._por_id[indicador]
        niveles = self.niveles(indicador)
        ficha = {
            "id": indicador,
            "titulo": d.get("title"),
            "tema": self._tema[indicador],
            "definicion": d.get("definition"),
            "poblacion_referencia": d.get("universe"),
            "tipo": d.get("type"),
            "unidad": d.get("unit"),
            "niveles_permitidos": "todos" if set(niveles) >= set(TODOS_LOS_NIVELES) else niveles,
            "cruce_por_pobreza": bool(d.get("crossable", False)),
            "desglose_por_categorias": bool(d.get("has_breakdown", False)),
            "fuente_oficial": d.get("official_source"),
            "nota": d.get("note") or d.get("notes"),
        }
        return {k: v for k, v in ficha.items() if v not in (None, "", [])}


def firma(indicadores: list[dict[str, Any]]) -> tuple:
    """Identifica una versión del catálogo para reconstruir el índice solo si cambia."""
    return tuple((d.get("id"), d.get("title"), tuple(d.get("levels_allowed") or ()),
                  d.get("crossable"), d.get("has_breakdown")) for d in indicadores)
