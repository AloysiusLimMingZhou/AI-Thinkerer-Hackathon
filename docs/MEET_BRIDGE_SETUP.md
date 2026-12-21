# Free Google Meet attendance (Meet bridge)

The bot joins Google Meet from your own computer, with no Recall account. A
Chrome window signed in to a spare Google account asks to join; the host lets
it in. You don't need to be in the call.

## How it works

- `apps/meet-bridge` is a Node worker the backend starts on demand. It drives
  your installed Chrome with Playwright, using a Chrome profile of its own
  (`data/meet-profile`), never your everyday profile.
- It hears the call by mixing the meeting's incoming WebRTC audio inside the
  page, and speaks through a synthetic microphone. Your real microphone and
  camera are never opened, and the window is muted, so nothing plays through
  your speakers.
- Audio goes to the same GPT-Live voice used for Discord. Answers, the
  "is it urgent?" follow-up and Discord escalation work the same way.

## One-time setup

1. Create a spare Google account for the bot, e.g. named "Alloy".
2. Install the bridge and sign the bot in:
   ```
   cd apps/meet-bridge
   npm install
   npm run setup
   ```
   A plain Chrome window opens on the bot's profile. Sign in to the spare
   account, then close that window. (Plain Chrome, so Google sign-in works.)
3. Restart the backend.

## Sending the bot

On the dashboard, choose **Google Meet**, paste the link, pick **Send with:
This computer (free)**, and send. Or open a Meet meeting and use **Send Alloy
now**. The host clicks **Admit**; the dashboard then shows "In the Meet call".

**Guest mode** (on by default) is for someone else's meeting: the bot joins
without a spoken introduction. It still answers when someone says Alloy,
Aloy or Aloysius, and replies to greetings and thanks. Only questions search
the knowledge base: a sentence ending in "?" or opening like one ("what is…",
"do you know…", "can you tell me…"). Statements and half sentences get no reply.

**Minutes link:** once admitted, the bot posts its dashboard page
(`WEB_BASE_URL/meetings/<id>`) in the Meet chat, like its reply to `/join` on
Discord. If the host has turned chat off, the bot carries on without it.

**Notes:** "Alloy, take note that …", "… please take note of that, Alloy",
"Alloy, let Aloy know that …" or "tell Aloysius that …" get "Okay, I'll take
note of that and let Aloysius know about it." The note goes into the minutes
under "Notes for Aloysius" (not to Discord). "Take note of that" notes what
was said just before. "Ask Aloy if …"
and "let Aloy know about it" are still questions for the owner.

**Echo:** a participant without headphones plays the bot's voice back into
the call. The bot ignores its own words heard back for 15 seconds after it
speaks, so it does not answer itself.

## Limits

- Keep the computer on and awake, with the backend running, until it leaves.
- One Meet call at a time.
- Speakers are not told apart: Meet mixes audio, so transcript lines are
  labelled "Meet participant".
- It leaves on its own when the meeting ends, when it is removed, when Meet
  says it is the only one there for a minute, or at the maximum attendance time.
- Meet's page can change. If joining starts failing, the error on the
  dashboard says which step failed.
