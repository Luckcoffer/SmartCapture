"""Acceptance thresholds and canonical rules for Embodied Filming Robot QA."""

from dataclasses import dataclass, asdict
from typing import Dict, Any


@dataclass(frozen=True)
class AcceptanceThresholds:
    # Final edited clip duration bounds (seconds)
    clip_min_duration_sec: float = 10.0
    clip_max_duration_sec: float = 20.0

    # Continuous readable duration required for front logo and right-side texture (seconds)
    min_front_readable_sec: float = 2.0
    min_side_readable_sec: float = 2.0

    # Framing center box: central 60% width x 60% height => [0.2, 0.8] normalized
    center_box_x_min: float = 0.20
    center_box_x_max: float = 0.80
    center_box_y_min: float = 0.20
    center_box_y_max: float = 0.80
    min_center_hit_rate: float = 0.80

    # Sharpness & confidence defaults (can be calibrated per camera/lighting setup)
    min_laplacian_var: float = 45.0
    min_track_confidence: float = 0.50

    # Anti-crop / real viewpoint verification thresholds
    max_digital_zoom_ratio: float = 1.15
    min_side_view_yaw_delta_deg: float = 25.0

    # Blind-test acceptance bar (5 independent runs from fresh directories, >=4 pass)
    blind_test_total_rounds: int = 5
    blind_test_min_passes: int = 4

    # Maximum gap (seconds) tolerated inside a "continuous" readable segment
    max_segment_gap_sec: float = 0.15

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


DEFAULT_THRESHOLDS = AcceptanceThresholds()
