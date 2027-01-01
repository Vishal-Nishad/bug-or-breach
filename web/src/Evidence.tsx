import type { ReactNode } from "react";
import type { ToolResult } from "./api";

// The same limits as the simple rule of the controller and the agent's evidence check
const MAX_ERROR_PERCENT = 5;
const MAX_P95_MS = 500;

type Row = Record<string, unknown>;
const row = (x: unknown): Row | null => (typeof x === "object" && x !== null && !Array.isArray(x) ? (x as Row) : null);
const text = (x: unknown): string => (x === null || x === undefined ? "not measured" : String(x));
const words = (name: string): string => name.replaceAll("_", " ");

/** What the tool really answered, so a person can compare it with the claim. A model can write a false sentence. */
export function Evidence({ item }: { item: ToolResult }) {
  return (
    <figure className="evidence">
      <figcaption>
        Measured by <code>{item.tool}</code>
      </figcaption>
      {versions(item) ?? metric(item) ?? dependencies(item) ?? changes(item) ?? logs(item) ?? network(item) ?? activity(item) ?? pipeline(item) ?? (
        <pre>{JSON.stringify(item.result, null, 2)}</pre>
      )}
    </figure>
  );
}

const amount = (value: unknown, unit: string): string =>
  value === null || value === undefined ? "not measured" : `${Number(value).toLocaleString("en")}${unit}`;

const cell = (value: unknown, unit: string, limit: number, before: Row | null = null, key = "") => (
  <td className={typeof value === "number" && value > limit ? "bad" : ""}>
    {amount(value, unit)}
    {before && <small> before: {amount(before[key], unit)}</small>}
  </td>
);

