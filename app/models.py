"""Pydantic models shared by the simulator and its HTTP API."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class DeviceType(str, Enum):
    """Types of devices the simulator can model."""

    LIGHT = "light"
    THERMOSTAT = "thermostat"
    LOCK = "lock"
    BLIND = "blind"
    PLUG = "plug"
    CAMERA = "camera"
    MOTION_SENSOR = "motion_sensor"
    TEMPERATURE_SENSOR = "temperature_sensor"
    CONTACT_SENSOR = "contact_sensor"


class EventLevel(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class Device(BaseModel):
    """A simulated device and its current state."""

    id: str
    name: str
    room: str
    type: DeviceType
    online: bool = True
    battery: float | None = None
    state: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime


class DeviceCreate(BaseModel):
    """Payload for creating an extra device at runtime."""

    id: str | None = None
    name: str
    room: str = "Unassigned"
    type: DeviceType
    online: bool = True
    battery: float | None = None


class Command(BaseModel):
    """A command sent to a device."""

    action: str
    params: dict[str, Any] = Field(default_factory=dict)


class Event(BaseModel):
    """Something that happened in the simulated home."""

    id: int
    timestamp: datetime
    device_id: str | None = None
    device_name: str | None = None
    room: str | None = None
    level: EventLevel = EventLevel.INFO
    action: str
    message: str


class Scene(BaseModel):
    """A named preset that applies several commands at once."""

    name: str
    description: str


class SimulationStatus(BaseModel):
    """Runtime information about the simulation loop."""

    running: bool
    tick_seconds: float
    ticks: int
    outdoor_temperature: float
    device_count: int
    event_count: int


class HomeSnapshot(BaseModel):
    """A complete point-in-time view of the simulated home."""

    devices: list[Device]
    events: list[Event]
    status: SimulationStatus
    scenes: list[Scene]
