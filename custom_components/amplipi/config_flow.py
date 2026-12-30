"""Setting up an AmpliPi."""

from __future__ import annotations

from ipaddress import ip_address
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from yarl import URL

from .client import AmpliPiClient, AmpliPiError, NotAnAmpliPiError
from .const import (
    CONF_LINKED_INPUTS,
    CONF_ZONES,
    DEFAULT_PORT,
    DOMAIN,
    LOGGER,
    SUBENTRY_ROOM,
)
from .coordinator import AmpliPiConfigEntry

TITLE = "AmpliPi"


class AmpliPiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Find or enter an AmpliPi."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._found: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> AmpliPiOptionsFlow:
        """Return the options flow."""
        return AmpliPiOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return what can be added to an AmpliPi."""
        return {SUBENTRY_ROOM: CombinedRoomFlow}

    async def _probe(self, data: dict[str, Any]) -> tuple[str | None, dict[str, str]]:
        """Return the unit's id, or the errors to show."""
        try:
            data.update(_address(data[CONF_HOST], data[CONF_PORT]))
        except ValueError:
            return None, {"base": "cannot_connect"}
        client = AmpliPiClient(
            async_get_clientsession(self.hass), data[CONF_HOST], data[CONF_PORT]
        )
        try:
            return (await client.get_state()).uid, {}
        except NotAnAmpliPiError:
            return None, {"base": "not_amplipi"}
        except AmpliPiError as err:
            LOGGER.debug("Cannot connect to %s: %s", data[CONF_HOST], err)
            return None, {"base": "cannot_connect"}

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle an AmpliPi found on the network."""
        self._found = {
            CONF_HOST: discovery_info.host,
            CONF_PORT: discovery_info.port or DEFAULT_PORT,
        }
        if not (uid := discovery_info.properties.get("uid")):
            return self.async_abort(reason="not_amplipi")
        await self.async_set_unique_id(uid)
        self._abort_if_unique_id_configured(updates=self._found, reload_on_update=False)

        found_uid, errors = await self._probe(self._found)
        if errors:
            return self.async_abort(reason=errors["base"])
        if found_uid != uid:
            return self.async_abort(reason="not_amplipi")
        self.context["title_placeholders"] = {"host": self._found[CONF_HOST]}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before adding a unit that was found."""
        if user_input is not None:
            return self.async_create_entry(title=TITLE, data=self._found)
        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"host": self._found[CONF_HOST]},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle an address typed by the user."""
        errors: dict[str, str] = {}
        if user_input is not None:
            uid, errors = await self._probe(user_input)
            if uid:
                await self.async_set_unique_id(uid, raise_on_progress=False)
                self._abort_if_unique_id_configured(
                    updates=user_input, reload_on_update=False
                )
                return self.async_create_entry(title=TITLE, data=user_input)
        return self.async_show_form(
            step_id="user", data_schema=_schema(user_input), errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            uid, errors = await self._probe(user_input)
            if uid:
                await self.async_set_unique_id(uid)
                self._abort_if_unique_id_mismatch(reason="different_amplipi")
                return self.async_update_and_abort(entry, data_updates=user_input)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_schema(user_input or dict(entry.data)),
            errors=errors,
        )


def _address(text: str, port: int) -> dict[str, Any]:
    """Return host and port, also from an address copied from a browser."""
    text = text.strip()
    try:
        return {CONF_HOST: str(ip_address(text)), CONF_PORT: port}
    except ValueError:
        url = URL(text if "://" in text else f"http://{text}")
    if not url.host:
        raise ValueError("no host")
    return {CONF_HOST: url.host, CONF_PORT: url.explicit_port or port}


class AmpliPiOptionsFlow(OptionsFlow):
    """Say what is connected to the analog inputs."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the player behind each input."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        # Labelled by name, as people know the inputs; stored by ID.
        streams = self.config_entry.runtime_data.data.playable_streams()
        inputs = {name: s.id for name, s in streams.items() if s.is_analog}
        if not inputs:
            return self.async_abort(reason="no_inputs")
        if user_input is not None:
            links = {str(inputs[n]): entity for n, entity in user_input.items()}
            return self.async_create_entry(data={CONF_LINKED_INPUTS: links})

        registry = er.async_get(self.hass)
        own = [e.entity_id for e in registry.entities.values() if e.platform == DOMAIN]
        selector = EntitySelector(
            EntitySelectorConfig(
                filter={"domain": "media_player"}, exclude_entities=own
            )
        )
        linked = self.config_entry.options.get(CONF_LINKED_INPUTS, {})
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        name,
                        description={"suggested_value": linked.get(str(stream_id))},
                    ): selector
                    for name, stream_id in inputs.items()
                }
            ),
        )


