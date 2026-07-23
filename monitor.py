from __future__ import annotations

import copy
import csv
import ctypes
import json
import math
import os
import platform
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, auto
from pathlib import Path
from typing import Any, Optional

try:
    import cv2  # type: ignore
except ImportError:
    cv2 = None

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None

try:
    import mss  # type: ignore
except ImportError:
    mss = None

try:
    import pyautogui  # type: ignore
except ImportError:
    pyautogui = None


APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
LOG_DIR = APP_DIR / "logs"


DEFAULT_CONFIG: dict[str, Any] = {
    "window_title_keyword": "Optodrum",
    "window_title_keywords": ["Optodrum", "Stimulus"],
    "target_window_title": "",
    "target_process_name": "",
    "target_window_class": "",
    "capture_fps": 12,
    "platform_inner_scale": 0.92,
    "center_zone_ratio": 0.70,
    "missing_delay_seconds": 0.8,
    "body_marker_grace_seconds": 0.3,
    "return_stable_seconds": 2.0,
    "resume_countdown_seconds": 1.5,
    "cooldown_seconds": 2.0,
    "auto_resume_timeout_seconds": 30.0,
    "yellow_hsv_lower": [20, 80, 100],
    "yellow_hsv_upper": [40, 255, 255],
    "yellow_marker_min_area": 5,
    "yellow_marker_max_area": 500,
    "yellow_marker_min_circularity": 0.2,
    "dark_gray_threshold": 90,
    "minimum_mouse_dark_area": 1000,
    "body_search_radius_ratio": 0.28,
    "motion_threshold": 25,
    "large_motion_area": 5000,
    "log_summary_interval_seconds": 1.0,
    "control_debounce_seconds": 0.5,
    "beep_enabled": True,
    "dry_run": True,
    "auto_pause": True,
    "auto_resume": True,
    "monitoring_enabled": True,
    "roi": None,
    "screen_layout": None,
    "monitor_index": None,
}


