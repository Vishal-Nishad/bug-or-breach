# Website

The page where a person approves or refuses a proposal. Later also the public browser sandbox (Stage 3).

**Status:** approval page working (Stage 2), at http://127.0.0.1:8098. The login is `APPROVER_NAME` and `APPROVER_PASSWORD` from `.env`.

React and TypeScript, built with Vite and served by Nginx. The page shows the tool's real numbers under each sentence of the agent, because a sentence can be wrong.

```powershell
npm install     # once
npm test
```
