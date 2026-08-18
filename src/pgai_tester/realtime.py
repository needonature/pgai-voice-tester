"""OpenAI Realtime API session config and connection.

Why speech-to-speech rather than STT -> LLM -> TTS: fusing the three stages cuts
turn latency from roughly 1.5s to 0.6s, and the model's semantic VAD ends turns
on utterance completeness instead of a silence timer -- which is what stops the
bot from talking over an agent that pauses mid-sentence.

The audio format is the trap worth knowing about. The GA API moved audio config
into a nested `session.audio.input/output` object; the older flat
`input_audio_format: "g711_ulaw"` is silently ignored, the session stays on
pcm16, and the call is loud static. `verify_format` checks the `session.updated`
echo rather than trusting the write.
"""

from __future__ import annotations

import json
from typing import Any

import websockets

REALTIME_URL = "wss://api.openai.com/v1/realtime"

#: Twilio Media Streams are 8 kHz G.711 mu-law. The Realtime API speaks it
#: natively, so phone audio passes through in both directions with no resampler.
PCMU = {"type": "audio/pcmu"}

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "end_call",
        "description": (
            "Hang up. Call this right after saying goodbye, once you have what you "
            "called for or it is clear you will not get it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "outcome": {
                    "type": "string",
                    "enum": ["objective_met", "refused", "gave_up", "dead_end"],
                },
                "summary": {"type": "string", "description": "One sentence: what happened."},
            },
            "required": ["outcome", "summary"],
        },
    },
    {
        "type": "function",
        "name": "log_observation",
        "description": (
            "Silently flag something the other side got wrong or handled badly. Use "
            "this the moment you notice it. It does not interrupt the conversation "
            "and the other side cannot tell you used it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                "note": {"type": "string", "description": "What went wrong, in one line."},
                "quote": {"type": "string", "description": "What they actually said."},
            },
            "required": ["severity", "note"],
        },
    },
]


def build_session(instructions: str, voice: str, *, eagerness: str = "medium",
                  transcribe_model: str = "gpt-4o-transcribe") -> dict[str, Any]:
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "instructions": instructions,
            "audio": {
                "input": {
                    "format": PCMU,
                    "turn_detection": {
                        "type": "semantic_vad",
                        "eagerness": eagerness,
                        "create_response": True,
                        "interrupt_response": True,
                    },
                    "transcription": {"model": transcribe_model},
                },
                "output": {"format": PCMU, "voice": voice, "speed": 1.0},
            },
            "tools": TOOLS,
            "tool_choice": "auto",
        },
    }


async def connect(api_key: str, model: str):
    return await websockets.connect(
        f"{REALTIME_URL}?model={model}",
        additional_headers={"Authorization": f"Bearer {api_key}"},
        max_size=None,
        ping_interval=20,
    )


def verify_format(session_updated: dict[str, Any]) -> tuple[bool, str]:
    """Confirm the mu-law format actually applied. Returns (ok, description)."""
    audio = (session_updated.get("session") or {}).get("audio") or {}
    got_in = ((audio.get("input") or {}).get("format") or {})
    got_out = ((audio.get("output") or {}).get("format") or {})
    in_type = got_in.get("type") if isinstance(got_in, dict) else got_in
    out_type = got_out.get("type") if isinstance(got_out, dict) else got_out
    ok = in_type == PCMU["type"] and out_type == PCMU["type"]
    return ok, f"input={in_type!r} output={out_type!r}"


def tool_result(call_id: str, payload: dict[str, Any]) -> str:
    return json.dumps({
        "type": "conversation.item.create",
        "item": {
            "type": "function_call_output",
            "call_id": call_id,
            "output": json.dumps(payload),
        },
    })
