"""HTTP API and dashboard for the smart home device simulator."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .models import Device, DeviceCreate, Event, HomeSnapshot, Scene, SimulationStatus
from .simulator import HomeSimulator

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_FILE = Path(
    os.getenv(
        "SIMULATOR_STATE_FILE",
        str(Path.home() / ".smart-home-simulator" / "state.json"),
    )
)
TICK_SECONDS = float(os.getenv("SIMULATOR_TICK_SECONDS", "2"))

simulator = HomeSimulator(tick_seconds=TICK_SECONDS, data_file=DATA_FILE)


def sse_frame(event: Event) -> str:
    """Serialize one event as a server-sent event frame."""
    payload = json.dumps(event.model_dump(mode="json"), ensure_ascii=False)
    return f"data: {payload}\n\n"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.simulator = simulator
    await simulator.start()
    yield
    await simulator.stop()


app = FastAPI(
    title="Smart Home Device Simulator",
    description="Simulated smart-home devices with live state, scenes and events.",
    version="0.1.0",
    lifespan=lifespan,
)


@app.exception_handler(KeyError)
async def not_found_handler(request: Request, exc: KeyError) -> JSONResponse:
    detail = exc.args[0] if exc.args else "Resource not found"
    return JSONResponse(status_code=404, content={"detail": str(detail)})


@app.exception_handler(ValueError)
async def bad_request_handler(request: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/devices", response_model=list[Device], tags=["Devices"])
async def list_devices() -> list[Device]:
    return await simulator.list_devices()


@app.get("/api/devices/{device_id}", response_model=Device, tags=["Devices"])
async def get_device(device_id: str) -> Device:
    return await simulator.get_device(device_id)


@app.post("/api/devices", response_model=Device, status_code=201, tags=["Devices"])
async def create_device(payload: DeviceCreate) -> Device:
    return await simulator.add_device(payload)


@app.delete("/api/devices/{device_id}", status_code=204, tags=["Devices"])
async def delete_device(device_id: str) -> Response:
    await simulator.remove_device(device_id)
    return Response(status_code=204)


@app.post("/api/devices/{device_id}/commands", response_model=Device, tags=["Devices"])
async def send_command(device_id: str, command: dict) -> Device:
    action = command.get("action")
    if not isinstance(action, str) or not action.strip():
        raise ValueError("Command must include a non-empty 'action'")
    params = command.get("params", {})
    if not isinstance(params, dict):
        raise ValueError("Command 'params' must be an object")
    return await simulator.command(device_id, action, params)


@app.get("/api/events", response_model=list[Event], tags=["Events"])
async def list_events(limit: int = Query(default=50, ge=1, le=300)) -> list[Event]:
    return await simulator.list_events(limit)


@app.get("/api/events/stream", tags=["Events"], response_class=StreamingResponse)
async def stream_events(request: Request) -> StreamingResponse:
    """Server-sent events stream of simulator activity."""
    queue = simulator.subscribe()

    async def generate():
        hello = {"id": 0, "message": "Connected to the event stream"}
        yield f"event: connected\ndata: {json.dumps(hello)}\n\n"
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield sse_frame(event)
        finally:
            simulator.unsubscribe(queue)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/scenes", response_model=list[Scene], tags=["Scenes"])
async def list_scenes() -> list[Scene]:
    return await simulator.list_scenes()


@app.post("/api/scenes/{name}/activate", response_model=list[Device], tags=["Scenes"])
async def activate_scene(name: str) -> list[Device]:
    return await simulator.activate_scene(name)


@app.get("/api/simulation", response_model=SimulationStatus, tags=["Simulation"])
async def simulation_status() -> SimulationStatus:
    return await simulator.status()


@app.post("/api/simulation/start", response_model=SimulationStatus, tags=["Simulation"])
async def start_simulation() -> SimulationStatus:
    await simulator.start()
    return await simulator.status()


@app.post("/api/simulation/stop", response_model=SimulationStatus, tags=["Simulation"])
async def stop_simulation() -> SimulationStatus:
    await simulator.stop()
    return await simulator.status()


@app.put("/api/simulation/speed", response_model=SimulationStatus, tags=["Simulation"])
async def set_simulation_speed(seconds: float = Query(ge=0.2, le=60)) -> SimulationStatus:
    await simulator.set_speed(seconds)
    return await simulator.status()


@app.get("/api/snapshot", response_model=HomeSnapshot, tags=["Simulation"])
async def snapshot() -> HomeSnapshot:
    devices, events, status, scenes = await asyncio.gather(
        simulator.list_devices(),
        simulator.list_events(50),
        simulator.status(),
        simulator.list_scenes(),
    )
    return HomeSnapshot(devices=devices, events=events, status=status, scenes=scenes)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
