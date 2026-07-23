from __future__ import annotations

import unittest

from monitor import (
    ActionKind,
    ControlResult,
    MonitorState,
    MonitorStateMachine,
    Observation,
    OptodrumController,
    OptodrumState,
    WindowInfo,
)


def config() -> dict[str, object]:
    return {
        "missing_delay_seconds": 0.8,
        "return_stable_seconds": 2.0,
        "resume_countdown_seconds": 1.5,
        "cooldown_seconds": 2.0,
        "auto_resume_timeout_seconds": 30.0,
        "auto_pause": True,
        "auto_resume": True,
    }


PRESENT = Observation(True, True, True, True, True, False)
ABSENT = Observation(False, False, False, False, False, False)
HAND_PRESENT = Observation(True, False, True, True, True, True)
EDGE_PRESENT = Observation(True, False, True, False, True, False)


class StateMachineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sm = MonitorStateMachine(config())
        self.sm.sync_running(0.0)
        self.assertTrue(self.sm.arm(0.0))

    def auto_pause(self) -> None:
        self.sm.update(ABSENT, 1.0)
        actions = self.sm.update(ABSENT, 1.81)
        self.assertEqual([ActionKind.PAUSE], [a.kind for a in actions])
        self.sm.handle_control_result(
            ActionKind.PAUSE, ControlResult(True, True, "paused"), 1.82
        )

    def test_normal_presence_never_emits_action(self) -> None:
        for moment in range(1, 601):
            self.assertEqual([], self.sm.update(PRESENT, float(moment)))
        self.assertEqual(MonitorState.MONITORING, self.sm.state)

    def test_short_marker_loss_does_not_pause(self) -> None:
        self.sm.update(ABSENT, 1.0)
        self.assertEqual([], self.sm.update(PRESENT, 1.2))
        self.assertEqual(MonitorState.MONITORING, self.sm.state)

    def test_missing_causes_exactly_one_pause(self) -> None:
        self.sm.update(ABSENT, 1.0)
        actions = self.sm.update(ABSENT, 1.81)
        self.assertEqual(1, len(actions))
        self.assertEqual(ActionKind.PAUSE, actions[0].kind)
        self.assertEqual([], self.sm.update(ABSENT, 2.0))
        self.sm.handle_control_result(ActionKind.PAUSE, ControlResult(True, True, "ok"), 2.01)
        self.assertEqual([], self.sm.update(ABSENT, 3.0))

    def test_hand_or_edge_blocks_return(self) -> None:
        self.auto_pause()
        self.assertEqual([], self.sm.update(HAND_PRESENT, 4.0))
        self.assertEqual(MonitorState.PAUSED_BY_MONITOR, self.sm.state)
        self.assertEqual([], self.sm.update(EDGE_PRESENT, 5.0))

    def test_stable_return_resumes_once_then_cooldown(self) -> None:
        self.auto_pause()
        self.sm.update(PRESENT, 2.0)
        self.sm.update(PRESENT, 4.01)
        self.assertEqual(MonitorState.RESUME_COUNTDOWN, self.sm.state)
        actions = self.sm.update(PRESENT, 5.52)
        resumes = [a for a in actions if a.kind == ActionKind.RESUME]
        self.assertEqual(1, len(resumes))
        self.sm.handle_control_result(ActionKind.RESUME, ControlResult(True, True, "ok"), 5.53)
        self.assertEqual(MonitorState.COOLDOWN, self.sm.state)
        self.assertEqual([], self.sm.update(ABSENT, 6.0))
        self.sm.update(ABSENT, 7.54)
        self.assertEqual(MonitorState.MONITORING, self.sm.state)

    def test_countdown_is_cancelled_if_mouse_disappears(self) -> None:
        self.auto_pause()
        self.sm.update(PRESENT, 2.0)
        self.sm.update(PRESENT, 4.01)
        self.assertEqual(MonitorState.RESUME_COUNTDOWN, self.sm.state)
        actions = self.sm.update(ABSENT, 4.2)
        self.assertFalse(any(a.kind == ActionKind.RESUME for a in actions))
        self.assertEqual(MonitorState.PAUSED_BY_MONITOR, self.sm.state)

    def test_manual_pause_never_grants_resume_ownership(self) -> None:
        self.sm.sync_paused(1.0)
        self.assertFalse(self.sm.pause_owned)
        self.assertEqual(MonitorState.DISARMED, self.sm.state)
        self.assertFalse(self.sm.arm(1.1))
        self.assertEqual([], self.sm.update(PRESENT, 10.0))

    def test_failed_pause_disarms_instead_of_retrying(self) -> None:
        self.sm.update(ABSENT, 1.0)
        self.sm.update(ABSENT, 1.81)
        self.sm.handle_control_result(
            ActionKind.PAUSE, ControlResult(False, False, "window missing"), 1.82
        )
        self.assertEqual(MonitorState.DISARMED, self.sm.state)
        self.assertFalse(self.sm.pause_owned)

    def test_external_space_clears_ownership(self) -> None:
        self.auto_pause()
        self.assertTrue(self.sm.pause_owned)
        self.sm.external_space_detected(3.0)
        self.assertFalse(self.sm.pause_owned)
        self.assertEqual(MonitorState.DISARMED, self.sm.state)

    def test_auto_resume_timeout_holds_pause(self) -> None:
        self.auto_pause()
        actions = self.sm.update(PRESENT, 31.83)
        self.assertTrue(self.sm.auto_resume_suspended)
        self.assertFalse(any(a.kind == ActionKind.RESUME for a in actions))
        self.assertEqual(MonitorState.PAUSED_BY_MONITOR, self.sm.state)
        self.assertEqual([], self.sm.update(PRESENT, 32.0), "timeout alarm must not repeat each frame")

    def test_countdown_emits_exactly_three_beeps(self) -> None:
        self.auto_pause()
        self.sm.update(PRESENT, 2.0)
        actions = self.sm.update(PRESENT, 4.01)
        actions += self.sm.update(PRESENT, 4.52)
        actions += self.sm.update(PRESENT, 5.02)
        actions += self.sm.update(PRESENT, 5.52)
        self.assertEqual(3, sum(action.kind == ActionKind.BEEP for action in actions))
        self.assertEqual(1, sum(action.kind == ActionKind.RESUME for action in actions))

    def test_auto_pause_can_be_completely_disabled(self) -> None:
        self.sm.config["auto_pause"] = False
        self.sm.update(ABSENT, 1.0)
        self.assertEqual([], self.sm.update(ABSENT, 20.0))
        self.assertEqual(MonitorState.MISSING_PENDING, self.sm.state)

    def test_dry_run_controller_never_performs_key(self) -> None:
        controller = OptodrumController(
            {
                "dry_run": True,
                "window_title_keyword": "Optodrum",
                "control_debounce_seconds": 0.5,
            }
        )
        result = controller.press_space("unit test", 1.0)
        self.assertTrue(result.success)
        self.assertFalse(result.performed)

    def test_live_mode_requires_explicit_running_sync_before_arm(self) -> None:
        live_config = config()
        live_config["dry_run"] = False
        machine = MonitorStateMachine(live_config)
        self.assertFalse(machine.arm(0.0))
        self.assertEqual(MonitorState.DISARMED, machine.state)
        machine.sync_running(0.1)
        self.assertTrue(machine.arm(0.2))

    def test_selected_window_identity_beats_keyword_guess(self) -> None:
        controller = OptodrumController({
            "target_window_title": "Stimulus",
            "target_process_name": "Optodrum.exe",
            "target_window_class": "MainWindow",
            "window_title_keywords": ["Optodrum", "Stimulus"],
            "window_title_keyword": "Optodrum",
        })
        selected = WindowInfo(10, "Stimulus", "Optodrum.exe", "MainWindow", 1, 500000)
        guessed = WindowInfo(20, "Optodrum manual", "chrome.exe", "Chrome", 2, 1000000)
        self.assertGreater(controller._match_score(selected), controller._match_score(guessed))


if __name__ == "__main__":
    unittest.main()
