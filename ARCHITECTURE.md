# Architecture

## How it works

This is a caller simulator, so the binding constraint is that *our* side has to
sound like a person on a cell phone, not a test harness. Everything follows from
that. The conversation runs on **speech-to-speech** (OpenAI Realtime) rather than
a Deepgram → LLM → TTS cascade: fusing the three stages cuts turn latency from
roughly 1.5s to 0.6s, and the model's semantic VAD ends turns on *utterance
completeness* rather than a silence timer — which is what stops the bot from
talking over an agent that pauses mid-sentence. Telephony is Twilio Media Streams
over a `<Connect><Stream>` websocket, chosen partly because the Realtime API
speaks G.711 μ-law natively, so 8 kHz phone audio passes through in both
directions with no resampler in the latency path. The one piece of the bridge
worth reading closely is barge-in: because we hand Twilio audio faster than
realtime, Twilio holds a playout buffer, so interrupting means `clear` to Twilio,
`response.cancel` to OpenAI, and flushing our recorder queue *at the same
instant* — cancel alone leaves several seconds of stale audio playing over the
callee, which is the single most common way one of these bots sounds broken.

We record locally from both directions of the websocket rather than relying on
carrier recording. That gives perfect speaker isolation with no diarization step
(channel 0 is the agent, channel 1 is us) and captures exactly what each side put
on the wire, so when audio is bad the recording shows which side broke it. The
sync model is the part that had to be right: inbound frames are the master clock,
and for each one we pop 160 bytes of our own audio off a FIFO, padding with μ-law
silence when we are not speaking. That models Twilio's *playout* rather than the
much faster rate at which the model hands us audio, which is why the channels
stay aligned for a whole call instead of drifting — a drifting timeline would
make every timestamp in the bug report wrong while nothing looked broken, so it
has tests.

## Decisions, and what they cost

**Speech-to-speech over a cascade.** The cascade is cheaper (~$0.06/min vs
~$0.20–0.45/min) and gives exact control over wording and perfect transcripts.
It loses on the only axis that gates this submission: a cascade stacks
endpointing + STT finalization + LLM TTFT + TTS TTFB into ~1.0–2.2s per turn.
Human turn gaps are ~200ms and phone users start wondering if the line dropped
around 1.2s, so a cascade sounds wrong on *every* turn. We accept worse
determinism and higher cost to buy naturalness. In-call transcription of the
agent is lossy, which is a known and acceptable gap — the channel WAVs are
written so a per-channel batch pass can be added later.

**Twilio over LiveKit SIP / Telnyx.** One REST call and one TwiML verb, plus
dual-channel recording and direct MP3 export as a carrier-side backup. No
differentiating need for an SFU.

**Raw websockets over Pipecat or LiveKit Agents.** Both are good, and Pipecat is
what I would reach for building this for production. For a suite this size the
framework's pipeline and frame abstractions are more surface to explain than the
~220 lines of bridge they replace, and the audio path *is* the thing worth
showing here rather than hiding.

**Not Vapi / Retell / Bland.** They would have produced a working call fastest,
by handing the graded part to a vendor — and the recording and steering hooks
this needs are exactly what those platforms abstract away.

**Local server behind a tunnel, not a deployment.** The brief explicitly does not
want production infrastructure, and hosting this would add a region hop to the
latency budget that is the primary thing being graded.

## What is deliberately not built yet

An earlier draft of this design had a second "Director" loop: a text model
watching the transcript between turns and injecting steering when a call drifted
off its objective. It was cut before the first call was placed, because it solves
a problem I had no evidence existed — I had not yet heard a single one of these
conversations. The same applies to the offline detector suite, the transcript
judge, and the cross-call consistency oracle.

The order is deliberate: get calls working, listen to them, and let what actually
breaks decide what gets built next. `scenarios/` holds three cases rather than
sixteen for the same reason — writing thirteen more against a persona prompt that
has never been heard out loud would be writing them twice. Prompts are versioned
(`prompts/patient_v1.md`) so that changes made in response to real audio are
visible as changes.
