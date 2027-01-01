import { useEffect, useRef, useState } from "react";
import { Evidence } from "../src/Evidence";
import { GUESSES, INCIDENTS, type Guess, type Incident, type Recording, type Step } from "./incidents";

const REPOSITORY = "https://github.com/Vishal-Nishad/bug-or-breach";
const SLOW_MS = 500; // the same limit as in the tables of Evidence.tsx

const day = (at: string) =>
  new Date(at).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
const clock = (at: string) => new Date(at).toISOString().slice(11, 19);
const ms = (value: number) => `${value.toLocaleString("en")} ms`;

/** The first thing that the agent measured: how slow each version is. */
function firstLook({ steps }: Recording) {
  const first = steps[0]!;
  if (first.what !== "measured") throw new Error("the first step is always a measurement");
  const { versions } = first.evidence.result as { versions: Record<"v1" | "v2", { now: { p95_ms: number } }> };
  return { evidence: first.evidence, v1: versions.v1.now.p95_ms, v2: versions.v2.now.p95_ms };
}

export function Site() {
  const [chosen, setChosen] = useState<Incident>();
  const story = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (chosen) story.current?.scrollIntoView?.(); // on a phone, it starts below the screen
  }, [chosen]);
  const days = [...new Set(INCIDENTS.map((i) => i.recording.opened_at).sort().map(day))];

  return (
    <>
      <header>
        <strong>BugOrBreach</strong>
        <a href={REPOSITORY}>Code on GitHub</a>
      </header>
      <main>
        <p className="recorded">Recorded from real runs on {days.join(" and ")}</p>
        <h1 className="question">Can you find the cause before the AI agent does?</h1>
        <p className="intro">
          I broke my own booking system on purpose. An AI agent looked for the cause, showed its evidence and proposed a
          fix. It can only propose. A person decides.
        </p>
        <p>
          The system is a hotel booking app that runs in two versions at the same time. <b>v1</b> is stable and gets 90% of
          the requests. <b>v2</b> is new and gets 10%. Both use the same database (Postgres) and the same cache (Redis).
        </p>

        <h2 id="incidents">Pick an incident</h2>
        <div className="cards">
          {INCIDENTS.map((incident) => {
            const { v1, v2 } = firstLook(incident.recording);
            return (
              <button key={incident.title} className="card" aria-pressed={incident === chosen} onClick={() => setChosen(incident)}>
                <strong>{incident.title}</strong>
                <span className="speeds">
                  <span>v1 <b className={v1 > SLOW_MS ? "slow" : ""}>{ms(v1)}</b></span>
                  <span>v2 <b className={v2 > SLOW_MS ? "slow" : ""}>{ms(v2)}</b></span>
                </span>
                <span className="quiet">{day(incident.recording.opened_at)}</span>
              </button>
            );
          })}
        </div>
        <p className="quiet">The times mean: 95% of the requests were faster than this.</p>

        <div ref={story} className="story">{chosen && <Story key={chosen.title} incident={chosen} />}</div>
      </main>
      <footer>
        <p>
          The system, the traffic and the faults were real, on my laptop. This page only shows the recording. It sends
          nothing and saves nothing.
        </p>
        <p>
          The agent was right in these three incidents, but it is not always right. See{" "}
          <a href={`${REPOSITORY}/blob/main/evals/results.md`}>its results in 12 recorded incidents</a> and{" "}
          <a href={`${REPOSITORY}/blob/main/evals/README.md`}>what it got wrong</a>.
        </p>
      </footer>
    </>
  );
}

type Stage = "guess" | "watch" | "decide" | "refused" | "approved";

