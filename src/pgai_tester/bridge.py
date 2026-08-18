"""Twilio Media Streams <-> OpenAI Realtime audio bridge.

Both sides speak 8 kHz G.711 mu-law in base64, so audio passes through in both
directions without decoding or resampling. We only decode for the recorder.

The detail that matters most here is barge-in. We hand Twilio audio far faster
than realtime, so Twilio holds a playout buffer. If the agent starts talking and
we only cancel the Realtime response, Twilio keeps playing several seconds of
stale audio over them -- which sounds exactly like a broken bot. Correct
barge-in is three things at the same instant: `clear` to Twilio, `response.cancel`
to OpenAI, and flushing our own recorder queue so the recording reflects what
was actually heard.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any

from .events import EventLog
from .realtime import build_session, connect, tool_result, verify_format
from .recorder import DualTrackRecorder
from .scenario import Scenario

# The GA API renamed several server events; accept both spellings rather than
# silently going deaf if the account is still on the older surface.
AUDIO_DELTA = ("response.output_audio.delta", "response.audio.delta")
AUDIO_TRANSCRIPT_DONE = ("response.output_audio_transcript.done", "response.audio_transcript.done")
INPUT_TRANSCRIPT_DONE = ("conversation.item.input_audio_transcription.completed",)

DRAIN_GRACE_SECONDS = 1.0


class CallBridge:
    def __init__(
        self,
        scenario: Scenario,
        recorder: DualTrackRecorder,
        log: EventLog,
        *,
        api_key: str,
        model: str,
        transcribe_model: str,
        max_seconds: int,
        prompt_version: str = "patient_v1",
    ) -> None:
        self.scenario = scenario
        self.recorder = recorder
        self.log = log
        self.api_key = api_key
        self.model = model
        self.transcribe_model = transcribe_model
        self.max_seconds = max_seconds
        self.prompt_version = prompt_version

        self.stream_sid: str | None = None
        self.openai_ws: Any = None
        self.finished = asyncio.Event()
        self.outcome: dict[str, Any] = {"outcome": "incomplete", "summary": ""}
        self.observations: list[dict[str, Any]] = []
        self.turns: list[dict[str, Any]] = []
        self._speaking = False
        self._hangup_when_drained = False
        self._drained_at: float | None = None
        self._started = time.monotonic()

    # -- helpers -----------------------------------------------------------
    async def _to_twilio(self, ws, message: dict[str, Any]) -> None:
        await ws.send_text(json.dumps(message))

    async def _to_openai(self, message: dict[str, Any]) -> None:
        await self.openai_ws.send(json.dumps(message))

    def _elapsed(self) -> float:
        return time.monotonic() - self._started

    # -- entry point -------------------------------------------------------
    async def run(self, twilio_ws) -> None:
        self.openai_ws = await connect(self.api_key, self.model)
        try:
            await self._to_openai(
                build_session(
                    self.scenario.instructions(self.prompt_version),
                    voice=self.scenario.persona.voice,
                    transcribe_model=self.transcribe_model,
                )
            )
            # Deliberately no initial response.create: a real caller waits to be
            # greeted rather than talking into a ringing phone.
            await asyncio.gather(
                self._pump_twilio(twilio_ws),
                self._pump_openai(twilio_ws),
                return_exceptions=True,
            )
        finally:
            with_close = getattr(self.openai_ws, "close", None)
            if with_close:
                await self.openai_ws.close()

    # -- Twilio -> OpenAI --------------------------------------------------
    async def _pump_twilio(self, twilio_ws) -> None:
        while not self.finished.is_set():
            try:
                raw = await asyncio.wait_for(twilio_ws.receive_text(), timeout=1.0)
            except asyncio.TimeoutError:
                self._check_deadlines()
                continue
            except Exception:
                break

            msg = json.loads(raw)
            event = msg.get("event")

            if event == "start":
                self.stream_sid = msg["start"]["streamSid"]
                self.log.emit("stream_start", stream_sid=self.stream_sid,
                              call_sid=msg["start"].get("callSid"))
            elif event == "media":
                payload = msg["media"]["payload"]
                self.recorder.write_inbound(base64.b64decode(payload))
                await self._to_openai({"type": "input_audio_buffer.append", "audio": payload})
                self._check_deadlines()
            elif event == "mark":
                self.log.emit("mark_played", name=msg.get("mark", {}).get("name"))
            elif event == "stop":
                self.log.emit("stream_stop")
                break

        self.finished.set()

    def _check_deadlines(self) -> None:
        if self._elapsed() > self.max_seconds:
            self.log.emit("watchdog_timeout", seconds=round(self._elapsed(), 1))
            self.outcome.setdefault("summary", "hit max call duration")
            self.finished.set()
        if self._hangup_when_drained and not self.recorder._outbound:
            # Let the tail of our goodbye actually reach the callee before hanging up.
            if self._drained_at is None:
                self._drained_at = time.monotonic()
            elif time.monotonic() - self._drained_at > DRAIN_GRACE_SECONDS:
                self.log.emit("hangup_after_drain")
                self.finished.set()

    # -- OpenAI -> Twilio --------------------------------------------------
    async def _pump_openai(self, twilio_ws) -> None:
        async for raw in self.openai_ws:
            if self.finished.is_set():
                break
            evt = json.loads(raw)
            kind = evt.get("type", "")

            if kind == "session.updated":
                ok, detail = verify_format(evt)
                self.log.emit("session_updated", format_ok=ok, detail=detail)
                if not ok:
                    # Wrong format here means static on the line, not a subtle bug.
                    self.log.emit("fatal", reason=f"mu-law format did not apply: {detail}")
            elif kind in AUDIO_DELTA:
                await self._send_audio(twilio_ws, evt["delta"])
            elif kind == "input_audio_buffer.speech_started":
                await self._barge_in(twilio_ws)
            elif kind in AUDIO_TRANSCRIPT_DONE:
                self._record_turn("patient", evt.get("transcript", ""))
            elif kind in INPUT_TRANSCRIPT_DONE:
                self._record_turn("agent", evt.get("transcript", ""))
            elif kind == "response.function_call_arguments.done":
                await self._handle_tool(evt)
            elif kind == "error":
                self.log.emit("openai_error", error=evt.get("error"))

        self.finished.set()

    async def _send_audio(self, twilio_ws, payload_b64: str) -> None:
        if not self.stream_sid:
            return
        self._speaking = True
        self.recorder.queue_outbound(base64.b64decode(payload_b64))
        await self._to_twilio(twilio_ws, {
            "event": "media",
            "streamSid": self.stream_sid,
            "media": {"payload": payload_b64},
        })

    async def _barge_in(self, twilio_ws) -> None:
        """The callee started talking. Stop ours everywhere, at once."""
        if not self._speaking:
            return
        self._speaking = False
        dropped = self.recorder.flush_outbound()
        if self.stream_sid:
            await self._to_twilio(twilio_ws, {"event": "clear", "streamSid": self.stream_sid})
        await self._to_openai({"type": "response.cancel"})
        self.log.emit("barge_in", dropped_bytes=dropped,
                      dropped_ms=round(dropped / 8.0, 1))

    def _record_turn(self, speaker: str, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        self.turns.append({"t": round(self.log.offset(), 2), "speaker": speaker, "text": text})
        self.log.emit("turn", speaker=speaker, text=text)

    async def _handle_tool(self, evt: dict[str, Any]) -> None:
        name = evt.get("name")
        try:
            args = json.loads(evt.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}

        if name == "log_observation":
            args["t"] = round(self.log.offset(), 2)
            self.observations.append(args)
            self.log.emit("observation", **args)
            await self.openai_ws.send(tool_result(evt["call_id"], {"ok": True}))
        elif name == "end_call":
            self.outcome = {"outcome": args.get("outcome", "unknown"),
                            "summary": args.get("summary", "")}
            self.log.emit("end_call_requested", **self.outcome)
            await self.openai_ws.send(tool_result(evt["call_id"], {"ok": True}))
            self._hangup_when_drained = True
