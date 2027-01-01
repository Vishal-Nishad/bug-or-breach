// @vitest-environment node
// What visitors really download: nothing private, and no request to anybody.
import { beforeAll, expect, test, vi } from "vitest";
import { build } from "vite";

let html = "", rest = "";
beforeAll(async () => {
  vi.stubEnv("NODE_ENV", "production"); // like `npm run build`. With "test", Vite makes a build for developers, with file paths
  const made = await build({ configFile: "vite.site.config.ts", logLevel: "error", build: { write: false } });
  if (!("output" in made)) throw new Error("one build is expected");
  for (const file of made.output) {
    const text = file.type === "chunk" ? file.code : String(file.source);
    if (file.fileName.endsWith(".html")) html = text;
    else rest += text;
  }
}, 60_000);

test("nothing private is in it", () => {
  expect(rest).toContain("redis-cache:6379"); // the recordings are really in it
  const all = html + rest;
  expect(all.match(/[\w.+-]+@[\w-]+\.[a-z]{2,}/gi)).toBeNull(); // an email
  expect(all.match(/\b\d{1,3}(\.\d{1,3}){3}\b/g)).toBeNull(); // an address in a network
  expect(all).not.toMatch(/gsk_|bearer |api[_-]?key|csrf|localhost|dev_only/i);
  expect(all.match(/\b[a-z]:[\\/]{1,2}(?!\/)\w+|\/(home|users)\/\w+/gi)).toBeNull(); // a path on my laptop
});

test("it needs no server: no request, no login, and only its own files", () => {
  expect(rest).not.toMatch(/\bfetch\(|XMLHttpRequest|WebSocket\(|EventSource|sendBeacon|localStorage|\/v1\//);
  expect(html).toContain("default-src 'none'");
  const files = [...html.matchAll(/(?:src|href)="([^"]+)"/g)].map((m) => m[1]!);
  expect(files.length).toBeGreaterThan(2);
  for (const file of files) expect(file).toMatch(/^(\.\/assets\/|data:,$)/); // it also works in a folder, as on GitHub Pages
});
