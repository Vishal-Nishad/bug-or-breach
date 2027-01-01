import { useCallback, useEffect, useState } from "react";
import type { Proposal } from "../src/api";
import { ProposalView } from "../src/ProposalView";

export type Step =
  | "starting" | "calming" | "ready" | "breaking" | "waiting" | "investigating" | "deciding" | "acting"
  | "repairing_by_hand" | "checking" | "finished" | "repairing" | "failed";

// The answer of demo/server.py
export type State = {
  step: Step;
  since: number; // seconds, like all times here
  until: number | null;
  now: number;
  fault: string | null;
  broken: string | null;
  steps: string[];
  proposal: Proposal | null;
  report: string | null;
  problem: string | null;
  runs_left: number;
  alert: string;
  faults: { id: string; group: string; label: string }[];
};
type Numbers = Partial<Record<"requests_per_second" | "p95_ms" | "error_percent", number>>;

const REFRESH_MS = 1000;
const NUMBERS_MS = 5000;

async function press(path: string, body: unknown): Promise<string> {
  try {
    const reply = await fetch(`/api/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Demo": "1" },
      body: JSON.stringify(body),
    });
    return reply.ok ? "" : ((await reply.json()) as { detail: string }).detail;
  } catch {
    return "The demo does not answer.";
  }
}

function minutes(seconds: number): string {
  const left = Math.max(0, Math.ceil(seconds));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
}

export function Demo() {
  const [state, setState] = useState<State>();
  const [away, setAway] = useState(false);
  const [problem, setProblem] = useState("");

  const refresh = useCallback(async () => {
    try {
      const reply = await fetch("/api/state");
      if (!reply.ok) throw new Error();
      setState((await reply.json()) as State);
      setAway(false);
    } catch {
      setAway(true);
    }
  }, []);
  useEffect(() => {
    void refresh();
    const timer = setInterval(refresh, REFRESH_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  async function click(path: string, body: unknown = {}) {
    setProblem(await press(path, body));
    await refresh();
  }

  return (
    <>
      <header>
        <strong>BugOrBreach, live</strong>
        <a href="https://github.com/Vishal-Nishad/bug-or-breach">Code</a>
      </header>
      <main className="demo">
        <h1>Break this system, and an AI agent finds out why</h1>
        <p>
          This is not a recording. A booking app is running right now with 30 users, in two versions: v1, and the new release v2
          with 10% of the traffic. The agent can only look. It proposes a repair, and you decide.
        </p>
        <Now />
        {away && <p role="alert">The demo does not answer. What you see may be old.</p>}
        {problem && <p role="alert">{problem}</p>}
        {state && <What state={state} click={click} />}
      </main>
    </>
  );
}

function Now() {
  const [numbers, setNumbers] = useState<Record<"v1" | "v2", Numbers>>();
  useEffect(() => {
    const load = () =>
      fetch("/api/numbers").then(async (reply) => setNumbers(reply.ok ? await reply.json() : undefined), () => setNumbers(undefined));
    void load();
    const timer = setInterval(load, NUMBERS_MS);
    return () => clearInterval(timer);
  }, []);
  const show = (value: number | undefined, unit: string) => (value === undefined ? "-" : `${value.toLocaleString("en")}${unit}`);
  return (
    <table className="now">
      <caption className="quiet">The last minute</caption>
      <thead>
        <tr><th>Version</th><th>Requests a second</th><th>95% are faster than</th><th>Errors</th></tr>
      </thead>
      <tbody>
        {(["v1", "v2"] as const).map((version) => {
          const now = numbers?.[version] ?? {};
          return (
            <tr key={version}>
              <th scope="row">{version}</th>
              <td>{show(now.requests_per_second, "")}</td>
              <td className={(now.p95_ms ?? 0) > 500 ? "bad" : ""}>{show(now.p95_ms, " ms")}</td>
              <td className={(now.error_percent ?? 0) > 5 ? "bad" : ""}>{show(now.error_percent, "%")}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

// What is happening, in one sentence. `left` is the time until the next step, if it is known
const SAYS: Record<Step, (left: string) => string> = {
  starting: () => "The system starts.",
  calming: (left) => `The system calms down, so that the agent does not see an old problem. You can break it in ${left}.`,
  ready: () => "Everything works. What do you want to break?",
  breaking: () => "The system is being broken.",
  waiting: (left) => `It is broken. Watch the numbers above. The agent looks at the last minutes, so it gets the alert in ${left}.`,
  investigating: () => "The agent investigates.",
  deciding: () => "The agent has a proposal. Now you decide.",
  acting: () => "Your decision is carried out.",
  repairing_by_hand: () => "The agent cannot repair this, and a person must do it. Here, a script plays this person.",
  checking: () => "The agent waits 2.5 minutes, and then measures if it helped.",
  finished: () => "The incident is over.",
  repairing: () => "Everything is being repaired.",
  failed: () => "The demo has a problem.",
};

function What({ state, click }: { state: State; click: (path: string, body?: unknown) => Promise<void> }) {
  const { step, proposal } = state;
  const groups = [...new Set(state.faults.map((f) => f.group))];
  return (
    <>
      <h2 role="status">{SAYS[step](state.until === null ? "a moment" : minutes(state.until - state.now))}</h2>
      {state.problem && <p role="alert">{state.problem}</p>}

      {step === "ready" && (
        <div className="faults">
          {groups.map((group) => (
            <section key={group} aria-label={group}>
              <h3>{group}</h3>
              {state.faults.filter((f) => f.group === group).map((f) => (
                <button key={f.id} disabled={state.runs_left === 0} onClick={() => click("break", { fault: f.id })}>{f.label}</button>
              ))}
            </section>
          ))}
          <p className="quiet">
            {state.runs_left === 0
              ? "The free plan of the AI is used up for today."
              : `The free plan of the AI is enough for ${state.runs_left} more. Everybody with this link sees the same system.`}
          </p>
        </div>
      )}

      {state.broken && (
        <dl className="told">
          <dt>What you broke</dt>
          <dd>{state.broken}</dd>
          <dt>What the agent is told</dt>
          <dd>“{state.alert}” Nothing else.</dd>
        </dl>
      )}

      {(step === "finished" || step === "failed") && (
        <button className="approve" onClick={() => click("again")}>Repair everything and start again</button>
      )}

      {proposal && (
        <ProposalView proposal={proposal} now={state.now * 1000} decide={(decision) => click("decision", { decision })} />
      )}
      {step === "finished" && !proposal && state.report && <pre>{state.report}</pre>}

      {state.steps.length > 0 && (
        <>
          <h2>What the agent does</h2>
          <ol className="steps">{state.steps.map((line, i) => <li key={i}>{line}</li>)}</ol>
        </>
      )}
    </>
  );
}
