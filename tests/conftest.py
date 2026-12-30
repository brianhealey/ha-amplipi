"""A small AmpliPi that behaves like the real one, and a set-up integration."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from copy import deepcopy
from typing import Any

import pytest
from aiohttp import web
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.amplipi.const import DOMAIN

UID = "0123456789abcdef"


def initial_state() -> dict[str, Any]:
    """Return four sources, four rooms (one unused) and some streams."""

    def stream(sid: int, name: str, kind: str, **info: Any) -> dict[str, Any]:
        return {"id": sid, "name": name, "type": kind, "disabled": False, "info": info}

    return {
        "info": {"uid": UID, "version": "0.7.0", "offline": False},
        "sources": [{"id": i, "name": f"Source {i}", "input": ""} for i in range(4)],
        "zones": [
            {
                "id": i,
                "name": name,
                "source_id": -1,
                "mute": True,
                "vol": -40,
                "vol_f": 0.5,
                "disabled": name == "Zone 4",
            }
            for i, name in enumerate(["Kitchen", "Study", "Patio", "Zone 4"])
        ],
        "groups": [],
        "presets": [],
        "streams": [
            {**stream(996, "Sonos", "rca", state="playing"), "input_index": 0},
            {**stream(997, "Input 2", "rca", state="playing"), "input_index": 1},
            stream(995, "Aux", "aux", state="playing"),
            stream(1, "AirPlay", "airplay", state="connected"),
            stream(
                2,
                "Spotify",
                "spotify_connect",
                state="playing",
                track="Song",
                artist="Artist",
                album="Album",
                supported_cmds=[
                    "play",
                    "pause",
                    "next",
                    "prev",
                    "seek",
                    "shuffle",
                    "repeat",
                ],
                duration=200,
                position=10.5,
                position_updated_at="2026-12-30T01:23:00.621012463Z",
                shuffle=True,
                repeat="all",
                img_url="https://example.com/a.jpg",
                art_id="aaa",
            ),
            stream(3, "Pandora", "pandora", state="error", error="No login saved"),
            stream(4, "Radio", "internet_radio", state="stopped"),
            stream(5, "Jazz", "internet_radio", state="stopped"),
        ],
    }


class FakeAmpliPi:
    """The parts of the AmpliPi API the integration uses."""

    def __init__(self) -> None:
        """Initialize the fake."""
        self.state = initial_state()
        self.requests: list[tuple[str, str, Any]] = []
        self.feeds: set[asyncio.Queue[str | None]] = set()
        self.fail: str | None = None
        self.art: bytes | None = b"picture"
        self.app = web.Application()
        self.app.router.add_get("/api", self._get)
        self.app.router.add_get("/api/subscribe", self._feed)
        self.app.router.add_patch("/api/zones", self._zones)
        self.app.router.add_patch("/api/sources/{id}", self._source)
        self.app.router.add_get("/api/streams/{id}/art", self._art)
        self.hardware: dict[str, Any] = {
            "units": [
                {
                    "online": True,
                    "temps": {
                        "amp1_c": 40,
                        "amp2_c": 45.5,
                        "psu1_c": 50,
                        "psu2_c": -999,
                    },
                    "fans": {"on": True, "over_temp": False, "failed": False},
                }
            ]
        }
        self.app.router.add_get("/api/system/{what}", self._system)
        self.app.router.add_get("/api/sources/{id}", self._get_source)
        self.app.router.add_post("/api/presets/{id}/load", self._command)
        self.app.router.add_post("/api/announce", self._announce)
        self.app.router.add_post("/api/stream", self._create)
        self.app.router.add_delete("/api/streams/{id}", self._delete)
        self.app.router.add_post("/api/streams/{id}/{cmd}", self._command)

    def zone(self, name: str) -> dict[str, Any]:
        """Return a room's raw state."""
        return next(z for z in self.state["zones"] if z["name"] == name)

    def stream(self, name: str) -> dict[str, Any]:
        """Return a stream's raw state."""
        return next(s for s in self.state["streams"] if s["name"] == name)

    def listen(self, source: int, stream: str | None, *rooms: str) -> None:
        """Put rooms on a source playing a stream."""
        self.state["sources"][source]["input"] = (
            f"stream={self.stream(stream)['id']}" if stream else ""
        )
        for room in rooms:
            self.zone(room).update(source_id=source, mute=False)

    def push(self) -> None:
        """Send the state to every feed."""
        for queue in self.feeds:
            queue.put_nowait(json.dumps(self.state))

    def drop_feeds(self) -> None:
        """End every feed."""
        for queue in self.feeds:
            queue.put_nowait(None)

    async def _get(self, request: web.Request) -> web.Response:
        if self.fail:
            return web.json_response({"message": self.fail}, status=500)
        return web.json_response(self.state)

    async def _system(self, request: web.Request) -> web.Response:
        if request.match_info["what"] == "hardware":
            return web.json_response(self.hardware)
        thermal = {"cpu_temp_c": 44.3, "under_voltage": False}
        return web.json_response({"thermal": thermal})

    async def _get_source(self, request: web.Request) -> web.Response:
        return web.json_response(self.state["sources"][int(request.match_info["id"])])

    async def _art(self, request: web.Request) -> web.Response:
        if self.art is None:
            return web.json_response({"message": "no artwork"}, status=404)
        return web.Response(body=self.art, content_type="image/png")

    async def _feed(self, request: web.Request) -> web.StreamResponse:
        if self.fail:
            return web.Response(status=503)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        self.feeds.add(queue)
        queue.put_nowait(json.dumps(self.state))
        try:
            while (event := await queue.get()) is not None:
                await response.write(f"data: {event}\n\n: ping\n\n".encode())
        finally:
            self.feeds.discard(queue)
        return response

    async def _change(
        self, request: web.Request, body: Any, change: Any
    ) -> web.Response:
        self.requests.append((request.method, request.path, body))
        if self.fail:
            return web.json_response({"message": self.fail}, status=400)
        change()
        self.push()
        return web.json_response(deepcopy(self.state))

    async def _zones(self, request: web.Request) -> web.Response:
        body = await request.json()

        def change() -> None:
            updates = [{**body["update"], "id": i} for i in body.get("zones", [])]
            for update in updates + body.get("updates", []):
                next(z for z in self.state["zones"] if z["id"] == update["id"]).update(
                    update
                )

        return await self._change(request, body, change)

    async def _source(self, request: web.Request) -> web.Response:
        body = await request.json()
        source = self.state["sources"][int(request.match_info["id"])]

        def change() -> None:
            before = self._used()
            source.update(body)
            unused = before - self._used()
            # The AmpliPi removes a temporary stream when it is not used any more.
            self.state["streams"] = [
                s
                for s in self.state["streams"]
                if s["id"] not in unused or not s.get("config", {}).get("temporary")
            ]

        return await self._change(request, body, change)

    def _used(self) -> set[int]:
        inputs = [s["input"] for s in self.state["sources"]]
        return {int(i.removeprefix("stream=")) for i in inputs if i}

    def one_dac(self) -> None:
        """Let only the first source play streams."""
        for source in self.state["sources"]:
            source["has_dac"] = source["id"] == 0
        self.push()

    async def _announce(self, request: web.Request) -> web.Response:
        return await self._change(request, await request.json(), lambda: None)

    async def _create(self, request: web.Request) -> web.Response:
        body = await request.json()
        # An ID is used again once the stream that had it is gone.
        sid = max(999, *(s["id"] for s in self.state["streams"])) + 1
        stream = {"id": sid, "disabled": False, "info": {"state": "playing"}, **body}
        return await self._change(
            request, body, lambda: self.state["streams"].append(stream)
        )

    async def _delete(self, request: web.Request) -> web.Response:
        def change() -> None:
            sid = int(request.match_info["id"])
            self.state["streams"] = [s for s in self.state["streams"] if s["id"] != sid]

        return await self._change(request, None, change)

    async def _command(self, request: web.Request) -> web.Response:
        return await self._change(request, None, lambda: None)


@pytest.fixture
async def amplipi(
    aiohttp_server: Any, socket_enabled: None
) -> AsyncGenerator[FakeAmpliPi]:
    """Return a running fake AmpliPi."""
    fake = FakeAmpliPi()
    server = await aiohttp_server(fake.app)
    fake.host, fake.port = server.host, server.port
    yield fake
    # The server waits for open feeds when it stops.
    fake.fail = "stopped"
    fake.drop_feeds()


@pytest.fixture
def entry(hass: HomeAssistant, amplipi: FakeAmpliPi) -> MockConfigEntry:
    """Return an entry for the fake AmpliPi, not set up yet."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="AmpliPi",
        unique_id=UID,
        data={CONF_HOST: amplipi.host, CONF_PORT: amplipi.port},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> MockConfigEntry:
    """Set up the integration."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def wait_for(condition: Any, timeout: float = 5) -> None:
    """Wait until something is true."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)
