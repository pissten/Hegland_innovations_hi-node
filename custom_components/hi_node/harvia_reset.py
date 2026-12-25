"""Dual-cycle som nullstiller Harvia sin interne 12-timer."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from .const import RESET_COOLDOWN_SECONDS

_LOGGER = logging.getLogger(__name__)

RESET_POWER_OFF_SECONDS = 10
RESET_POWER_ON_WAIT_SECONDS = 8

# Soft: reset i ledig gap når remaining er under dette.
PREEMPTIVE_SOFT_MINUTES = 45
# Kritisk: reset selv midt i booking.
PREEMPTIVE_CRITICAL_MINUTES = 5

_UNAVAILABLE_STATES = {"", "unknown", "unavailable", "none"}


def parse_remaining_minutes(state_str: str | None) -> int | None:
    """Les minutter fra Harvia-verdier som HH:MM, HH:MM:SS eller minutter."""
    if state_str is None:
        return None
    raw = str(state_str).strip().lower()
    if raw in _UNAVAILABLE_STATES:
        return None
    parts = raw.split(":")
    if len(parts) == 1:
        return int(parts[0]) if parts[0].isdigit() else None
    if len(parts) not in (2, 3) or any(not part.isdigit() for part in parts):
        return None
    hours, minutes = int(parts[0]), int(parts[1])
    if minutes > 59:
        return None
    if len(parts) == 3 and int(parts[2]) > 59:
        return None
    return hours * 60 + minutes


def _in_cooldown(
    last_reset: str | None,
    now: datetime | None,
    cooldown_seconds: float,
) -> bool:
    if not last_reset or now is None or cooldown_seconds <= 0:
        return False
    try:
        last_dt = datetime.fromisoformat(str(last_reset))
    except (TypeError, ValueError):
        return False
    if last_dt.tzinfo is not None and now.tzinfo is None:
        last_dt = last_dt.replace(tzinfo=None)
    elif last_dt.tzinfo is None and now.tzinfo is not None:
        last_dt = last_dt.replace(tzinfo=now.tzinfo)
    return (now - last_dt).total_seconds() < cooldown_seconds


def automatic_reset_reason(
    *,
    feature_enabled: bool,
    oven_desired: bool,
    heater_limit_reached: bool,
    remaining_minutes: int | None,
    power_is_on: bool | None,
    remaining_low_handled: bool,
    power_off_handled: bool,
    in_booking: bool = False,
    soft_minutes: int = PREEMPTIVE_SOFT_MINUTES,
    critical_minutes: int = PREEMPTIVE_CRITICAL_MINUTES,
    last_reset: str | None = None,
    now: datetime | None = None,
    cooldown_seconds: float = RESET_COOLDOWN_SECONDS,
    harvia_online: bool | None = None,
    power_supply_ok: bool | None = None,
    harvia_available: bool | None = None,
) -> str | None:
    """Velg resetårsak.

    Prefererer gap mellom bookinger (soft). Under aktiv booking resettes
    bare ved kritisk remaining, power-feedback eller lokal 12t-grense.
    Ingen automatisk reset kjøres når strømforsyning/sikring er nede,
    Harvia er lokalt offline, Harvia er utilgjengelig uten bekreftet
    strømforsyning, eller forrige reset ble kjørt innenfor cooldown.
    Ved rent sky-utfall (harvia_available=False, power_supply_ok=True)
    tillates fortsatt lokal heater_12h-reset via HKL-releet.
    """
    if not feature_enabled or not oven_desired:
        return None
    if power_supply_ok is False or harvia_online is False:
        return None
    if harvia_available is False and power_supply_ok is not True:
        return None
    if _in_cooldown(last_reset, now, cooldown_seconds):
        return None
    if heater_limit_reached:
        return "heater_12h"
    if power_is_on is False and not power_off_handled:
        return "feedback"
    if remaining_minutes is None or remaining_low_handled:
        return None
    if remaining_minutes == 0:
        return "periodic"
    if remaining_minutes <= critical_minutes:
        return "preemptive"
    if remaining_minutes <= soft_minutes and not in_booking:
        return "preemptive_gap"
    return None


def _is_entity_unavailable(hass, entity_id: str) -> bool:
    states = getattr(hass, "states", None)
    if states is None:
        return False
    state = states.get(entity_id)
    return state is not None and state.state in ("unavailable", "unknown")


async def run_reset_cycle(hass, oven_entity_id: str, power_entity_id: str) -> None:
    """Slå av ovn og Harvia-strøm, vent, og start dem igjen i riktig rekkefølge.

    Hopper rent over Harvia-bryteren når den er unavailable/unknown, og
    fanger andre feil (f.eks. skyfeil eller start-guard) slik at HKL-releet
    alltid slås tilbake på.
    """
    skip_power = _is_entity_unavailable(hass, power_entity_id)
    if skip_power:
        _LOGGER.info(
            "Hopper over %s under reset fordi entiteten er unavailable/unknown",
            power_entity_id,
        )
    await _set_switch(hass, oven_entity_id, False)
    if not skip_power:
        try:
            await _set_switch(hass, power_entity_id, False)
        except Exception as err:
            _LOGGER.warning("Klarte ikke å slå av %s under reset: %s", power_entity_id, err)
    await asyncio.sleep(RESET_POWER_OFF_SECONDS)
    if not skip_power:
        try:
            await _set_switch(hass, power_entity_id, True)
        except Exception as err:
            _LOGGER.warning("Klarte ikke å slå på %s under reset: %s", power_entity_id, err)
    await asyncio.sleep(RESET_POWER_ON_WAIT_SECONDS)
    await _set_switch(hass, oven_entity_id, True)


async def _set_switch(hass, entity_id: str, on: bool) -> None:
    await hass.services.async_call(
        "switch",
        "turn_on" if on else "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
