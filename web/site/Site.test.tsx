import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { GUESSES, INCIDENTS, type Guess, type Incident } from "./incidents";
import { Site } from "./Site";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const pick = (incident: Incident) => click(new RegExp(`^${incident.title}`));
const named = INCIDENTS.map((incident) => [incident.title, incident] as const);
const measured = ({ recording }: Incident) => recording.steps.flatMap((s) => (s.what === "measured" ? [s.evidence] : []));

test("the page says that it is a recording, and from which days", () => {
  render(<Site />);
  expect(screen.getByText("Recorded from real runs on 25 December 2026 and 29 December 2026")).toBeTruthy();
});

test("the cards show only what a user notices, not the cause", () => {
  render(<Site />);
  const cards = INCIDENTS.map((i) => screen.getByRole("button", { name: new RegExp(`^${i.title}`) }));
  expect(cards.map((c) => [...c.querySelectorAll("b")].map((b) => b.textContent))).toEqual([
    ["40 ms", "9,324 ms"], ["7,128 ms", "6,842 ms"], ["5,571 ms", "45 ms"],
  ]);
  for (const card of cards) expect(card.textContent).not.toMatch(/redis|release|rush|traffic|users/i);
});

test.each(named)("%s: from the guess to the recovery", (_, incident) => {
  const { recording } = incident;
  render(<Site />);
  pick(incident);
  // Before the guess there is only the complaint and the first measurement
  expect(screen.getByText(recording.alert)).toBeTruthy();
  expect(screen.queryByText(/The agent says/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();

  click(GUESSES[incident.answer]);
  expect(screen.queryByText(/The agent says/)).toBeNull(); // it is still working
  click("Skip to the diagnosis");
  expect(screen.getByText(/^The agent says/)).toBeTruthy();
  const claims = screen.getByRole("region", { name: "The diagnosis" }).querySelectorAll(".claim");
  expect([...claims].map((c) => c.querySelector("p")!.textContent)).toEqual(recording.diagnosis.evidence.map((e) => e.claim));
  for (const claim of claims) expect(claim.querySelector("figure")).toBeTruthy(); // with its measurement

  expect(screen.getByText(recording.effect)).toBeTruthy(); // clear before the click
  expect(screen.queryByText(incident.broken)).toBeNull();
  click("Approve");
  expect(screen.getByText("The system recovered")).toBeTruthy();
  expect(screen.getByText(/The agent measured again, 2\.5 minutes later/)).toBeTruthy();
  expect(screen.getByText(incident.broken)).toBeTruthy();
  expect(screen.getByText("You were right, and so was the agent.")).toBeTruthy();
});

test("a wrong guess is not called right", () => {
  render(<Site />);
  for (const incident of INCIDENTS) {
    for (const guess of (Object.keys(GUESSES) as Guess[]).filter((g) => g !== incident.answer)) {
      pick(INCIDENTS.find((i) => i !== incident)!); // another one, so that this one starts from the beginning
      pick(incident);
      click(GUESSES[guess]);
      click("Skip to the diagnosis");
      click("Approve");
      expect(screen.getByText(`You said “${GUESSES[guess]}”. The agent was right this time.`)).toBeTruthy();
      expect(screen.queryByText(/You were right/)).toBeNull();
    }
  }
});

test("a refusal does not invent a result", () => {
  render(<Site />);
  pick(INCIDENTS[0]!);
  click(GUESSES.redis);
  click("Skip to the diagnosis");
  click("Refuse");
  expect(screen.getByText(/there is no recording of a refusal/)).toBeTruthy();
  expect(screen.queryByText("The system recovered")).toBeNull();
  expect(screen.queryByRole("button", { name: "Refuse" })).toBeNull();
  click("Approve");
  expect(screen.getByText("The system recovered")).toBeTruthy();
});

test("the investigation plays at its real speed", () => {
  vi.useFakeTimers();
  const [incident] = INCIDENTS;
  const { steps } = incident!.recording;
  const list = () => within(screen.getByRole("region", { name: "The investigation" })).queryAllByRole("listitem").filter((l) => l.querySelector(".when"));
  const wait = (seconds: number) => act(() => void vi.advanceTimersByTime(seconds * 1000));
  render(<Site />);
  pick(incident!);
  click(GUESSES.postgres);
  expect(list()).toHaveLength(0);
  wait(steps[0]!.after_seconds + 0.2);
  expect(list()).toHaveLength(1);
  wait(1);
  expect(list()).toHaveLength(steps.filter((s) => s.after_seconds <= 3.1).length);
  expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  wait(steps.at(-1)!.after_seconds);
  expect(list()).toHaveLength(steps.length);
  expect(screen.getByRole("button", { name: "Approve" })).toBeTruthy();
});

test("the mistakes of the agent have a note", () => {
  render(<Site />);
  pick(INCIDENTS[0]!);
  click(GUESSES.release);
  click("Skip to the diagnosis");
  const claim = screen.getByText(/v1 p95 latency is 44 ms/).closest("section")!;
  expect(claim.textContent).toContain("44 ms is wrong");
  expect(within(claim).getByText("40 ms")).toBeTruthy(); // what was really measured
  expect(screen.getByText(/It ruled out: .*an attack/).nextSibling!.textContent).toContain("could not rule one out");
  expect(screen.getByText("In the log of v1: 0 such lines.")).toBeTruthy();
});

test.each(named)("%s: what my code did is not called work of the agent", (_, incident) => {
  render(<Site />);
  pick(incident);
  click(GUESSES.redis);
  click("Skip to the diagnosis");
  const shown = [...document.querySelectorAll(".steps > li p:first-child")].map((p) => (p.textContent!.startsWith("My code") ? "code" : "model"));
  expect(shown).toEqual(incident.recording.steps.map((s) => s.by));
});

test("nobody claims that a limit repaired the rush", () => {
  render(<Site />);
  pick(INCIDENTS[2]!);
  click(GUESSES.rush);
  click("Skip to the diagnosis");
  click("Approve");
  expect(screen.getByRole("region", { name: "What happened" }).textContent).toContain("Nobody set a limit in this run");
});

// ---------- the recorded files ----------

test.each(named)("%s: the recording is complete", (_, incident) => {
  const { recording } = incident;
  const ids = measured(incident).map((e) => e.id);
  for (const { id } of recording.diagnosis.evidence) expect(ids).toContain(id);
  for (const { evidence_id } of recording.diagnosis.ruled_out) expect(ids).toContain(evidence_id);
  expect(recording.steps.at(-1)!.what).toBe("diagnosed");
  const seconds = recording.steps.map((s) => s.after_seconds);
  expect(seconds).toEqual([...seconds].sort((a, b) => a - b));
  // The numbers in the table after the fix are the ones in the agent's own sentence
  for (const [version, { p95_ms }] of Object.entries(recording.after.versions))
    expect(recording.after.text).toContain(`${version} has p95 ${p95_ms} ms`);
  if (!recording.after.versions.v2) expect(recording.after.text).toContain("v2 gets no traffic");
});

test.each(named)("%s: each number in a claim was measured, or has a note", (_, incident) => {
  const plain = (text: string) => text.replace(/[,\u202f\u00a0]/g, "");
  const { recording, claimNotes } = incident;
  recording.diagnosis.evidence.forEach(({ id, claim }, i) => {
    const found = plain(JSON.stringify(measured(incident).find((e) => e.id === id)));
    const all = (plain(claim).replace(/\bv\d|p95/g, "").match(/\d+(\.\d+)?/g) ?? []).map(Number);
    const numbers = (found.match(/\d+(\.\d+)?/g) ?? []).map(Number);
    // "around 7000" is a rounded 7128 and 6842
    const unknown = all.filter((n) => !numbers.includes(n) && !(claim.includes("around") && numbers.some((m) => Math.abs(m - n) / n < 0.03)));
    expect(unknown, claimNotes?.[i] ?? claim).toEqual([]);
  });
});
