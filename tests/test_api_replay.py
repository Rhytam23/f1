"""Tests for the historical replay served over `/ws/race`."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.api import app as api
from backend.telemetry.schema import DataSource, RaceTelemetry, TyreCompound

LAP_TIMES_S = [92.0, 92.1, 92.3, 92.6, 93.0, 93.5]


def _frames() -> list[RaceTelemetry]:
    frames, clock = [], datetime(2023, 7, 9, 14, tzinfo=timezone.utc)
    for lap, lap_time in enumerate([*LAP_TIMES_S, 94.0], start=1):
        for half in range(2):
            frames.append(
                RaceTelemetry(
                    source=DataSource.REAL_CAR,
                    source_timestamp=clock + timedelta(seconds=half * lap_time / 2),
                    sequence_id=len(frames) + 1,
                    car_id="VER",
                    lap=lap,
                    position=1,
                    speed_kph=250.0,
                    tyre_compound=TyreCompound.MEDIUM,
                    tyre_age_laps=lap,
                    fuel_load_kg=110.0 - lap * 1.7,
                )
            )
        clock += timedelta(seconds=lap_time)
    return frames


@pytest.fixture
def replay(monkeypatch):
    def start(frames=None, error=None, command=None):
        class FakeAdapter:
            def __init__(self, **_):
                pass

            async def connect(self):
                if error:
                    raise error

            async def stream(self):
                for frame in frames or []:
                    yield frame

        monkeypatch.setattr(api, "FastF1Adapter", FakeAdapter)
        socket = TestClient(api.app).websocket_connect("/ws/race")
        ws = socket.__enter__()
        assert ws.receive_json()["type"] == "CONNECTED"
        ws.send_json(command or {"action": "start_replay", "circuit": "silverstone", "driver": "VER"})
        opened.append(socket)
        return ws

    opened = []
    yield start
    for socket in opened:
        socket.__exit__(None, None, None)


def test_replay_streams_every_frame_and_learns_from_real_lap_times(replay):
    frames = _frames()
    ws = replay(frames)
    updates = [ws.receive_json() for _ in frames]

    assert {u["type"] for u in updates} == {"RACE_STATE_UPDATE"}
    assert updates[-1]["current_lap"] == 7
    # Laps get slower, so the fitted model must report wear. Constant lap times would not.
    assert updates[-1]["degradation_rate_s_per_lap"] > 0
    assert updates[-1]["reasons"]


def test_replay_reports_when_data_cannot_be_loaded(replay):
    ws = replay(error=RuntimeError("no cache"))
    assert ws.receive_json() == {"type": "REPLAY_ERROR", "message": "Replay data could not be loaded."}


def test_replay_rejects_unknown_circuit(replay):
    ws = replay(command={"action": "start_replay", "circuit": "monza"})
    assert ws.receive_json() == {"type": "REPLAY_ERROR", "message": "No replay data for monza."}


def test_malformed_message_gets_an_answer(replay):
    ws = replay(command=["not", "an", "object"])
    assert ws.receive_json()["type"] == "ERROR"
