"""Ren fase 2-logikk som kan testes uten Home Assistant."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .const import VOLTAGE_FAULT_THRESHOLD_V


@dataclass(frozen=True)
class OvenHealth:
    """Samlet 3-lags helsevurdering for ovnskurs, lokal WiFi og Harvia Cloud."""

    fault_code: str | None = None
    healthy: bool = True
    power_supply_ok: bool | None = None
    harvia_online: bool | None = None
    harvia_cloud_ok: bool | None = None
    reason: str = "OK"
    details: dict = field(default_factory=dict)


HEALTH_FAULT_TITLES: dict[str, str] = {
    "breaker_tripped": "Sikring utløst!",
    "voltage_loss": "Spenning borte!",
    "harvia_offline": "Harvia offline!",
    "harvia_unavailable": "Harvia utilgjengelig",
}


def evaluate_oven_health(
    *,
    breaker_state: str | None = None,
    breaker_device_class: str | None = None,
    voltages: dict[str, float | None] | None = None,
    harvia_online_state: str | None = None,
    harvia_power_state: str | None = None,
    voltage_threshold_v: float = VOLTAGE_FAULT_THRESHOLD_V,
) -> OvenHealth:
    """Vurder ovnshelse i tre uavhengige lag før høyeste prioritet velges.

    Lag 1: Fysisk strømforsyning (hjelpekontakt på sikring + spenning, aldri W/A)
    Lag 2: Lokal nettverkskontakt (harvia_online)
    Lag 3: Sky-tilgjengelighet (Harvia-entitet unavailable/unknown)
    """
    voltages_map = dict(voltages or {})

    # Lag 1: fysisk strømforsyning
    breaker_ok: bool | None = None
    if breaker_state in ("on", "off"):
        if breaker_device_class in ("problem", "safety"):
            breaker_ok = breaker_state != "on"
        else:
            breaker_ok = breaker_state == "on"

    low_phases = {
        entity_id: value
        for entity_id, value in voltages_map.items()
        if value is not None and value < voltage_threshold_v
    }
    has_voltage_reading = any(value is not None for value in voltages_map.values())

    if breaker_ok is False or low_phases:
        power_supply_ok: bool | None = False
    elif breaker_ok is True or has_voltage_reading:
        power_supply_ok = True
    else:
        power_supply_ok = None

    # Lag 2: lokal WiFi/LAN-kontakt
    if harvia_online_state == "on":
        harvia_online: bool | None = True
    elif harvia_online_state == "off":
        harvia_online = False
    else:
        harvia_online = None

    # Lag 3: Harvia Cloud / HA-entitet
    if harvia_power_state in ("unavailable", "unknown"):
        harvia_cloud_ok: bool | None = False
    elif harvia_power_state in ("on", "off"):
        harvia_cloud_ok = True
    else:
        harvia_cloud_ok = None

    details = {"voltages": voltages_map}
    if breaker_state is not None:
        details["breaker_state"] = breaker_state
    if low_phases:
        details["low_phases"] = low_phases
    if harvia_power_state is not None:
        details["harvia_power_state"] = harvia_power_state

    if breaker_ok is False:
        return OvenHealth(
            fault_code="breaker_tripped",
            healthy=False,
            power_supply_ok=power_supply_ok,
            harvia_online=harvia_online,
            harvia_cloud_ok=harvia_cloud_ok,
            reason="Sikring for badstueovn har løst ut",
            details=details,
        )

    if low_phases:
        phase_text = ", ".join(
            f"{eid}: {val:.1f} V" for eid, val in sorted(low_phases.items())
        )
        return OvenHealth(
            fault_code="voltage_loss",
            healthy=False,
            power_supply_ok=power_supply_ok,
            harvia_online=harvia_online,
            harvia_cloud_ok=harvia_cloud_ok,
            reason=f"Spenning mangler på ovnskurs ({phase_text})",
            details=details,
        )

    if harvia_online is False:
        reason = (
            "Harvia mangler lokal WiFi-kontakt (spenning på kurs er OK)"
            if power_supply_ok is True
            else "Harvia er offline – ingen lokal kontakt (sjekk sikring/WiFi)"
        )
        return OvenHealth(
            fault_code="harvia_offline",
            healthy=False,
            power_supply_ok=power_supply_ok,
            harvia_online=harvia_online,
            harvia_cloud_ok=harvia_cloud_ok,
            reason=reason,
            details=details,
        )

    if harvia_cloud_ok is False:
        if power_supply_ok is True and harvia_online is True:
            reason = (
                "Harvia har mistet kontakt med Harvia Cloud "
                "(spenning og lokal WiFi er OK)"
            )
        elif power_supply_ok is True:
            reason = "Harvia er utilgjengelig i skyen (spenning på kurs er OK)"
        else:
            reason = "Harvia er offline/utilgjengelig – sjekk sikring eller nett"
        return OvenHealth(
            fault_code="harvia_unavailable",
            healthy=False,
            power_supply_ok=power_supply_ok,
            harvia_online=harvia_online,
            harvia_cloud_ok=harvia_cloud_ok,
            reason=reason,
            details=details,
        )

    return OvenHealth(
        fault_code=None,
        healthy=True,
        power_supply_ok=power_supply_ok,
        harvia_online=harvia_online,
        harvia_cloud_ok=harvia_cloud_ok,
        reason="OK",
        details=details,
    )


def health_alarm_transition(
    *,
    previous_alarm: bool,
    previous_code: str | None,
    current_alarm: bool,
    current_code: str | None,
    health: OvenHealth,
    entry_title: str,
) -> tuple[str, str] | None:
    """Returner (title, message) ved ny/endret helsealarm eller ved recovery."""
    if current_alarm and (not previous_alarm or current_code != previous_code):
        label = HEALTH_FAULT_TITLES.get(current_code or "", "Ovnskurs-problem")
        icon = "⚠️" if current_code == "harvia_unavailable" else "🚨"
        return (f"{icon} {entry_title}: {label}", health.reason)
    if previous_alarm and not current_alarm and health.healthy:
        return (
            f"✅ {entry_title}: Tilbake i normal drift",
            "Ovnskurs og Harvia-kontakt er tilbake til normalen.",
        )
    return None


def next_health_alarm(
    fault_since: str | None,
    previous_code: str | None,
    *,
    health: OvenHealth,
    now: datetime,
    physical_delay_seconds: float,
    comm_delay_seconds: float,
) -> tuple[str | None, str | None, bool]:
    """Beregn debouncet (fault_since, fault_code, alarm_active) for ovnshelse."""
    if health.healthy or not health.fault_code:
        return None, None, False
    delay = (
        physical_delay_seconds
        if health.fault_code in ("breaker_tripped", "voltage_loss")
        else comm_delay_seconds
    )
    since = None
    if fault_since and previous_code == health.fault_code:
        try:
            since = datetime.fromisoformat(fault_since)
        except (TypeError, ValueError):
            pass
    if since is None:
        since = now
    elapsed = max(0.0, (now - since).total_seconds())
    return since.isoformat(), health.fault_code, elapsed >= max(0.0, float(delay))


def expire_overrides(
    overrides: dict[str, bool],
    override_until: dict[str, str | None],
    now: datetime,
) -> tuple[dict[str, bool], dict[str, str | None], set[str]]:
    """Nullstill overstyringer når fristen er passert."""
    next_overrides = dict(overrides)
    next_until = dict(override_until)
    changed: set[str] = set()
    for role, raw_deadline in override_until.items():
        if not raw_deadline:
            continue
        try:
            deadline = datetime.fromisoformat(raw_deadline)
        except (TypeError, ValueError):
            deadline = now
        if now >= deadline:
            next_overrides[role] = False
            next_until[role] = None
            changed.add(role)
    return next_overrides, next_until, changed


def next_oven_mismatch(
    mismatch_since: str | None,
    *,
    desired_on: bool,
    oven_on: bool | None,
    power_on: bool | None,
    now: datetime,
    delay_seconds: float,
) -> tuple[str | None, bool]:
    """Beregn kontinuerlig ovnsavvik og alarm etter valgt forsinkelse."""
    mismatching = desired_on and (oven_on is not True or power_on is False)
    if not mismatching:
        return None, False

    since = None
    if mismatch_since:
        try:
            since = datetime.fromisoformat(mismatch_since)
        except (TypeError, ValueError):
            pass
    if since is None:
        since = now
    elapsed = max(0.0, (now - since).total_seconds())
    return since.isoformat(), elapsed >= max(0.0, float(delay_seconds))


def should_notify_alarm(previous: bool, current: bool) -> bool:
    """Varsle bare når alarmen går fra av til på."""
    return bool(current and not previous)


def physical_toggle_override(current_override: bool, new_state: str) -> tuple[bool, bool]:
    """Beregn (next_override, start_timer) fra fysisk bryterendring av bruker.

    Ved manuell ON startes tidsstyrt override. Ved manuell OFF oppheves bare
    eventuell aktiv override (aldri tving PÅ igjen når brukeren slo av).
    """
    if new_state == "on":
        return True, True
    if new_state == "off":
        return False, False
    return bool(current_override), False


def notify_call_spec(
    target: str,
    *,
    title: str,
    message: str,
    notify_entities: set[str] | frozenset[str] = frozenset(),
) -> tuple[str, str, dict] | None:
    """Velg riktig notify-tjenestekall for både entity-id og klassisk tjenestenavn."""
    clean = str(target or "").strip()
    if not clean.startswith("notify.") or len(clean) <= len("notify."):
        return None
    if clean in notify_entities:
        return ("notify", "send_message", {"entity_id": clean, "title": title, "message": message})
    service = clean.removeprefix("notify.")
    if service == "send_message":
        return None
    return ("notify", service, {"title": title, "message": message})


def should_run_door_pulse(
    *,
    feature_enabled: bool,
    door_currently_on: bool | None,
    busy: bool,
) -> bool:
    """Dørpuls kjører kun når modulen er på, ikke allerede pulser, og dør er av."""
    if not feature_enabled or busy:
        return False
    return door_currently_on is not True
