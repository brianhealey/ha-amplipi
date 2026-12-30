"""Setting up an AmpliPi."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .client import AmpliPiClient, AmpliPiError, NotAnAmpliPiError
from .const import CONF_LINKED_INPUTS, DEFAULT_PORT, DOMAIN, LOGGER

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

    async def _probe(self, data: dict[str, Any]) -> tuple[str | None, dict[str, str]]:
        """Return the unit's id, or the errors to show."""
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
        self._abort_if_unique_id_configured(updates=self._found)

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
                self._abort_if_unique_id_configured(updates=user_input)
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
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_schema(user_input or dict(entry.data)),
            errors=errors,
        )


class AmpliPiOptionsFlow(OptionsFlowWithReload):
    """Say what is connected to the analog inputs."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the player behind each input."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        state = self.config_entry.runtime_data.data
        # Labelled by name, as people know the inputs; stored by ID.
        inputs = {
            name: stream.id
            for name, stream in state.playable_streams().items()
            if stream.is_analog
        }
        if not inputs:
            return self.async_abort(reason="no_inputs")
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_LINKED_INPUTS: {
                        str(inputs[name]): entity_id
                        for name, entity_id in user_input.items()
                        if entity_id
                    }
                }
            )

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
