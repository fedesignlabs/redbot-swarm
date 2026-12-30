from google.protobuf import struct_pb2 as _struct_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class RobotInfo(_message.Message):
    __slots__ = ("schema_version", "robot_id", "capabilities", "host_version", "firmware_version", "firmware_board")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROBOT_ID_FIELD_NUMBER: _ClassVar[int]
    CAPABILITIES_FIELD_NUMBER: _ClassVar[int]
    HOST_VERSION_FIELD_NUMBER: _ClassVar[int]
    FIRMWARE_VERSION_FIELD_NUMBER: _ClassVar[int]
    FIRMWARE_BOARD_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    robot_id: str
    capabilities: _containers.RepeatedScalarFieldContainer[str]
    host_version: str
    firmware_version: str
    firmware_board: str
    def __init__(self, schema_version: _Optional[int] = ..., robot_id: _Optional[str] = ..., capabilities: _Optional[_Iterable[str]] = ..., host_version: _Optional[str] = ..., firmware_version: _Optional[str] = ..., firmware_board: _Optional[str] = ...) -> None: ...

class RobotState(_message.Message):
    __slots__ = ("schema_version", "robot_id", "mode", "motion", "health", "sensors", "active_task_id")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROBOT_ID_FIELD_NUMBER: _ClassVar[int]
    MODE_FIELD_NUMBER: _ClassVar[int]
    MOTION_FIELD_NUMBER: _ClassVar[int]
    HEALTH_FIELD_NUMBER: _ClassVar[int]
    SENSORS_FIELD_NUMBER: _ClassVar[int]
    ACTIVE_TASK_ID_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    robot_id: str
    mode: str
    motion: _struct_pb2.Struct
    health: _struct_pb2.Struct
    sensors: _struct_pb2.Struct
    active_task_id: str
    def __init__(self, schema_version: _Optional[int] = ..., robot_id: _Optional[str] = ..., mode: _Optional[str] = ..., motion: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ..., health: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ..., sensors: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ..., active_task_id: _Optional[str] = ...) -> None: ...

class LedCommand(_message.Message):
    __slots__ = ("schema_version", "robot_id", "left_a", "left_b", "right_a", "right_b")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROBOT_ID_FIELD_NUMBER: _ClassVar[int]
    LEFT_A_FIELD_NUMBER: _ClassVar[int]
    LEFT_B_FIELD_NUMBER: _ClassVar[int]
    RIGHT_A_FIELD_NUMBER: _ClassVar[int]
    RIGHT_B_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    robot_id: str
    left_a: int
    left_b: int
    right_a: int
    right_b: int
    def __init__(self, schema_version: _Optional[int] = ..., robot_id: _Optional[str] = ..., left_a: _Optional[int] = ..., left_b: _Optional[int] = ..., right_a: _Optional[int] = ..., right_b: _Optional[int] = ...) -> None: ...

class VelocityCommand(_message.Message):
    __slots__ = ("schema_version", "robot_id", "linear_m_s", "angular_rad_s")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROBOT_ID_FIELD_NUMBER: _ClassVar[int]
    LINEAR_M_S_FIELD_NUMBER: _ClassVar[int]
    ANGULAR_RAD_S_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    robot_id: str
    linear_m_s: float
    angular_rad_s: float
    def __init__(self, schema_version: _Optional[int] = ..., robot_id: _Optional[str] = ..., linear_m_s: _Optional[float] = ..., angular_rad_s: _Optional[float] = ...) -> None: ...

class Task(_message.Message):
    __slots__ = ("schema_version", "robot_id", "task_id", "task_type", "parameters_json", "status", "progress", "message", "created_at", "updated_at")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROBOT_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_TYPE_FIELD_NUMBER: _ClassVar[int]
    PARAMETERS_JSON_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PROGRESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    robot_id: str
    task_id: str
    task_type: str
    parameters_json: str
    status: str
    progress: float
    message: str
    created_at: str
    updated_at: str
    def __init__(self, schema_version: _Optional[int] = ..., robot_id: _Optional[str] = ..., task_id: _Optional[str] = ..., task_type: _Optional[str] = ..., parameters_json: _Optional[str] = ..., status: _Optional[str] = ..., progress: _Optional[float] = ..., message: _Optional[str] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ...) -> None: ...

