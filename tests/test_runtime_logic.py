"""Ren regresjonstest av fase 2-runtime uten Home Assistant."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "custom_components"))

from hi_node.runtime_logic import (  # noqa: E402
    expire_overrides,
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


if __name__ == "__main__":
    unittest.main()
