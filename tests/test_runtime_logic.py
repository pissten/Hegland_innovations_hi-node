"""Ren regresjonstest av fase 2-runtime uten Home Assistant."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "custom_components"))

from hi_node.runtime_logic import (  # noqa: E402
    evaluate_oven_health,
    expire_overrides,
    health_alarm_transition,
    next_health_alarm,
    next_oven_mismatch,
    notify_call_spec,
    physical_toggle_override,
    should_notify_alarm,
    should_run_door_pulse,
)

NOW = datetime(2026, 10, 28, 20, 0, tzinfo=timezone.utc)


class OverrideExpiryTests(unittest.TestCase):
    def test_expired_override_is_cleared_with_its_deadline(self):
        overrides = {"oven": True, "door": True, "light": False}
        deadlines = {
            "oven": (NOW - timedelta(seconds=1)).isoformat(),
            "door": (NOW + timedelta(minutes=1)).isoformat(),
            "light": None,
        }

        next_overrides, next_deadlines, changed = expire_overrides(
            overrides, deadlines, NOW
        )

        self.assertEqual(changed, {"oven"})
        self.assertFalse(next_overrides["oven"])
        self.assertIsNone(next_deadlines["oven"])
        self.assertTrue(next_overrides["door"])
        self.assertEqual(next_deadlines["door"], deadlines["door"])


class AlarmLogicTests(unittest.TestCase):
    def test_mismatch_must_be_continuous_for_configured_delay(self):
        since, alarm = next_oven_mismatch(
            None,
            desired_on=True,
            oven_on=False,
            power_on=True,
            now=NOW,
            delay_seconds=45,
        )
        self.assertEqual(since, NOW.isoformat())
        self.assertFalse(alarm)

        since, alarm = next_oven_mismatch(
            since,
            desired_on=True,
            oven_on=False,
            power_on=True,
            now=NOW + timedelta(seconds=44),
            delay_seconds=45,
        )
        self.assertFalse(alarm)

        since, alarm = next_oven_mismatch(
            since,
            desired_on=True,
            oven_on=False,
            power_on=True,
            now=NOW + timedelta(seconds=45),
            delay_seconds=45,
        )
        self.assertTrue(alarm)

    def test_matching_output_resets_mismatch_window(self):
        since, alarm = next_oven_mismatch(
            NOW.isoformat(),
            desired_on=True,
            oven_on=True,
            power_on=True,
            now=NOW + timedelta(minutes=1),
            delay_seconds=45,
        )

        self.assertIsNone(since)
        self.assertFalse(alarm)

    def test_harvia_power_must_also_be_on_when_bound(self):
        since, alarm = next_oven_mismatch(
            (NOW - timedelta(seconds=45)).isoformat(),
            desired_on=True,
            oven_on=True,
            power_on=False,
            now=NOW,
            delay_seconds=45,
        )

        self.assertIsNotNone(since)
        self.assertTrue(alarm)


class NotifyDebounceTests(unittest.TestCase):
    def test_notify_only_on_rising_alarm_edge(self):
        self.assertTrue(should_notify_alarm(False, True))
        self.assertFalse(should_notify_alarm(True, True))
        self.assertFalse(should_notify_alarm(True, False))
        self.assertFalse(should_notify_alarm(False, False))


class PhysicalToggleOverrideTests(unittest.TestCase):
    def test_manual_on_starts_override_and_manual_off_clears_without_bouncing(self):
        self.assertEqual(physical_toggle_override(False, "on"), (True, True))
        self.assertEqual(physical_toggle_override(True, "off"), (False, False))
        self.assertEqual(physical_toggle_override(False, "off"), (False, False))
        self.assertEqual(physical_toggle_override(True, "unavailable"), (True, False))


class NotifyTargetTests(unittest.TestCase):
    def test_mobile_app_service_and_notify_entity_both_resolve(self):
        self.assertEqual(
            notify_call_spec(
                "notify.mobile_app_sm_g947b",
                title="T",
                message="M",
                notify_entities=frozenset({"notify.sms_gateway"}),
            ),
            ("notify", "mobile_app_sm_g947b", {"title": "T", "message": "M"}),
        )
        self.assertEqual(
            notify_call_spec(
                "notify.sms_gateway",
                title="T",
                message="M",
                notify_entities=frozenset({"notify.sms_gateway"}),
            ),
            (
                "notify",
                "send_message",
                {"entity_id": "notify.sms_gateway", "title": "T", "message": "M"},
            ),
        )
        self.assertIsNone(notify_call_spec("invalid", title="T", message="M"))
        self.assertIsNone(notify_call_spec("notify.send_message", title="T", message="M"))


class DoorPulseRuleTests(unittest.TestCase):
    def test_pulse_only_runs_when_enabled_idle_and_door_not_already_on(self):
        self.assertTrue(should_run_door_pulse(feature_enabled=True, door_currently_on=False, busy=False))
        self.assertTrue(should_run_door_pulse(feature_enabled=True, door_currently_on=None, busy=False))
        self.assertFalse(should_run_door_pulse(feature_enabled=True, door_currently_on=True, busy=False))
        self.assertFalse(should_run_door_pulse(feature_enabled=False, door_currently_on=False, busy=False))
        self.assertFalse(should_run_door_pulse(feature_enabled=True, door_currently_on=False, busy=True))


class OvenHealthTests(unittest.TestCase):
    def test_healthy_when_all_optional_bindings_absent_or_normal(self):
        self.assertTrue(evaluate_oven_health().healthy)
        health = evaluate_oven_health(
            breaker_state="on",
            breaker_device_class="power",
            voltages={"sensor.phase_a_v": 231.0, "sensor.phase_b_v": 229.5},
            harvia_online_state="on",
            harvia_power_state="on",
        )
        self.assertTrue(health.healthy)
        self.assertIsNone(health.fault_code)
        self.assertTrue(health.power_supply_ok)
        self.assertTrue(health.harvia_online)

    def test_breaker_tripped_handles_raw_and_problem_device_classes(self):
        raw_fault = evaluate_oven_health(
            breaker_state="off",
            breaker_device_class=None,
            harvia_online_state="off",
        )
        self.assertEqual(raw_fault.fault_code, "breaker_tripped")
        self.assertFalse(raw_fault.power_supply_ok)
        self.assertFalse(raw_fault.healthy)

        prob_fault = evaluate_oven_health(
            breaker_state="on",
            breaker_device_class="problem",
        )
        self.assertEqual(prob_fault.fault_code, "breaker_tripped")
        self.assertFalse(prob_fault.power_supply_ok)

        prob_ok = evaluate_oven_health(
            breaker_state="off",
            breaker_device_class="safety",
        )
        self.assertTrue(prob_ok.healthy)
        self.assertTrue(prob_ok.power_supply_ok)

    def test_voltage_loss_detects_missing_phase_and_ignores_none(self):
        fault = evaluate_oven_health(
            voltages={
                "sensor.phase_a_v": 230.0,
                "sensor.phase_b_v": 0.0,
                "sensor.phase_c_v": 231.0,
            },
            harvia_online_state="off",
        )
        self.assertEqual(fault.fault_code, "voltage_loss")
        self.assertFalse(fault.power_supply_ok)
        self.assertIn("sensor.phase_b_v", fault.reason)

        ok = evaluate_oven_health(voltages={"sensor.phase_a_v": None})
        self.assertTrue(ok.healthy)

    def test_harvia_offline_and_unavailable_priority(self):
        offline = evaluate_oven_health(
            harvia_online_state="off",
            harvia_power_state="unavailable",
        )
        self.assertEqual(offline.fault_code, "harvia_offline")
        self.assertFalse(offline.harvia_online)

        unavail = evaluate_oven_health(
            harvia_online_state="on",
            harvia_power_state="unavailable",
        )
        self.assertEqual(unavail.fault_code, "harvia_unavailable")
        self.assertTrue(unavail.harvia_online)

    def test_health_alarm_uses_physical_and_comm_delays(self):
        physical = evaluate_oven_health(breaker_state="off")
        since, code, active = next_health_alarm(
            None,
            None,
            health=physical,
            now=NOW,
            physical_delay_seconds=10,
            comm_delay_seconds=45,
        )
        self.assertEqual(code, "breaker_tripped")
        self.assertFalse(active)
        _, _, active = next_health_alarm(
            since,
            code,
            health=physical,
            now=NOW + timedelta(seconds=10),
            physical_delay_seconds=10,
            comm_delay_seconds=45,
        )
        self.assertTrue(active)

        comm = evaluate_oven_health(harvia_online_state="off")
        since, code, active = next_health_alarm(
            None,
            None,
            health=comm,
            now=NOW,
            physical_delay_seconds=10,
            comm_delay_seconds=45,
        )
        self.assertFalse(active)
        _, _, active = next_health_alarm(
            since,
            code,
            health=comm,
            now=NOW + timedelta(seconds=44),
            physical_delay_seconds=10,
            comm_delay_seconds=45,
        )
        self.assertFalse(active)
        _, _, active = next_health_alarm(
            since,
            code,
            health=comm,
            now=NOW + timedelta(seconds=45),
            physical_delay_seconds=10,
            comm_delay_seconds=45,
        )
        self.assertTrue(active)

    def test_all_three_layers_populated_even_on_higher_priority_fault(self):
        health = evaluate_oven_health(
            breaker_state="off",
            voltages={"sensor.phase_a_v": 230.0},
            harvia_online_state="off",
            harvia_power_state="unavailable",
        )
        self.assertEqual(health.fault_code, "breaker_tripped")
        self.assertFalse(health.power_supply_ok)
        self.assertFalse(health.harvia_online)
        self.assertFalse(health.harvia_cloud_ok)

    def test_contextual_reasons_distinguish_power_wifi_and_cloud_faults(self):
        wifi_only = evaluate_oven_health(
            voltages={"sensor.phase_a_v": 230.0},
            harvia_online_state="off",
            harvia_power_state="on",
        )
        self.assertEqual(wifi_only.fault_code, "harvia_offline")
        self.assertTrue(wifi_only.power_supply_ok)
        self.assertIn("spenning på kurs er OK", wifi_only.reason)

        wifi_unknown_power = evaluate_oven_health(
            harvia_online_state="off",
            harvia_power_state="unavailable",
        )
        self.assertIn("sjekk sikring/WiFi", wifi_unknown_power.reason)

        cloud_only = evaluate_oven_health(
            voltages={"sensor.phase_a_v": 230.0},
            harvia_online_state="on",
            harvia_power_state="unavailable",
        )
        self.assertEqual(cloud_only.fault_code, "harvia_unavailable")
        self.assertTrue(cloud_only.power_supply_ok)
        self.assertTrue(cloud_only.harvia_online)
        self.assertFalse(cloud_only.harvia_cloud_ok)
        self.assertIn("spenning og lokal WiFi er OK", cloud_only.reason)

        cloud_power_ok = evaluate_oven_health(
            voltages={"sensor.phase_a_v": 230.0},
            harvia_power_state="unavailable",
        )
        self.assertIn("spenning på kurs er OK", cloud_power_ok.reason)

        cloud_unknown_power = evaluate_oven_health(
            harvia_power_state="unavailable",
        )
        self.assertIn("sjekk sikring eller nett", cloud_unknown_power.reason)

    def test_health_alarm_transition_covers_raise_dedupe_escalate_and_recovery(self):
        cloud = evaluate_oven_health(
            voltages={"sensor.phase_a_v": 230.0},
            harvia_online_state="on",
            harvia_power_state="unavailable",
        )
        raised = health_alarm_transition(
            previous_alarm=False,
            previous_code=None,
            current_alarm=True,
            current_code="harvia_unavailable",
            health=cloud,
            entry_title="Væmt",
        )
        self.assertIsNotNone(raised)
        self.assertTrue(raised[0].startswith("⚠️"))

        # Repeated active tick with same code sends nothing
        self.assertIsNone(
            health_alarm_transition(
                previous_alarm=True,
                previous_code="harvia_unavailable",
                current_alarm=True,
                current_code="harvia_unavailable",
                health=cloud,
                entry_title="Væmt",
            )
        )

        # Escalation to physical fault notifies immediately
        breaker = evaluate_oven_health(breaker_state="off")
        escalated = health_alarm_transition(
            previous_alarm=True,
            previous_code="harvia_unavailable",
            current_alarm=True,
            current_code="breaker_tripped",
            health=breaker,
            entry_title="Væmt",
        )
        self.assertIsNotNone(escalated)
        self.assertTrue(escalated[0].startswith("🚨"))

        # Recovery sends a clean OK notification
        healthy = evaluate_oven_health(
            breaker_state="on",
            harvia_online_state="on",
            harvia_power_state="on",
        )
        recovered = health_alarm_transition(
            previous_alarm=True,
            previous_code="breaker_tripped",
            current_alarm=False,
            current_code=None,
            health=healthy,
            entry_title="Væmt",
        )
        self.assertIsNotNone(recovered)
        self.assertTrue(recovered[0].startswith("✅"))

        # No recovery notification when alarm was never active
        self.assertIsNone(
            health_alarm_transition(
                previous_alarm=False,
                previous_code=None,
                current_alarm=False,
                current_code=None,
                health=healthy,
                entry_title="Væmt",
            )
        )


if __name__ == "__main__":
    unittest.main()