class NextTaskReply(_message.Message):
    __slots__ = ("schema_version", "robot_id", "task")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROBOT_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    robot_id: str
    task: Task
    def __init__(self, schema_version: _Optional[int] = ..., robot_id: _Optional[str] = ..., task: _Optional[_Union[Task, _Mapping]] = ...) -> None: ...

class TaskStatusUpdate(_message.Message):
    __slots__ = ("schema_version", "robot_id", "task_id", "status", "progress", "message")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROBOT_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PROGRESS_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    robot_id: str
    task_id: str
    status: str
    progress: float
    message: str
    def __init__(self, schema_version: _Optional[int] = ..., robot_id: _Optional[str] = ..., task_id: _Optional[str] = ..., status: _Optional[str] = ..., progress: _Optional[float] = ..., message: _Optional[str] = ...) -> None: ...

class CameraCommand(_message.Message):
    __slots__ = ("schema_version", "robot_id", "enabled", "fps", "width", "height", "quality")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROBOT_ID_FIELD_NUMBER: _ClassVar[int]
    ENABLED_FIELD_NUMBER: _ClassVar[int]
    FPS_FIELD_NUMBER: _ClassVar[int]
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    HEIGHT_FIELD_NUMBER: _ClassVar[int]
    QUALITY_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    robot_id: str
    enabled: bool
    fps: int
    width: int
    height: int
    quality: int
    def __init__(self, schema_version: _Optional[int] = ..., robot_id: _Optional[str] = ..., enabled: _Optional[bool] = ..., fps: _Optional[int] = ..., width: _Optional[int] = ..., height: _Optional[int] = ..., quality: _Optional[int] = ...) -> None: ...

class BenchSnapshot(_message.Message):
    __slots__ = ("schema_version", "robot_id", "boot_id", "snapshot_index", "uptime_ms", "front_bumper_pressed", "rear_bumper_pressed", "button_pressed", "range_age_ms", "range_status", "range_mm", "button_count")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROBOT_ID_FIELD_NUMBER: _ClassVar[int]
    BOOT_ID_FIELD_NUMBER: _ClassVar[int]
    SNAPSHOT_INDEX_FIELD_NUMBER: _ClassVar[int]
    UPTIME_MS_FIELD_NUMBER: _ClassVar[int]
    FRONT_BUMPER_PRESSED_FIELD_NUMBER: _ClassVar[int]
    REAR_BUMPER_PRESSED_FIELD_NUMBER: _ClassVar[int]
    BUTTON_PRESSED_FIELD_NUMBER: _ClassVar[int]
    RANGE_AGE_MS_FIELD_NUMBER: _ClassVar[int]
    RANGE_STATUS_FIELD_NUMBER: _ClassVar[int]
    RANGE_MM_FIELD_NUMBER: _ClassVar[int]
    BUTTON_COUNT_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    robot_id: str
    boot_id: int
    snapshot_index: int
    uptime_ms: int
    front_bumper_pressed: bool
    rear_bumper_pressed: bool
    button_pressed: bool
    range_age_ms: int
    range_status: str
    range_mm: int
    button_count: int
    def __init__(self, schema_version: _Optional[int] = ..., robot_id: _Optional[str] = ..., boot_id: _Optional[int] = ..., snapshot_index: _Optional[int] = ..., uptime_ms: _Optional[int] = ..., front_bumper_pressed: _Optional[bool] = ..., rear_bumper_pressed: _Optional[bool] = ..., button_pressed: _Optional[bool] = ..., range_age_ms: _Optional[int] = ..., range_status: _Optional[str] = ..., range_mm: _Optional[int] = ..., button_count: _Optional[int] = ...) -> None: ...
