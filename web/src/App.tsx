import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, ApiError, type Proposal, type Session } from "./api";
import { cause, ProposalView, STATUS, timeLeft } from "./ProposalView";

const REFRESH_MS = 3000;

export function App() {
  const [session, setSession] = useState<Session | null>();
  useEffect(() => {
    api.session().then(setSession, () => setSession(null));
  }, []);
  if (session === undefined) return null; // for a moment, until we know who it is
  if (session === null) return <LogIn onDone={setSession} />;
  return <Proposals session={session} onLogOut={() => setSession(null)} />;
}

function LogIn({ onDone }: { onDone: (session: Session) => void }) {
  const [problem, setProblem] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      onDone(await api.logIn(String(form.get("name")), String(form.get("password"))));
    } catch (e) {
      setProblem(e instanceof ApiError ? e.message : "Something went wrong.");
    }
  }
  return (
    <form className="login" onSubmit={submit}>
      <h1>BugOrBreach</h1>
      <p className="quiet">The agent proposes. A person decides.</p>
      <label>Name<input name="name" autoComplete="username" required autoFocus /></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
      <button className="approve">Log in</button>
      {problem && <p role="alert">{problem}</p>}
    </form>
  );
}

function Proposals({ session, onLogOut }: { session: Session; onLogOut: () => void }) {
  const [proposals, setProposals] = useState<Proposal[]>();
  const [chosen, setChosen] = useState<string>();
  const [problem, setProblem] = useState("");
  const [now, setNow] = useState(Date.now());

  const refresh = useCallback(async () => {
    try {
      setProposals(await api.proposals());
      setProblem("");
    } catch (e) {
      if (e instanceof ApiError && e.code === 401) onLogOut();
      else setProblem("The list could not be refreshed. What you see may be old.");
    }
  }, [onLogOut]);

  useEffect(() => {
    void refresh();
    const list = setInterval(refresh, REFRESH_MS);
    const clock = setInterval(() => setNow(Date.now()), 1000);
    return () => {
      clearInterval(list);
      clearInterval(clock);
    };
  }, [refresh]);

  const shown = proposals?.find((p) => p.proposal_id === chosen) ?? proposals?.[0];
  return (
    <>
      <header>
        <strong>BugOrBreach</strong>
        <span className="quiet">{session.name}</span>
        <button onClick={() => api.logOut(session.csrf_token).then(onLogOut, onLogOut)}>Log out</button>
      </header>
      {problem && <p role="alert">{problem}</p>}
      <main>
        <nav aria-label="Proposals">
          {proposals?.map((p) => (
            <button key={p.proposal_id} aria-current={p === shown} onClick={() => setChosen(p.proposal_id)}>
              <span className={`status ${p.status}`}>
                {STATUS[p.status]}{p.status === "waiting" && `, ${timeLeft(p.expires_at, now)}`}
              </span>
              {cause(p.diagnosis)}
              <span className="quiet">{new Date(p.created_at).toLocaleString([], { hour12: false })}</span>
            </button>
          ))}
        </nav>
        {shown && (
          <ProposalView
            key={shown.proposal_id}
            proposal={shown}
            now={now}
            askReason
            decide={(decision, reason) =>
              // refresh also after an error: somebody else may have decided
              api.decide(shown.proposal_id, decision, reason, session.csrf_token).finally(refresh)}
          />
        )}
        {proposals?.length === 0 && <p className="quiet">Nothing to decide. New proposals appear here by themselves.</p>}
      </main>
    </>
  );
}
