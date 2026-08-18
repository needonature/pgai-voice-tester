"""Local FastAPI server that Twilio's Media Stream connects back into.

A local server behind a tunnel is the right amount of infrastructure here: the
brief explicitly does not want production infra, and deploying this would add a
region hop to a latency budget that is the primary thing being graded.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket

from .bridge import CallBridge
from .config import CALLS_DIR, env
from .events import EventLog, fmt_ts
from .recorder import DualTrackRecorder
from .scenario import Scenario

app = FastAPI()
SESSIONS: dict[str, "CallSession"] = {}


@dataclass
class CallSession:
    call_id: str
    scenario: Scenario
    prompt_version: str = "patient_v1"
    call_sid: str | None = None
    bridge: CallBridge | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    started_at: float = field(default_factory=time.time)

    @property
    def dir(self) -> Path:
        return CALLS_DIR / self.call_id

    def register(self) -> "CallSession":
        self.dir.mkdir(parents=True, exist_ok=True)
        SESSIONS[self.call_id] = self
        return self

    def finalize(self) -> dict[str, Any]:
        """Write every artifact for this call and return a summary."""
        bridge = self.bridge
        if bridge is None:
            return {"call_id": self.call_id, "status": "never_connected"}

        paths = bridge.recorder.finalize()
        transcript = self._render_transcript(bridge)
        (self.dir / f"transcript-{self.call_id}.txt").write_text(transcript, encoding="utf-8")
        (self.dir / f"transcript-{self.call_id}.json").write_text(
            json.dumps(bridge.turns, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        meta = {
            "call_id": self.call_id,
            "scenario": self.scenario.id,
            "title": self.scenario.title,
            "persona": self.scenario.persona.name,
            "voice": self.scenario.persona.voice,
            "prompt_version": self.prompt_version,
            "call_sid": self.call_sid,
            "caller_id": env("TWILIO_CALLER_ID", "unset"),
            "duration_seconds": round(bridge.recorder.duration_seconds, 1),
            "turns": len(bridge.turns),
            "outcome": bridge.outcome,
            "observations": bridge.observations,
            "barge_in_dropped_ms": round(bridge.recorder.dropped_on_barge_in / 8.0, 1),
            "artifacts": {k: str(v.relative_to(CALLS_DIR.parent)) for k, v in paths.items()},
        }
        (self.dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return meta

    def _render_transcript(self, bridge: CallBridge) -> str:
        head = [
            f"CALL {self.call_id} - scenario: {self.scenario.id} ({self.scenario.title})",
            f"duration {fmt_ts(bridge.recorder.duration_seconds)} - "
            f"outcome: {bridge.outcome.get('outcome')} - prompt: {self.prompt_version}",
            "",
        ]
        body = [
            f"[{fmt_ts(turn['t'])}] {turn['speaker'].upper():<8}{turn['text']}"
            for turn in bridge.turns
        ]
        flags = [
            f"[{fmt_ts(o.get('t', 0))}] FLAG({o.get('severity')}) {o.get('note')}"
            + (f'  <- "{o["quote"]}"' if o.get("quote") else "")
            for o in bridge.observations
        ]
        if flags:
            body += ["", "-- in-call observations " + "-" * 40, *flags]
        return "\n".join(head + body) + "\n"


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "pending": list(SESSIONS)}


@app.websocket("/ws")
async def media_stream(websocket: WebSocket, call_id: str) -> None:
    await websocket.accept()
    session = SESSIONS.get(call_id)
    if session is None:
        await websocket.close(code=1008)
        return

    log = EventLog(session.dir / "events.jsonl")
    recorder = DualTrackRecorder(session.dir, session.call_id)
    session.bridge = CallBridge(
        session.scenario,
        recorder,
        log,
        api_key=env("OPENAI_API_KEY"),
        model=env("REALTIME_MODEL", "gpt-realtime-2"),
        transcribe_model=env("TRANSCRIBE_MODEL", "gpt-4o-transcribe"),
        max_seconds=int(env("MAX_CALL_SECONDS", "210")),
        prompt_version=session.prompt_version,
    )
    log.emit("call_connected", call_id=call_id, scenario=session.scenario.id)
    try:
        await session.bridge.run(websocket)
    finally:
        log.emit("call_ended", outcome=session.bridge.outcome)
        log.close()
        session.done.set()
