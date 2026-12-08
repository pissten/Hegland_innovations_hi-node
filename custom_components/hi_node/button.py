"""Manuelle handlingsknapper for Harvia-reset og dørpuls."""

from homeassistant.components.button import ButtonEntity

from .const import DOMAIN
from .entity import HiEntity
from .features import has_feature


async def async_setup_entry(hass, entry, async_add_entities):
    runtime = hass.data[DOMAIN][entry.entry_id]
    entities = []
    if runtime._harvia_available():
        entities.append(HarviaResetButton(runtime))
    if has_feature(runtime.normalized, "door_pulse") and runtime._door_entity_ids():
        entities.append(DoorPulseButton(runtime))
    if entities:
        async_add_entities(entities)


class HarviaResetButton(HiEntity, ButtonEntity):
    """Nullstill Harvia sin interne 12-timer."""

    _attr_icon = "mdi:restart"

    def __init__(self, runtime) -> None:
        super().__init__(
            runtime,
            "harvia_reset",
            "Nullstill Harvia 12t",
            group="harvia",
        )

    async def async_press(self) -> None:
        await self.runtime.async_reset_harvia_now()


class DoorPulseButton(HiEntity, ButtonEntity):
    """Åpne dørmagneten i et kort pulsintervall."""

    _attr_icon = "mdi:door-open"

    def __init__(self, runtime) -> None:
        super().__init__(
            runtime,
            "door_pulse",
            "Åpne dør (puls)",
            group="door",
        )

    async def async_press(self) -> None:
        await self.runtime.async_pulse_door_now()
