"""Configuración del servidor enaho-mcp, leída de variables de entorno."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # URL base de la API ENAHO del Grupo 3 (sin barra final).
    api_url: str = "https://inei-backend.onrender.com"
    # Tiempo máximo por solicitud. El motor R y el arranque en frío de Render
    # pueden tardar, por eso el valor por defecto es generoso.
    timeout: float = 90.0
    # Reintentos ante 502/503/504 o fallos de conexión.
    retries: int = 2
    # Caché local de respuestas (los datos son anuales y versionados).
    cache_ttl: float = 3600.0
    cache_max: int = 512

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            api_url=os.environ.get("ENAHO_API_URL", cls.api_url).rstrip("/"),
            timeout=_float("ENAHO_API_TIMEOUT", cls.timeout),
            retries=max(0, _int("ENAHO_API_RETRIES", cls.retries)),
            cache_ttl=_float("ENAHO_CACHE_TTL", cls.cache_ttl),
            cache_max=max(0, _int("ENAHO_CACHE_MAX", cls.cache_max)),
        )