class CombinedRoomFlow(ConfigSubentryFlow):
    """Make several zones one room."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a room."""
        return self._async_step(None, user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change a room."""
        return self._async_step(self._get_reconfigure_subentry(), user_input)

    def _async_step(
        self, room: ConfigSubentry | None, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        entry: AmpliPiConfigEntry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        taken = {
            zone_id
            for other in entry.subentries.values()
            if room is None or other.subentry_id != room.subentry_id
            for zone_id in other.data.get(CONF_ZONES, ())
        }
        zones = {
            str(zone.id): zone.name
            for zone in entry.runtime_data.data.zones.values()
            if not zone.disabled and zone.id not in taken
        }
        if len(zones) < 2:
            return self.async_abort(reason="not_enough_zones")

        errors: dict[str, str] = {}
        if user_input is not None:
            chosen = [i for i in zones if i in user_input[CONF_ZONES]]
            if len(chosen) > 1:
                names = [zones[i] for i in chosen]
                title = (
                    user_input.get(CONF_NAME, "").strip()
                    or _shared_name(names)
                    or " + ".join(names)
                )
                data = {CONF_ZONES: [int(i) for i in chosen]}
                if room is None:
                    return self.async_create_entry(title=title, data=data)
                return self.async_update_and_abort(entry, room, title=title, data=data)
            errors[CONF_ZONES] = "choose_two"
            suggested = user_input
        elif room is not None:
            ids = [str(i) for i in room.data[CONF_ZONES]]
            suggested = {
                CONF_NAME: room.title,
                CONF_ZONES: [i for i in ids if i in zones],
            }
        else:
            suggested = {CONF_ZONES: _likely_room(zones)}

        schema = vol.Schema(
            {
                vol.Required(CONF_ZONES): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=zone_id, label=name)
                            for zone_id, name in zones.items()
                        ],
                        multiple=True,
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                vol.Optional(CONF_NAME): TextSelector(),
            }
        )
        return self.async_show_form(
            step_id="user" if room is None else "reconfigure",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )


def _shared_name(names: list[str]) -> str:
    """Return "Living Room" for "Living Room Front" and "Living Room Back"."""
    words = []
    for same in zip(*(name.split() for name in names), strict=False):
        if len({word.casefold() for word in same}) > 1:
            break
        words.append(same[0])
    return " ".join(words)


def _likely_room(zones: dict[str, str]) -> list[str]:
    """Return the zones whose names differ only in the last word."""
    by_start: dict[str, list[str]] = {}
    for zone_id, name in zones.items():
        start, _, end = name.casefold().rpartition(" ")
        # "Zone 1" and "Zone 2" are names nobody chose.
        if start and not end.isdigit():
            by_start.setdefault(start, []).append(zone_id)
    return next((ids for ids in by_start.values() if len(ids) > 1), [])


def _schema(values: dict[str, Any] | None) -> vol.Schema:
    values = values or {}
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=values.get(CONF_HOST, vol.UNDEFINED)): str,
            vol.Required(
                CONF_PORT, default=values.get(CONF_PORT, DEFAULT_PORT)
            ): vol.All(int, vol.Range(min=1, max=65535)),
        }
    )
