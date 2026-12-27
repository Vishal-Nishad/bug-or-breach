import { useState } from "react";
import { api, ApiError, type Proposal, type Status } from "./api";
import { Evidence } from "./Evidence";

export const STATUS: Record<Status, string> = {
  waiting: "Waiting for you",
  refused: "Refused",
  expired: "Expired",
  by_hand: "Approved, repair by hand",
  acting: "Approved, in progress",
  done: "Done",
  failed: "Failed, nothing changed",
  outdated: "Out of date, nothing changed",
  not_known: "Result not known",
};

const LONGEST_WAIT = 40 * 60_000; // the agent looks for about 33 minutes after a repair by hand, and then reports

const REPORT = {
  recovered: "The system recovered",
  not_recovered: "The system has not recovered",
  not_measured: "The agent could not measure whether it helped",
};

const words = (name: string) => name.replaceAll("_", " ");
export const cause = ({ root_cause, component }: Proposal["diagnosis"]) =>
  words(root_cause) + (component === "none" ? "" : `: ${component}`); // "traffic: none" reads like "no traffic"
const clock = (at: string) => new Date(at).toLocaleTimeString([], { hour12: false });

export function timeLeft(expires: string, now: number): string {
  const seconds = Math.max(0, Math.floor((Date.parse(expires) - now) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

type Props = { proposal: Proposal; now: number; csrf: string; onChange: () => void };

export function ProposalView({ proposal, now, csrf, onChange }: Props) {
  const { diagnosis } = proposal;
  return (
    <article>
      <p className={`status ${proposal.status}`}>{STATUS[proposal.status]}</p>
      <h1>{cause(diagnosis)}</h1>
      <p className="quiet">
        Alert: “{proposal.alert}” The agent's confidence is {diagnosis.confidence}.
      </p>

      {proposal.status === "waiting" ? (
        <Decide proposal={proposal} now={now} csrf={csrf} onChange={onChange} />
      ) : (
        <p className="result">{proposal.result ?? proposal.effect}</p>
      )}
      {(proposal.status === "done" || proposal.status === "by_hand") && (
        <section className={`report ${proposal.report?.outcome ?? ""}`} aria-label="Did it help?">
          {proposal.report ? (
            <>
              <strong>{REPORT[proposal.report.outcome]}</strong>
              <p>{proposal.report.text}</p>
            </>
          ) : (
            <p className="quiet">
              {now - Date.parse(proposal.finished_at ?? "") > LONGEST_WAIT
                ? "The agent did not report whether it helped. Please check it yourself."
                : "The agent is measuring whether it helped. This takes a few minutes."}
            </p>
          )}
        </section>
      )}

      <h2>Why the agent thinks so</h2>
      <p className="quiet">The agent can be wrong. Compare each sentence with the numbers under it.</p>
      {diagnosis.evidence.map((claim, i) => {
        const source = proposal.evidence.find((e) => e.id === claim.id);
        return (
          <section className="claim" key={i}>
            <p>{claim.claim}</p>
            {source && <Evidence item={source} />}
          </section>
        );
      })}

      {diagnosis.ruled_out.length > 0 && (
        <>
          <h2>What it ruled out</h2>
          <p>{diagnosis.ruled_out.map((r) => words(r.cause)).join(", ")}</p>
        </>
      )}

      <h2>History</h2>
      <ol className="history">
        {proposal.history.map((h, i) => (
          <li key={i}>
            <time>{clock(h.at)}</time> {STATUS[h.status]} <span className="quiet">by {h.by}{h.note && `: ${h.note}`}</span>
          </li>
        ))}
      </ol>
    </article>
  );
}

function Decide({ proposal, now, csrf, onChange }: Props) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  async function decide(decision: "approve" | "refuse") {
    setBusy(true);
    setProblem("");
    try {
      await api.decide(proposal.proposal_id, decision, reason, csrf);
    } catch (e) {
      setProblem(e instanceof ApiError ? e.message : "Something went wrong.");
    } finally {
      setBusy(false);
      onChange(); // also after an error: somebody else may have decided
    }
  }

  return (
    <section className="decide" aria-label="Your decision">
      <p>If you approve: <strong>{proposal.effect}</strong></p>
      <label>
        Reason (optional)
        <input value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
      </label>
      <div className="buttons">
        <button className="approve" disabled={busy} onClick={() => decide("approve")}>
          {busy ? "Working…" : `Approve ${words(proposal.diagnosis.action)}`}
        </button>
        <button disabled={busy} onClick={() => decide("refuse")}>Refuse</button>
        <span className="quiet">Expires in {timeLeft(proposal.expires_at, now)}</span>
      </div>
      {problem && <p role="alert">{problem}</p>}
    </section>
  );
}