function versions({ tool, result }: ToolResult): ReactNode {
  const found = tool === "compare_versions" ? row(row(result)?.versions) : null;
  const v1 = row(row(found?.v1)?.now);
  const v2 = row(row(found?.v2)?.now);
  if (!v1 || !v2) return null;
  // The same number of minutes directly before. The agent sees both, so a claim can be about both
  const before1 = row(row(found?.v1)?.before);
  const before2 = row(row(found?.v2)?.before);
  const minutes = text(row(result)?.minutes);
  const lines: [string, string, string, number][] = [
    ["Requests", "requests", "", Infinity],
    ["Server errors", "server_error_percent", "%", MAX_ERROR_PERCENT],
    ["Client errors", "client_error_percent", "%", Infinity], // such as a wrong password, or a room that is taken
    ["Median time", "median_ms", " ms", MAX_P95_MS],
    ["95% are faster than", "p95_ms", " ms", MAX_P95_MS],
  ];
  return (
    <table>
      <thead>
        <tr>
          <th>Last {minutes} minutes{(before1 || before2) && `, and the ${minutes} before`}</th><th>v1</th><th>v2</th>
        </tr>
      </thead>
      <tbody>
        {lines.map(([label, key, unit, limit]) => (
          <tr key={key}>
            <th>{label}</th>
            {cell(v1[key], unit, limit, before1, key)}
            {cell(v2[key], unit, limit, before2, key)}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const METRICS: Record<string, [string, string, number]> = {
  p95_ms: ["95% are faster than", " ms", MAX_P95_MS],
  server_error_percent: ["Server errors", "%", MAX_ERROR_PERCENT],
  requests_per_second: ["Requests per second", "", Infinity],
};

function metric({ tool, result }: ToolResult): ReactNode {
  const series = tool === "query_metric" ? row(row(result)?.series) : null;
  const known = METRICS[text(row(result)?.metric)];
  if (!series || !known) return null;
  const [label, unit, limit] = known;
  const values = new Map<string, Row>(); // time: { v1, v2 }
  for (const version of ["v1", "v2"]) {
    const points = series[version];
    if (!Array.isArray(points)) return null;
    for (const point of points) {
      if (!Array.isArray(point)) return null;
      values.set(text(point[0]), { ...values.get(text(point[0])), [version]: point[1] });
    }
  }
  return (
    <table>
      <thead><tr><th>{label} (UTC)</th><th>v1</th><th>v2</th></tr></thead>
      <tbody>
        {[...values].map(([time, at]) => (
          <tr key={time}><th>{time}</th>{cell(at.v1, unit, limit)}{cell(at.v2, unit, limit)}</tr>
        ))}
      </tbody>
    </table>
  );
}

function changes({ tool, result }: ToolResult): ReactNode {
  const found = tool === "get_deployments" ? row(result)?.changes : null;
  if (!Array.isArray(found)) return null;
  return (
    <ul className="logs">
      <li>v2 had {text(row(result)?.v2_percent_now)}% of the traffic.</li>
      {found.map(row).map((change, i) => (
        <li key={i}>{text(change?.what)}, {text(change?.minutes_ago)} minutes earlier</li>
      ))}
    </ul>
  );
}

function dependencies({ tool, result }: ToolResult): ReactNode {
  const found = tool === "check_dependencies" ? row(row(result)?.dependencies) : null;
  if (!found) return null;
  return (
    <table>
      <thead><tr><th>Dependency</th><th>Answers now</th><th>Answered</th><th>Details</th></tr></thead>
      <tbody>
        {Object.entries(found).map(([name, state]) => {
          const { reachable_now: now, reachable_percent: share, ...details } = row(state) ?? {};
          return (
            <tr key={name}>
              <th>{name}</th>
              <td className={now === false ? "bad" : ""}>{now === true ? "yes" : now === false ? "no" : "not measured"}</td>
              <td>{typeof share === "number" ? `${share}% of the time` : "not measured"}</td>
              <td>{Object.entries(details).map(([what, value]) => `${words(what)}: ${text(value)}`).join(", ")}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

const rows = (x: unknown): Row[] => (Array.isArray(x) ? x.map(row).filter((r) => r !== null) : []);

function network({ tool, result }: ToolResult): ReactNode {
  const links = tool === "analyze_network" ? row(result)?.links : null;
  if (!Array.isArray(links)) return null;
  const failed = (link: Row): string =>
    [
      ...["refused", "no_answer", "broken_off", "waiting"].map((why) => [why, link[why]]),
      ...Object.entries(row(row(link.encryption)?.failed) ?? {}),
    ].filter(([, count]) => count).map(([why, count]) => `${words(text(why))}: ${amount(count, "")}`).join(", ");
  const over = (link: Row) => link.failed_in_last_2_minutes === 0; // such as the old connections of a version that was started again
  return (
    <table>
      <thead><tr><th>Connection</th><th>Packets sent again</th><th>Failed</th><th>Usual answer</th><th>The program itself</th></tr></thead>
      <tbody>
        {rows(links).map((link, i) => (
          <tr key={i}>
            <th>{text(link.from)} → {text(link.to)}</th>
            {cell(link.sent_again_percent, "%", 0.99)}
            <td className={failed(link) && !over(link) ? "bad" : ""}>
              {failed(link) ? failed(link) + (over(link) ? ", but none in the last 2 minutes" : "") : "none"}
            </td>
            <td>{amount(row(link.answer_ms)?.median, " ms")}</td>
            <td>{"own_ms" in link ? amount(link.own_ms, " ms") : ""}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function activity({ tool, result }: ToolResult): ReactNode {
  const logins = tool === "get_security_activity" ? row(row(result)?.logins) : null;
  if (!logins) return null;
  const failed = (period: unknown) => `${amount(row(period)?.failed, "")} of ${amount(row(period)?.tries, "")}`;
  return (
    <ul className="logs">
      <li>{failed(logins.now)} logins failed. Before: {failed(logins.before)}</li>
      {Object.entries(row(logins.now_by_version) ?? {}).map(([version, now]) => (
        <li key={version}>{version}: {failed(now)} logins failed</li>
      ))}
      {rows(logins.addresses_with_most_failed_accounts).map((from) => (
        <li key={text(from.address)}>
          From the address <code className="inline">{text(from.address)}</code>: {amount(from.tries, "")} tries,{" "}
          {amount(from.failed_accounts, "")} accounts failed, {amount(from.opened_accounts, "")} opened
        </li>
      ))}
      {rows(row(row(result)?.records_read)?.accounts).map((account) => (
        <li key={text(account.account_id)}>
          Account {text(account.account_id)} read {amount(account.records, "")} records. Usually, it reads{" "}
          {amount(account.records_usually, "")} in this time
        </li>
      ))}
      {rows(row(result)?.sent_to_unknown_addresses).map((sent, i) => (
        <li key={i}>
          <b>{text(sent.from)}</b> sent {amount(sent.sent_kb, " KB")} to the unknown address{" "}
          <code className="inline">{text(sent.name_it_asked_for ?? sent.address)}</code>
        </li>
      ))}
    </ul>
  );
}

function pipeline({ tool, result }: ToolResult): ReactNode {
  const events = tool === "get_event_pipeline" ? row(row(result)?.events) : null;
  if (!events) return null;
  const stopped = Object.entries(row(row(result)?.answers_now) ?? {}).filter(([, answers]) => answers !== true);
  return (
    <>
      <table>
        <thead><tr><th>Messages</th><th>Wait to be sent</th><th>The oldest waits</th><th>In Kafka, not read</th><th>Saved</th><th>Wrong format</th></tr></thead>
        <tbody>
          {Object.entries({ ...events, emails: row(result)?.emails }).map(([kind, numbers]) => {
            const n = row(numbers) ?? {};
            const has = (key: string, unit = "", limit = Infinity) => (key in n ? cell(n[key], unit, limit) : <td></td>);
            return (
              <tr key={kind}>
                <th>{kind}</th>
                {has("waiting_in_outbox")}{has("oldest_waits_seconds", " s", 59)}{has("not_read_yet", "", 19)}{has("saved")}{has("failed", "", 0)}
              </tr>
            );
          })}
        </tbody>
      </table>
      {stopped.map(([part, answers]) => <p key={part}>{part} {answers === false ? "does not answer" : "was not measured"}.</p>)}
    </>
  );
}

function logs({ tool, result }: ToolResult): ReactNode {
  const groups = tool === "search_logs" ? row(result)?.groups : null;
  if (!Array.isArray(groups)) return null;
  if (groups.length === 0) return <p className="quiet">No matching log lines.</p>;
  return (
    <ul className="logs">
      {groups.slice(0, 5).map(row).map((group, i) => (
        <li key={i}>
          <b>{text(group?.count)}×</b> {text(group?.version ?? row(result)?.component)}, last at {text(group?.last)}
          {/* Log text is untrusted. React shows it as text and never runs it */}
          <code>{text(group?.example)}</code>
        </li>
      ))}
    </ul>
  );
}
