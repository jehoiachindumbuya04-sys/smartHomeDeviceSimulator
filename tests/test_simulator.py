"""Unit and API tests for the smart home simulator."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import json

from app.main import app, sse_frame
from app.models import DeviceType
from app.simulator import HomeSimulator


def make_simulator(tmp_path: Path) -> HomeSimulator:
    return HomeSimulator(data_file=tmp_path / "state.json")


async def test_seed_home(tmp_path: Path) -> None:
    sim = make_simulator(tmp_path)
    devices = await sim.list_devices()
    assert len(devices) == 50
    assert {device.type for device in devices} >= {
        DeviceType.LIGHT,
        DeviceType.THERMOSTAT,
        DeviceType.LOCK,
        DeviceType.CAMERA,
        DeviceType.MOTION_SENSOR,
    }
    assert (await sim.get_device("front_door_lock")).state["locked"] is True
    assert (await sim.get_device("living_room_light")).state["on"] is True
    assert len({device.room for device in devices}) == 12


async def test_old_state_file_is_upgraded(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"version": 1, "devices": [], "events": []}), encoding="utf-8")
    sim = HomeSimulator(data_file=path)
    assert len(await sim.list_devices()) == 50


async def test_light_commands_clamp_values(tmp_path: Path) -> None:
    sim = make_simulator(tmp_path)
    await sim.command("living_room_light", "turn_on")
    await sim.command("living_room_light", "set_brightness", {"brightness": 180})
    device = await sim.get_device("living_room_light")
    assert device.state["on"] is True
    assert device.state["brightness"] == 100
    await sim.command("living_room_light", "toggle")
    assert (await sim.get_device("living_room_light")).state["on"] is False


async def test_action_must_match_device_type(tmp_path: Path) -> None:
    sim = make_simulator(tmp_path)
    with pytest.raises(ValueError, match="Unsupported action"):
        await sim.command("living_room_thermostat", "set_brightness", {"brightness": 50})
    with pytest.raises(KeyError):
        await sim.command("does_not_exist", "turn_on")


async def test_thermostat_heats_room(tmp_path: Path) -> None:
    sim = make_simulator(tmp_path)
    await sim.command("living_room_thermostat", "set_mode", {"mode": "heat"})
    await sim.command("living_room_thermostat", "set_target", {"target": 25})
    before = sim._room_temperature["Living Room"]
    for _ in range(10):
        await sim.tick_once()
    after = sim._room_temperature["Living Room"]
    assert after > before
    sensor = await sim.get_device("living_room_temp")
    assert 15 <= sensor.state["temperature"] <= 35
    assert (await sim.status()).ticks == 10


async def test_motion_triggers_automation(tmp_path: Path) -> None:
    sim = make_simulator(tmp_path)
    await sim.command("living_room_light", "set_auto", {"enabled": True})
    await sim.command("living_room_motion", "trigger")
    light = await sim.get_device("living_room_light")
    assert light.state["on"] is True
    assert light.state["brightness"] == light.state["auto_brightness"]
    motion = await sim.get_device("living_room_motion")
    assert motion.state["motion"] is True


async def test_away_scene(tmp_path: Path) -> None:
    sim = make_simulator(tmp_path)
    await sim.command("living_room_light", "turn_on")
    await sim.command("front_door_lock", "unlock")
    await sim.activate_scene("away")
    for device_id in ("living_room_light", "kitchen_light", "bedroom_light"):
        assert (await sim.get_device(device_id)).state["on"] is False
    assert (await sim.get_device("front_door_lock")).state["locked"] is True
    assert (await sim.get_device("front_camera")).state["recording"] is True
    assert (await sim.get_device("living_room_thermostat")).state["target"] == 18


async def test_event_listeners(tmp_path: Path) -> None:
    sim = make_simulator(tmp_path)
    queue = sim.subscribe()
    await sim.command("front_door_lock", "unlock")
    event = queue.get_nowait()
    assert event.action == "unlock"
    assert event.device_id == "front_door_lock"
    sim.unsubscribe(queue)
    assert queue not in sim._listeners


async def test_state_persists(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    first = HomeSimulator(data_file=path)
    await first.command("bedroom_light", "turn_on")
    await first.command("bedroom_blind", "set_position", {"position": 42})
    second = HomeSimulator(data_file=path)
    assert (await second.get_device("bedroom_light")).state["on"] is True
    assert (await second.get_device("bedroom_blind")).state["position"] == 42


async def test_sse_frame(tmp_path: Path) -> None:
    sim = make_simulator(tmp_path)
    queue = sim.subscribe()
    await sim.command("front_door_lock", "unlock")
    frame = sse_frame(queue.get_nowait())
    assert frame.startswith("data: ")
    assert json.loads(frame.removeprefix("data: ").strip())["action"] == "unlock"
    sim.unsubscribe(queue)


def test_http_api() -> None:
    with TestClient(app) as client:
        devices = client.get("/api/devices")
        assert devices.status_code == 200
        assert len(devices.json()) == 50

        command = client.post(
            "/api/devices/living_room_light/commands",
            json={"action": "turn_on"},
        )
        assert command.status_code == 200
        assert command.json()["state"]["on"] is True

        missing = client.post(
            "/api/devices/unknown/commands",
            json={"action": "toggle"},
        )
        assert missing.status_code == 404

        invalid = client.post(
            "/api/devices/living_room_thermostat/commands",
            json={"action": "set_brightness", "params": {"brightness": 50}},
        )
        assert invalid.status_code == 400
        assert "Unsupported action" in invalid.json()["detail"]

        assert client.post("/api/scenes/movie/activate").status_code == 200
        assert client.put("/api/simulation/speed?seconds=0.5").status_code == 200
        assert client.get("/api/events?limit=5").status_code == 200
        assert client.get("/api/snapshot").status_code == 200

        assert client.get("/health").json() == {"status": "ok"}

        dashboard = client.get("/")
        assert dashboard.status_code == 200
        assert "Smart Home Simulator" in dashboard.text
