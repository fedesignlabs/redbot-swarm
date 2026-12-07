import math
from dataclasses import dataclass


@dataclass(frozen=True)
class TwistCommand:
    linear_m_s: float
    angular_rad_s: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.linear_m_s) or not math.isfinite(self.angular_rad_s):
            raise ValueError("Twist values must be finite")


@dataclass(frozen=True)
class WheelTargets:
    left_rad_s: float
    right_rad_s: float
