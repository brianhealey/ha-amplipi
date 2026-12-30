"""Constants for the AmpliPi integration."""

import logging
from typing import Final

DOMAIN: Final = "amplipi"
# The first AmpliPi software with everything that is used here.
MIN_VERSION = (0, 7)

MANUFACTURER: Final = "MicroNova"
DEFAULT_PORT: Final = 80
CONF_LINKED_INPUTS: Final = "linked_inputs"
CONF_ZONES: Final = "zones"
# A subentry: several zones that are one room.
SUBENTRY_ROOM: Final = "room"

LOGGER = logging.getLogger(__package__)
