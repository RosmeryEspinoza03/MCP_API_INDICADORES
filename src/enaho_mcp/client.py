"""Cliente HTTP de la API ENAHO: caché, timeouts, reintentos y errores tipados.

El MCP no calcula nada: todas las cifras salen de la API (y, por detrás, del
motor R con el paquete survey), igual que en el portal web.
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Any

import httpx

from .config import Settings

RETRY_STATUS = {502, 503, 504}


class EnahoAPIError(Exception):
    """Error devuelto por la API (o al no poder contactarla)."""

    def __init__(self, status: int | None, code: str, message: str,
                 payload: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.payload = payload or {}


class _TTLCache:
    def __init__(self, max_items: int, ttl: float):
        self.max_items = max_items
        self.ttl = ttl
        self._data: OrderedDict[tuple, tuple[float, Any]] = OrderedDict()

    def get(self, key: tuple) -> Any | None:
        item = self._data.get(key)
        if item is None:
            return None
        ts, value = item
        if time.monotonic() - ts > self.ttl:
            self._data.pop(key, None)
            return None
        self._data.move_to_end(key)
        return value

    def set(self, key: tuple, value: Any) -> None:
        if self.max_items <= 0:
            return
        self._data[key] = (time.monotonic(), value)
        self._data.move_to_end(key)
        while len(self._data) > self.max_items:
            self._data.popitem(last=False)


def _clean(params: dict[str, Any]) -> dict[str, Any]:
    """Quita parámetros vacíos para no mandarlos a la API."""
    return {k: v for k, v in params.items() if v not in (None, "", [])}


class EnahoClient:
    def __init__(self, settings: Settings | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings or Settings.from_env()
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._cache = _TTLCache(self.settings.cache_max, self.settings.cache_ttl)

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self.settings.api_url,
                timeout=httpx.Timeout(self.settings.timeout, connect=20.0),
                transport=self._transport,
                headers={"Accept": "application/json", "User-Agent": "enaho-mcp/0.1"},
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = _clean(params or {})
        key = (path, tuple(sorted((k, str(v)) for k, v in params.items())))
        cached = self._cache.get(key)
        if cached is not None:
            return cached

        last_error: EnahoAPIError | None = None
        for attempt in range(self.settings.retries + 1):
            try:
                resp = await self._client().get(path, params=params)
            except httpx.TimeoutException:
                last_error = EnahoAPIError(
                    None, "timeout",
                    f"La API no respondió en {self.settings.timeout:.0f} s. Puede estar "
                    "iniciándose (arranque en frío) o el motor R está ocupado.")
            except httpx.HTTPError as e:
                last_error = EnahoAPIError(None, "connection_error",
                                           f"No se pudo conectar con la API: {e}")
            else:
                if resp.status_code == 200:
                    data = resp.json()
                    self._cache.set(key, data)
                    return data
                error = self._to_error(resp)
                if resp.status_code not in RETRY_STATUS:
                    raise error
                last_error = error
            if attempt < self.settings.retries:
                await asyncio.sleep(min(2 ** attempt, 8))
        assert last_error is not None
        raise last_error

    @staticmethod
    def _to_error(resp: httpx.Response) -> EnahoAPIError:
        try:
            body = resp.json()
        except ValueError:
            body = {}
        detail = body.get("detail", body) if isinstance(body, dict) else {}
        if isinstance(detail, dict):
            code = str(detail.get("error", f"http_{resp.status_code}"))
            message = str(detail.get("message", resp.text[:300]))
            payload = detail
        else:
            code = f"http_{resp.status_code}"
            message = str(detail) if detail else resp.text[:300]
            payload = {}
        return EnahoAPIError(resp.status_code, code, message, payload)
