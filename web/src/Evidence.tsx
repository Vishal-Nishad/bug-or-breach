import type { ReactNode } from "react";
import type { ToolResult } from "./api";

// The same limits as the simple rule of the controller and the agent's evidence check
const MAX_ERROR_PERCENT = 5;
const MAX_P95_MS = 500;

type Row = Record<string, unknown>;
const row = (x: unknown): Row | null => (typeof x === "object" && x !== null && !Array.isArray(x) ? (x as Row) : null);
const text = (x: unknown): string => (x === null || x === undefined ? "not measured" : String(x));

/** What the tool really answered, so a person can compare it with the claim. A model can write a false sentence. */
export function Evidence({ item }: { item: ToolResult }) {
  return (
    <figure className="evidence">
      <figcaption>
        Measured by <code>{item.tool}</code>
      </figcaption>
      {versions(item) ?? metric(item) ?? dependencies(item) ?? changes(item) ?? logs(item) ?? (
        <pre>{JSON.stringify(item.result, null, 2)}</pre>
      )}
    </figure>
  );
}

const cell = (value: unknown, unit: string, limit: number) => (
  <td className={typeof value === "number" && value > limit ? "bad" : ""}>
    {value === null || value === undefined ? "not measured" : `${Number(value).toLocaleString("en")}${unit}`}
  </td>
);

function versions({ tool, result }: ToolResult): ReactNode {
  const found = tool === "compare_versions" ? row(row(result)?.versions) : null;
  const v1 = row(row(found?.v1)?.now);
  const v2 = row(row(found?.v2)?.now);
  if (!v1 || !v2) return null;
  const lines: [string, string, string, number][] = [
    ["Requests", "requests", "", Infinity],
    ["Server errors", "server_error_percent", "%", MAX_ERROR_PERCENT],
    ["Median time", "median_ms", " ms", MAX_P95_MS],
    ["95% are faster than", "p95_ms", " ms", MAX_P95_MS],
  ];
  return (
    <table>
      <thead>
        <tr><th>Last {text(row(result)?.minutes)} minutes</th><th>v1</th><th>v2</th></tr>
      </thead>
      <tbody>
        {lines.map(([label, key, unit, limit]) => (
          <tr key={key}><th>{label}</th>{cell(v1[key], unit, limit)}{cell(v2[key], unit, limit)}</tr>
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
      <thead><tr><th>Dependency</th><th>Answers now</th><th>Answered</th></tr></thead>
      <tbody>
        {Object.entries(found).map(([name, state]) => {
          const now = row(state)?.reachable_now;
          const share = row(state)?.reachable_percent;
          return (
            <tr key={name}>
              <th>{name}</th>
              <td className={now === false ? "bad" : ""}>{now === true ? "yes" : now === false ? "no" : "not measured"}</td>
              <td>{typeof share === "number" ? `${share}% of the time` : "not measured"}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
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
