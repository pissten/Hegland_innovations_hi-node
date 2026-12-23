"""Ren fase 2-logikk som kan testes uten Home Assistant."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .const import VOLTAGE_FAULT_THRESHOLD_V


@dataclass(frozen=True)
class OvenHealth:
    """Samlet helsevurdering for ovnskurs og Harvia-kommunikasjon."""

    fault_code: str | None = None
    healthy: bool = True
    power_supply_ok: bool | None = None
    harvia_online: bool | None = None
    reason: str = "OK"
    details: dict = field(default_factory=dict)


def evaluate_oven_health(
    *,
    breaker_state: str | None = None,
    breaker_device_class: str | None = None,
    voltages: dict[str, float | None] | None = None,
    harvia_online_state: str | None = None,
    harvia_power_state: str | None = None,
    voltage_threshold_v: float = VOLTAGE_FAULT_THRESHOLD_V,
) -> OvenHealth:
    """Vurder ovnshelse ut fra mekanisk sikring, spenning (aldri W/A) og Harvia-kontakt.

    Prioritet:
    1. breaker_tripped  (hjelpekontakt på sikring)
    2. voltage_loss     (én eller flere spenningsfaser < terskel)
    3. harvia_offline   (lokal online-sensor er off)
    4. harvia_unavailable (Harvia-entitet er unavailable/unknown)
    """
    voltages_map = dict(voltages or {})
    power_supply_ok: bool | None = None
    harvia_online: bool | None = None

    if breaker_state in ("on", "off"):
        if breaker_device_class in ("problem", "safety"):
            power_supply_ok = breaker_state != "on"
        else:
            power_supply_ok = breaker_state == "on"
        if not power_supply_ok:
            return OvenHealth(
                fault_code="breaker_tripped",
                healthy=False,
                power_supply_ok=False,
                harvia_online=False if harvia_online_state == "off" else None,
                reason="Sikring for badstueovn har løst ut",
                details={"breaker_state": breaker_state, "voltages": voltages_map},
            )

    low_phases = {
        entity_id: value
        for entity_id, value in voltages_map.items()
        if value is not None and value < voltage_threshold_v
    }
    if voltages_map:
        if low_phases:
            phase_text = ", ".join(f"{eid}: {val:.1f} V" for eid, val in sorted(low_phases.items()))
            return OvenHealth(
                fault_code="voltage_loss",
                healthy=False,
                power_supply_ok=False,
                harvia_online=False if harvia_online_state == "off" else None,
                reason=f"Spenning mangler på ovnskurs ({phase_text})",
                details={"low_phases": low_phases, "voltages": voltages_map},
            )
        if any(value is not None for value in voltages_map.values()):
            power_supply_ok = True

    if harvia_online_state == "off":
        return OvenHealth(
            fault_code="harvia_offline",
            healthy=False,
            power_supply_ok=power_supply_ok,
            harvia_online=False,
            reason="Harvia er offline – ingen lokal kontakt (sjekk sikring/WiFi)",
            details={"voltages": voltages_map},
        )
    if harvia_online_state == "on":
        harvia_online = True

    if harvia_power_state in ("unavailable", "unknown"):
        return OvenHealth(
            fault_code="harvia_unavailable",
            healthy=False,
            power_supply_ok=power_supply_ok,
            harvia_online=harvia_online,
            reason="Harvia-integrasjonen er utilgjengelig (unknown/unavailable)",
            details={"harvia_power_state": harvia_power_state, "voltages": voltages_map},
        )

    return OvenHealth(
        fault_code=None,
        healthy=True,
        power_supply_ok=power_supply_ok,
        harvia_online=harvia_online,
        reason="OK",
        details={"voltages": voltages_map},
    )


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
