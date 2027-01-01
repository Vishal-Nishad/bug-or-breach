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

test("the numbers from before are shown too, because a claim can use them", async () => {
  // "955 ms now, 15 before" could not be checked, although the agent saw both
  const now = { requests: 900, server_error_percent: 0, median_ms: 9, p95_ms: 955 };
  const evidence = [{ id: "ev_1", tool: "compare_versions", arguments: {}, result: { minutes: 3, versions: {
    v1: { reachable: true, now, before: { ...now, p95_ms: 15 } }, v2: { reachable: true, now, before: null } } } }];
  list = [{ ...waiting, evidence }];
  const { container } = render(<App />);
  await screen.findByText("v1 remains healthy");
  const row = [...container.querySelectorAll("tbody tr")].find((r) => r.textContent?.startsWith("95%"))!;
  expect([...row.children].map((c) => c.textContent)).toEqual(["95% are faster than", "955 ms before: 15 ms", "955 ms"]);
  expect(container.querySelector("thead")!.textContent).toContain("and the 3 before");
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
      redis: { reachable_now: false, reachable_percent: 66.7 }, rabbitmq: { reachable_now: null, reachable_percent: null },
      postgres: { reachable_now: true, reachable_percent: 100, sessions_waiting_for_a_lock: 14, longest_transaction_seconds: null } } } },
    { id: "ev_3", tool: "get_deployments", arguments: {}, result: { v2_percent_now: 10, changes: [{ what: "v2 started", minutes_ago: 4 }] } },
  ];
  list = [{ ...waiting, evidence, diagnosis: { ...waiting.diagnosis, evidence: evidence.map((e) => ({ id: e.id, claim: e.id })) } }];
  const { container } = render(<App />);
  const cells = (within: Element) => [...within.querySelectorAll("tbody tr")].map((r) => [...r.children].map((c) => c.textContent));
  await screen.findByText("ev_1");
  const [metric, dependencies] = container.querySelectorAll("table");
  expect(cells(metric!)).toEqual([["15:00:14", "25 ms", "not measured"], ["15:01:04", "26 ms", "2,300 ms"]]);
  expect(cells(dependencies!)).toEqual([["redis", "no", "66.7% of the time", ""], ["rabbitmq", "not measured", "not measured", ""],
    ["postgres", "yes", "100% of the time", "sessions waiting for a lock: 14, longest transaction seconds: not measured"]]);
  expect(screen.getByText("v2 started, 4 minutes earlier")).toBeTruthy();
  expect(container.querySelector("pre")).toBeNull();
});

test("a person can read who attacks, which connection is bad, and where events wait", async () => {
  const links = [
    { from: "nginx", to: "booking-v2", sent_again_percent: 4.8, answer_ms: { median: 205 } },
    { from: "booking-v1", to: "redis", sent_again_percent: 0, broken_off: 65, answer_ms: { median: 350 }, own_ms: 0.02 },
    { from: "users", to: "nginx", sent_again_percent: null, answer_ms: { median: null }, encryption: { worked: 0, failed: { certificate_expired: 39 } } },
    { from: "nginx", to: "booking-v1", sent_again_percent: 0, broken_off: 5, failed_in_last_2_minutes: 0, answer_ms: { median: 20 } }];
  const seen = { logins: { now: { tries: 1640, failed: 1330 }, before: { tries: 140, failed: 7 }, now_by_version: { v2: { tries: 14, failed: 13 } }, addresses_with_most_failed_accounts: [
      { address: "ab12", tries: 1520, failed_accounts: 310, opened_accounts: 6 }] },
    records_read: { accounts: [{ account_id: 7, records: 90000, records_usually: 2000 }] },
    sent_to_unknown_addresses: [{ from: "booking-v1", address: "172.18.0.9", name_it_asked_for: "files.example", sent_kb: 9000 }] };
  const way = { answers_now: { kafka: false, "event-service": true }, events: { "bookings.events": { waiting_in_outbox: 210, oldest_waits_seconds: 241, saved: 0, failed: 0 } },
    emails: { waiting_in_outbox: 0, oldest_waits_seconds: 0 } };
  const evidence = [{ id: "ev_1", tool: "analyze_network", arguments: {}, result: { links } },
    { id: "ev_2", tool: "get_security_activity", arguments: {}, result: seen }, { id: "ev_3", tool: "get_event_pipeline", arguments: {}, result: way }];
  list = [{ ...waiting, evidence, diagnosis: { ...waiting.diagnosis, evidence: evidence.map((e) => ({ id: e.id, claim: e.id })) } }];
  const { container } = render(<App />);
  await screen.findByText("ev_1");
  const rows = (table: Element) => [...table.querySelectorAll("tbody tr")].map((r) => [...r.children].map((c) => c.textContent));
  const [network, pipeline] = container.querySelectorAll("table");
  expect(rows(network!)).toEqual([["nginx → booking-v2", "4.8%", "none", "205 ms", ""], ["booking-v1 → redis", "0%", "broken off: 65", "350 ms", "0.02 ms"],
    ["users → nginx", "not measured", "certificate expired: 39", "not measured", ""],
    ["nginx → booking-v1", "0%", "broken off: 5, but none in the last 2 minutes", "20 ms", ""]]); // so it is not red
  expect(rows(pipeline!)).toEqual([["bookings.events", "210", "241 s", "", "0", "0"], ["emails", "0", "0 s", "", "", ""]]);
  expect([...container.querySelectorAll("td.bad")].map((c) => c.textContent)).toEqual(["4.8%", "broken off: 65", "certificate expired: 39", "241 s"]);
  expect([...container.querySelectorAll(".logs li")].map((c) => c.textContent)).toEqual(["1,330 of 1,640 logins failed. Before: 7 of 140", "v2: 13 of 14 logins failed",
    "From the address ab12: 1,520 tries, 310 accounts failed, 6 opened", "Account 7 read 90,000 records. Usually, it reads 2,000 in this time",
    "booking-v1 sent 9,000 KB to the unknown address files.example"]);
  expect(screen.getByText("kafka does not answer.")).toBeTruthy();
  expect(container.querySelector("pre")).toBeNull();
});

test("every number of the comparison is in the table, also the client errors", async () => {
  // A real one from 1 January. The claim was about client errors, and the page said "compare the sentence with the numbers under it"
  const part = (client_error_percent: number) => ({ requests: 5550, server_error_percent: 0, client_error_percent, median_ms: 15, p95_ms: 57 });
  const evidence = [{ id: "ev_1", tool: "compare_versions", arguments: {}, result: { minutes: 5, versions: {
    v1: { reachable: true, now: part(23.3), before: part(2.5) }, v2: { reachable: true, now: part(22), before: part(1.9) } } } }];
  list = [{ ...waiting, evidence, diagnosis: { ...waiting.diagnosis, evidence: [{ id: "ev_1", claim: "client errors rose" }] } }];
  render(<App />);
  const line = (await screen.findByText("Client errors")).closest("tr")!;
  expect([...line.children].map((c) => c.textContent)).toEqual(["Client errors", "23.3% before: 2.5%", "22% before: 1.9%"]);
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
