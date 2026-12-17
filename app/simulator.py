"""In-memory simulation engine for a small smart home.

The simulator owns device state, drives periodic changes on a background task,
records an event log, and applies named scenes. All state mutations happen
under an :class:`asyncio.Lock` so HTTP handlers and the tick loop cannot race.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections import deque
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

from .models import Device, DeviceCreate, DeviceType, Event, EventLevel, Scene, SimulationStatus

MAX_EVENTS = 300
STATE_VERSION = 2  # Bump when the seed data or saved schema changes.
EventQueue = asyncio.Queue[Event]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _float_param(params: dict[str, Any], key: str, default: float | None = None) -> float:
    value = params.get(key, default)
    if value is None:
        raise ValueError(f"Missing required parameter '{key}'")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Parameter '{key}' must be a number") from exc


def _int_param(params: dict[str, Any], key: str, default: int | None = None) -> int:
    return int(_float_param(params, key, default))


def _bool_param(params: dict[str, Any], key: str, default: bool | None = None) -> bool:
    value = params.get(key, default)
    if value is None:
        raise ValueError(f"Missing required parameter '{key}'")
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "1", "yes", "on"}:
        return True
    if isinstance(value, str) and value.lower() in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"Parameter '{key}' must be a boolean")


def _choice_param(params: dict[str, Any], key: str, choices: Iterable[str]) -> str:
    value = params.get(key)
    if value not in choices:
        choices_text = ", ".join(sorted(choices))
        raise ValueError(f"Parameter '{key}' must be one of: {choices_text}")
    return str(value)


Handler = Callable[["HomeSimulator", Device, dict[str, Any]], None]


class HomeSimulator:
    """Simulate devices and expose safe async operations on their state."""

    def __init__(
        self,
        *,
        tick_seconds: float = 2.0,
        data_file: Path | None = None,
        autostart: bool = False,
    ) -> None:
        self.tick_seconds = tick_seconds
        self.data_file = data_file or Path.home() / ".smart-home-simulator" / "state.json"
        self.devices: dict[str, Device] = {}
        self.events: deque[Event] = deque(maxlen=MAX_EVENTS)
        self._event_id = 0
        self._listeners: set[EventQueue] = set()
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._ticks = 0
        self.outdoor_temperature = 18.0
        self._room_temperature: dict[str, float] = {
            "Living Room": 21.5,
            "Kitchen": 21.0,
            "Bedroom": 20.0,
            "Hallway": 20.5,
            "Entrance": 19.5,
            "Dining Room": 21.0,
            "Bathroom": 22.0,
            "Office": 20.5,
            "Garage": 16.0,
            "Patio": 17.0,
            "Laundry": 19.0,
            "Guest Room": 20.0,
        }
        self._camera_alert_cooldown: dict[str, datetime] = {}
        self._handlers = self._build_handlers()
        self._scenes = self._build_scenes()
        self.load_or_seed()

    # ------------------------------------------------------------------
    # Bootstrap
    # ------------------------------------------------------------------
    @staticmethod
    def default_state(device_type: DeviceType) -> dict[str, Any]:
        """Return a fresh state dictionary for a device type."""
        states: dict[DeviceType, dict[str, Any]] = {
            DeviceType.LIGHT: {
                "on": False,
                "brightness": 80,
                "color_temp": 4000,
                "auto": False,
                "auto_brightness": 60,
                "auto_off_minutes": 0,
                "turned_on_at": None,
            },
            DeviceType.THERMOSTAT: {"mode": "auto", "target": 21.0, "fan": "auto"},
            DeviceType.LOCK: {"locked": True},
            DeviceType.BLIND: {"position": 100, "tilt": 0},
            DeviceType.PLUG: {"on": False, "power_w": 0.0, "base_power_w": 60.0},
            DeviceType.CAMERA: {
                "recording": False,
                "motion_detect": True,
                "privacy_mode": False,
            },
            DeviceType.MOTION_SENSOR: {
                "motion": False,
                "sensitivity": 70,
                "last_triggered": None,
            },
            DeviceType.TEMPERATURE_SENSOR: {"temperature": 21.0, "humidity": 45.0},
            DeviceType.CONTACT_SENSOR: {"open": False},
        }
        return deepcopy(states[device_type])

    @staticmethod
    def seed_devices() -> list[Device]:
        """A 50-device sample home spread across twelve rooms."""
        now = utcnow()
        specs: list[tuple[str, str, str, DeviceType, float | None]] = [
            # Living room, kitchen and bedroom
            ("living_room_light", "Living Room Lamp", "Living Room", DeviceType.LIGHT, None),
            ("kitchen_light", "Kitchen Ceiling", "Kitchen", DeviceType.LIGHT, None),
            ("bedroom_light", "Bedroom Lamp", "Bedroom", DeviceType.LIGHT, None),
            ("living_room_thermostat", "Main Thermostat", "Living Room", DeviceType.THERMOSTAT, None),
            ("front_door_lock", "Front Door Lock", "Entrance", DeviceType.LOCK, 87),
            ("back_door_lock", "Back Door Lock", "Kitchen", DeviceType.LOCK, 64),
            ("living_room_blind", "Living Room Blinds", "Living Room", DeviceType.BLIND, None),
            ("bedroom_blind", "Bedroom Blinds", "Bedroom", DeviceType.BLIND, None),
            ("tv_plug", "TV Power Plug", "Living Room", DeviceType.PLUG, None),
            ("front_camera", "Front Door Camera", "Entrance", DeviceType.CAMERA, None),
            ("living_room_motion", "Living Room Motion", "Living Room", DeviceType.MOTION_SENSOR, 92),
            ("hallway_motion", "Hallway Motion", "Hallway", DeviceType.MOTION_SENSOR, 78),
            ("living_room_temp", "Living Room Climate", "Living Room", DeviceType.TEMPERATURE_SENSOR, 96),
            ("front_door_contact", "Front Door Contact", "Entrance", DeviceType.CONTACT_SENSOR, 71),
            # More lighting
            ("dining_light", "Dining Room Chandelier", "Dining Room", DeviceType.LIGHT, None),
            ("hallway_light", "Hallway Strip", "Hallway", DeviceType.LIGHT, None),
            ("bathroom_light", "Bathroom Vanity", "Bathroom", DeviceType.LIGHT, None),
            ("office_light", "Office Desk Lamp", "Office", DeviceType.LIGHT, None),
            ("garage_light", "Garage Work Light", "Garage", DeviceType.LIGHT, None),
            ("patio_light", "Patio Floodlight", "Patio", DeviceType.LIGHT, None),
            ("guest_light", "Guest Room Lamp", "Guest Room", DeviceType.LIGHT, None),
            # Climate control
            ("bedroom_thermostat", "Bedroom Thermostat", "Bedroom", DeviceType.THERMOSTAT, None),
            ("office_thermostat", "Office Thermostat", "Office", DeviceType.THERMOSTAT, None),
            # Entry points
            ("garage_lock", "Garage Door Lock", "Garage", DeviceType.LOCK, 73),
            ("patio_lock", "Patio Door Lock", "Patio", DeviceType.LOCK, 58),
            # Window coverings
            ("kitchen_blind", "Kitchen Blinds", "Kitchen", DeviceType.BLIND, None),
            ("office_blind", "Office Blinds", "Office", DeviceType.BLIND, None),
            ("dining_blind", "Dining Room Blinds", "Dining Room", DeviceType.BLIND, None),
            ("guest_blind", "Guest Room Blinds", "Guest Room", DeviceType.BLIND, None),
            # Power outlets
            ("kitchen_plug", "Coffee Maker Plug", "Kitchen", DeviceType.PLUG, None),
            ("office_plug", "Computer Plug", "Office", DeviceType.PLUG, None),
            ("bedroom_plug", "Bedside Plug", "Bedroom", DeviceType.PLUG, None),
            ("patio_plug", "Patio Outlet", "Patio", DeviceType.PLUG, None),
            ("garage_plug", "Garage Outlet", "Garage", DeviceType.PLUG, None),
            ("laundry_plug", "Washer Plug", "Laundry", DeviceType.PLUG, None),
            # Cameras
            ("backyard_camera", "Backyard Camera", "Patio", DeviceType.CAMERA, None),
            ("garage_camera", "Garage Camera", "Garage", DeviceType.CAMERA, None),
            ("hallway_camera", "Hallway Camera", "Hallway", DeviceType.CAMERA, None),
            # Motion sensors
            ("kitchen_motion", "Kitchen Motion", "Kitchen", DeviceType.MOTION_SENSOR, 83),
            ("entry_motion", "Entry Motion", "Entrance", DeviceType.MOTION_SENSOR, 68),
            ("bedroom_motion", "Bedroom Motion", "Bedroom", DeviceType.MOTION_SENSOR, 90),
            ("office_motion", "Office Motion", "Office", DeviceType.MOTION_SENSOR, 74),
            ("patio_motion", "Patio Motion", "Patio", DeviceType.MOTION_SENSOR, 55),
            # Climate sensors
            ("kitchen_temp", "Kitchen Climate", "Kitchen", DeviceType.TEMPERATURE_SENSOR, 94),
            ("bedroom_temp", "Bedroom Climate", "Bedroom", DeviceType.TEMPERATURE_SENSOR, 88),
            ("office_temp", "Office Climate", "Office", DeviceType.TEMPERATURE_SENSOR, 91),
            ("patio_temp", "Patio Weather", "Patio", DeviceType.TEMPERATURE_SENSOR, 67),
            # Door and window contacts
            ("back_door_contact", "Back Door Contact", "Kitchen", DeviceType.CONTACT_SENSOR, 76),
            ("garage_contact", "Garage Contact", "Garage", DeviceType.CONTACT_SENSOR, 61),
            ("patio_contact", "Patio Door Contact", "Patio", DeviceType.CONTACT_SENSOR, 82),
        ]
        devices = [
            Device(
                id=device_id,
                name=name,
                room=room,
                type=device_type,
                battery=battery,
                state=HomeSimulator.default_state(device_type),
                updated_at=now,
            )
            for device_id, name, room, device_type, battery in specs
        ]
        initial_states: dict[str, dict[str, Any]] = {
            "living_room_light": {"on": True, "brightness": 65},
            "living_room_blind": {"position": 75},
            "living_room_thermostat": {"target": 22.0},
            "office_light": {"on": True, "brightness": 40},
            "bedroom_light": {"auto": True},
            "tv_plug": {"on": True, "power_w": 58.0},
            "front_camera": {"recording": True},
        }
        for device in devices:
            device.state.update(initial_states.get(device.id, {}))
        return devices

    def load_or_seed(self) -> None:
        """Load persisted state, falling back to the seeded 50-device home."""
        loaded = False
        if self.data_file.exists():
            try:
                payload = json.loads(self.data_file.read_text(encoding="utf-8"))
                if payload.get("version") == STATE_VERSION:
                    for raw in payload.get("devices", []):
                        device = Device.model_validate(raw)
                        expected = self.default_state(device.type)
                        expected.update(device.state)
                        device.state = expected
                        self.devices[device.id] = device
                    self._room_temperature.update(payload.get("room_temperature", {}))
                    self._ticks = int(payload.get("ticks", 0))
                    self.outdoor_temperature = float(
                        payload.get("outdoor_temperature", self.outdoor_temperature)
                    )
                    self._event_id = int(payload.get("event_id", 0))
                    for raw in payload.get("events", [])[-MAX_EVENTS:]:
                        self.events.append(Event.model_validate(raw))
                    loaded = True
            except (OSError, ValueError, KeyError, TypeError):
                # Corrupt or outdated state should never stop the simulator.
                self.devices.clear()
                self.events.clear()
        if not loaded:
            for device in self.seed_devices():
                self.devices[device.id] = device
            self._record(None, "system", f"Loaded {len(self.devices)} sample devices")

    def _persist(self) -> None:
        try:
            self.data_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": STATE_VERSION,
                "devices": [device.model_dump(mode="json") for device in self.devices.values()],
                "events": [event.model_dump(mode="json") for event in self.events],
                "event_id": self._event_id,
                "ticks": self._ticks,
                "outdoor_temperature": self.outdoor_temperature,
                "room_temperature": self._room_temperature,
            }
            self.data_file.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        except OSError:
            # Persistence is best-effort; the simulator keeps running in memory.
            pass

    # ------------------------------------------------------------------
    # Event handling
    # ------------------------------------------------------------------
    def _record(
        self,
        device: Device | None,
        action: str,
        message: str,
        level: EventLevel = EventLevel.INFO,
    ) -> Event:
        self._event_id += 1
        event = Event(
            id=self._event_id,
            timestamp=utcnow(),
            device_id=device.id if device else None,
            device_name=device.name if device else "System",
            room=device.room if device else None,
            level=level,
            action=action,
            message=message,
        )
        self.events.append(event)
        for queue in tuple(self._listeners):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass
        return event

    def subscribe(self) -> EventQueue:
        queue: EventQueue = asyncio.Queue(maxsize=100)
        self._listeners.add(queue)
        return queue

    def unsubscribe(self, queue: EventQueue) -> None:
        self._listeners.discard(queue)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="home-simulator-loop")
        self._record(None, "simulation", "Simulation started")

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._persist()
        self._record(None, "simulation", "Simulation stopped")

    async def _loop(self) -> None:
        while self._running:
            await asyncio.sleep(self.tick_seconds)
            try:
                await self.tick_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive background guard
                self._record(None, "simulation", f"Tick failed: {exc}", EventLevel.ERROR)

    async def set_speed(self, tick_seconds: float) -> float:
        if not 0.2 <= tick_seconds <= 60:
            raise ValueError("tick_seconds must be between 0.2 and 60")
        async with self._lock:
            self.tick_seconds = round(tick_seconds, 2)
        self._record(None, "simulation", f"Simulation speed set to {self.tick_seconds}s per tick")
        return self.tick_seconds

    async def status(self) -> SimulationStatus:
        async with self._lock:
            return SimulationStatus(
                running=self._running,
                tick_seconds=self.tick_seconds,
                ticks=self._ticks,
                outdoor_temperature=self.outdoor_temperature,
                device_count=len(self.devices),
                event_count=len(self.events),
            )

    # ------------------------------------------------------------------
    # Device operations
    # ------------------------------------------------------------------
    async def list_devices(self) -> list[Device]:
        async with self._lock:
            return [deepcopy(device) for device in self.devices.values()]

    async def get_device(self, device_id: str) -> Device:
        async with self._lock:
            device = self.devices.get(device_id)
            if device is None:
                raise KeyError(device_id)
            return deepcopy(device)

    async def add_device(self, payload: DeviceCreate) -> Device:
        device_id = payload.id or f"{payload.type.value}_{len(self.devices) + 1}"
        if not device_id.strip():
            raise ValueError("Device id cannot be empty")
        async with self._lock:
            if device_id in self.devices:
                raise ValueError(f"Device '{device_id}' already exists")
            device = Device(
                id=device_id,
                name=payload.name,
                room=payload.room,
                type=payload.type,
                online=payload.online,
                battery=payload.battery,
                state=self.default_state(payload.type),
                updated_at=utcnow(),
            )
            self.devices[device_id] = device
            self._room_temperature.setdefault(payload.room, 21.0)
            self._record(device, "device.added", f"Added {device.name} to {device.room}")
            self._persist()
            return deepcopy(device)

    async def remove_device(self, device_id: str) -> None:
        async with self._lock:
            device = self.devices.pop(device_id, None)
            if device is None:
                raise KeyError(device_id)
            self._record(device, "device.removed", f"Removed {device.name}")
            self._persist()

    async def list_events(self, limit: int = 50) -> list[Event]:
        limit = int(clamp(limit, 1, MAX_EVENTS))
        async with self._lock:
            return list(reversed(self.events))[:limit]

    async def list_scenes(self) -> list[Scene]:
        return [
            Scene(name=name, description=description)
            for name, description in self._scene_descriptions.items()
        ]

    async def command(self, device_id: str, action: str, params: dict[str, Any] | None = None) -> Device:
        """Execute a command and return the updated device."""
        params = params or {}
        async with self._lock:
            device = self.devices.get(device_id)
            if device is None:
                raise KeyError(device_id)
            allowed = self._action_types().get(action)
            handler = self._handlers.get(action)
            if allowed is None or device.type not in allowed or handler is None:
                raise ValueError(self._unknown_action_message(device.type))
            handler(self, device, params)
            if device.type is DeviceType.LIGHT and device.state.get("on"):
                device.state["turned_on_at"] = utcnow().isoformat()
            device.updated_at = utcnow()
            self._persist()
            return deepcopy(device)

    async def activate_scene(self, name: str) -> list[Device]:
        key = name.lower()
        actions = self._scenes.get(key)
        if actions is None:
            raise KeyError(name)
        updated: list[Device] = []
        async with self._lock:
            for device_id, action, params in actions:
                device = self.devices.get(device_id)
                if device is None:
                    continue
                handler = self._handlers.get(action)
                if handler is None:  # pragma: no cover - scenes use known actions
                    continue
                handler(self, device, params)
                device.updated_at = utcnow()
                updated.append(deepcopy(device))
            self._record(None, "scene.activated", f"Activated scene '{key}'")
            self._persist()
        return updated

    @staticmethod
    def _unknown_action_message(device_type: DeviceType) -> str:
        actions = sorted(
            name for name, types in HomeSimulator._action_types().items() if device_type in types
        )
        return f"Unsupported action for {device_type.value}. Available: {', '.join(actions)}"

    @staticmethod
    def _action_types() -> dict[str, frozenset[DeviceType]]:
        all_types = frozenset(DeviceType)
        return {
            "turn_on": frozenset({DeviceType.LIGHT, DeviceType.PLUG}),
            "turn_off": frozenset({DeviceType.LIGHT, DeviceType.PLUG}),
            "toggle": frozenset({DeviceType.LIGHT, DeviceType.PLUG, DeviceType.LOCK, DeviceType.CAMERA, DeviceType.CONTACT_SENSOR}),
            "set_brightness": frozenset({DeviceType.LIGHT}),
            "set_color_temp": frozenset({DeviceType.LIGHT}),
            "set_auto": frozenset({DeviceType.LIGHT}),
            "set_target": frozenset({DeviceType.THERMOSTAT}),
            "set_mode": frozenset({DeviceType.THERMOSTAT}),
            "set_fan": frozenset({DeviceType.THERMOSTAT}),
            "lock": frozenset({DeviceType.LOCK}),
            "unlock": frozenset({DeviceType.LOCK}),
            "open": frozenset({DeviceType.BLIND, DeviceType.CONTACT_SENSOR}),
            "close": frozenset({DeviceType.BLIND, DeviceType.CONTACT_SENSOR}),
            "set_position": frozenset({DeviceType.BLIND}),
            "set_tilt": frozenset({DeviceType.BLIND}),
            "start_recording": frozenset({DeviceType.CAMERA}),
            "stop_recording": frozenset({DeviceType.CAMERA}),
            "set_privacy_mode": frozenset({DeviceType.CAMERA}),
            "trigger": frozenset({DeviceType.MOTION_SENSOR}),
            "clear": frozenset({DeviceType.MOTION_SENSOR}),
            "set_sensitivity": frozenset({DeviceType.MOTION_SENSOR}),
            "set_online": all_types,
            "set_battery": all_types,
        }

    # ------------------------------------------------------------------
    # Command handlers
    # ------------------------------------------------------------------
    def _build_handlers(self) -> dict[str, Handler]:
        return {
            "turn_on": self._turn_on,
            "turn_off": self._turn_off,
            "toggle": self._toggle,
            "set_brightness": self._set_brightness,
            "set_color_temp": self._set_color_temp,
            "set_auto": self._set_auto,
            "set_target": self._set_target,
            "set_mode": self._set_mode,
            "set_fan": self._set_fan,
            "lock": self._lock_device,
            "unlock": self._unlock_device,
            "open": self._open,
            "close": self._close,
            "set_position": self._set_position,
            "set_tilt": self._set_tilt,
            "start_recording": self._start_recording,
            "stop_recording": self._stop_recording,
            "set_privacy_mode": self._set_privacy_mode,
            "trigger": self._trigger_motion,
            "clear": self._clear_motion,
            "set_sensitivity": self._set_sensitivity,
            "set_online": self._set_online,
            "set_battery": self._set_battery,
        }

    @staticmethod
    def _require_type(device: Device, *types: DeviceType) -> None:
        if device.type not in types:
            names = ", ".join(item.value for item in types)
            raise ValueError(f"Action not valid for {device.type.value}; expected {names}")

    def _turn_on(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.LIGHT, DeviceType.PLUG)
        device.state["on"] = True
        sim._record(device, "turn_on", f"{device.name} turned on")

    def _turn_off(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.LIGHT, DeviceType.PLUG)
        device.state["on"] = False
        if device.type is DeviceType.PLUG:
            device.state["power_w"] = 0.0
        sim._record(device, "turn_off", f"{device.name} turned off")

    def _toggle(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(
            device,
            DeviceType.LIGHT,
            DeviceType.PLUG,
            DeviceType.LOCK,
            DeviceType.CAMERA,
            DeviceType.CONTACT_SENSOR,
        )
        key = {
            DeviceType.LIGHT: "on",
            DeviceType.PLUG: "on",
            DeviceType.LOCK: "locked",
            DeviceType.CAMERA: "recording",
            DeviceType.CONTACT_SENSOR: "open",
        }[device.type]
        device.state[key] = not device.state[key]
        sim._record(device, "toggle", f"{device.name} toggled to {device.state[key]}")

    def _set_brightness(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.LIGHT)
        brightness = _int_param(params, "brightness")
        device.state["brightness"] = int(clamp(brightness, 0, 100))
        sim._record(device, "set_brightness", f"{device.name} brightness set to {device.state['brightness']}%")

    def _set_color_temp(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.LIGHT)
        value = int(clamp(_int_param(params, "color_temp"), 2200, 6500))
        device.state["color_temp"] = value
        sim._record(device, "set_color_temp", f"{device.name} color temperature set to {value}K")

    def _set_auto(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.LIGHT)
        enabled = _bool_param(params, "enabled")
        device.state["auto"] = enabled
        sim._record(device, "set_auto", f"{device.name} motion automation {'enabled' if enabled else 'disabled'}")

    def _set_target(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.THERMOSTAT)
        value = round(clamp(_float_param(params, "target"), 5, 35), 1)
        device.state["target"] = value
        sim._room_temperature.setdefault(device.room, value)
        sim._record(device, "set_target", f"{device.name} target set to {value}C")

    def _set_mode(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.THERMOSTAT)
        value = _choice_param(params, "mode", {"off", "heat", "cool", "auto"})
        device.state["mode"] = value
        sim._record(device, "set_mode", f"{device.name} mode set to {value}")

    def _set_fan(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.THERMOSTAT)
        value = _choice_param(params, "fan", {"auto", "low", "medium", "high"})
        device.state["fan"] = value
        sim._record(device, "set_fan", f"{device.name} fan set to {value}")

    def _lock_device(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.LOCK)
        device.state["locked"] = True
        sim._record(device, "lock", f"{device.name} locked")

    def _unlock_device(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.LOCK)
        device.state["locked"] = False
        sim._record(device, "unlock", f"{device.name} unlocked", EventLevel.WARNING)

    def _open(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.BLIND, DeviceType.CONTACT_SENSOR)
        if device.type is DeviceType.BLIND:
            device.state["position"] = 100
        else:
            device.state["open"] = True
        sim._record(device, "open", f"{device.name} opened")

    def _close(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.BLIND, DeviceType.CONTACT_SENSOR)
        if device.type is DeviceType.BLIND:
            device.state["position"] = 0
        else:
            device.state["open"] = False
        sim._record(device, "close", f"{device.name} closed")

    def _set_position(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.BLIND)
        value = int(clamp(_int_param(params, "position"), 0, 100))
        device.state["position"] = value
        sim._record(device, "set_position", f"{device.name} position set to {value}%")

    def _set_tilt(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.BLIND)
        value = int(clamp(_int_param(params, "tilt"), 0, 100))
        device.state["tilt"] = value
        sim._record(device, "set_tilt", f"{device.name} tilt set to {value}%")

    def _start_recording(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.CAMERA)
        device.state["recording"] = True
        device.state["privacy_mode"] = False
        sim._record(device, "start_recording", f"{device.name} started recording")

    def _stop_recording(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.CAMERA)
        device.state["recording"] = False
        sim._record(device, "stop_recording", f"{device.name} stopped recording")

    def _set_privacy_mode(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.CAMERA)
        enabled = _bool_param(params, "enabled")
        device.state["privacy_mode"] = enabled
        if enabled:
            device.state["recording"] = False
        sim._record(device, "set_privacy_mode", f"{device.name} privacy mode {'enabled' if enabled else 'disabled'}")

    def _trigger_motion(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.MOTION_SENSOR)
        device.state["motion"] = True
        device.state["last_triggered"] = utcnow().isoformat()
        sim._record(device, "motion", f"Motion detected by {device.name}", EventLevel.WARNING)
        sim._react_to_motion(device)

    def _clear_motion(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.MOTION_SENSOR)
        device.state["motion"] = False
        sim._record(device, "motion_cleared", f"{device.name} is clear")

    def _set_sensitivity(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        self._require_type(device, DeviceType.MOTION_SENSOR)
        value = int(clamp(_int_param(params, "sensitivity"), 0, 100))
        device.state["sensitivity"] = value
        sim._record(device, "set_sensitivity", f"{device.name} sensitivity set to {value}%")

    def _set_online(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        online = _bool_param(params, "online")
        device.online = online
        device.updated_at = utcnow()
        sim._record(
            device,
            "connectivity",
            f"{device.name} is {'online' if online else 'offline'}",
            EventLevel.INFO if online else EventLevel.WARNING,
        )

    def _set_battery(self, sim: HomeSimulator, device: Device, params: dict[str, Any]) -> None:
        value = int(clamp(_int_param(params, "level"), 0, 100))
        device.battery = value
        sim._record(device, "battery", f"{device.name} battery set to {value}%")

    # ------------------------------------------------------------------
    # Tick behaviour
    # ------------------------------------------------------------------
    async def tick_once(self) -> None:
        """Advance the simulation by one step."""
        async with self._lock:
            now = utcnow()
            self._ticks += 1
            for device in self.devices.values():
                if not device.online:
                    continue
                self._drain_battery(device, now)
                if not device.online:
                    continue
                if device.type is DeviceType.THERMOSTAT:
                    self._tick_thermostat(device)
                elif device.type is DeviceType.TEMPERATURE_SENSOR:
                    self._tick_temperature_sensor(device)
                elif device.type is DeviceType.MOTION_SENSOR:
                    self._tick_motion_sensor(device, now)
                elif device.type is DeviceType.LIGHT:
                    self._tick_light(device, now)
                elif device.type is DeviceType.PLUG:
                    self._tick_plug(device)
                elif device.type is DeviceType.CAMERA:
                    self._tick_camera(device, now)
            if self._ticks % 5 == 0:
                self._persist()

    def _drain_battery(self, device: Device, now: datetime) -> None:
        if device.battery is None:
            return
        device.battery = max(0, device.battery - random.uniform(0.005, 0.03))
        if device.battery <= 0:
            device.online = False
            device.updated_at = now
            self._record(device, "battery.empty", f"{device.name} went offline (battery empty)", EventLevel.ERROR)

    def _tick_thermostat(self, device: Device) -> None:
        room = device.room
        current = self._room_temperature.setdefault(room, device.state["target"])
        target = float(device.state["target"])
        mode = device.state["mode"]
        rate = random.uniform(0.08, 0.22)
        if mode == "heat" or (mode == "auto" and target > current + 0.2):
            current += min(rate, max(0.0, target - current))
        elif mode == "cool" or (mode == "auto" and target < current - 0.2):
            current -= min(rate, max(0.0, current - target))
        else:
            current += random.uniform(-0.02, 0.02)
        self._room_temperature[room] = round(current, 2)

    def _tick_temperature_sensor(self, device: Device) -> None:
        ambient = self._room_temperature.setdefault(device.room, 21.0)
        device.state["temperature"] = round(ambient + random.uniform(-0.15, 0.15), 1)
        humidity = float(device.state.get("humidity", 45.0)) + random.uniform(-0.2, 0.2)
        device.state["humidity"] = round(clamp(humidity, 20, 80), 1)

    def _tick_motion_sensor(self, device: Device, now: datetime) -> None:
        sensitivity = float(device.state.get("sensitivity", 70))
        chance = (sensitivity / 100) * 0.02
        last = device.state.get("last_triggered")
        if device.state.get("motion") and last:
            try:
                triggered_at = datetime.fromisoformat(last)
                if now - triggered_at > timedelta(seconds=20):
                    device.state["motion"] = False
                    self._record(device, "motion_cleared", f"{device.name} is clear")
                    return
            except (TypeError, ValueError):
                device.state["motion"] = False
        if not device.state.get("motion") and random.random() < chance:
            self._trigger_motion(self, device, {})

    def _react_to_motion(self, device: Device) -> None:
        for candidate in self.devices.values():
            if candidate.room != device.room or not candidate.online:
                continue
            if candidate.type is DeviceType.LIGHT and candidate.state.get("auto"):
                candidate.state["on"] = True
                candidate.state["brightness"] = int(candidate.state.get("auto_brightness", 60))
                candidate.state["auto_off_minutes"] = 2
                candidate.state["turned_on_at"] = utcnow().isoformat()
                self._record(candidate, "automation", f"{candidate.name} turned on by motion in {device.room}")
            elif candidate.type is DeviceType.CAMERA and candidate.state.get("recording"):
                last = self._camera_alert_cooldown.get(candidate.id)
                now = utcnow()
                if last is None or now - last > timedelta(seconds=30):
                    self._camera_alert_cooldown[candidate.id] = now
                    self._record(candidate, "camera.motion", f"{candidate.name} detected motion while recording", EventLevel.WARNING)

    def _tick_light(self, device: Device, now: datetime) -> None:
        minutes = float(device.state.get("auto_off_minutes", 0) or 0)
        turned_on_at = device.state.get("turned_on_at")
        if minutes <= 0 or not device.state.get("on") or not turned_on_at:
            return
        try:
            started = datetime.fromisoformat(turned_on_at)
        except (TypeError, ValueError):
            return
        if now - started >= timedelta(minutes=minutes):
            device.state["on"] = False
            device.state["auto_off_minutes"] = 0
            device.state["turned_on_at"] = None
            self._record(device, "auto_off", f"{device.name} turned off automatically")

    def _tick_plug(self, device: Device) -> None:
        if device.state.get("on"):
            base = float(device.state.get("base_power_w", 60.0))
            device.state["power_w"] = round(max(0.0, base + random.uniform(-5, 5)), 1)
        else:
            device.state["power_w"] = 0.0

    def _tick_camera(self, device: Device, now: datetime) -> None:  # noqa: ARG002
        # Camera state is event-driven; this hook is reserved for future
        # behaviour such as storage rotation.
        return

    # ------------------------------------------------------------------
    # Scenes
    # ------------------------------------------------------------------
    def _build_scenes(self) -> dict[str, list[tuple[str, str, dict[str, Any]]]]:
        return {
            "morning": [
                ("living_room_light", "turn_on", {}),
                ("living_room_light", "set_brightness", {"brightness": 100}),
                ("kitchen_light", "turn_on", {}),
                ("living_room_blind", "open", {}),
                ("living_room_thermostat", "set_target", {"target": 22}),
            ],
            "away": [
                ("living_room_light", "turn_off", {}),
                ("kitchen_light", "turn_off", {}),
                ("bedroom_light", "turn_off", {}),
                ("front_door_lock", "lock", {}),
                ("back_door_lock", "lock", {}),
                ("tv_plug", "turn_off", {}),
                ("front_camera", "start_recording", {}),
                ("living_room_thermostat", "set_target", {"target": 18}),
                ("living_room_thermostat", "set_mode", {"mode": "auto"}),
            ],
            "night": [
                ("living_room_light", "turn_off", {}),
                ("kitchen_light", "turn_off", {}),
                ("bedroom_light", "set_brightness", {"brightness": 10}),
                ("bedroom_light", "turn_on", {}),
                ("living_room_blind", "close", {}),
                ("bedroom_blind", "close", {}),
                ("front_door_lock", "lock", {}),
                ("back_door_lock", "lock", {}),
                ("front_camera", "start_recording", {}),
                ("living_room_thermostat", "set_target", {"target": 19}),
            ],
            "movie": [
                ("living_room_light", "turn_on", {}),
                ("living_room_light", "set_brightness", {"brightness": 15}),
                ("living_room_light", "set_color_temp", {"color_temp": 2700}),
                ("living_room_blind", "close", {}),
                ("tv_plug", "turn_on", {}),
            ],
        }

    _scene_descriptions = {
        "morning": "Lights up, blinds open, comfortable temperature.",
        "away": "Lights and plugs off, doors locked, camera recording, eco temperature.",
        "night": "Most lights off, dim bedroom, blinds closed, doors locked.",
        "movie": "Dim living room, blinds closed, TV on.",
    }
