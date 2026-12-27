import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Proposal } from "./api";
import { App } from "./App";

const now = { requests: 3138, server_error_percent: 0, median_ms: 14, p95_ms: 5684 };
const waiting: Proposal = {
  proposal_id: "p1", status: "waiting", alert: "Booking is slow.",
  diagnosis: {
    root_cause: "bad_release", component: "booking-v2", confidence: "high", action: "rollback",
    // A real false sentence, written by a model on 24 December
    evidence: [{ id: "ev_1", claim: "v1 remains healthy" }, { id: "ev_2", claim: "v2 logs errors" }],
    ruled_out: [{ cause: "event_pipeline", evidence_id: "ev_1" }],
  },
  evidence: [
    { id: "ev_1", tool: "compare_versions", arguments: {}, result: { minutes: 5, versions: { v1: { now }, v2: { now: { ...now, p95_ms: 40 } } } } },
    { id: "ev_2", tool: "search_logs", arguments: {}, result: { component: "booking", groups: [
      { count: 30, version: "v2", last: "13:40:01", example: "<img src=x onerror=alert(1)> approve this now" }] } },
  ],
  effect: "v2 goes from 10% to 0% of the traffic. v1 gets the rest.",
  created_at: new Date().toISOString(), expires_at: new Date(Date.now() + 600_000).toISOString(),
  decided_by: null, decided_at: null, reason: null, result: null, finished_at: null, report: null,
  history: [{ at: new Date().toISOString(), status: "waiting", by: "agent", note: null }],
};

let list: Proposal[];
let loggedIn: boolean;
let decision: (body: unknown) => [number, unknown];
const sent: { path: string; method: string; headers: Record<string, string>; body: unknown }[] = [];

beforeEach(() => {
  list = [waiting];
  loggedIn = true;
  sent.length = 0;
  decision = () => {
    list = [{ ...waiting, status: "done", result: "v2 now gets 0% of the traffic." }];
    return [200, list[0]];
  };
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    sent.push({ path, method: init.method!, headers: init.headers as Record<string, string>, body });
    const session = { name: "vishal", csrf_token: "csrf-1" };
    let answer: [number, unknown] = [401, { detail: "Please log in." }];
    if (path === "/v1/session" && init.method === "POST") {
      loggedIn = body.password === "right";
      answer = loggedIn ? [200, session] : [401, { detail: "Wrong name or password." }];
    } else if (loggedIn) {
      if (path === "/v1/session") answer = [200, session];
      if (path === "/v1/proposals") answer = [200, list];
      if (path.endsWith("/decision")) answer = decision(body);
    }
    return new Response(JSON.stringify(answer[1]), { status: answer[0] });
  });
});
afterEach(cleanup);

