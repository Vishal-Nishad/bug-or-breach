# MCP server

Read-only tools the agent uses to look at metrics, logs, releases, the network and logins, and to search the runbooks.

**Status:** 9 tools working (Stage 3)

| Tool | Answers |
|---|---|
| `compare_versions` | Is only one version bad, or both? |
| `query_metric` | When did it start? Are there more requests than usual? |
| `search_logs` | What errors are in the logs? |
| `check_dependencies` | Do Postgres, Redis, RabbitMQ and Kafka answer, and how busy are they? |
| `analyze_network` | Do packets get lost between two services? Is a connection refused, broken off or late? Does the encryption fail? |
| `get_security_activity` | Who tries many accounts, who reads far more records than usual, and which server sends data to an unknown address? |
| `get_event_pipeline` | Do emails or events wait somewhere between the booking app, Kafka and the event service? |
| `get_deployments` | What was started, or which traffic change was made, just before? |
| `search_runbooks` | What is known about problems like this? Advice only, never evidence |

Every tool only reads, and limits the size of its answer. If a tool cannot reach its source, it returns an error. It never returns an empty answer, because the agent would read that as "nothing is wrong".

## Where the numbers about attacks come from

| Number | Source |
|---|---|
| Logins that failed, by address and account | The event service, which reads `security.logins` from Kafka |
| Records that an account has read | The log of the booking app. Each request line has the ID of the account and the number of records |
| Data sent to an unknown address | The [network analyzer](../network-analyzer/README.md) |

The tool never sees an email or a real address. A login has only hashes that need a secret key. They are enough to see that 3 addresses tried 260 accounts each, and nobody can read who that was.

It shows the time before next to the time now. "52,095 records" alone says nothing. "52,095, and 1,680 in the same time before" does. If the event service is behind, the tool says so, because then an attack can be missing in the numbers.

## Recorded incidents

An incident can be recorded and investigated again later, with exactly the same evidence. The [evaluation](../evals/README.md) needs this.

- `app/record.py` asks Prometheus, Loki, the controller and the event service everything that a tool could ask at this moment, and saves the answers in one small file. Then it asks 61 questions to the running system and to the file. If one answer is different, it refuses the recording.
- `app/replay.py` gives every recorded incident its own address. Behind it are the same tools with the same code. They cannot tell the difference.

What the *sources* said is saved, not what the tools made of it. So a corrected tool also works with old recordings.

## How the runbook search works

1. A job, `runbooks-index`, splits the [runbooks](../runbooks/README.md) into parts. For each part it saves the words, and a list of numbers that stands for the meaning. It runs once at every start, and works only if a runbook or the model changed.
2. For a question, Postgres makes two lists: one by words (BM25) and one by meaning (pgvector). A part that is high in both wins.
3. The agent gets the best 3 parts with their source.

- The model that makes the numbers is a file of 92 MB inside the image. So the search is free, needs no internet, and no text leaves the machine.
- The index has a small Postgres of its own. The guide for "Postgres is down" must be readable when the Postgres of the app is down.
- The MCP server can only read the index. Only the job may write.

How good it is, and what I compared: [evals/runbook-search](../evals/runbook-search/README.md)
