"use client";

import { useActionState, useState } from "react";
import { removeFromComputer, sendFromComputer, type ActionState } from "@/app/actions";
import type { MeetBridgeStatus } from "@/lib/api-types";
import styles from "./DiscordAttendancePanel.module.css";

const SETUP: Record<string, string> = {
  MEET_PROFILE_SETUP: "Sign the bot's Chrome profile in once: run “npm run setup” in apps/meet-bridge, sign in to the bot's Google account, then close that window.",
  MEET_BRIDGE_DEPENDENCIES: "Install the bridge: run “npm install” in apps/meet-bridge.",
  MEET_CHROME_EXECUTABLE: "Install Google Chrome, or set MEET_CHROME_EXECUTABLE to chrome.exe.",
  DISCORD_NODE_EXECUTABLE: "Install Node.js 22 or newer.",
  OPENAI_API_KEY: "Set OPENAI_API_KEY in the backend .env.",
  MEET_BRIDGE_ENABLED: "Set MEET_BRIDGE_ENABLED=true in the backend .env.",
};

interface Props {
  sessionId: string;
  agent: string;
  status: MeetBridgeStatus;
  view: { label: string; detail: string; canLeave: boolean };
}

/** The free way into Google Meet: a Chrome window on this computer, signed in as the bot. */
export function MeetBridgePanel({ sessionId, agent, status, view }: Props) {
  const attending = view.canLeave;
  return (
    <section className={styles.panel} aria-labelledby="meet-bridge-title">
      <div>
        <h2 id="meet-bridge-title">{status.attendance ? view.label : `Send ${agent} from this computer`}</h2>
        <p>
          {status.attendance
            ? view.detail
            : `Free. A Chrome window on this computer asks to join as ${agent}; the host lets it in. You don't need to be in the call. Keep this computer on and awake until it leaves.`}
        </p>
      </div>
      {attending ? (
        <Leave sessionId={sessionId} agent={agent} />
      ) : !status.configured ? (
        <div>
          <p>Before the first meeting:</p>
          <ul>{status.missing.map((m) => <li key={m}>{SETUP[m] ?? m}</li>)}</ul>
        </div>
      ) : status.busy_with && status.busy_with !== sessionId ? (
        <p>{agent} is in another Meet call. Remove it there first; one Chrome profile attends one call at a time.</p>
      ) : !status.meeting_url ? (
        <p>This meeting has no https://meet.google.com/… link, so it can't be joined from this computer.</p>
      ) : (
        <Send sessionId={sessionId} agent={agent} again={!!status.attendance} />
      )}
    </section>
  );
}

function Send({ sessionId, agent, again }: { sessionId: string; agent: string; again: boolean }) {
  const [state, action, pending] = useActionState<ActionState, FormData>(sendFromComputer.bind(null, sessionId), null);
  const [guest, setGuest] = useState(true);
  return (
    <form action={action} style={{ display: "grid", gap: 12 }}>
      <label style={{ display: "flex", gap: 8 }}>
        <input type="checkbox" name="guest" value="yes" checked={guest} onChange={(e) => setGuest(e.target.checked)} />
        <span>Guest mode: join quietly, with no spoken introduction. It still answers when someone says “{agent}”.</span>
      </label>
      <label style={{ display: "flex", gap: 8 }}>
        <input type="checkbox" name="consent" value="yes" required />
        <span>The host and people in this meeting know {agent} will join and transcribe it.</span>
      </label>
      <div>
        <button type="submit" className="btn btn-primary" disabled={pending}>
          <span className="lamp" aria-hidden="true" /> {pending ? "Opening…" : again ? `Send ${agent} again` : `Send ${agent} now`}
        </button>
      </div>
      <p aria-live="polite">{state?.error ?? state?.ok ?? ""}</p>
    </form>
  );
}

function Leave({ sessionId, agent }: { sessionId: string; agent: string }) {
  const [state, action, pending] = useActionState<ActionState, FormData>((prev) => removeFromComputer(sessionId, prev), null);
  const [confirming, setConfirming] = useState(false);
  return (
    <form action={action} className={styles.controls}>
      {confirming ? (
        <>
          <button type="submit" className="btn btn-primary" disabled={pending}>{pending ? "Leaving…" : `Yes, remove ${agent}`}</button>
          <button type="button" className="btn btn-quiet" onClick={() => setConfirming(false)}>Keep it</button>
        </>
      ) : (
        <button type="button" className="btn btn-quiet" onClick={() => setConfirming(true)}>Remove {agent} from the call</button>
      )}
      <p aria-live="polite">{state?.error ?? state?.ok ?? ""}</p>
    </form>
  );
}