class ConfigManager:
    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self.config: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            self.save()
            return self.config
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("configuration root must be an object")
            self.config.update(raw)
            self._validate()
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            backup = self.path.with_suffix(f".broken-{datetime.now():%Y%m%d-%H%M%S}.json")
            try:
                self.path.replace(backup)
            except OSError:
                pass
            self.config = copy.deepcopy(DEFAULT_CONFIG)
            self.save()
            print(f"[WARN] Invalid config replaced with defaults: {exc}")
        return self.config

    def _validate(self) -> None:
        cfg = self.config
        cfg["capture_fps"] = min(60, max(1, int(cfg["capture_fps"])))
        for key in ("platform_inner_scale", "center_zone_ratio"):
            cfg[key] = min(1.0, max(0.1, float(cfg[key])))
        for key in (
            "missing_delay_seconds", "body_marker_grace_seconds", "return_stable_seconds",
            "resume_countdown_seconds", "cooldown_seconds", "auto_resume_timeout_seconds",
            "control_debounce_seconds", "log_summary_interval_seconds",
        ):
            cfg[key] = max(0.0, float(cfg[key]))
        if len(cfg["yellow_hsv_lower"]) != 3 or len(cfg["yellow_hsv_upper"]) != 3:
            raise ValueError("yellow HSV limits must each contain three integers")
        for key in ("yellow_marker_min_area", "yellow_marker_max_area", "minimum_mouse_dark_area"):
            cfg[key] = max(0, int(cfg[key]))
        if cfg["yellow_marker_min_area"] > cfg["yellow_marker_max_area"]:
            raise ValueError("yellow_marker_min_area exceeds yellow_marker_max_area")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(self.config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(temporary, self.path)


class MonitorState(Enum):
    DISARMED = auto()
    MONITORING = auto()
    MISSING_PENDING = auto()
    PAUSED_BY_MONITOR = auto()
    RETURN_PENDING = auto()
    RESUME_COUNTDOWN = auto()
    COOLDOWN = auto()


class OptodrumState(Enum):
    UNKNOWN = auto()
    RUNNING = auto()
    PAUSED = auto()


class ActionKind(Enum):
    PAUSE = auto()
    RESUME = auto()
    BEEP = auto()


@dataclass
class Observation:
    mouse_present: bool
    valid_return: bool
    marker_found: bool = False
    marker_centered: bool = False
    dark_verified: bool = False
    large_motion: bool = False


@dataclass
class StateAction:
    kind: ActionKind
    reason: str
    beep_index: int = 0


@dataclass
class ControlResult:
    success: bool
    performed: bool
    message: str


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    process_name: str
    class_name: str
    pid: int
    area: int


class MonitorStateMachine:
    """Pure timing/state logic. Physical key sending is deliberately external."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.state = MonitorState.DISARMED
        self.optodrum_state = OptodrumState.UNKNOWN
        self.monitoring_enabled = False
        self.pause_owned = False
        self.pending_action: Optional[ActionKind] = None
        self.state_since = 0.0
        self.missing_since: Optional[float] = None
        self.return_since: Optional[float] = None
        self.paused_since: Optional[float] = None
        self.countdown_started: Optional[float] = None
        self.cooldown_started: Optional[float] = None
        self.countdown_beeps_sent = 0
        self.auto_resume_suspended = False
        self.last_reason = "Waiting for startup"

    def arm(self, now: float) -> bool:
        if self.optodrum_state == OptodrumState.PAUSED:
            self.last_reason = "Arm rejected: Optodrum is believed paused; use Ctrl+F8 after it is running"
            return False
        if self.optodrum_state == OptodrumState.UNKNOWN:
            if not bool(self.config.get("dry_run", False)):
                self.last_reason = "Live arm rejected: press Ctrl+F8 to confirm Optodrum is running"
                return False
            self.optodrum_state = OptodrumState.RUNNING
            self.last_reason = "DRY-RUN armed with simulated running state"
        else:
            self.last_reason = "Monitoring armed"
        self.monitoring_enabled = True
        self.pause_owned = False
        self.auto_resume_suspended = False
        self._enter(MonitorState.MONITORING, now)
        return True

    def disarm(self, now: float, reason: str, clear_ownership: bool = True) -> None:
        self.monitoring_enabled = False
        if clear_ownership:
            self.pause_owned = False
        self.pending_action = None
        self.last_reason = reason
        self._enter(MonitorState.DISARMED, now)

    def sync_running(self, now: float, reason: str = "Manual sync: running") -> None:
        self.optodrum_state = OptodrumState.RUNNING
        self.pause_owned = False
        self.auto_resume_suspended = False
        self.last_reason = reason
        self._enter(MonitorState.MONITORING if self.monitoring_enabled else MonitorState.DISARMED, now)

    def sync_paused(self, now: float, reason: str = "Manual sync: paused") -> None:
        self.optodrum_state = OptodrumState.PAUSED
        self.disarm(now, reason, clear_ownership=True)

    def external_space_detected(self, now: float) -> None:
        if self.optodrum_state == OptodrumState.RUNNING:
            self.optodrum_state = OptodrumState.PAUSED
        elif self.optodrum_state == OptodrumState.PAUSED:
            self.optodrum_state = OptodrumState.RUNNING
        else:
            self.optodrum_state = OptodrumState.UNKNOWN
        self.disarm(now, "External Space detected: ownership cleared; synchronize and re-arm")

    def update(self, obs: Observation, now: float) -> list[StateAction]:
        actions: list[StateAction] = []
        if not self.monitoring_enabled or self.state == MonitorState.DISARMED:
            return actions

        if self.state == MonitorState.MONITORING:
            if not obs.mouse_present:
                self.missing_since = now
                self.last_reason = "Mouse absent: confirmation timer started"
                self._enter(MonitorState.MISSING_PENDING, now)

        elif self.state == MonitorState.MISSING_PENDING:
            if obs.mouse_present:
                self.last_reason = "Mouse returned before missing delay"
                self._enter(MonitorState.MONITORING, now)
            elif (
                self.missing_since is not None
                and now - self.missing_since >= float(self.config["missing_delay_seconds"])
                and self.pending_action is None
            ):
                if not bool(self.config["auto_pause"]):
                    self.last_reason = "Mouse confirmed absent; auto-pause is off"
                elif self.optodrum_state != OptodrumState.RUNNING:
                    self.disarm(now, "Pause blocked: Optodrum is not believed running")
                else:
                    self.pending_action = ActionKind.PAUSE
                    actions.append(StateAction(ActionKind.PAUSE, "Mouse absent beyond missing delay"))

        elif self.state in (
            MonitorState.PAUSED_BY_MONITOR,
            MonitorState.RETURN_PENDING,
            MonitorState.RESUME_COUNTDOWN,
        ):
            if not self.pause_owned:
                self.disarm(now, "Resume blocked: pause ownership was lost")
                return actions
            if (
                self.paused_since is not None
                and not self.auto_resume_suspended
                and now - self.paused_since >= float(self.config["auto_resume_timeout_seconds"])
            ):
                self.auto_resume_suspended = True
                self.last_reason = "Auto-resume timeout: manual confirmation required"
                self._enter(MonitorState.PAUSED_BY_MONITOR, now)
                return [StateAction(ActionKind.BEEP, self.last_reason, 0)]

            if self.state == MonitorState.PAUSED_BY_MONITOR:
                if (
                    bool(self.config["auto_resume"])
                    and not self.auto_resume_suspended
                    and obs.valid_return
                ):
                    self.return_since = now
                    self.last_reason = "Centered verified mouse: return timer started"
                    self._enter(MonitorState.RETURN_PENDING, now)

            elif self.state == MonitorState.RETURN_PENDING:
                if not obs.valid_return:
                    self.return_since = None
                    self.last_reason = "Return conditions interrupted"
                    self._enter(MonitorState.PAUSED_BY_MONITOR, now)
                elif (
                    self.return_since is not None
                    and now - self.return_since >= float(self.config["return_stable_seconds"])
                ):
                    self.countdown_started = now
                    self.countdown_beeps_sent = 1
                    self.last_reason = "Return stable: resume countdown"
                    self._enter(MonitorState.RESUME_COUNTDOWN, now)
                    actions.append(StateAction(ActionKind.BEEP, "Resume countdown", 1))

            elif self.state == MonitorState.RESUME_COUNTDOWN:
                if not obs.valid_return:
                    self.countdown_started = None
                    self.last_reason = "Resume countdown cancelled: return conditions failed"
                    self._enter(MonitorState.PAUSED_BY_MONITOR, now)
                elif self.countdown_started is not None:
                    duration = max(0.3, float(self.config["resume_countdown_seconds"]))
                    elapsed = now - self.countdown_started
                    target_beeps = min(3, 1 + int(elapsed / (duration / 3.0)))
                    while self.countdown_beeps_sent < target_beeps:
                        self.countdown_beeps_sent += 1
                        actions.append(
                            StateAction(ActionKind.BEEP, "Resume countdown", self.countdown_beeps_sent)
                        )
                    if elapsed >= duration and self.pending_action is None:
                        if self.optodrum_state != OptodrumState.PAUSED:
                            self.disarm(now, "Resume blocked: Optodrum is not believed paused")
                        else:
                            self.pending_action = ActionKind.RESUME
                            actions.append(StateAction(ActionKind.RESUME, "Return stable and countdown complete"))

        elif self.state == MonitorState.COOLDOWN:
            if (
                self.cooldown_started is not None
                and now - self.cooldown_started >= float(self.config["cooldown_seconds"])
            ):
                self.last_reason = "Resume cooldown complete"
                self._enter(MonitorState.MONITORING, now)

        return actions

    def handle_control_result(self, kind: ActionKind, result: ControlResult, now: float) -> None:
        if self.pending_action != kind:
            return
        self.pending_action = None
        self.last_reason = result.message
        if not result.success:
            self.disarm(now, f"Control failed: {result.message}")
            return
        if kind == ActionKind.PAUSE:
            self.pause_owned = True
            self.optodrum_state = OptodrumState.PAUSED
            self.paused_since = now
            self.auto_resume_suspended = False
            self._enter(MonitorState.PAUSED_BY_MONITOR, now)
        elif kind == ActionKind.RESUME:
            self.pause_owned = False
            self.optodrum_state = OptodrumState.RUNNING
            self.cooldown_started = now
            self._enter(MonitorState.COOLDOWN, now)

    def missing_duration(self, now: float) -> float:
        return 0.0 if self.missing_since is None else max(0.0, now - self.missing_since)

    def return_duration(self, now: float) -> float:
        return 0.0 if self.return_since is None else max(0.0, now - self.return_since)

    def _enter(self, state: MonitorState, now: float) -> None:
        self.state = state
        self.state_since = now
        if state != MonitorState.MISSING_PENDING:
            self.missing_since = None
        if state not in (MonitorState.RETURN_PENDING, MonitorState.RESUME_COUNTDOWN):
            self.return_since = None


@dataclass
class DetectionResult:
    marker_found: bool
    marker_center: Optional[tuple[int, int]]
    marker_area: float
    marker_centered: bool
    dark_area: float
    dark_verified: bool
    fallback_dark: bool
    yellow_mask: Any
    dark_mask: Any
    dark_contours: list[Any]


@dataclass
class MotionResult:
    large_motion: bool
    largest_area: float
    mask: Any


class MouseDetector:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config

    def detect(self, frame: Any) -> DetectionResult:
        height, width = frame.shape[:2]
        center = (width // 2, height // 2)
        radius = int(min(width, height) * 0.5 * float(self.config["platform_inner_scale"]))
        platform_mask = np.zeros((height, width), dtype=np.uint8)
        cv2.circle(platform_mask, center, radius, 255, -1)

        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        lower = np.array(self.config["yellow_hsv_lower"], dtype=np.uint8)
        upper = np.array(self.config["yellow_hsv_upper"], dtype=np.uint8)
        yellow = cv2.inRange(hsv, lower, upper)
        yellow = cv2.bitwise_and(yellow, platform_mask)
        kernel = np.ones((3, 3), np.uint8)
        yellow = cv2.morphologyEx(yellow, cv2.MORPH_OPEN, kernel)
        yellow = cv2.morphologyEx(yellow, cv2.MORPH_CLOSE, kernel)

        candidates: list[tuple[float, tuple[int, int], float]] = []
        contours, _ = cv2.findContours(yellow, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_area = float(self.config["yellow_marker_min_area"])
        max_area = float(self.config["yellow_marker_max_area"])
        min_circularity = float(self.config.get("yellow_marker_min_circularity", 0.2))
        for contour in contours:
            area = float(cv2.contourArea(contour))
            if not min_area <= area <= max_area:
                continue
            x, y, w, h = cv2.boundingRect(contour)
            aspect = w / max(1.0, float(h))
            perimeter = float(cv2.arcLength(contour, True))
            circularity = 4.0 * math.pi * area / (perimeter * perimeter) if perimeter else 0.0
            moments = cv2.moments(contour)
            if moments["m00"] == 0 or not 0.35 <= aspect <= 2.85 or circularity < min_circularity:
                continue
            point = (int(moments["m10"] / moments["m00"]), int(moments["m01"] / moments["m00"]))
            distance = math.dist(point, center)
            if distance > radius:
                continue
            size_score = 1.0 - abs(area - (min_area + max_area) / 2.0) / max(1.0, max_area)
            score = circularity * 2.0 + size_score - 0.2 * distance / max(1.0, radius)
            candidates.append((score, point, area))

        candidates.sort(key=lambda item: item[0], reverse=True)
        marker_center = candidates[0][1] if candidates else None
        marker_area = candidates[0][2] if candidates else 0.0

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        dark = cv2.threshold(gray, int(self.config["dark_gray_threshold"]), 255, cv2.THRESH_BINARY_INV)[1]
        dark = cv2.bitwise_and(dark, platform_mask)
        dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, kernel)
        dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        dark_contours_all, _ = cv2.findContours(dark, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        substantial = [c for c in dark_contours_all if cv2.contourArea(c) >= min_area]

        dark_area = 0.0
        nearby_contours: list[Any] = []
        search_radius = max(12, int(radius * float(self.config.get("body_search_radius_ratio", 0.28))))
        if marker_center is not None:
            local_mask = np.zeros_like(dark)
            cv2.circle(local_mask, marker_center, search_radius, 255, -1)
            local_dark = cv2.bitwise_and(dark, local_mask)
            local_contours, _ = cv2.findContours(local_dark, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            nearby_contours = list(local_contours)
            dark_area = max((float(cv2.contourArea(c)) for c in local_contours), default=0.0)

        minimum_dark = float(self.config["minimum_mouse_dark_area"])
        dark_verified = marker_center is not None and dark_area >= minimum_dark
        center_ratio = float(self.config["center_zone_ratio"])
        marker_centered = marker_center is not None and math.dist(marker_center, center) <= radius * center_ratio

        fallback_dark = False
        for contour in substantial:
            area = float(cv2.contourArea(contour))
            if area < minimum_dark:
                continue
            x, y, w, h = cv2.boundingRect(contour)
            aspect = w / max(1.0, float(h))
            moments = cv2.moments(contour)
            if moments["m00"] == 0 or not 0.18 <= aspect <= 5.5:
                continue
            contour_center = (
                int(moments["m10"] / moments["m00"]), int(moments["m01"] / moments["m00"])
            )
            if math.dist(contour_center, center) <= radius * 0.95:
                fallback_dark = True
                break

        return DetectionResult(
            marker_found=marker_center is not None,
            marker_center=marker_center,
            marker_area=marker_area,
            marker_centered=marker_centered,
            dark_area=dark_area,
            dark_verified=dark_verified,
            fallback_dark=fallback_dark,
            yellow_mask=yellow,
            dark_mask=dark,
            dark_contours=nearby_contours,
        )


class MotionDetector:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.previous: Optional[Any] = None

    def reset(self) -> None:
        self.previous = None

    def detect(self, frame: Any, body_center: Optional[tuple[int, int]]) -> MotionResult:
        gray = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (7, 7), 0)
        empty = np.zeros_like(gray)
        if self.previous is None:
            self.previous = gray
            return MotionResult(False, 0.0, empty)
        difference = cv2.absdiff(self.previous, gray)
        self.previous = gray
        mask = cv2.threshold(
            difference, int(self.config["motion_threshold"]), 255, cv2.THRESH_BINARY
        )[1]
        if body_center is not None:
            radius = int(min(frame.shape[:2]) * float(self.config.get("body_search_radius_ratio", 0.28)))
            cv2.circle(mask, body_center, max(15, radius), 0, -1)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        mask = cv2.dilate(mask, np.ones((9, 9), np.uint8), iterations=2)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        largest = max((float(cv2.contourArea(c)) for c in contours), default=0.0)
        return MotionResult(largest >= float(self.config["large_motion_area"]), largest, mask)


class ScreenCapture:
    def __init__(self) -> None:
        self._capture = mss.mss()

    def close(self) -> None:
        self._capture.close()

    def layout(self) -> list[dict[str, int]]:
        return [
            {key: int(mon[key]) for key in ("left", "top", "width", "height")}
            for mon in self._capture.monitors
        ]

    def grab(self, region: dict[str, int]) -> Any:
        image = np.asarray(self._capture.grab(region))
        return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)

    def grab_virtual_desktop(self) -> tuple[Any, dict[str, int]]:
        virtual = self.layout()[0]
        return self.grab(virtual), virtual


class ROISelector:
    WINDOW = "Select platform - ENTER confirm / ESC cancel"

    @staticmethod
    def select(capture: ScreenCapture) -> Optional[tuple[dict[str, int], int]]:
        image, virtual = capture.grab_virtual_desktop()
        height, width = image.shape[:2]
        scale = min(1.0, 1600.0 / width, 900.0 / height)
        shown = image if scale == 1.0 else cv2.resize(image, None, fx=scale, fy=scale)
        selection = cv2.selectROI(ROISelector.WINDOW, shown, showCrosshair=True, fromCenter=False)
        cv2.destroyWindow(ROISelector.WINDOW)
        x, y, w, h = selection
        if w < 20 or h < 20:
            return None
        roi = {
            "left": int(round(virtual["left"] + x / scale)),
            "top": int(round(virtual["top"] + y / scale)),
            "width": int(round(w / scale)),
            "height": int(round(h / scale)),
        }
        if roi["width"] < 80 or roi["height"] < 80:
            raise ValueError("Selected ROI is too small (minimum 80 x 80 pixels)")
        monitor_index = ROISelector._best_monitor(roi, capture.layout()[1:])
        return roi, monitor_index

    @staticmethod
    def _best_monitor(roi: dict[str, int], monitors: list[dict[str, int]]) -> int:
        best_index, best_area = 1, -1
        for index, monitor in enumerate(monitors, start=1):
            x1 = max(roi["left"], monitor["left"])
            y1 = max(roi["top"], monitor["top"])
            x2 = min(roi["left"] + roi["width"], monitor["left"] + monitor["width"])
            y2 = min(roi["top"] + roi["height"], monitor["top"] + monitor["height"])
            area = max(0, x2 - x1) * max(0, y2 - y1)
            if area > best_area:
                best_index, best_area = index, area
        return best_index


class OptodrumController:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.last_sent_at = -1e9
        self._is_windows = platform.system() == "Windows"
        self.cached_target_hwnd = 0
        self.last_target_title = str(config.get("target_window_title", ""))
        self.last_status = "Target not checked"
        if pyautogui is not None:
            pyautogui.PAUSE = 0.05

    @staticmethod
    def _user32() -> Any:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
        user32.IsWindow.argtypes = [ctypes.c_void_p]
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        user32.IsIconic.argtypes = [ctypes.c_void_p]
        user32.ShowWindowAsync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.restype = ctypes.c_bool
        user32.SetActiveWindow.argtypes = [ctypes.c_void_p]
        user32.SetFocus.argtypes = [ctypes.c_void_p]
        user32.AttachThreadInput.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_bool]
        user32.AttachThreadInput.restype = ctypes.c_bool
        user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ulong, ctypes.c_void_p]
        if hasattr(user32, "SwitchToThisWindow"):
            user32.SwitchToThisWindow.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        return user32

    @staticmethod
    def _kernel32() -> Any:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentThreadId.restype = ctypes.c_ulong
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)
        ]
        return kernel32

    def _window_title(self, hwnd: int) -> str:
        if not hwnd:
            return ""
        user32 = self._user32()
        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value.strip()

    def _window_pid(self, hwnd: int) -> int:
        process_id = ctypes.c_ulong(0)
        self._user32().GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        return int(process_id.value)

    def _window_class(self, hwnd: int) -> str:
        buffer = ctypes.create_unicode_buffer(256)
        self._user32().GetClassNameW(hwnd, buffer, len(buffer))
        return buffer.value

    def _process_name(self, pid: int) -> str:
        if not pid:
            return ""
        kernel32 = self._kernel32()
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            size = ctypes.c_ulong(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return Path(buffer.value).name
            return ""
        finally:
            kernel32.CloseHandle(handle)

    def enumerate_windows(self) -> list[WindowInfo]:
        if not self._is_windows:
            return []
        user32 = self._user32()
        windows: list[WindowInfo] = []
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        class Rect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(Rect)]

        @callback_type
        def enum_callback(hwnd: int, _lparam: int) -> bool:
            handle = int(hwnd)
            if not user32.IsWindowVisible(handle):
                return True
            pid = self._window_pid(handle)
            title = self._window_title(handle)
            if pid == os.getpid() or not title:
                return True
            rect = Rect()
            user32.GetWindowRect(handle, ctypes.byref(rect))
            area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
            if area < 4000 and not user32.IsIconic(handle):
                return True
            windows.append(WindowInfo(
                hwnd=handle,
                title=title,
                process_name=self._process_name(pid),
                class_name=self._window_class(handle),
                pid=pid,
                area=area,
            ))
            return True

        user32.EnumWindows(enum_callback, 0)
        return windows

    def set_target(self, info: WindowInfo) -> None:
        self.cached_target_hwnd = info.hwnd
        self.last_target_title = info.title
        self.config["target_window_title"] = info.title
        self.config["target_process_name"] = info.process_name
        self.config["target_window_class"] = info.class_name
        self.last_status = f"Selected: {info.process_name or 'unknown'} / {info.title}"

    def _match_score(self, info: WindowInfo) -> int:
        score = 0
        selected_title = str(self.config.get("target_window_title", "")).casefold()
        selected_process = str(self.config.get("target_process_name", "")).casefold()
        selected_class = str(self.config.get("target_window_class", "")).casefold()
        identity_matches = (
            (selected_process and info.process_name.casefold() == selected_process)
            or (selected_title and info.title.casefold() == selected_title)
        )
        if info.hwnd == self.cached_target_hwnd and identity_matches:
            return 1000000
        if selected_process and info.process_name.casefold() == selected_process:
            score += 10000
        if selected_title and info.title.casefold() == selected_title:
            score += 7000
        elif selected_title and selected_title in info.title.casefold():
            score += 3000
        if selected_class and info.class_name.casefold() == selected_class:
            score += 1000
        configured_keywords = self.config.get("window_title_keywords", [])
        keywords = list(configured_keywords) if isinstance(configured_keywords, list) else []
        legacy = str(self.config.get("window_title_keyword", "")).strip()
        if legacy and legacy.casefold() not in [str(k).casefold() for k in keywords]:
            keywords.append(legacy)
        for index, keyword in enumerate(keywords):
            if str(keyword).strip() and str(keyword).casefold() in info.title.casefold():
                score += max(100, 500 - index * 50)
                break
        return score + min(info.area // 100000, 50)

    def _find_window(self) -> Optional[WindowInfo]:
        windows = self.enumerate_windows()
        ranked = sorted(((self._match_score(info), info) for info in windows), key=lambda x: x[0], reverse=True)
        if not ranked or ranked[0][0] <= 50:
            self.last_status = "Target not found - press F6 to select"
            return None
        target = ranked[0][1]
        self.cached_target_hwnd = target.hwnd
        self.last_target_title = target.title
        return target

    def foreground_title(self) -> str:
        if not self._is_windows:
            return ""
        hwnd = int(self._user32().GetForegroundWindow() or 0)
        return self._window_title(hwnd)

    def is_optodrum_foreground(self) -> bool:
        if not self._is_windows:
            return False
        foreground = int(self._user32().GetForegroundWindow() or 0)
        target = self._find_window()
        return target is not None and foreground == target.hwnd

    def activate_target(self, reason: str = "Focus test") -> ControlResult:
        if not self._is_windows:
            return ControlResult(False, False, "Window activation is supported only on Windows")
        target = self._find_window()
        if target is None:
            return ControlResult(False, False, self.last_status)
        user32 = self._user32()
        kernel32 = self._kernel32()
        hwnd = target.hwnd
        attached_threads: list[tuple[int, int]] = []
        try:
            if user32.IsIconic(hwnd):
                user32.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
            else:
                user32.ShowWindowAsync(hwnd, 5)  # SW_SHOW

            foreground = int(user32.GetForegroundWindow() or 0)
            foreground_thread = int(user32.GetWindowThreadProcessId(foreground, None)) if foreground else 0
            target_thread = int(user32.GetWindowThreadProcessId(hwnd, None))
            current_thread = int(kernel32.GetCurrentThreadId())
            for other_thread in {foreground_thread, target_thread}:
                if other_thread and other_thread != current_thread:
                    if user32.AttachThreadInput(current_thread, other_thread, True):
                        attached_threads.append((current_thread, other_thread))

            for attempt in range(4):
                if attempt == 1:
                    # A press/release of ALT grants the caller a foreground transition on Windows.
                    user32.keybd_event(0x12, 0, 0, None)  # VK_MENU down
                    user32.keybd_event(0x12, 0, 0x0002, None)  # KEYEVENTF_KEYUP
                elif attempt == 2 and hasattr(user32, "SwitchToThisWindow"):
                    user32.SwitchToThisWindow(hwnd, True)
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
                user32.SetActiveWindow(hwnd)
                user32.SetFocus(hwnd)
                time.sleep(0.10)
                if int(user32.GetForegroundWindow() or 0) == hwnd:
                    self.last_status = f"Focused: {target.title}"
                    return ControlResult(True, True, self.last_status)
            actual = self.foreground_title() or "unknown"
            self.last_status = f"Focus failed; foreground is '{actual}'"
            return ControlResult(False, False, self.last_status)
        except Exception as exc:
            self.last_status = f"Window activation error: {exc}"
            return ControlResult(False, False, self.last_status)
        finally:
            for current_thread, other_thread in reversed(attached_threads):
                user32.AttachThreadInput(current_thread, other_thread, False)

    def press_space(self, reason: str, now: float) -> ControlResult:
        if bool(self.config["dry_run"]):
            message = f"DRY-RUN: would press Space ({reason}); use F7 to test focus"
            self.last_status = message
            print(message)
            return ControlResult(True, False, message)
        if now - self.last_sent_at < float(self.config["control_debounce_seconds"]):
            return ControlResult(False, False, "Space blocked by control debounce")
        activation = self.activate_target(reason)
        if not activation.success:
            return activation
        target = self._find_window()
        foreground = int(self._user32().GetForegroundWindow() or 0) if self._is_windows else 0
        if target is None or foreground != target.hwnd:
            return ControlResult(False, False, "Foreground changed after activation; no key sent")
        try:
            pyautogui.press("space")
            self.last_sent_at = time.monotonic()
            message = f"Space sent safely to '{target.title}' ({reason})"
            self.last_status = message
            return ControlResult(True, True, message)
        except Exception as exc:
            self.last_status = f"Key send error: {exc}"
            return ControlResult(False, False, self.last_status)


class WindowSelector:
    WINDOW = "Select Optodrum control window"

    @staticmethod
    def select(controller: OptodrumController) -> Optional[WindowInfo]:
        windows = controller.enumerate_windows()
        if not windows:
            return None
        windows.sort(key=lambda item: (controller._match_score(item), item.area), reverse=True)
        selected: dict[str, Optional[WindowInfo]] = {"value": None}
        row_height = 46
        header_height = 86
        visible = windows[:14]
        width = 900
        height = header_height + row_height * len(visible) + 18
        canvas = np.full((height, width, 3), (28, 24, 18), dtype=np.uint8)
        cv2.putText(canvas, "SELECT THE OPTODRUM / STIMULUS WINDOW", (24, 32),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.75, (235, 242, 246), 2, cv2.LINE_AA)
        cv2.putText(canvas, "Click a row to save it.  R refreshes.  ESC cancels.", (24, 62),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.48, (170, 190, 202), 1, cv2.LINE_AA)
        for index, info in enumerate(visible):
            top = header_height + index * row_height
            color = (42, 37, 29) if index % 2 == 0 else (48, 42, 33)
            cv2.rectangle(canvas, (16, top), (width - 16, top + row_height - 3), color, -1)
            cv2.putText(canvas, f"{index + 1:02d}", (28, top + 29), cv2.FONT_HERSHEY_SIMPLEX,
                        0.5, (220, 190, 72), 1, cv2.LINE_AA)
            process = info.process_name or "unknown.exe"
            cv2.putText(canvas, process[:24], (76, top + 29), cv2.FONT_HERSHEY_SIMPLEX,
                        0.48, (104, 210, 218), 1, cv2.LINE_AA)
            cv2.putText(canvas, info.title[:78], (270, top + 29), cv2.FONT_HERSHEY_SIMPLEX,
                        0.48, (225, 232, 237), 1, cv2.LINE_AA)

        def on_mouse(event: int, _x: int, y: int, _flags: int, _param: Any) -> None:
            if event != cv2.EVENT_LBUTTONDOWN or y < header_height:
                return
            index = (y - header_height) // row_height
            if 0 <= index < len(visible):
                selected["value"] = visible[index]

        cv2.namedWindow(WindowSelector.WINDOW, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(WindowSelector.WINDOW, width, min(height, 820))
        cv2.setMouseCallback(WindowSelector.WINDOW, on_mouse)
        refresh = False
        try:
            while selected["value"] is None:
                cv2.imshow(WindowSelector.WINDOW, canvas)
                key = cv2.waitKey(30) & 0xFF
                if key == 27:
                    return None
                if key in (ord("r"), ord("R")):
                    refresh = True
                    break
        finally:
            cv2.destroyWindow(WindowSelector.WINDOW)
        if refresh:
            return WindowSelector.select(controller)
        return selected["value"]


class KeyboardShortcuts:
    VK_F6 = 0x75
    VK_F7 = 0x76
    VK_CONTROL = 0x11
    VK_SPACE = 0x20
    VK_F8 = 0x77
    VK_F9 = 0x78
    VK_F10 = 0x79
    VK_F11 = 0x7A
    VK_F12 = 0x7B

    def __init__(self) -> None:
        self._is_windows = platform.system() == "Windows"
        self._down: dict[int, bool] = {}

    def poll(self) -> list[str]:
        if not self._is_windows:
            return []
        user32 = ctypes.windll.user32
        control = bool(user32.GetAsyncKeyState(self.VK_CONTROL) & 0x8000)
        events: list[str] = []
        mapping = {
            self.VK_F6: "F6",
            self.VK_F7: "F7",
            self.VK_F8: "CTRL_F8" if control else "F8",
            self.VK_F9: "CTRL_F9" if control else "F9",
            self.VK_F10: "F10",
            self.VK_F11: "F11",
            self.VK_F12: "F12",
            self.VK_SPACE: "SPACE",
        }
        for key, name in mapping.items():
            down = bool(user32.GetAsyncKeyState(key) & 0x8000)
            if down and not self._down.get(key, False):
                events.append(name)
            self._down[key] = down
        return events


class Beeper:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config

    def beep(self, index: int = 0, alarm: bool = False) -> None:
        if not bool(self.config.get("beep_enabled", True)):
            return
        try:
            if platform.system() == "Windows":
                import winsound

                frequency = 1200 if alarm else 700 + max(0, index) * 180
                winsound.Beep(frequency, 170)
            else:
                print("\a", end="", flush=True)
        except Exception:
            pass


class EventLogger:
    FIELDS = [
        "timestamp", "event", "state", "optodrum_state", "body_point_found", "body_x",
        "body_y", "body_centered", "yellow_area", "dark_area", "large_motion",
        "motion_area", "mouse_missing", "pause_action", "resume_action", "action_result",
        "dry_run", "error", "reason",
    ]

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.path = LOG_DIR / f"monitor_{datetime.now():%Y%m%d}.csv"
        self.last_summary = -1e9
        new_file = not self.path.exists() or self.path.stat().st_size == 0
        self._file = self.path.open("a", newline="", encoding="utf-8-sig")
        self._writer = csv.DictWriter(self._file, fieldnames=self.FIELDS)
        if new_file:
            self._writer.writeheader()
            self._file.flush()

    def close(self) -> None:
        self._file.flush()
        self._file.close()

    def log(
        self,
        event: str,
        sm: MonitorStateMachine,
        detection: Optional[DetectionResult] = None,
        motion: Optional[MotionResult] = None,
        reason: str = "",
        action_result: str = "",
        error: str = "",
    ) -> None:
        point = detection.marker_center if detection else None
        row = {
            "timestamp": datetime.now().isoformat(timespec="milliseconds"),
            "event": event,
            "state": sm.state.name,
            "optodrum_state": sm.optodrum_state.name,
            "body_point_found": bool(detection and detection.marker_found),
            "body_x": "" if point is None else point[0],
            "body_y": "" if point is None else point[1],
            "body_centered": bool(detection and detection.marker_centered),
            "yellow_area": 0.0 if detection is None else round(detection.marker_area, 2),
            "dark_area": 0.0 if detection is None else round(detection.dark_area, 2),
            "large_motion": bool(motion and motion.large_motion),
            "motion_area": 0.0 if motion is None else round(motion.largest_area, 2),
            "mouse_missing": not bool(detection and detection.dark_verified),
            "pause_action": event == "PAUSE_ACTION",
            "resume_action": event == "RESUME_ACTION",
            "action_result": action_result,
            "dry_run": bool(self.config["dry_run"]),
            "error": error,
            "reason": reason,
        }
        self._writer.writerow(row)
        self._file.flush()

    def maybe_summary(
        self,
        now: float,
        sm: MonitorStateMachine,
        detection: DetectionResult,
        motion: MotionResult,
    ) -> None:
        if now - self.last_summary >= float(self.config["log_summary_interval_seconds"]):
            self.last_summary = now
            self.log("SUMMARY", sm, detection, motion, sm.last_reason)


class DebugRenderer:
    WINDOW = "OD Mouse Monitor"

    BG = (29, 24, 18)
    PANEL = (43, 36, 28)
    PANEL_ALT = (51, 43, 34)
    BORDER = (72, 61, 48)
    TEXT = (241, 238, 232)
    MUTED = (173, 158, 139)
    CYAN = (218, 203, 67)
    GREEN = (132, 211, 86)
    AMBER = (76, 185, 244)
    RED = (111, 91, 245)

    @staticmethod
    def _fit(text: str, max_width: int, scale: float = 0.46, thickness: int = 1) -> str:
        if cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thickness)[0][0] <= max_width:
            return text
        shortened = text
        while shortened and cv2.getTextSize(
            shortened + "...", cv2.FONT_HERSHEY_SIMPLEX, scale, thickness
        )[0][0] > max_width:
            shortened = shortened[:-1]
        return shortened + "..."

    @staticmethod
    def _text(
        canvas: Any,
        text: str,
        position: tuple[int, int],
        color: tuple[int, int, int],
        scale: float = 0.46,
        thickness: int = 1,
    ) -> None:
        cv2.putText(
            canvas, text, position, cv2.FONT_HERSHEY_SIMPLEX,
            scale, color, thickness, cv2.LINE_AA,
        )

    @classmethod
    def _card(cls, canvas: Any, x: int, y: int, w: int, h: int, title: str) -> None:
        cv2.rectangle(canvas, (x, y), (x + w, y + h), cls.PANEL, -1)
        cv2.rectangle(canvas, (x, y), (x + 4, y + h), cls.CYAN, -1)
        cls._text(canvas, title.upper(), (x + 18, y + 23), cls.MUTED, 0.38, 1)

    @classmethod
    def _pill(
        cls,
        canvas: Any,
        x: int,
        y: int,
        text: str,
        color: tuple[int, int, int],
    ) -> int:
        text_width = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.40, 1)[0][0]
        width = text_width + 24
        cv2.rectangle(canvas, (x, y), (x + width, y + 28), cls.PANEL_ALT, -1)
        cv2.circle(canvas, (x + 11, y + 14), 4, color, -1)
        cls._text(canvas, text, (x + 20, y + 19), cls.TEXT, 0.40, 1)
        return width

    @classmethod
    def _state_color(cls, state: MonitorState) -> tuple[int, int, int]:
        if state in (MonitorState.MONITORING, MonitorState.COOLDOWN):
            return cls.GREEN
        if state in (MonitorState.MISSING_PENDING, MonitorState.RETURN_PENDING,
                     MonitorState.RESUME_COUNTDOWN):
            return cls.AMBER
        if state == MonitorState.PAUSED_BY_MONITOR:
            return cls.RED
        return cls.MUTED

    @staticmethod
    def render(
        frame: Any,
        detection: DetectionResult,
        motion: MotionResult,
        sm: MonitorStateMachine,
        config: dict[str, Any],
        now: float,
        mouse_present: bool,
        controller: OptodrumController,
    ) -> Any:
        annotated = frame.copy()
        h, w = annotated.shape[:2]
        center = (w // 2, h // 2)
        radius = int(min(w, h) * 0.5 * float(config["platform_inner_scale"]))
        center_radius = int(radius * float(config["center_zone_ratio"]))
        cv2.circle(annotated, center, radius, DebugRenderer.CYAN, 2)
        cv2.circle(annotated, center, center_radius, DebugRenderer.AMBER, 1)
        if detection.dark_contours:
            cv2.drawContours(annotated, detection.dark_contours, -1, DebugRenderer.RED, 2)
        if detection.marker_center is not None:
            marker_color = DebugRenderer.GREEN if detection.dark_verified else DebugRenderer.RED
            cv2.circle(annotated, detection.marker_center, 9, marker_color, 2)
            cv2.circle(annotated, detection.marker_center, 2, marker_color, -1)

        desired_height = min(600, max(430, h))
        video_scale = min(desired_height / max(1, h), 720 / max(1, w))
        video_width = max(1, int(w * video_scale))
        video_height = max(1, int(h * video_scale))
        interpolation = cv2.INTER_CUBIC if video_scale > 1 else cv2.INTER_AREA
        video = cv2.resize(annotated, (video_width, video_height), interpolation=interpolation)

        margin = 16
        header_height = 72
        footer_height = 60
        panel_width = 370
        content_height = max(video_height, 570)
        canvas_width = margin * 3 + video_width + panel_width
        canvas_height = header_height + content_height + footer_height + margin
        canvas = np.full((canvas_height, canvas_width, 3), DebugRenderer.BG, dtype=np.uint8)

        state_color = DebugRenderer._state_color(sm.state)
        DebugRenderer._text(canvas, "OD / PLATFORM WATCH", (margin, 26), DebugRenderer.MUTED, 0.42, 1)
        DebugRenderer._text(canvas, sm.state.name.replace("_", " "), (margin, 55), state_color, 0.74, 2)

        pill_x = max(330, video_width - 20)
        pill_x += DebugRenderer._pill(
            canvas, pill_x, 23, "MOUSE PRESENT" if mouse_present else "MOUSE MISSING",
            DebugRenderer.GREEN if mouse_present else DebugRenderer.RED,
        ) + 10
        DebugRenderer._pill(
            canvas, pill_x, 23, "SIMULATION" if config["dry_run"] else "LIVE CONTROL",
            DebugRenderer.AMBER if config["dry_run"] else DebugRenderer.RED,
        )

        video_x = margin
        video_y = header_height + (content_height - video_height) // 2
        cv2.rectangle(
            canvas, (video_x - 2, video_y - 2),
            (video_x + video_width + 1, video_y + video_height + 1), DebugRenderer.BORDER, 2,
        )
        canvas[video_y:video_y + video_height, video_x:video_x + video_width] = video

        panel_x = margin * 2 + video_width
        card_width = panel_width
        card_y = header_height

        DebugRenderer._card(canvas, panel_x, card_y, card_width, 108, "Control target")
        target = controller.last_target_title or "Not selected - press F6"
        DebugRenderer._text(
            canvas, DebugRenderer._fit(target, card_width - 34, 0.48),
            (panel_x + 18, card_y + 51), DebugRenderer.TEXT, 0.48, 1,
        )
        DebugRenderer._text(
            canvas, DebugRenderer._fit(controller.last_status, card_width - 34, 0.40),
            (panel_x + 18, card_y + 79),
            DebugRenderer.GREEN if controller.last_status.startswith("Focused") else DebugRenderer.MUTED,
            0.40, 1,
        )

        card_y += 120
        DebugRenderer._card(canvas, panel_x, card_y, card_width, 142, "Detection")
        marker = "NONE" if detection.marker_center is None else f"{detection.marker_center[0]}, {detection.marker_center[1]}"
        detection_rows = [
            ("BODY MARKER", marker, DebugRenderer.GREEN if detection.marker_found else DebugRenderer.RED),
            ("CENTER ZONE", "YES" if detection.marker_centered else "NO",
             DebugRenderer.GREEN if detection.marker_centered else DebugRenderer.MUTED),
            ("YELLOW AREA", f"{detection.marker_area:.1f} px", DebugRenderer.TEXT),
            ("DARK BODY", f"{detection.dark_area:.1f} px", DebugRenderer.TEXT),
        ]
        for index, (label, value, color) in enumerate(detection_rows):
            y = card_y + 48 + index * 22
            DebugRenderer._text(canvas, label, (panel_x + 18, y), DebugRenderer.MUTED, 0.36, 1)
            DebugRenderer._text(canvas, value, (panel_x + 190, y), color, 0.42, 1)

        card_y += 154
        DebugRenderer._card(canvas, panel_x, card_y, card_width, 103, "Timing / motion")
        DebugRenderer._text(canvas, "MISSING", (panel_x + 18, card_y + 50), DebugRenderer.MUTED, 0.36, 1)
        DebugRenderer._text(canvas, f"{sm.missing_duration(now):.2f} s", (panel_x + 112, card_y + 50),
                            DebugRenderer.TEXT, 0.44, 1)
        DebugRenderer._text(canvas, "RETURN", (panel_x + 210, card_y + 50), DebugRenderer.MUTED, 0.36, 1)
        DebugRenderer._text(canvas, f"{sm.return_duration(now):.2f} s", (panel_x + 286, card_y + 50),
                            DebugRenderer.TEXT, 0.44, 1)
        motion_color = DebugRenderer.RED if motion.large_motion else DebugRenderer.GREEN
        DebugRenderer._text(canvas, "LARGE MOTION", (panel_x + 18, card_y + 79), DebugRenderer.MUTED, 0.36, 1)
        DebugRenderer._text(canvas, "YES" if motion.large_motion else "NO", (panel_x + 142, card_y + 79),
                            motion_color, 0.42, 1)
        DebugRenderer._text(canvas, f"{motion.largest_area:.0f} px", (panel_x + 210, card_y + 79),
                            DebugRenderer.TEXT, 0.42, 1)

        card_y += 115
        remaining = max(92, header_height + content_height - card_y)
        DebugRenderer._card(canvas, panel_x, card_y, card_width, remaining, "Last event")
        reason = sm.last_reason or "No events yet"
        first = DebugRenderer._fit(reason, card_width - 36, 0.41)
        DebugRenderer._text(canvas, first, (panel_x + 18, card_y + 51), DebugRenderer.TEXT, 0.41, 1)
        controls = (
            f"Optodrum {sm.optodrum_state.name}  |  pause {bool(config['auto_pause'])}  "
            f"resume {bool(config['auto_resume'])}"
        )
        DebugRenderer._text(
            canvas, DebugRenderer._fit(controls, card_width - 36, 0.36),
            (panel_x + 18, card_y + 77), DebugRenderer.MUTED, 0.36, 1,
        )

        footer_y = header_height + content_height + 22
        DebugRenderer._text(
            canvas,
            "F6 TARGET   F7 TEST FOCUS   F8 ARM   F9 ROI   F10 SIMULATION   F11 AUTO-RESUME   F12 STOP",
            (margin, footer_y), DebugRenderer.TEXT, 0.39, 1,
        )
        DebugRenderer._text(
            canvas,
            "CTRL+F8 RUNNING   CTRL+F9 PAUSED   C CALIBRATE   S SAVE   Q / ESC QUIT",
            (margin, footer_y + 24), DebugRenderer.MUTED, 0.37, 1,
        )
        return canvas


class CalibrationUI:
    CONTROL_WINDOW = "Calibration Controls"

    def __init__(self, manager: ConfigManager, capture: ScreenCapture, roi: dict[str, int]) -> None:
        self.manager = manager
        self.config = manager.config
        self.capture = capture
        self.roi = roi

    def run(self) -> bool:
        original = copy.deepcopy(self.config)
        cv2.namedWindow(self.CONTROL_WINDOW, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(self.CONTROL_WINDOW, 620, 500)
        values = {
            "Y H low": (self.config["yellow_hsv_lower"][0], 179),
            "Y S low": (self.config["yellow_hsv_lower"][1], 255),
            "Y V low": (self.config["yellow_hsv_lower"][2], 255),
            "Y H high": (self.config["yellow_hsv_upper"][0], 179),
            "Y S high": (self.config["yellow_hsv_upper"][1], 255),
            "Y V high": (self.config["yellow_hsv_upper"][2], 255),
            "Dark gray": (self.config["dark_gray_threshold"], 255),
            "Marker min": (self.config["yellow_marker_min_area"], 5000),
            "Marker max": (self.config["yellow_marker_max_area"], 10000),
            "Mouse dark min": (self.config["minimum_mouse_dark_area"], 50000),
            "Center percent": (int(self.config["center_zone_ratio"] * 100), 100),
            "Large motion": (self.config["large_motion_area"], 100000),
        }
        for name, (value, maximum) in values.items():
            cv2.createTrackbar(name, self.CONTROL_WINDOW, int(value), maximum, lambda _value: None)
        detector = MouseDetector(self.config)
        try:
            while True:
                self._read_trackbars()
                frame = self.capture.grab(self.roi)
                result = detector.detect(frame)
                preview = frame.copy()
                if result.marker_center is not None:
                    cv2.circle(preview, result.marker_center, 9, (0, 255, 0), 2)
                if result.dark_contours:
                    cv2.drawContours(preview, result.dark_contours, -1, (255, 0, 255), 2)
                cv2.putText(
                    preview,
                    f"yellow={result.marker_area:.1f} dark={result.dark_area:.1f} verified={result.dark_verified}",
                    (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 1, cv2.LINE_AA,
                )
                cv2.imshow("Calibration Preview", preview)
                cv2.imshow("Calibration Yellow Mask", result.yellow_mask)
                cv2.imshow("Calibration Dark Mask", result.dark_mask)
                key = cv2.waitKey(20) & 0xFF
                if key in (ord("s"), ord("S")):
                    self.manager.save()
                    return True
                if key == 27:
                    self.config.clear()
                    self.config.update(original)
                    return False
        finally:
            for name in (
                self.CONTROL_WINDOW, "Calibration Preview", "Calibration Yellow Mask",
                "Calibration Dark Mask",
            ):
                try:
                    cv2.destroyWindow(name)
                except Exception:
                    pass

    def _read_trackbars(self) -> None:
        value = lambda name: cv2.getTrackbarPos(name, self.CONTROL_WINDOW)
        lower = [value("Y H low"), value("Y S low"), value("Y V low")]
        upper = [value("Y H high"), value("Y S high"), value("Y V high")]
        self.config["yellow_hsv_lower"] = [min(a, b) for a, b in zip(lower, upper)]
        self.config["yellow_hsv_upper"] = [max(a, b) for a, b in zip(lower, upper)]
        self.config["dark_gray_threshold"] = value("Dark gray")
        marker_min, marker_max = value("Marker min"), value("Marker max")
        self.config["yellow_marker_min_area"] = min(marker_min, marker_max)
        self.config["yellow_marker_max_area"] = max(marker_min, marker_max)
        self.config["minimum_mouse_dark_area"] = value("Mouse dark min")
        self.config["center_zone_ratio"] = max(0.1, value("Center percent") / 100.0)
        self.config["large_motion_area"] = value("Large motion")


class OptodrumMonitorApp:
    def __init__(self) -> None:
        self.manager = ConfigManager()
        self.config = self.manager.load()
        self.capture = ScreenCapture()
        self.controller = OptodrumController(self.config)
        self.detector = MouseDetector(self.config)
        self.motion_detector = MotionDetector(self.config)
        self.state_machine = MonitorStateMachine(self.config)
        self.shortcuts = KeyboardShortcuts()
        self.beeper = Beeper(self.config)
        self.logger = EventLogger(self.config)
        self.last_verified_at: Optional[float] = None
        self.roi = self._ensure_roi()
        if platform.system() == "Windows" and not (
            self.config.get("target_window_title") or self.config.get("target_process_name")
        ):
            self._select_control_window(initial=True)

    def _ensure_roi(self, force: bool = False) -> dict[str, int]:
        layout = self.capture.layout()
        saved_roi = self.config.get("roi")
        saved_layout = self.config.get("screen_layout")
        if not force and self._valid_roi(saved_roi) and saved_layout == layout:
            return {key: int(saved_roi[key]) for key in ("left", "top", "width", "height")}
        if saved_roi and saved_layout != layout:
            print("[INFO] Display layout/resolution changed; please select the platform again.")
        selected = ROISelector.select(self.capture)
        if selected is None:
            raise RuntimeError("ROI selection cancelled")
        roi, monitor_index = selected
        self.config["roi"] = roi
        self.config["monitor_index"] = monitor_index
        self.config["screen_layout"] = layout
        self.manager.save()
        return roi

    @staticmethod
    def _valid_roi(value: Any) -> bool:
        return isinstance(value, dict) and all(
            isinstance(value.get(key), int) and value[key] > (0 if key in ("width", "height") else -100000)
            for key in ("left", "top", "width", "height")
        )

    def run(self) -> int:
        now = time.monotonic()
        if bool(self.config.get("monitoring_enabled", True)):
            self.state_machine.arm(now)
        self.logger.log("START", self.state_machine, reason="Application started")
        last_state = self.state_machine.state
        try:
            while True:
                loop_started = time.monotonic()
                frame = self.capture.grab(self.roi)
                detection = self.detector.detect(frame)
                motion = self.motion_detector.detect(frame, detection.marker_center)
                mouse_present = self._presence(detection, loop_started)
                observation = Observation(
                    mouse_present=mouse_present,
                    valid_return=(
                        detection.marker_found and detection.marker_centered
                        and detection.dark_verified and not motion.large_motion
                    ),
                    marker_found=detection.marker_found,
                    marker_centered=detection.marker_centered,
                    dark_verified=detection.dark_verified,
                    large_motion=motion.large_motion,
                )

                for event in self.shortcuts.poll():
                    if self._handle_global_event(event, loop_started, detection, motion):
                        return 0
                actions = self.state_machine.update(observation, loop_started)
                for action in actions:
                    self._execute_action(action, loop_started, detection, motion)

                if self.state_machine.state != last_state:
                    self.logger.log(
                        "STATE_CHANGE", self.state_machine, detection, motion,
                        reason=f"{last_state.name} -> {self.state_machine.state.name}: {self.state_machine.last_reason}",
                    )
                    last_state = self.state_machine.state
                self.logger.maybe_summary(loop_started, self.state_machine, detection, motion)
                view = DebugRenderer.render(
                    frame, detection, motion, self.state_machine, self.config, loop_started,
                    mouse_present, self.controller,
                )
                cv2.imshow(DebugRenderer.WINDOW, view)
                key = cv2.waitKeyEx(1)
                if self._handle_window_key(key, loop_started, detection, motion):
                    return 0

                target = 1.0 / float(self.config["capture_fps"])
                remaining = target - (time.monotonic() - loop_started)
                if remaining > 0:
                    time.sleep(remaining)
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            self.logger.log("FATAL", self.state_machine, reason="Fatal error", error=str(exc))
            print(f"[ERROR] {exc}")
            return 1
        finally:
            self.logger.log("STOP", self.state_machine, reason="Application stopped")
            self.logger.close()
            self.capture.close()
            cv2.destroyAllWindows()

    def _presence(self, detection: DetectionResult, now: float) -> bool:
        if detection.marker_found and detection.dark_verified:
            self.last_verified_at = now
            return True
        if (
            detection.fallback_dark and self.last_verified_at is not None
            and now - self.last_verified_at <= float(self.config["body_marker_grace_seconds"])
        ):
            return True
        return False

    def _execute_action(
        self,
        action: StateAction,
        now: float,
        detection: DetectionResult,
        motion: MotionResult,
    ) -> None:
        if action.kind == ActionKind.BEEP:
            self.beeper.beep(action.beep_index, alarm=action.beep_index == 0)
            self.logger.log("BEEP", self.state_machine, detection, motion, action.reason)
            return
        if action.kind == ActionKind.PAUSE:
            self.beeper.beep(alarm=True)
        result = self.controller.press_space(action.reason, now)
        self.state_machine.handle_control_result(action.kind, result, time.monotonic())
        event = "PAUSE_ACTION" if action.kind == ActionKind.PAUSE else "RESUME_ACTION"
        self.logger.log(
            event, self.state_machine, detection, motion, action.reason,
            action_result=result.message, error="" if result.success else result.message,
        )

    def _handle_global_event(
        self,
        event: str,
        now: float,
        detection: DetectionResult,
        motion: MotionResult,
    ) -> bool:
        if event == "SPACE":
            if (
                self.controller.is_optodrum_foreground()
                and now - self.controller.last_sent_at > 0.75
            ):
                self.state_machine.external_space_detected(now)
                self.logger.log("EXTERNAL_SPACE", self.state_machine, detection, motion, self.state_machine.last_reason)
            return False
        if event == "F8":
            if self.state_machine.monitoring_enabled:
                self.state_machine.disarm(now, "F8: monitoring disabled")
            else:
                self.state_machine.arm(now)
        elif event == "F6":
            self._select_control_window(initial=False)
        elif event == "F7":
            result = self.controller.activate_target("F7 focus test")
            self.state_machine.last_reason = result.message
            self.logger.log(
                "FOCUS_TEST", self.state_machine, detection, motion, result.message,
                action_result=result.message, error="" if result.success else result.message,
            )
        elif event == "CTRL_F8":
            self.state_machine.sync_running(now)
        elif event == "CTRL_F9":
            self.state_machine.sync_paused(now)
        elif event == "F9":
            self._reselect_roi(now)
        elif event == "F10":
            self.config["dry_run"] = not bool(self.config["dry_run"])
            self.state_machine.disarm(now, "F10 changed dry-run; re-arm explicitly")
        elif event == "F11":
            self.config["auto_resume"] = not bool(self.config["auto_resume"])
            if not self.config["auto_resume"] and self.state_machine.state in (
                MonitorState.RETURN_PENDING, MonitorState.RESUME_COUNTDOWN
            ):
                self.state_machine._enter(MonitorState.PAUSED_BY_MONITOR, now)
                self.state_machine.last_reason = "F11: auto-resume disabled"
        elif event == "F12":
            self.config["auto_pause"] = False
            self.config["auto_resume"] = False
            self.state_machine.disarm(now, "F12 EMERGENCY: all automatic control disabled")
            self.beeper.beep(alarm=True)
        self.logger.log(f"HOTKEY_{event}", self.state_machine, detection, motion, self.state_machine.last_reason)
        return False

    def _handle_window_key(
        self,
        key: int,
        now: float,
        detection: DetectionResult,
        motion: MotionResult,
    ) -> bool:
        low = key & 0xFF
        if low in (ord("q"), ord("Q"), 27):
            return True
        if low in (ord("c"), ord("C")):
            self.state_machine.disarm(now, "Calibration opened; re-arm after calibration")
            saved = CalibrationUI(self.manager, self.capture, self.roi).run()
            self.detector = MouseDetector(self.config)
            self.motion_detector.reset()
            self.logger.log("CALIBRATION", self.state_machine, detection, motion, "saved" if saved else "cancelled")
        elif low in (ord("s"), ord("S")):
            self.config["monitoring_enabled"] = self.state_machine.monitoring_enabled
            self.manager.save()
            self.state_machine.last_reason = "Configuration saved"
            self.logger.log("CONFIG_SAVED", self.state_machine, detection, motion, self.state_machine.last_reason)
        elif platform.system() != "Windows":
            fallback = {
                0x75: "F6", 0x76: "F7", 0x77: "F8", 0x78: "F9", 0x79: "F10",
                0x7A: "F11", 0x7B: "F12", 7208960: "F6", 7274496: "F7",
                7340032: "F8", 7405568: "F9", 7471104: "F10", 7536640: "F11",
                7602176: "F12",
            }
            if key in fallback:
                self._handle_global_event(fallback[key], now, detection, motion)
        return False

    def _reselect_roi(self, now: float) -> None:
        self.state_machine.disarm(now, "ROI reselection opened")
        selected = ROISelector.select(self.capture)
        if selected is None:
            self.state_machine.last_reason = "ROI reselection cancelled"
            return
        self.roi, monitor_index = selected
        self.config["roi"] = self.roi
        self.config["monitor_index"] = monitor_index
        self.config["screen_layout"] = self.capture.layout()
        self.manager.save()
        self.motion_detector.reset()
        self.last_verified_at = None
        self.state_machine.last_reason = "ROI saved; press F8 to re-arm"

    def _select_control_window(self, initial: bool) -> None:
        now = time.monotonic()
        if not initial:
            self.state_machine.disarm(now, "Control window selection opened")
        selected = WindowSelector.select(self.controller)
        if selected is None:
            self.controller.last_status = "Window selection cancelled - press F6 to retry"
            if not initial:
                self.state_machine.last_reason = self.controller.last_status
            return
        self.controller.set_target(selected)
        self.manager.save()
        self.state_machine.last_reason = f"Control target saved: {selected.title}"


def dependency_error() -> Optional[str]:
    missing = []
    for module, name in ((cv2, "opencv-python"), (np, "numpy"), (mss, "mss"), (pyautogui, "pyautogui")):
        if module is None:
            missing.append(name)
    if missing:
        return "Missing dependencies: " + ", ".join(missing) + ". Run install_dependencies.bat."
    if sys.version_info < (3, 10):
        return "Python 3.10 or newer is required."
    return None


def main() -> int:
    problem = dependency_error()
    if problem:
        print(f"[ERROR] {problem}")
        return 2
    if platform.system() != "Windows":
        print("[WARN] Detection can run here, but real Optodrum key control is Windows-only.")
    try:
        return OptodrumMonitorApp().run()
    except Exception as exc:
        print(f"[FATAL] Startup failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
