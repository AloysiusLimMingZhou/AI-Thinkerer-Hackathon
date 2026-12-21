# Discord meeting investigation: 3 November 2026

Meeting: `3afb7a14-1548-45fd-9ea9-1e59a3aa3965`, starting at 21:53 Malaysia time.
Evidence came from read-only inspection of the saved meeting, transcript, events,
knowledge chunks, questions, and cost ledger. No paid provider call, Discord join,
or owner notification was made during this investigation.

## Findings

| Observation | Evidence and cause | Change |
| --- | --- | --- |
| "Yo, Lucius" received no reply | The configured delegate name was Aloysius. The decision explicitly recorded `wake name not detected`. | Keep explicit wake-name matching. Use the configured name; a distinct delegate name would also reduce confusion with the owner. |
| The next Deloitte question returned unknown | The copied knowledge contains the date, approval dependency, time slots, and promotion plan. Offline replay of the original retrieval query ranks the Deloitte chunk first. An answer-model request completed, but its raw structured response and grounding outcome were not recorded. | Clarify that "latest update" means the latest supplied notes, preserving tentative status. Record selected chunk IDs, retrieval time, model kind, and grounding outcome. A live retest is required to verify the model's first-answer behavior. |
| "It's quite urgent. Could you let Aloysius know about it?" became another unknown question | The urgency parser marked the whole utterance uncertain because it contained `?`. A second pending question was created. "Yes, it is urgent" then matched both and triggered clarification. | Evaluate the initial urgency statement independently of a later notification question. Negative urgency language across the full utterance continues to prevent notification. |
| "All right, thank you so much, Aloysius" returned unknown | The strict social whitelist did not recognize this acknowledgement. The normal factual pipeline then deferred and opened an unnecessary question. | Handle narrowly recognized acknowledgements locally, after the address/live/mute/staleness checks. This avoids an answer-model request and returns "You're welcome." |
| Interleaved speakers can break follow-ups | The previous logic required the immediately preceding transcript line to be from the same speaker and used the latest meeting-wide Q&A as retrieval context. | Retrieve persisted Q&A by the original utterance's participant ID, with a speaker-name fallback only when IDs are absent. Scope follow-up history, recent topic queries, and answer dialogue to that participant. |
| Busy conversations can stall transcription | Both STT semaphore slots remained occupied through answer generation and speech synthesis. Same-speaker tasks waited for the entire previous reply before starting STT. | Release STT slots immediately after transcription. Preserve per-speaker ingestion order afterward, with a ten-task total bound and the existing waiting-queue bound. Spoken answers remain serialized through the meeting lock and playback transport. |
| Export says "Captions by Recall" | This meeting actually used Discord audio and OpenAI transcription. The export label was hardcoded. | Select the caption label from the meeting platform. |

## Measured latency

For the first recognized Deloitte question:

| Stage | Duration |
| --- | ---: |
| Speech start to STT request | 5.96 s |
| STT request to completion | 1.56 s |
| Transcript saved to answer decision | 6.11 s |
| Decision to audio queued | 1.10 s |
| Speech start to audio queued | 14.75 s |

The first stage includes the user's speaking time, end-of-speech detection, and
audio preparation. These are not measurements of silence after the user finished.
The answer-log timestamp is answer generation time, not audible playback start.

Across settled calls in this meeting, STT requests took 0.59–3.61 s, answer requests
1.88–6.03 s, and speech-provider requests 0.73–2.61 s. These are historical provider
durations, not latency guarantees for the revised code.

Twelve clips had the generic `transcription_or_reply_failed` event. Their raw audio
was not retained, so this investigation cannot establish whether they were silence,
empty transcripts, or other failures. Future failures record the pipeline stage and
exception type without dumping provider messages or audio.

## Diagnostics and remaining work

- `agent.retrieval`: selected chunk IDs, retrieval duration, model kind, grounding result.
- `discord.audio_timing`: audio length, STT queue time, STT time, speaker-order wait,
  and capture-to-ingestion duration.
- `voice.started`: the Discord player's playing acknowledgement. This distinguishes
  playback start from the pre-existing completion event.
- Timing diagnostics remain in the backend event log and do not clutter Activity.

The current architecture waits for a completed audio clip, generates a complete
answer, and buffers synthesized speech before sending it to Discord. The queue fixes
remove avoidable contention; they do not turn this into a streaming voice agent.
Streaming transcription/synthesis and interruption handling would be a separate
change requiring provider and playback work.

After the backend reloads, retest in a private call using the configured delegate
name: ask for the latest Deloitte update, say thanks, ask an unsupported question,
confirm urgency with the original two-sentence wording, and interleave two people's
questions and follow-ups. Check the new diagnostics before attributing any remaining
delay to a particular provider or accepting a first-answer reliability claim.

## Validation

- Focused backend suite: 42 passed, including the new urgency, acknowledgement,
  speaker-context, diagnostics, and STT-slot regression cases.
- Compatibility suite: 50 passed across Google Meet, existing conversation
  handling, playback, and owner-reply regressions (92 backend tests in the two
  completed runs).
- Discord Node worker suite: 9 passed.
- Web suite: 6 passed; TypeScript checking passed.
- Python source compilation and `git diff --check` passed.
- A complete backend-suite run was attempted but stalled during existing upload
  tests. A second run excluding those tests also stalled after 122 completed
  cases. Both were stopped; neither is a complete passing-suite result. The
  initial shell-based attempt also encountered Windows temporary-directory and
  asyncio loopback setup problems. No full-suite success is claimed.
