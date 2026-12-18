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


@dataclass(frozen=True)
class CameraSettings:
    fps: int
    width: int
    height: int
    quality: int


MAX_JPEG_BYTES = 256 * 1024


def is_valid_jpeg(data: bytes) -> bool:
    return (
        isinstance(data, (bytes, bytearray))
        and 3 <= len(data) <= MAX_JPEG_BYTES
        and data[:2] == b"\xff\xd8"
        and data[-2:] == b"\xff\xd9"
    )


@dataclass(frozen=True)
class LedLevels:
    left_a: int
    left_b: int
    right_a: int
    right_b: int

    def __post_init__(self) -> None:
        levels = (self.left_a, self.left_b, self.right_a, self.right_b)
        if any(
            type(level) is not int or not 0 <= level <= 255
            for level in levels
        ):
            raise ValueError("LED levels must be integers from 0 to 255")
