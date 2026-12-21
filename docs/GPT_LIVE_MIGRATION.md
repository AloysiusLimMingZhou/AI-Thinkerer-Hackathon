# Native GPT-Live implementation plan

Goal: replace Discord's completed-clip STT and ElevenLabs speech path with a
persistent `gpt-live-1` audio connection. Target 2–3 seconds from end of speech to
first useful audio for simple turns; verify in a real call before claiming it.
The user chose native Live, including the change of voice and connected-time cost.

Architecture: stream mixed mono PCM16 at 16 kHz from the existing supervised Node
worker into a server-owned Live WebSocket. Keep participant attribution metadata
outside the audio stream. Feed input transcript turns through MeetingService so
wake-name, speaker identity, evidence validation and urgent owner notifications
remain application-controlled. Send approved results to Live as commentary and
stream PCM output to Discord without waiting for a complete MP3. Native unsolicited
output is discarded; only an application-approved reply opens playback.

Constraints: retain the existing monthly cap, never expose API keys to Node, never
automatically retry an ambiguous paid session, close on leave/budget expiry,
and retain the original pipeline as an explicit rollback mode. Muting suppresses
output while transcription continues and the connected session remains billed.
Do not invent speech completion events: Live transcript deltas have no turn-done marker; use bounded
silence detection and Discord's actual player acknowledgements.

Tasks:

- [x] Extend bounded IPC for live audio and PCM playback; implement a 100 ms mixer
  and streaming player, with mixed-speaker, stale-generation and media validation tests.
- [x] Implement server Live connection, transcript coalescing, approved-output gate,
  usage settlement, duration watchdog, shutdown and fake-WebSocket tests.
- [x] Wire native mode into Discord attendance and lifecycle; preserve legacy mode,
  no-key startup, mute/stop/leave behavior and owner replies.
- [x] Expand conversational prompt and local acknowledgement handling; test thanks,
  acknowledgements and factual statements without requiring a question mark.
- [x] Run focused provider, attendance, conversation and Node tests. Document exact
  validation limits, cost and live-call measurements still needed.

References checked 3 November 2026:
- https://developers.openai.com/api/docs/guides/live
- https://developers.openai.com/api/docs/guides/voice-websockets
- https://developers.openai.com/api/docs/guides/live-prompting
- https://developers.openai.com/api/docs/guides/live-delegation
- https://developers.openai.com/api/docs/models/gpt-live-1

Voice sessions cost $0.05 per minute, billed per second of connected time, including
silence and backend work. Backend model calls are billed separately. Use the final
session usage, not just received audio length, to settle the reserved voice cost.

## Implemented configuration and validation

The local configuration now selects `gpt_live`, model `gpt-live-1`, voice `marin`,
and a 3600-second maximum connection. Existing credentials and the USD 5 soft /
USD 8 hard monthly limits were preserved. Restart the backend before a new
Discord `/join`; set `DISCORD_VOICE_MODE=legacy` to roll back.

Latest checks after the playback stability repair: the full backend suite passed
all 263 tests. All 13 Node voice tests, 6 web tests, TypeScript checking, Python
source compilation and whitespace checking passed. The Node suite now includes
the actual Discord audio player and encoder surviving a 1.6-second provider gap;
it no longer relies exclusively on a mocked player for streaming behavior.

The automated checks mock provider WebSockets and Discord network transports. No
paid provider connection, live Discord join, or owner notification was made by the
assistant during this repair. The user's recorded native call confirms model access;
audible speech and response latency still need a fresh call after the repair. Output
completion now requires transcript coverage of the approved text and its closing
words followed by a quiet drain window. The silence-only 1.2-second cutoff was
removed. This remains a conservative transcript heuristic, not a provider turn-done
event. Premature, duplicated or unknown
playback completion ACKs are rejected.

This is a streaming voice transport with a guarded backend, not an unconditional
2–3 second factual-answer guarantee. Local acknowledgements skip the answer model;
knowledge questions still wait for backend retrieval and evidence validation.

## Follow-up: partial speech and unexpected departure

The 23:16 Malaysia call on 3 November recorded a two-sentence Deloitte answer at
23:17:13.981. Its spoken transcript stopped after the first sentence; `voice.played`
was recorded at 23:17:19.928 and `live_connection_lost` seven milliseconds later.
The old catch-all reader did not distinguish local IPC failures from socket errors,
so the historical event alone cannot prove a network failure.

The installed Discord audio player stops a playing resource after five missing
frames, approximately 100 ms. A real-player test reproduced a false Idle transition
during a normal provider gap. Later chunks for that stream encounter the worker's
replay/queue guard, and the old backend escalated that exception into leaving the
call. A second regression reproduced truncation by the independent 1.2-second
silence-only end timer. These are defects in the original native migration, not
evidence that the supplied knowledge was missing.

Changes:

- Native player tolerates gaps until explicit PCM end/stop. Unexpected Idle before
  explicit end reports failure rather than successful playback.
- Completion checks transcript progress and closing words before draining output;
  incomplete speech times out as a failed reply instead of successful delivery.
- Local playback/RPC and individual provider-command errors are isolated from actual
  WebSocket receive failures. A later answer can use the same healthy connection.
- Native voice is instructed to read all approved sentences and let the application
  control interruptions, rather than stopping for background speech.

The historical answer request itself took about 5.3 seconds. These playback fixes
do not establish a 2–3 second factual-answer response time. A fresh audible call is
still required to validate the complete experience after the repair.
