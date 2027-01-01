import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Proposal } from "../src/api";
import { Demo, type State } from "./Demo";

const at = "2027-01-12T10:00:00Z";
const proposal: Proposal = {
  proposal_id: "p1", status: "waiting", alert: "Users say that booking has problems.",
  diagnosis: {
    root_cause: "dependency", component: "redis", confidence: "high", action: "fix_dependency",
    evidence: [{ id: "ev_1", claim: "Redis does not answer" }], ruled_out: [],
  },
  evidence: [{ id: "ev_1", tool: "check_dependencies", arguments: {}, result: { dependencies: { redis: { reachable_now: false } } } }],
  effect: "A person repairs redis.", created_at: at, expires_at: "2027-01-12T10:10:00Z", decided_by: null, decided_at: null,
  reason: null, result: null, finished_at: null, report: null, history: [{ at, status: "waiting", by: "agent", note: null }],
};
const ready: State = {
  step: "ready", since: 0, until: null, now: Date.parse(at) / 1000, fault: null, broken: null, steps: [], proposal: null, report: null,
  problem: null, runs_left: 12, alert: "Users say that booking has problems.",
  faults: [{ id: "slow-v2", group: "Bug", label: "Release a slow v2" }, { id: "redis-down", group: "Dependency", label: "Stop Redis" }],
};

let state: State;
let refusal: string | undefined;
const sent: { path: string; headers: Record<string, string>; body: unknown }[] = [];
beforeEach(() => {
  state = ready;
  refusal = undefined;
  sent.length = 0;
  vi.stubGlobal("fetch", async (path: string, init?: RequestInit) => {
    if (path === "/api/state") return new Response(JSON.stringify(state));
    if (path === "/api/numbers") return new Response(JSON.stringify({ v1: { requests_per_second: 12.5, p95_ms: 44, error_percent: 0 }, v2: { p95_ms: 2100 } }));
    sent.push({ path, headers: init!.headers as Record<string, string>, body: JSON.parse(String(init!.body)) });
    return refusal ? new Response(JSON.stringify({ detail: refusal }), { status: 409 }) : new Response("{}", { status: 202 });
  });
});
afterEach(cleanup);

test("a button breaks one thing, and nobody can type anything", async () => {
  render(<Demo />);
  const bugs = await screen.findByRole("region", { name: "Bug" });
  await userEvent.click(within(bugs).getByRole("button", { name: "Release a slow v2" }));
  expect(sent).toEqual([{ path: "/api/break", headers: { "Content-Type": "application/json", "X-Demo": "1" }, body: { fault: "slow-v2" } }]);
  expect(screen.queryByRole("textbox")).toBeNull();
});

test("the numbers show what is bad, and a missing one is not zero", async () => {
  render(<Demo />);
  const v2 = (await screen.findByText("2,100 ms")).closest("tr")!;
  expect(within(v2).getByText("2,100 ms").className).toBe("bad");
  expect(within(v2).getAllByText("-")).toHaveLength(2);
});

test("the visitor sees the evidence and decides, without a text field", async () => {
  state = { ...ready, step: "deciding", fault: "redis-down", broken: "Redis is stopped.", steps: ["compare_versions ok"], proposal };
  render(<Demo />);
  expect(await screen.findByText("Redis does not answer")).toBeTruthy();
  expect(screen.getByText("Redis is stopped.")).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "Stop Redis" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Approve fix dependency" }));
  expect(sent.map((s) => [s.path, s.body])).toEqual([["/api/decision", { decision: "approve" }]]);
});

test("the time until the next step is shown, and a refused click says why", async () => {
  state = { ...ready, step: "calming", until: ready.now + 125 };
  render(<Demo />);
  expect(await screen.findByText(/You can break it in 2:05/)).toBeTruthy();
  cleanup();
  state = ready;
  refusal = "Something else is happening at the moment.";
  render(<Demo />);
  await userEvent.click(await screen.findByRole("button", { name: "Stop Redis" }));
  expect(await screen.findByText(refusal)).toBeTruthy();
});

test("when the plan of the AI is used up, the buttons say so", async () => {
  state = { ...ready, runs_left: 0 };
  render(<Demo />);
  expect((await screen.findByRole("button", { name: "Stop Redis" })).hasAttribute("disabled")).toBe(true);
  expect(screen.getByText(/used up/)).toBeTruthy();
});

test("after the end, everything can start again", async () => {
  state = { ...ready, step: "finished", fault: "slow-v2", broken: "v2 has a slow query.", report: "Cause: no fault." };
  render(<Demo />);
  expect(await screen.findByText("Cause: no fault.")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Repair everything and start again" }));
  expect(sent[0]!.path).toBe("/api/again");
});
