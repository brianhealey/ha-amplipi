"""Async client for the AmpliPi HTTP API."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterable
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout
from yarl import URL

from .models import AmpliPiState, parse_state

REQUEST_TIMEOUT = ClientTimeout(total=10)
# The feed sends something at least every 15 seconds.
FEED_TIMEOUT = ClientTimeout(total=None, sock_connect=10, sock_read=40)
# The AmpliPi first downloads and converts the audio.
ANNOUNCE_TIMEOUT = ClientTimeout(total=75)
MAX_EVENT = 4 * 1024 * 1024


class AmpliPiError(Exception):
    """The AmpliPi refused a request; the message says why."""


class AmpliPiConnectionError(AmpliPiError):
    """The AmpliPi could not be reached."""


class NotAnAmpliPiError(AmpliPiError):
    """The host answers, but not like a supported AmpliPi."""


class AmpliPiClient:
    """Talk to one AmpliPi."""

    def __init__(self, session: ClientSession, host: str, port: int) -> None:
        """Initialize the client."""
        self._session = session
        self._base = URL.build(scheme="http", host=host, port=port)

    @property
    def url(self) -> str:
        """Return the address of the web page."""
        return str(self._base)

    async def get_state(self) -> AmpliPiState:
        """Return the current state."""
        return await self._request("GET", "/api")

    async def set_source_stream(
        self, source_id: int, stream_id: int | None
    ) -> AmpliPiState:
        """Choose what a source plays; None for nothing."""
        value = "" if stream_id is None else f"stream={stream_id}"
        return await self._request(
            "PATCH", f"/api/sources/{source_id}", {"input": value}
        )

    async def update_rooms(
        self, room_ids: Iterable[int], **changes: Any
    ) -> AmpliPiState:
        """Change several rooms at once."""
        return await self._request(
            "PATCH", "/api/zones", {"zones": sorted(room_ids), "update": changes}
        )

    async def update_each_room(self, updates: list[dict[str, Any]]) -> AmpliPiState:
        """Change several rooms at once, each in its own way."""
        return await self._request("PATCH", "/api/zones", {"updates": updates})

    async def stream_command(self, stream_id: int, command: str) -> AmpliPiState:
        """Send play, pause, next and so on to a stream."""
        return await self._request("POST", f"/api/streams/{stream_id}/{command}")

    async def announce(
        self, url: str, zone_ids: Iterable[int], volume: float | None
    ) -> AmpliPiState:
        """Play a sound over whatever plays, then put everything back.

        Returns once the AmpliPi has the sound; they play one after another.
        """
        how = {"keep_volume": True} if volume is None else {"vol_f": volume}
        body = {"media": url, "zones": sorted(zone_ids), "wait": False, **how}
        return await self._request("POST", "/api/announce", body, ANNOUNCE_TIMEOUT)

    async def create_temporary_stream(
        self, name: str, kind: str, config: dict[str, Any]
    ) -> AmpliPiState:
        """Add a stream that the AmpliPi removes once it is not used any more."""
        body = {"name": name, "type": kind, "config": {**config, "temporary": True}}
        return await self._request("POST", "/api/stream", body)

    async def set_equalizer(self, source_id: int, enabled: bool) -> AmpliPiState:
        """Turn a source's equalizer on or off, keeping its settings."""
        path = f"/api/sources/{source_id}"
        # A change replaces the whole setting, so take the present one.
        source = await self._fetch(path)
        body = {"eq": {**source["eq"], "enabled": enabled}}
        return await self._request("PATCH", path, body)

    async def load_preset(self, preset_id: int) -> AmpliPiState:
        """Load a preset."""
        return await self._request("POST", f"/api/presets/{preset_id}/load")

    async def get_health(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return the state of the boards, and of the computer on them."""
        return (
            await self._fetch("/api/system/hardware"),
            await self._fetch("/api/system/stats"),
        )

    async def delete_stream(self, stream_id: int) -> AmpliPiState:
        """Remove a stream."""
        return await self._request("DELETE", f"/api/streams/{stream_id}")

    async def get_art(self, stream_id: int) -> tuple[bytes, str]:
        """Return the artwork of what a stream is playing, and its type."""
        try:
            async with self._session.get(
                self._base.with_path(f"/api/streams/{stream_id}/art"),
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise AmpliPiError(f"no artwork: HTTP {response.status}")
                return await response.read(), response.content_type
        except (ClientError, TimeoutError) as err:
            raise AmpliPiConnectionError(str(err) or type(err).__name__) from err

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        limit: ClientTimeout = REQUEST_TIMEOUT,
    ) -> AmpliPiState:
        return _parse(await self._send(method, path, body, limit))

    async def _fetch(self, path: str) -> dict[str, Any]:
        """Return an answer that is not the whole state."""
        try:
            answer = json.loads(await self._send("GET", path))
        except ValueError as err:
            raise AmpliPiError(f"unexpected answer from {path}") from err
        if not isinstance(answer, dict):
            raise AmpliPiError(f"unexpected answer from {path}")
        return answer

    async def _send(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        limit: ClientTimeout = REQUEST_TIMEOUT,
    ) -> str:
        try:
            async with self._session.request(
                method,
                self._base.with_path(path),
                json=body,
                timeout=limit,
                allow_redirects=False,
            ) as response:
                raw = await response.text()
                status = response.status
        except (ClientError, TimeoutError) as err:
            raise AmpliPiConnectionError(str(err) or type(err).__name__) from err
        if status >= 400:
            raise AmpliPiError(_error_text(raw) or f"HTTP {status}")
        return raw

    async def events(self) -> AsyncIterator[AmpliPiState]:
        """Yield the state now and after every change, until the feed ends."""
        try:
            async with self._session.get(
                self._base.with_path("/api/subscribe"),
                timeout=FEED_TIMEOUT,
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise AmpliPiConnectionError(f"event feed: HTTP {response.status}")
                buffer = bytearray()
                async for chunk in response.content.iter_any():
                    buffer += chunk
                    while (end := buffer.find(b"\n")) >= 0:
                        line = bytes(buffer[:end])
                        del buffer[: end + 1]
                        if line.startswith(b"data: "):
                            yield _parse(line[6:].decode())
                    if len(buffer) > MAX_EVENT:
                        raise AmpliPiConnectionError("event feed: event too large")
        except (ClientError, TimeoutError) as err:
            raise AmpliPiConnectionError(str(err) or type(err).__name__) from err


def _parse(raw: str) -> AmpliPiState:
    try:
        return parse_state(json.loads(raw))
    except (ValueError, KeyError, TypeError, AttributeError) as err:
        raise NotAnAmpliPiError("unexpected answer") from err


def _error_text(raw: str) -> str | None:
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    for key in ("message", "detail", "error"):
        if isinstance(data.get(key), str):
            return data[key]
    return None
