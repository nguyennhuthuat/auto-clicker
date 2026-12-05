"""Human-like mouse trajectory generation and random target sampling."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .models import MovementConfig, SavedPoint, ScreenGeometry, TargetMode


@dataclass(frozen=True)
class TrajectoryStep:
    """A single timed sample along a cursor movement path."""

    x: float
    y: float
    dt: float  # seconds to wait after moving to (x, y)


def minimum_jerk(t: float) -> float:
    """Minimum-jerk easing curve (Flash & Hogan human arm/hand movement model).

    Produces smooth zero-velocity, zero-acceleration start and stop.
    """
    t = max(0.0, min(1.0, t))
    return t * t * t * (10.0 + t * (-15.0 + 6.0 * t))


def sample_random_in_circle(
    cx: float,
    cy: float,
    radius: float,
    rng: random.Random | None = None,
) -> tuple[float, float]:
    """Uniformly sample a random point inside a circle of radius R around (cx, cy).

    Uses a mild Gaussian bias toward the center when radius > 0 so clicks cluster
    naturally around the target like a real human rather than hugging the rim.
    """
    r = rng or random
    if radius <= 0:
        return float(cx), float(cy)

    angle = r.uniform(0.0, 2.0 * math.pi)
    # Mix uniform disk and centered distribution for organic spread
    u = r.random()
    dist = radius * (u ** 0.65)
    return cx + dist * math.cos(angle), cy + dist * math.sin(angle)


def pick_target_point(
    config: MovementConfig,
    saved_points: list[SavedPoint],
    screen: ScreenGeometry,
    cycle_index: int = 0,
    rng: random.Random | None = None,
) -> tuple[tuple[float, float], int, SavedPoint | None]:
    """Choose the next random target point according to MovementConfig.

    Returns:
        ((target_x, target_y), active_saved_index_or_-1, anchor_saved_point_or_None)
    """
    r = rng or random
    mode = config.target_mode

    if mode == TargetMode.AROUND_SAVED and saved_points:
        idx = cycle_index % len(saved_points)
        anchor = saved_points[idx]
        tx, ty = sample_random_in_circle(anchor.x, anchor.y, config.random_radius, r)
        return screen.clamp(tx, ty), idx, anchor

    if mode == TargetMode.RANDOM_SAVED and saved_points:
        idx = r.randrange(len(saved_points))
        anchor = saved_points[idx]
        tx, ty = sample_random_in_circle(anchor.x, anchor.y, config.random_radius, r)
        return screen.clamp(tx, ty), idx, anchor

    if mode == TargetMode.CUSTOM_REGION:
        left, top, right, bottom = config.region.normalized()
        left_c, top_c = screen.clamp(left, top)
        right_c, bottom_c = screen.clamp(right, bottom)
        if right_c <= left_c:
            right_c = left_c + 1
        if bottom_c <= top_c:
            bottom_c = top_c + 1
        tx = r.uniform(left_c, right_c)
        ty = r.uniform(top_c, bottom_c)
        anchor = saved_points[cycle_index % len(saved_points)] if saved_points else None
        idx = cycle_index % len(saved_points) if saved_points else -1
        return screen.clamp(tx, ty), idx, anchor

    # FULL_SCREEN (also graceful fallback when saved_points is empty)
    margin = min(config.screen_margin, max(0, min(screen.width, screen.height) // 4))
    min_x = screen.x + margin
    max_x = screen.x + max(margin + 1, screen.width - 1 - margin)
    min_y = screen.y + margin
    max_y = screen.y + max(margin + 1, screen.height - 1 - margin)
    tx = r.uniform(min_x, max_x)
    ty = r.uniform(min_y, max_y)
    anchor = saved_points[0] if saved_points else None
    return screen.clamp(tx, ty), (0 if saved_points else -1), anchor


def generate_natural_trajectory(
    start: tuple[float, float],
    end: tuple[float, float],
    screen: ScreenGeometry,
    duration: float = 0.45,
    natural_curve: bool = True,
    human_jitter: bool = True,
    hz: int = 90,
    rng: random.Random | None = None,
) -> list[TrajectoryStep]:
    """Generate a realistic human-like cursor trajectory from `start` to `end`.

    Features:
    - Cubic Bezier path with natural lateral wrist arc
    - Minimum-jerk ease-in / ease-out velocity curve
    - Optional subtle hand micro-tremor (fading cleanly to 0 at endpoints)
    - Optional slight human overshoot + corrective settling on longer moves
    """
    r = rng or random
    x0, y0 = float(start[0]), float(start[1])
    x3, y3 = screen.clamp(float(end[0]), float(end[1]))

    dx = x3 - x0
    dy = y3 - y0
    dist = math.hypot(dx, dy)

    if not natural_curve or duration <= 0.02 or dist < 1.5:
        return [TrajectoryStep(x=x3, y=y3, dt=0.0)]

    # Scale duration slightly with distance so short hops aren't sluggish and long
    # sweeps aren't unrealistically snappy, while staying close to user config.
    effective_duration = max(0.06, float(duration))
    steps = max(10, min(240, int(round(effective_duration * hz))))
    base_dt = effective_duration / steps

    # Unit perpendicular vector for lateral arc
    ux = dx / dist
    uy = dy / dist
    px = -uy
    py = ux

    # Random lateral curvature proportional to distance (capped for elegance)
    arc_sign = r.choice((-1.0, 1.0))
    arc_mag = min(dist * r.uniform(0.08, 0.24), 160.0) * arc_sign
    arc_mag2 = arc_mag * r.uniform(0.35, 0.95) + r.uniform(-12.0, 12.0)

    t1 = r.uniform(0.22, 0.42)
    t2 = r.uniform(0.58, 0.82)
    cx1 = x0 + dx * t1 + px * arc_mag
    cy1 = y0 + dy * t1 + py * arc_mag
    cx2 = x0 + dx * t2 + px * arc_mag2
    cy2 = y0 + dy * t2 + py * arc_mag2

    # Optional subtle overshoot on longer distances (> 120px)
    overshoot = human_jitter and dist > 120.0 and r.random() < 0.35
    if overshoot:
        over_px = r.uniform(3.0, min(14.0, dist * 0.035))
        over_lat = r.uniform(-4.0, 4.0)
        main_end_x, main_end_y = screen.clamp(
            x3 + ux * over_px + px * over_lat,
            y3 + uy * over_px + py * over_lat,
        )
        main_steps = max(8, int(steps * 0.84))
        settle_steps = max(4, steps - main_steps)
    else:
        main_end_x, main_end_y = x3, y3
        main_steps = steps
        settle_steps = 0

    # Low-frequency smooth hand tremor parameters
    tremor_amp = min(2.2, dist * 0.008) if human_jitter else 0.0
    phase_a = r.uniform(0.0, 2.0 * math.pi)
    phase_b = r.uniform(0.0, 2.0 * math.pi)
    freq_a = r.uniform(2.0, 4.5)
    freq_b = r.uniform(4.5, 8.0)

    trajectory: list[TrajectoryStep] = []

    for i in range(1, main_steps + 1):
        u = i / main_steps
        s = minimum_jerk(u)
        inv = 1.0 - s

        # Cubic Bezier interpolation
        bx = (
            inv * inv * inv * x0
            + 3.0 * inv * inv * s * cx1
            + 3.0 * inv * s * s * cx2
            + s * s * s * main_end_x
        )
        by = (
            inv * inv * inv * y0
            + 3.0 * inv * inv * s * cy1
            + 3.0 * inv * s * s * cy2
            + s * s * s * main_end_y
        )

        # Fade micro-tremor to 0 at start and end
        if tremor_amp > 0.0 and i < main_steps:
            envelope = math.sin(math.pi * u) ** 1.4
            jitter_lat = tremor_amp * envelope * (
                0.65 * math.sin(freq_a * math.pi * u + phase_a)
                + 0.35 * math.sin(freq_b * math.pi * u + phase_b)
            )
            bx += px * jitter_lat
            by += py * jitter_lat

        bx, by = screen.clamp(bx, by)
        dt = base_dt * r.uniform(0.88, 1.12) if human_jitter else base_dt
        trajectory.append(TrajectoryStep(x=bx, y=by, dt=dt))

    # Corrective settling phase after overshoot
    if settle_steps > 0:
        sx0, sy0 = main_end_x, main_end_y
        for j in range(1, settle_steps + 1):
            u = j / settle_steps
            s = minimum_jerk(u)
            bx = sx0 + (x3 - sx0) * s
            by = sy0 + (y3 - sy0) * s
            bx, by = screen.clamp(bx, by)
            dt = base_dt * 1.15
            trajectory.append(TrajectoryStep(x=bx, y=by, dt=dt))

    # Guarantee final sample lands cleanly on exact target
    if trajectory:
        trajectory[-1] = TrajectoryStep(x=x3, y=y3, dt=0.0)
    else:
        trajectory.append(TrajectoryStep(x=x3, y=y3, dt=0.0))

    return trajectory