function Story({ incident }: { incident: Incident }) {
  const { recording } = incident;
  const [stage, setStage] = useState<Stage>("guess");
  const [guess, setGuess] = useState<Guess>();
  const [elapsed, setElapsed] = useState(0);
  const end = recording.steps.at(-1)!.after_seconds;
  const investigation = useRef<HTMLElement>(null);

  useEffect(() => {
    if (stage !== "watch") return;
    investigation.current?.scrollIntoView?.(); // or the new steps appear below the screen
    const start = Date.now();
    const timer = setInterval(() => {
      const seconds = (Date.now() - start) / 1000;
      setElapsed(seconds);
      if (seconds >= end) setStage("decide");
    }, 100);
    return () => clearInterval(timer);
  }, [stage, end]);

  const watching = stage === "watch";
  const steps = watching ? recording.steps.filter((s) => s.after_seconds <= elapsed) : recording.steps;
  return (
    <article aria-label={incident.title}>
      <h2>{incident.title}</h2>
      <p className="quiet">
        Recorded from a real run on {day(recording.opened_at)}, {clock(recording.opened_at)} UTC, with the model{" "}
        <span className="unbroken">{recording.model}</span>.
      </p>
      <blockquote>{recording.alert}</blockquote>
      <p>This is the first thing that the agent measured:</p>
      <Evidence item={firstLook(recording).evidence} />

      {!guess ? (
        <section className="decide" aria-label="Your guess">
          <h3>What is the cause?</h3>
          <div className="guesses">
            {(Object.keys(GUESSES) as Guess[]).map((g) => (
              <button key={g} onClick={() => { setGuess(g); setStage("watch"); }}>{GUESSES[g]}</button>
            ))}
          </div>
        </section>
      ) : (
        <>
          <p className="guessed">Your guess: <b>{GUESSES[guess]}</b></p>
          <section ref={investigation} className="investigation" aria-busy={watching} aria-label="The investigation">
            <h3>The investigation</h3>
            <p role="status">
              {watching ? "The agent is working, at its real speed." : `The agent needed ${end} seconds.`}
            </p>
            {watching && (
              <p className="playing">
                <span className="clock" aria-hidden="true">{elapsed.toFixed(1)} s</span>
                <button onClick={() => setStage("decide")}>Skip to the diagnosis</button>
              </p>
            )}
            <ol className="steps">
              {steps.map((step, i) => (
                <li key={i}>
                  <span className="when">{step.after_seconds} s</span>
                  <div><StepView step={step} first={i === 0} /></div>
                </li>
              ))}
            </ol>
          </section>
          {!watching && <Diagnosis incident={incident} />}
          {(stage === "decide" || stage === "refused") && (
            <section className="decide" aria-label="Your decision">
              <h3>The agent proposes: {ACTIONS[recording.diagnosis.action] ?? words(recording.diagnosis.action)}</h3>
              <p>If you approve: <strong>{recording.effect}</strong></p>
              <div className="buttons">
                <button className="approve" onClick={() => setStage("approved")}>Approve</button>
                {stage === "decide" && <button onClick={() => setStage("refused")}>Refuse</button>}
              </div>
              {stage === "refused" && (
                <p className="refused" role="status">
                  You refused, so nothing is changed. In the real run the fix was approved, so there is no recording of a
                  refusal. You can still approve and see what happened.
                </p>
              )}
            </section>
          )}
          {stage === "approved" && <Outcome incident={incident} guess={guess} />}
        </>
      )}
    </article>
  );
}

const words = (name: string) => name.replaceAll("_", " ");
const capital = (name: string) => name.charAt(0).toUpperCase() + name.slice(1);

const ACTIONS: Record<string, string> = {
  reduce_canary: "send less traffic to v2",
  fix_dependency: "repair the broken service",
  rate_limit: "limit the traffic",
};
const CAUSES: Record<string, string> = {
  bad_release: "a bad new version of the app",
  dependency: "a broken service",
  traffic: "too many users",
  attack: "an attack",
  no_fault: "a false alarm",
};