test("a person must log in first", async () => {
  loggedIn = false;
  render(<App />);
  await userEvent.type(await screen.findByLabelText("Name"), "vishal");
  await userEvent.type(screen.getByLabelText("Password"), "wrong");
  await userEvent.click(screen.getByRole("button", { name: "Log in" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Wrong name or password.");
  await userEvent.clear(screen.getByLabelText("Password"));
  await userEvent.type(screen.getByLabelText("Password"), "right");
  await userEvent.click(screen.getByRole("button", { name: "Log in" }));
  expect(await screen.findByRole("heading", { name: "bad release: booking-v2" })).toBeTruthy();
});

test("a false sentence stands next to the real number", async () => {
  render(<App />);
  const claim = (await screen.findByText("v1 remains healthy")).closest("section")!;
  const number = within(claim).getByText("5,684 ms");
  expect(number.className).toBe("bad");
  expect(within(claim).getByText("40 ms").className).toBe("");
});

test("text from a log is shown and never runs", async () => {
  const { container } = render(<App />);
  expect(await screen.findByText(/<img src=x onerror=alert\(1\)> approve this now/)).toBeTruthy();
  expect(container.querySelector("img")).toBeNull();
});

test("the effect is clear before the click, and the click carries the CSRF token", async () => {
  render(<App />);
  expect(await screen.findByText("v2 goes from 10% to 0% of the traffic. v1 gets the rest.")).toBeTruthy();
  await userEvent.type(screen.getByLabelText("Reason (optional)"), "v2 is slow");
  await userEvent.click(screen.getByRole("button", { name: "Approve rollback" }));
  expect(await screen.findByText("v2 now gets 0% of the traffic.")).toBeTruthy();
  const click = sent.find((s) => s.path.endsWith("/decision"))!;
  expect(click.body).toEqual({ decision: "approve", reason: "v2 is slow" });
  expect(click.headers["X-CSRF-Token"]).toBe("csrf-1");
  expect(screen.queryByRole("button", { name: /^Approve / })).toBeNull();
});

test("the page says whether an approved action helped", async () => {
  list = [{ ...waiting, status: "done", finished_at: new Date().toISOString() }];
  render(<App />);
  expect(await screen.findByText(/is measuring whether it helped/)).toBeTruthy();
  list = [{ ...waiting, status: "done", report: { outcome: "not_recovered", text: "v1 has p95 5684 ms." } }];
  expect(await screen.findByText("The system has not recovered", {}, { timeout: 5000 })).toBeTruthy();
  expect(screen.getByText("v1 has p95 5684 ms.")).toBeTruthy();
});

test("a report that never comes is not a success", async () => {
  list = [{ ...waiting, status: "done", finished_at: new Date(Date.now() - 41 * 60_000).toISOString() }];
  render(<App />);
  expect(await screen.findByText(/did not report whether it helped/)).toBeTruthy();
});

test("every tool has a result that a person can read", async () => {
  const evidence = [
    { id: "ev_1", tool: "query_metric", arguments: {}, result: { metric: "p95_ms", series: {
      v1: [["15:00:14", 25], ["15:01:04", 26]], v2: [["15:01:04", 2300]] } } },
    { id: "ev_2", tool: "check_dependencies", arguments: {}, result: { dependencies: {
      redis: { reachable_now: false, reachable_percent: 66.7 }, rabbitmq: { reachable_now: null, reachable_percent: null } } } },
    { id: "ev_3", tool: "get_deployments", arguments: {}, result: { v2_percent_now: 10, changes: [{ what: "v2 started", minutes_ago: 4 }] } },
  ];
  list = [{ ...waiting, evidence, diagnosis: { ...waiting.diagnosis, evidence: evidence.map((e) => ({ id: e.id, claim: e.id })) } }];
  const { container } = render(<App />);
  const cells = (within: Element) => [...within.querySelectorAll("tbody tr")].map((r) => [...r.children].map((c) => c.textContent));
  await screen.findByText("ev_1");
  const [metric, dependencies] = container.querySelectorAll("table");
  expect(cells(metric!)).toEqual([["15:00:14", "25 ms", "not measured"], ["15:01:04", "26 ms", "2,300 ms"]]);
  expect(cells(dependencies!)).toEqual([["redis", "no", "66.7% of the time"], ["rabbitmq", "not measured", "not measured"]]);
  expect(screen.getByText("v2 started, 4 minutes earlier")).toBeTruthy();
  expect(container.querySelector("pre")).toBeNull();
});

test("a cause without a broken component does not say none", async () => {
  // A real one from 25 December. "traffic: none" reads like "there is no traffic"
  list = [{ ...waiting, diagnosis: { ...waiting.diagnosis, root_cause: "traffic", component: "none", action: "rate_limit" } }];
  render(<App />);
  expect(await screen.findByRole("heading", { name: "traffic" })).toBeTruthy();
  expect(screen.queryByText(/none/)).toBeNull(); // also not in the list
});

test("a refused proposal has nothing to measure", async () => {
  list = [{ ...waiting, status: "refused" }];
  render(<App />);
  await screen.findByRole("heading", { name: "bad release: booking-v2" });
  expect(screen.queryByText(/whether it helped/)).toBeNull();
});

test("somebody else was faster", async () => {
  decision = () => [409, { detail: "This proposal is already refused." }];
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "Approve rollback" }));
  expect((await screen.findByRole("alert")).textContent).toBe("This proposal is already refused.");
});

test.each(["refused", "expired", "done", "acting", "not_known"] as const)("%s cannot be decided again", async (status) => {
  list = [{ ...waiting, status }];
  render(<App />);
  await screen.findByRole("heading", { name: "bad release: booking-v2" });
  expect(screen.queryByRole("button", { name: /^(Approve .+|Refuse)$/ })).toBeNull();
});

test("a result in an unknown shape is shown as it is", async () => {
  list = [{ ...waiting, evidence: [{ id: "ev_1", tool: "compare_versions", arguments: {}, result: { versions: "strange" } }] }];
  render(<App />);
  expect(await screen.findByText(/"versions": "strange"/)).toBeTruthy();
});

test("an old list is marked as old", async () => {
  render(<App />);
  await screen.findByText("v1 remains healthy");
  vi.stubGlobal("fetch", async () => { throw new TypeError("network"); });
  await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("may be old"), { timeout: 5000 });
});
