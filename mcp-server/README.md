# MCP server

Read-only tools the agent uses to look at metrics, logs, releases, the network and logins, and to search the runbooks.

**Status:** 6 tools working

| Tool | Answers |
|---|---|
| `compare_versions` | Is only one version bad, or both? |
| `query_metric` | When did it start? Are there more requests than usual? |
| `search_logs` | What errors are in the logs? |
| `check_dependencies` | Do Postgres, Redis and RabbitMQ answer, and how busy are they? |
| `get_deployments` | What was started, or which traffic change was made, just before? |
| `search_runbooks` | What is known about problems like this? Advice only, never evidence |

## How the runbook search works

1. A job, `runbooks-index`, splits the [runbooks](../runbooks/README.md) into parts. For each part it saves the words, and a list of numbers that stands for the meaning. It runs once at every start, and works only if a runbook or the model changed.
2. For a question, Postgres makes two lists: one by words (BM25) and one by meaning (pgvector). A part that is high in both wins.
3. The agent gets the best 3 parts with their source.

- The model that makes the numbers is a file of 92 MB inside the image. So the search is free, needs no internet, and no text leaves the machine.
- The index has a small Postgres of its own. The guide for "Postgres is down" must be readable when the Postgres of the app is down.
- The MCP server can only read the index. Only the job may write.

How good it is, and what I compared: [evals/runbook-search](../evals/runbook-search/README.md)