function StepView({ step, first }: { step: Step; first: boolean }) {
  if (step.what === "diagnosed")
    return <p>The agent writes its diagnosis. My code checks that each number in it was really measured. It passes.</p>;
  if (step.what === "read") {
    const guides = [...new Set(step.guides.map((g) => g.split("#")[0]!))];
    return (
      <p>
        My code finds a repair guide for this and gives it to the agent: <code>{guides.join(", ")}</code>. A guide is
        advice. It never counts as evidence.
      </p>
    );
  }
  const { tool, arguments: asked, result } = step.evidence;
  const other = (result as { other_version?: { version: string; matching_lines: number } }).other_version;
  const what: Record<string, string> = {
    compare_versions: "The agent compares the two versions.",
    check_dependencies: "The agent checks the services that both versions use.",
    search_logs: `The agent searches the log of ${asked.version ?? "both versions"} for warnings and errors.`,
    query_metric: "My code counts the requests, because the version with the most traffic is slow.",
  };
  return (
    <>
      <p>{what[tool] ?? `The agent asks ${tool}.`}{first && " You saw the result above."}</p>
      {!first && <Evidence item={step.evidence} />}
      {other && <p>In the log of {other.version}: {other.matching_lines} such lines.</p>}
    </>
  );
}

function Diagnosis({ incident: { recording, claimNotes, ruledOutNote } }: { incident: Incident }) {
  const { diagnosis, steps } = recording;
  const cause = diagnosis.root_cause === "dependency" ? `${capital(diagnosis.component)} is broken` : capital(CAUSES[diagnosis.root_cause]!);
  return (
    <section aria-label="The diagnosis">
      <h3 className="cause">The agent says: {cause}</h3>
      <p className="quiet">
        It says that its confidence is {diagnosis.confidence}. It can be wrong, so compare each sentence with the numbers
        under it.
      </p>
      {diagnosis.evidence.map((claim, i) => {
        const source = steps.find((s) => s.what === "measured" && s.evidence.id === claim.id);
        return (
          <section className="claim" key={i}>
            <p>{claim.claim}</p>
            {claimNotes?.[i] && <p className="note"><b>My note:</b> {claimNotes[i]}</p>}
            {source?.what === "measured" && <Evidence item={source.evidence} />}
          </section>
        );
      })}
      {diagnosis.ruled_out.length > 0 && (
        <p>It ruled out: {diagnosis.ruled_out.map((r) => CAUSES[r.cause] ?? words(r.cause)).join(", ")}.</p>
      )}
      {ruledOutNote && <p className="note"><b>My note:</b> {ruledOutNote}</p>}
    </section>
  );
}

function Outcome({ incident, guess }: { incident: Incident; guess: Guess }) {
  const { recording } = incident;
  const { after } = recording;
  const before = firstLook(recording);
  const minutes = (Date.parse(after.at) - Date.parse(recording.decided_at)) / 60_000;
  return (
    <section className="report recovered" aria-label="What happened">
      <h3>The system recovered</h3>
      <ol className="history">
        <li><time>{clock(recording.decided_at)}</time> In the real run, it was approved too. {recording.result} {incident.repair}</li>
        <li><time>{clock(after.at)}</time> The agent measured again, {minutes.toFixed(1)} minutes later:</li>
      </ol>
      <div className="evidence">
        <table>
          <thead><tr><th>95% are faster than</th><th>At the alert</th><th>After</th></tr></thead>
          <tbody>
            {(["v1", "v2"] as const).map((v) => (
              <tr key={v}>
                <th>{v}</th>
                <td className={before[v] > SLOW_MS ? "bad" : ""}>{ms(before[v])}</td>
                <td>{after.versions[v] ? ms(after.versions[v].p95_ms) : "gets no traffic"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h3>What was really wrong</h3>
      <p>{incident.broken}</p>
      <p className="verdict">
        {guess === incident.answer ? "You were right, and so was the agent." : `You said “${GUESSES[guess]}”. The agent was right this time.`}
      </p>
      <p><a href="#incidents">Pick another incident</a></p>
    </section>
  );
}
