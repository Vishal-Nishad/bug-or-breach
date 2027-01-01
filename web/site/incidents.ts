// The three incidents of the public page. The files in incidents/ come from scripts/export_incidents.py and are never edited.
// Everything else here is written by hand: what was really broken, what a person did, and where the agent was wrong.
import type { ToolResult } from "../src/api";
import redisDown from "./incidents/redis-down.json";
import rush from "./incidents/rush.json";
import wrongRedisAddress from "./incidents/wrong-redis-address.json";

export type Step = { after_seconds: number } & (
  | { what: "measured"; by: "model" | "code"; evidence: ToolResult }
  | { what: "read"; by: "code"; because_of: string; guides: string[] }
  | { what: "diagnosed"; by: "model" }
);

export type Recording = {
  id: string;
  alert: string;
  model: string;
  opened_at: string;
  steps: Step[];
  diagnosis: {
    root_cause: string;
    component: string;
    confidence: string;
    action: string;
    evidence: { id: string; claim: string }[];
    ruled_out: { cause: string; evidence_id: string }[];
  };
  effect: string;
  decided_at: string;
  result: string | null;
  after: { at: string; text: string; versions: Record<string, { p95_ms: number; server_error_percent: number }> };
};

export const GUESSES = {
  release: "The new version, v2",
  redis: "Redis, the cache",
  postgres: "Postgres, the database",
  rush: "Far more users than usual",
};
export type Guess = keyof typeof GUESSES;

export type Incident = {
  recording: Recording;
  title: string; // only what a user or a chart shows, never the cause
  answer: Guess;
  broken: string;
  repair: string;
  claimNotes?: Record<number, string>; // number of the claim: what is wrong with it
  ruledOutNote?: string;
};

export const INCIDENTS: Incident[] = [
  {
    recording: wrongRedisAddress as unknown as Recording,
    title: "Only the new version is slow",
    answer: "release",
    broken:
      "I had started v2 with a wrong address for Redis. So its log was full of errors about Redis, but Redis was fine. Repairing Redis would not have helped.",
    repair: "The controller of my system moved the traffic.",
    claimNotes: { 0: "44 ms is wrong. That was v1 in the 5 minutes before. Now it was 40 ms. My check accepts both, because both were measured." },
    ruledOutNote: "Ignore the word “attack”. The agent had no tool that can show an attack, so it could not rule one out.",
  },
  {
    recording: redisDown as unknown as Recording,
    title: "Both versions are slow",
    answer: "redis",
    broken:
      "I had stopped Redis. The app works without it, but it waits some seconds for Redis before it asks Postgres. Taking v2 out of the traffic would not have helped, because v1 had the same problem.",
    repair: "I started Redis again.",
  },
  {
    recording: rush as unknown as Recording,
    title: "Only the stable version is slow",
    answer: "rush",
    broken:
      "Nothing was broken. I had sent 450 more users. v1 gets 90% of all requests, so only v1 became slow. The logs had no error.",
    repair:
      "Nobody set a limit in this run. My test ended the rush. So you see that the app is fine again after a rush, but not that a limit helps.",
  },
];
