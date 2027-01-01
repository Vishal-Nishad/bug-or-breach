# Website

Three pages from one project, with the same tables:

| Page | For whom | Where |
|---|---|---|
| Approval page, `src/` | The person who approves or refuses a proposal | http://127.0.0.1:8098, with the login `APPROVER_NAME` and `APPROVER_PASSWORD` from `.env` |
| Live demo, `demo/` | A visitor breaks the real system with fixed buttons | [demo/server.py](../demo/README.md) shows it on port 8100 |
| Public page, `site/` | Everybody. Pick one of three recorded incidents, guess the cause, watch the agent, approve the fix | GitHub Pages |

**Status:** the approval page works (Stage 2). The public page and the live demo work (Stage 3). The sandbox, where visitors break their own copy, comes in Stages 4 and 5.

React and TypeScript, built with Vite. All pages show the real numbers of the tools under each sentence of the agent, because a sentence can be wrong.

```powershell
npm install        # once
npm test           # all pages
npm run build      # all pages: dist/, dist-site/ and dist-demo/
npm run site       # look at the built public page
```

## The public page

It is only files. It needs no server, no key and no login, and it sends nothing. A test builds it and fails if it finds a request, an email address, a network address, a secret or a path of my laptop.

The incidents are real runs of the whole system from 25 and 29 December 2026, up to the recovery. The recordings in `evals/` end with the proposal, so they are not used here.

| File | Purpose |
|---|---|
| `site/incidents/*.json` | The recordings. `python scripts/export_incidents.py` takes them out of the agent's database. Never edit them |
| `site/incidents.ts` | The words that I wrote: what was really broken, what a person did, and where the agent was wrong |
| `site/Site.tsx` | The page |

**Publish:** on GitHub, Actions, Website, Run workflow. A push alone never changes the page. Once before the first time: Settings, Pages, Source: GitHub Actions.
