"""Core configuration, state, and telemetry models for Auto-Clicker."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class TargetMode(str, Enum):
    """How each cycle chooses the target point to move to."""

    AROUND_SAVED = "around_saved"      # Random point within radius R around saved point(s)
    RANDOM_SAVED = "random_saved"      # Pick a random saved point (+ optional jitter radius)
    CUSTOM_REGION = "custom_region"    # Random point inside a user-defined rectangle
    FULL_SCREEN = "full_screen"        # Random point anywhere on screen (with safe margin)


class ClickType(str, Enum):
    """Mouse left-click action type."""

    SINGLE = "single"
    DOUBLE = "double"
    HOLD = "hold"


class LoopMode(str, Enum):
    """Continuous loop termination strategy."""

    INFINITE = "infinite"          # Repeat continuously until manually stopped
    FIXED_CYCLES = "fixed_cycles"  # Stop after N cycles
    DURATION = "duration"          # Stop after total elapsed seconds


class BackendPreference(str, Enum):
    """Preferred OS mouse input backend."""

    AUTO = "auto"
    WIN32 = "win32"
    MACOS = "macos"
    UINPUT = "uinput"
    YDOTOOL = "ydotool"
    SIMULATION = "simulation"


class EnginePhase(str, Enum):
    """Current live phase of the automation engine."""

    IDLE = "idle"
    START_DELAY = "start_delay"
    MOVING = "moving"
    CLICKING = "clicking"
    RETURNING = "returning"
    WAITING = "waiting"
    PAUSED = "paused"


@dataclass
class ScreenGeometry:
    """Logical screen bounding box in display coordinates."""

    x: int = 0
    y: int = 0
    width: int = 1920
    height: int = 1080
    scale: float = 1.0

    def clamp(self, px: float, py: float, margin: int = 0) -> tuple[float, float]:
        min_x = float(self.x + margin)
        max_x = float(self.x + max(margin, self.width - 1 - margin))
        min_y = float(self.y + margin)
        max_y = float(self.y + max(margin, self.height - 1 - margin))
        return (
            max(min_x, min(max_x, px)),
            max(min_y, min(max_y, py)),
        )


@dataclass
class SavedPoint:
    """A saved mouse coordinate."""

    x: int
    y: int
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"x": int(self.x), "y": int(self.y), "label": str(self.label)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SavedPoint:
        return cls(
            x=int(data.get("x", 0)),
            y=int(data.get("y", 0)),
            label=str(data.get("label", "")),
        )


@dataclass
class TargetRegion:
    """Rectangular area on screen for custom random targeting."""

    x1: int = 200
    y1: int = 150
    x2: int = 1200
    y2: int = 750

    def normalized(self) -> tuple[int, int, int, int]:
        left, right = sorted((int(self.x1), int(self.x2)))
        top, bottom = sorted((int(self.y1), int(self.y2)))
        return left, top, right, bottom

    def to_dict(self) -> dict[str, int]:
        l, t, r, b = self.normalized()
        return {"x1": l, "y1": t, "x2": r, "y2": b}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TargetRegion:
        return cls(
            x1=int(data.get("x1", 200)),
            y1=int(data.get("y1", 150)),
            x2=int(data.get("x2", 1200)),
            y2=int(data.get("y2", 750)),
        )


@dataclass
class MovementConfig:
    """Natural human-like cursor movement settings."""

    target_mode: TargetMode = TargetMode.AROUND_SAVED
    random_radius: int = 30                # px around saved point
    screen_margin: int = 40                # safe border margin for full screen mode
    region: TargetRegion = field(default_factory=TargetRegion)
    natural_curve: bool = True             # Cubic Bezier arc + ease-in-out
    human_jitter: bool = True              # Subtle hand tremor + slight overshoot
    duration_min: float = 0.30             # seconds
    duration_max: float = 0.65             # seconds
    return_to_saved: bool = False          # Return smoothly to the saved anchor after click

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_mode": self.target_mode.value,
            "random_radius": int(self.random_radius),
            "screen_margin": int(self.screen_margin),
            "region": self.region.to_dict(),
            "natural_curve": bool(self.natural_curve),
            "human_jitter": bool(self.human_jitter),
            "duration_min": float(self.duration_min),
            "duration_max": float(self.duration_max),
            "return_to_saved": bool(self.return_to_saved),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MovementConfig:
        mode_raw = data.get("target_mode", TargetMode.AROUND_SAVED.value)
        try:
            mode = TargetMode(mode_raw)
        except ValueError:
            mode = TargetMode.AROUND_SAVED
        return cls(
            target_mode=mode,
            random_radius=max(0, int(data.get("random_radius", 30))),
            screen_margin=max(0, int(data.get("screen_margin", 40))),
            region=TargetRegion.from_dict(data.get("region", {})),
            natural_curve=bool(data.get("natural_curve", True)),
            human_jitter=bool(data.get("human_jitter", True)),
            duration_min=max(0.05, float(data.get("duration_min", 0.30))),
            duration_max=max(0.05, float(data.get("duration_max", 0.65))),
            return_to_saved=bool(data.get("return_to_saved", False)),
        )


@dataclass
class ClickConfig:
    """Left-click behavior settings."""

    enabled: bool = True
    click_type: ClickType = ClickType.SINGLE
    clicks_per_cycle: int = 1
    hold_min_ms: int = 45
    hold_max_ms: int = 95
    inter_click_delay_ms: int = 110

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "click_type": self.click_type.value,
            "clicks_per_cycle": max(1, int(self.clicks_per_cycle)),
            "hold_min_ms": max(10, int(self.hold_min_ms)),
            "hold_max_ms": max(10, int(self.hold_max_ms)),
            "inter_click_delay_ms": max(20, int(self.inter_click_delay_ms)),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ClickConfig:
        raw_type = data.get("click_type", ClickType.SINGLE.value)
        try:
            click_type = ClickType(raw_type)
        except ValueError:
            click_type = ClickType.SINGLE
        return cls(
            enabled=bool(data.get("enabled", True)),
            click_type=click_type,
            clicks_per_cycle=max(1, int(data.get("clicks_per_cycle", 1))),
            hold_min_ms=max(10, int(data.get("hold_min_ms", 45))),
            hold_max_ms=max(10, int(data.get("hold_max_ms", 95))),
            inter_click_delay_ms=max(20, int(data.get("inter_click_delay_ms", 110))),
        )


@dataclass
class TimerConfig:
    """Timer and continuous loop settings."""

    loop_mode: LoopMode = LoopMode.INFINITE
    max_cycles: int = 50
    max_duration_sec: int = 1800          # 30 minutes when loop_mode == DURATION
    interval_sec: float = 2.0             # Wait between cycles
    interval_jitter_sec: float = 0.5      # Random +/- jitter on interval
    start_delay_sec: int = 3              # Countdown before first cycle

    def to_dict(self) -> dict[str, Any]:
        return {
            "loop_mode": self.loop_mode.value,
            "max_cycles": max(1, int(self.max_cycles)),
            "max_duration_sec": max(1, int(self.max_duration_sec)),
            "interval_sec": max(0.05, float(self.interval_sec)),
            "interval_jitter_sec": max(0.0, float(self.interval_jitter_sec)),
            "start_delay_sec": max(0, int(self.start_delay_sec)),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TimerConfig:
        raw_mode = data.get("loop_mode", LoopMode.INFINITE.value)
        try:
            loop_mode = LoopMode(raw_mode)
        except ValueError:
            loop_mode = LoopMode.INFINITE
        return cls(
            loop_mode=loop_mode,
            max_cycles=max(1, int(data.get("max_cycles", 50))),
            max_duration_sec=max(1, int(data.get("max_duration_sec", 1800))),
            interval_sec=max(0.05, float(data.get("interval_sec", 2.0))),
            interval_jitter_sec=max(0.0, float(data.get("interval_jitter_sec", 0.5))),
            start_delay_sec=max(0, int(data.get("start_delay_sec", 3))),
        )


@dataclass
class AppConfig:
    """Complete persisted configuration for Auto-Clicker."""

    saved_points: list[SavedPoint] = field(default_factory=list)
    movement: MovementConfig = field(default_factory=MovementConfig)
    click: ClickConfig = field(default_factory=ClickConfig)
    timer: TimerConfig = field(default_factory=TimerConfig)
    backend: BackendPreference = BackendPreference.AUTO
    simulation_mode: bool = False
    failsafe_on_manual_move: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "saved_points": [pt.to_dict() for pt in self.saved_points],
            "movement": self.movement.to_dict(),
            "click": self.click.to_dict(),
            "timer": self.timer.to_dict(),
            "backend": self.backend.value,
            "simulation_mode": bool(self.simulation_mode),
            "failsafe_on_manual_move": bool(self.failsafe_on_manual_move),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppConfig:
        raw_backend = data.get("backend", BackendPreference.AUTO.value)
        try:
            backend = BackendPreference(raw_backend)
        except ValueError:
            backend = BackendPreference.AUTO
        points = [
            SavedPoint.from_dict(item)
            for item in data.get("saved_points", [])
            if isinstance(item, dict)
        ]
        return cls(
            saved_points=points,
            movement=MovementConfig.from_dict(data.get("movement", {})),
            click=ClickConfig.from_dict(data.get("click", {})),
            timer=TimerConfig.from_dict(data.get("timer", {})),
            backend=backend,
            simulation_mode=bool(data.get("simulation_mode", False)),
            failsafe_on_manual_move=bool(data.get("failsafe_on_manual_move", False)),
        )


@dataclass
class EngineTelemetry:
    """Live snapshot emitted from the automation engine to the UI."""

    phase: EnginePhase = EnginePhase.IDLE
    running: bool = False
    paused: bool = False
    cycles_completed: int = 0
    clicks_performed: int = 0
    elapsed_sec: float = 0.0
    countdown_sec: float = 0.0
    countdown_total_sec: float = 0.0
    active_point_index: int = -1
    current_pos: tuple[float, float] | None = None
    last_target: tuple[float, float] | None = None
    active_path: list[tuple[float, float]] = field(default_factory=list)
    last_click_pos: tuple[float, float] | None = None
    last_click_seq: int = 0
    status_text: str = "Sẵn sàng"

    def progress_fraction(self) -> float:
        if self.countdown_total_sec <= 0:
            return 0.0
        elapsed = self.countdown_total_sec - self.countdown_sec
        return max(0.0, min(1.0, elapsed / self.countdown_total_sec))

    def copy(self) -> EngineTelemetry:
        data = asdict(self)
        data["phase"] = self.phase
        return EngineTelemetry(**data)
