"""Authentication and blocking calls, built on garmin_personal_api's public API."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

from garmin_personal_api import (
    GarminPersonalApiClient,
    HttpError,
    PersonalApiAuthenticator,
    resolve_api_key,
)


def _default_authenticate(force_refresh: bool) -> str:
    """Return a bearer token, reusing the library's on-disk cache unless refreshing."""
    api_key = resolve_api_key()
    with PersonalApiAuthenticator() as authenticator:
        return authenticator.obtain_token(api_key, force_refresh=force_refresh).access_token


class GarminService:
    """Holds one client and runs its methods, refreshing the token once on HTTP 401."""

    def __init__(
        self,
        authenticate: Callable[[bool], str] = _default_authenticate,
        client_factory: Callable[[str], Any] = GarminPersonalApiClient,
    ) -> None:
        self._authenticate = authenticate
        self._client_factory = client_factory
        self._client: Any = None
        self._lock = threading.Lock()

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = self._client_factory(self._authenticate(False))
        return self._client

    def _refresh_client(self) -> Any:
        token = self._authenticate(True)
        if self._client is None:
            self._client = self._client_factory(token)
        else:
            self._client.update_bearer_token(token)
        return self._client

    def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Call a client method (blocking). On HTTP 401, get a fresh token and retry once."""
        with self._lock:
            client = self._get_client()
            try:
                return getattr(client, method)(*args, **kwargs)
            except HttpError as exc:
                if exc.status_code != 401:
                    raise
            client = self._refresh_client()
            return getattr(client, method)(*args, **kwargs)

    async def acall(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Run :meth:`call` in a worker thread."""
        return await asyncio.to_thread(self.call, method, *args, **kwargs)
