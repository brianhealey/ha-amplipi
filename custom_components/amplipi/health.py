"""How the AmpliPi itself is doing: temperatures, power and fans."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import AmpliPiClient, AmpliPiError
from .const import DOMAIN, LOGGER

INTERVAL = timedelta(seconds=30)
# Reported for a sensor that is not fitted.
NOT_FITTED = -100


@dataclass(frozen=True, slots=True)
class Health:
    """The hottest and worst of all units. None where there is no such sensor."""

    amplifier_temperature: float | None = None
    power_supply_temperature: float | None = None
    processor_temperature: float | None = None
    fans_running: bool | None = None
    fan_problem: bool | None = None
    too_hot: bool | None = None
    low_voltage: bool | None = None


def parse_health(hardware: dict[str, Any], stats: dict[str, Any]) -> Health:
    """Combine what the AmpliPi says about its boards and its computer."""
    units = [u for u in hardware.get("units") or [] if u.get("online")]
    temps = [u.get("temps") or {} for u in units]
    fans = [u["fans"] for u in units if u.get("fans")]
    thermal = stats.get("thermal") or {}

    def hottest(*names: str) -> float | None:
        values = [t[name] for t in temps for name in names if name in t]
        return max((v for v in values if v > NOT_FITTED), default=None)

    def worst(name: str) -> bool | None:
        return any(f.get(name) for f in fans) if fans else None

    return Health(
        amplifier_temperature=hottest("amp1_c", "amp2_c"),
        power_supply_temperature=hottest("psu1_c", "psu2_c"),
        processor_temperature=thermal.get("cpu_temp_c"),
        fans_running=worst("on"),
        fan_problem=worst("failed"),
        too_hot=worst("over_temp"),
        low_voltage=thermal.get("under_voltage"),
    )


class HealthCoordinator(DataUpdateCoordinator[Health]):
    """Ask now and then. None of this is on the event feed."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: AmpliPiClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} health",
            update_interval=INTERVAL,
            always_update=False,
        )
        self.data = Health()
        self._client = client

    async def _async_update_data(self) -> Health:
        try:
            return parse_health(*await self._client.get_health())
        except (AmpliPiError, KeyError, TypeError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
