# How good is the runbook search?

The agent searches 10 guides, split into 50 parts, and reads the best 3. This measures the search alone, without the agent. If the right part is not found, no prompt can repair that.

## Result, 25 December 2026

39 questions that nobody used while the search was built:

| Search by | Right part first | Right part in the first 3 | Right runbook in the first 3 |
|---|---|---|---|
| words only | 17 of 39 | 27 of 39 | 33 of 39 |
| meaning only | 21 of 39 | 29 of 39 | **39 of 39** |
| **both (in use)** | **23 of 39** | **32 of 39** | 37 of 39 |

Of the 10 questions that are written like the agent's own, all 10 found the right part. Most misses are vague messages of a support person, such as "the site sometimes shows old data": 6 of 10. One search takes about 50 ms on a laptop.

With so few questions, a difference of two or three proves nothing.

Later on the same day I changed some guides, and not because of these questions. I repaired the booking app, so it behaves differently in a rush and with a lock. And one guide got a missing error text, which I found with the error texts below. With the guides of today the same questions give 33 and 36 of 39.

## The same with real error texts

When the agent finds an error in the logs, its code searches the guides with the text of that error. So I also measured this, with every different error that the booking app logged while I broke the system: 33 lines, and I know the cause of each.

| Search by | Right part first | Right part in the first 3 | Right runbook in the first 3 |
|---|---|---|---|
| words only | 30 of 33 | 30 of 33 | 32 of 33 |
| meaning only | 13 of 33 | 28 of 33 | 30 of 33 |
| **both (in use)** | 26 of 33 | **33 of 33** | 33 of 33 |

I wrote the guides after the same faults. So this shows that the search works with an error text, but it is not an independent test.

Four of the lines, with `QueuePool limit`, came from a rush. Since I repaired the app, a rush no longer causes them, but a lock in Postgres does. So their right part is now in the guide for locks.

## The questions

| File | Written by | Used for |
|---|---|---|
| [questions.yaml](questions.yaml) | Me. I also wrote the guides | Every decision below |
| [final-questions.yaml](final-questions.yaml) | `gpt-oss-120b`. It saw only the titles of the guides | The first result above. Searched only after everything was decided |
| [log-errors.yaml](log-errors.yaml) | The booking app, in its logs | The search with an error text |

On my own questions the search found 44 of 47. On the others it found 32 of 39. So a score on questions that were used for tuning looks better than it is.

One of my own questions described how the app locked up in a rush. That no longer happens, so I replaced it. With the guides of today my questions give 42 of 47.

I chose the right parts for each question by reading the guides, before the first search.

## What I compared

All with my own 47 questions, right part in the first 3. The model that turns text into numbers runs on the processor, inside the container.

| Model | Meaning only | With words |
|---|---|---|
| **mdbr-leaf-ir (in use)** | 38 | **44** |
| arctic-embed-s | 36 | 42 |
| arctic-embed-s, 8 bit | 34 | 41 |
| bge-small-en-v1.5 | 34 | 41 |
| granite-embedding-small | 34 | 39 |
| all-MiniLM-L6-v2 | 32 | 39 |
| arctic-embed-xs | 34 | 36 |

Words only: 36 with BM25, which knows that a rare word says more than a common one. 31 with `ts_rank_cd`, the ranking that Postgres already has.

## Tested and not used

- **A second model that sorts the results again (reranker).** The best of three put the right part first 33 times instead of 27, but in the first 3 it was 44 as before. The agent reads all 3, so it would only cost 0.6 to 1.6 seconds for each search.
- **A limit that says "no guide is about this".** The best part is up to 0.51 similar for a question that no guide answers, and only 0.32 for one that has an answer. No limit can tell them apart. So the tool says honestly that the nearest parts may not fit.
- **Other weights, and titles or text left out.** All differences were smaller than the noise.

What helped most was better words in the guides. People say "the cache" and not "Redis". Four changed sentences moved the result from 36 to 39 of the 42 questions that I had then. I added 5 questions after that.

## Run it

From the root of the project, with the MCP server running:

```powershell
docker compose exec mcp-server python -m app.measure_search /questions/final-questions.yaml --misses
```
