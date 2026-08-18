"""Twilio outbound calling.

`<Connect><Stream>` (not `<Start><Stream>`) is what makes the stream
bidirectional. `<Start>` is receive-only and fails silently: the call connects,
the logs look healthy, and the callee hears nothing at all.
"""

from __future__ import annotations

from twilio.rest import Client

from .config import assert_dialable, caller_id, env


def client() -> Client:
    return Client(env("TWILIO_ACCOUNT_SID"), env("TWILIO_AUTH_TOKEN"))


def twiml(ws_url: str, call_id: str) -> str:
    return (
        "<Response><Connect>"
        f'<Stream url="{ws_url}?call_id={call_id}" />'
        "</Connect></Response>"
    )


def place_call(to: str, ws_url: str, call_id: str, max_seconds: int) -> str:
    """Dial the test line. Returns the Twilio call SID."""
    destination = assert_dialable(to)  # hard allowlist -- no bypass
    call = client().calls.create(
        to=destination,
        from_=caller_id(),
        twiml=twiml(ws_url, call_id),
        # Carrier-side backup for the local dual-track recording.
        record=True,
        recording_channels="dual",
        recording_track="both",
        # Second, independent stop alongside the in-process watchdog.
        time_limit=max_seconds,
    )
    return call.sid


def hangup(call_sid: str) -> None:
    try:
        client().calls(call_sid).update(status="completed")
    except Exception:
        pass  # already ended
