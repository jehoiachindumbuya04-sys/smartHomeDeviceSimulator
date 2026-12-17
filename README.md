<<<<<<< HEAD
# smartHomeDeviceSimulator
=======
# Smart Home Device Simulator

A small FastAPI application that simulates a smart home: devices with realistic
state, periodic background changes, automation rules, named scenes, a live
event stream, and a browser dashboard. No external services, database, or API
keys are needed.

## Features

- **50 sample devices** across twelve rooms, covering lights, thermostats,
  locks, blinds, plugs, cameras, motion/temperature sensors, and door contacts.
  A few devices start in an active state so the dashboard looks lived-in.
- **Live simulation loop** — temperature drifts toward the thermostat target,
  motion sensors trigger randomly and auto-clear, motion-enabled lights turn on
  automatically and switch off again, plugs report power draw, and batteries
  slowly drain (devices go offline when empty).
- **Scenes** — `morning`, `away`, `night`, and `movie` apply several commands at
  once.
- **Event log + SSE** — every change is recorded and streamed to the dashboard
  over `GET /api/events/stream`.
- **Dashboard** — control devices, filter by room/type, change simulation speed,
  pause/resume, and watch activity in real time.
- **Persistence** — state is saved as JSON and restored on restart. A saved
  state from an older sample-data version is replaced with the new 50-device
  set automatically.

## Quick start

Use the virtual environment from the parent repository, or create one:

```bash
cd smart-home-device-simulator
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS/Linux
pip install -r requirements.txt
python run.py
```

Open <http://127.0.0.1:8000>. Interactive API docs are at
<http://127.0.0.1:8000/docs>.

### Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | Bind address used by `run.py` |
| `PORT` | `8000` | Bind port used by `run.py` |
| `LOG_LEVEL` | `info` | Uvicorn log level |
| `SIMULATOR_TICK_SECONDS` | `2` | Background tick interval |
| `SIMULATOR_STATE_FILE` | `~/.smart-home-simulator/state.json` | Where state is persisted |

## API examples

```bash
# Current state of the whole home
curl http://127.0.0.1:8000/api/snapshot

# Turn on a light and set its brightness
curl -X POST http://127.0.0.1:8000/api/devices/living_room_light/commands \
  -H 'Content-Type: application/json' \
  -d '{"action": "turn_on"}'

curl -X POST http://127.0.0.1:8000/api/devices/living_room_light/commands \
  -H 'Content-Type: application/json' \
  -d '{"action": "set_brightness", "params": {"brightness": 35}}'

# Set the thermostat
curl -X POST http://127.0.0.1:8000/api/devices/living_room_thermostat/commands \
  -H 'Content-Type: application/json' \
  -d '{"action": "set_target", "params": {"target": 22.5}}'

# Trigger motion (motion-enabled lights react)
curl -X POST http://127.0.0.1:8000/api/devices/living_room_motion/commands \
  -H 'Content-Type: application/json' \
  -d '{"action": "trigger"}'

# Activate a scene
curl -X POST http://127.0.0.1:8000/api/scenes/night/activate

# Speed up or pause the simulation
curl -X PUT 'http://127.0.0.1:8000/api/simulation/speed?seconds=0.5'
curl -X POST http://127.0.0.1:8000/api/simulation/stop
```

### Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/devices` | List devices |
| `GET` | `/api/devices/{id}` | Get one device |
| `POST` | `/api/devices` | Add a device |
| `DELETE` | `/api/devices/{id}` | Remove a device |
| `POST` | `/api/devices/{id}/commands` | Send `{action, params}` |
| `GET` | `/api/events?limit=50` | Recent events |
| `GET` | `/api/events/stream` | Server-sent event stream |
| `GET` | `/api/scenes` | List scenes |
| `POST` | `/api/scenes/{name}/activate` | Apply a scene |
| `GET` | `/api/simulation` | Simulation status |
| `POST` | `/api/simulation/start` / `/stop` | Control the loop |
| `PUT` | `/api/simulation/speed?seconds=...` | Change tick interval |
| `GET` | `/api/snapshot` | Devices + events + status + scenes |

### Commands by device type

| Type | Actions |
| --- | --- |
| `light` | `toggle`, `turn_on`, `turn_off`, `set_brightness`, `set_color_temp`, `set_auto` |
| `thermostat` | `set_target`, `set_mode` (`off`/`heat`/`cool`/`auto`), `set_fan` |
| `lock` | `lock`, `unlock`, `toggle` |
| `blind` | `open`, `close`, `set_position`, `set_tilt` |
| `plug` | `toggle`, `turn_on`, `turn_off` |
| `camera` | `toggle`, `start_recording`, `stop_recording`, `set_privacy_mode` |
| `motion_sensor` | `trigger`, `clear`, `set_sensitivity` |
| `contact_sensor` | `open`, `close`, `toggle` |
| `temperature_sensor` | read-only |
| *all* | `set_online` (`online`), `set_battery` (`level`) |

Numeric parameters are clamped to safe ranges, and invalid actions return
`400` with a message listing the actions valid for that device type.

## Tests

```bash
pip install pytest pytest-asyncio httpx
pytest
```

## Project layout

```
smart-home-device-simulator/
├── app/
│   ├── main.py          # FastAPI routes and SSE stream
│   ├── models.py        # Pydantic schemas
│   ├── simulator.py     # State, commands, tick loop, scenes, persistence
│   └── static/          # Browser dashboard
├── run.py
├── requirements.txt
└── tests/
```
>>>>>>> d1056f7 (Initial commit)
