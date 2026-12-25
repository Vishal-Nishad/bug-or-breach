// The API of the approval service. The format is contracts/approval.openapi.yaml.

export type Status =
  | "waiting" | "refused" | "expired" | "by_hand" | "acting" | "done" | "failed" | "outdated" | "not_known";

export type ToolResult = { id: string; tool: string; arguments: Record<string, unknown>; result: unknown };

export type Proposal = {
  proposal_id: string;
  status: Status;
  alert: string;
  diagnosis: {
    root_cause: string;
    component: string;
    confidence: string;
    action: string;
    evidence: { id: string; claim: string }[];
    ruled_out: { cause: string; evidence_id: string }[];
  };
  evidence: ToolResult[];
  effect: string;
  created_at: string;
  expires_at: string;
  decided_by: string | null;
  decided_at: string | null;
  reason: string | null;
  result: string | null;
  finished_at: string | null;
  report: { outcome: "recovered" | "not_recovered" | "not_measured"; text: string } | null;
  history: { at: string; status: Status; by: string; note: string | null }[];
};

export type Session = { name: string; csrf_token: string };

export class ApiError extends Error {
  constructor(readonly code: number, message: string) {
    super(message);
  }
}

async function call<T>(method: string, path: string, body?: unknown, csrf?: string): Promise<T> {
  let reply: Response;
  try {
    reply = await fetch(`/v1${path}`, {
      method,
      headers: {
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
        ...(csrf === undefined ? {} : { "X-CSRF-Token": csrf }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "The approval service cannot be reached.");
  }
  if (reply.status === 204) return undefined as T;
  const data = await reply.json().catch(() => null);
  if (!reply.ok) {
    const detail = data?.detail;
    throw new ApiError(reply.status, typeof detail === "string" ? detail : `Something went wrong (HTTP ${reply.status}).`);
  }
  return data as T;
}

export const api = {
  session: () => call<Session>("GET", "/session"),
  logIn: (name: string, password: string) => call<Session>("POST", "/session", { name, password }),
  logOut: (csrf: string) => call<void>("DELETE", "/session", undefined, csrf),
  proposals: () => call<Proposal[]>("GET", "/proposals"),
  decide: (id: string, decision: "approve" | "refuse", reason: string, csrf: string) =>
    call<Proposal>("POST", `/proposals/${id}/decision`, { decision, reason: reason.trim() || null }, csrf),
};
