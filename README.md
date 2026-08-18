# pgai-voice-tester

An automated **patient simulator**. It places real phone calls to a voice agent,
holds a natural spoken conversation as a patient with a specific goal, records
both sides of the call, and produces transcripts and flagged issues.

Built for the Pretty Good AI engineering challenge. The line under test is
`+1-805-439-8008` — the front desk agent for *Pivot Point Orthopedics*.

```
Twilio PSTN  ──8kHz μ-law──▶  local bridge  ──8kHz μ-law──▶  OpenAI Realtime
   (call)     ◀──────────────  (FastAPI/ws)  ◀──────────────   (speech-to-speech)
                                    │
                                    ├── dual-track recorder ─▶ stereo wav ─▶ mp3
                                    └── events.jsonl ─▶ transcript-NN.txt
```

## Setup

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/), and `ffmpeg`.

```bash
uv sync
cp .env.example .env      # fill in Twilio + OpenAI credentials
```

Twilio has to reach this machine, so open a tunnel in a second terminal and put
its hostname in `.env` as `PUBLIC_HOST`:

```bash
cloudflared tunnel --url http://localhost:8080
```

Then confirm everything is wired up before spending money on a call:

```bash
uv run pgai doctor
```

`doctor` checks credentials, that the caller ID is actually owned by the Twilio
account, that `ffmpeg` is present, that the tunnel reaches the local server, and
that the scenarios parse.

## Run

```bash
uv run pgai call 01        # one scenario, end to end
uv run pgai batch          # the whole suite, sequentially
uv run pgai scenarios      # list what's available
```

Each call writes everything to `calls/call-NN/`:

| File | What it is |
|---|---|
| `call-NN.mp3` | mono mixdown — just press play |
| `call-NN.stereo.mp3` | agent left, patient right, for scrubbing to a timestamp |
| `transcript-NN.txt` | both sides, timestamped, with in-call flags |
| `transcript-NN.json` | same, machine-readable |
| `events.jsonl` | every bridge/model event with a ms offset |
| `meta.json` | scenario, outcome, duration, observations |

## Adding a test case

Scenarios are YAML, not code. Copy one in `scenarios/`, change the persona and
the objective, and it shows up in `pgai scenarios` immediately.

```yaml
id: 09_vague_complaint
title: Caller is not sure which body part hurts
persona: {name: ..., dob: ..., phone: ..., insurance: ..., voice: ballad, delivery: ...}
objective: >
  ...what this person wants...
checklist: [...]        # things that must happen before the call can end
edge_probe: >           # what to try once the main goal is handled
policy_expectation: >   # what a correct agent should do (used when grading)
barge_in: false         # true = deliberately interrupt mid-sentence
```

## Safety

- `ALLOWED_DESTINATIONS` is a hard allowlist enforced on every dial path, with no
  bypass flag. The bot cannot call anything else.
- Every call is placed from one number (`TWILIO_CALLER_ID`), recorded into
  `meta.json` so the number reported on the submission form is verifiable.
- Two independent stops: an in-process watchdog and Twilio's own `time_limit`.
- Calls run strictly one at a time.
- Personas are fabricated. No real patient data is used anywhere.

## Layout

```
src/pgai_tester/
  config.py      env + the dialing allowlist
  mulaw.py       G.711 codec (audioop was removed in Python 3.13)
  recorder.py    dual-track capture, playout-rate sync, wav/mp3 output
  realtime.py    OpenAI Realtime session config + tools
  bridge.py      the audio bridge — passthrough, barge-in, tool calls
  server.py      FastAPI websocket endpoint Twilio streams into
  telephony.py   Twilio outbound call
  cli.py         doctor / call / batch
scenarios/       one YAML per test case
prompts/         versioned persona prompts — patient_v1.md, v2...
calls/           per-call artifacts
```

## Status

Working: outbound calling, the audio bridge, dual-track recording, in-call
transcripts and observations, three scenarios.

Deliberately not built yet — waiting on evidence from real calls that they are
needed: the offline detector suite, the transcript judge, the cross-call
consistency oracle, and the rest of the scenario suite. See
[ARCHITECTURE.md](ARCHITECTURE.md) for why.
