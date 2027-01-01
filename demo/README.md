# Live demo

One page with fixed buttons, in front of the real system. A visitor breaks something, watches the agent, and approves or refuses its proposal.

**Status:** built, and tested on 31 December 2026 in the same container image that a Codespace uses, on a Linux without anything of mine: the setup, the start, and the [smoke test](../scripts/smoke_test.py) with 26 checks. On 1 January, a whole incident worked there too: Redis stopped, the proposal after 7 seconds, approved, repaired, recovered. Not yet tried in a real Codespace.

It is meant for an interview: I start it in a [GitHub Codespace](https://docs.github.com/en/codespaces), and send one link. The visitor needs no account and installs nothing.

```
visitor ──► port 8100, the only public one ──► demo/server.py ──► chaos/break.py       breaks and repairs
                                                      ├─────────► agent                gets the alert, nothing else
                                                      └─────────► approval service     approve or refuse
```

## Show it

1. Once: on GitHub, Settings, Codespaces, add the secret `GROQ_API_KEY` for this repository. Use a key that is only for the demo. In the same settings, change the idle timeout from 30 to 240 minutes, or the demo stops while you talk.
2. On the page of the repository: Code, Codespaces, "Create codespace on main". It downloads and builds everything, about 10 minutes. It needs 4 cores: with 2, the 30 normal users alone were too much, and v1 needed 2 seconds for a page without any fault.
3. In the terminal: `bash demo/start.sh`. The buttons work after 10 minutes, because before that, normal traffic looks like the start of a rush.
4. In the tab "Ports": right click on 8100, Port Visibility, Public. **Only this one.** Copy its address and send it. After a restart of the Codespace, GitHub makes it private again.
5. After the interview: Ctrl+C, and then **delete** the Codespace on https://github.com/codespaces. A free account has [120 core hours a month](https://docs.github.com/en/billing/concepts/product-billing/github-codespaces), so 30 hours with 4 cores. A stopped Codespace costs no hours, but its files still count for the free 15 GB.

Before each demo, start `demo/start.sh` again. It repairs everything first.

On a laptop, with the system running, it is `docker build --target demo --output web/dist-demo web` once, then `python demo/server.py`, and http://127.0.0.1:8100.

## What a stranger can do with the link

| | |
|---|---|
| Press one of 11 buttons | The page sends the name of a fault. The server compares it with a fixed list |
| Approve or refuse the proposal of the agent | Like the approver on the real page. The login stays in the server, and the browser never sees it |
| Start again | Repairs everything, and v2 gets 10% of the traffic again |

Nothing else. No text of a visitor reaches a command, the agent, or a log. One fault at a time, and at most 12 for each start, because the free plan of the AI has a daily limit. Everybody with the link sees the same system.

**Never share the editor or the terminal of a Codespace.** It has a token that can change the repository, and the key of the AI.

## Files

| File | Purpose |
|---|---|
| `server.py` | The buttons, one incident at a time. Only the standard library of Python |
| `start.sh` | Passwords, certificates, images, start |
| `../.devcontainer/devcontainer.json` | The settings of the Codespace |
| `../web/demo/` | The page. It uses the same parts as the approval page |

Tests: `agent\.venv\Scripts\python -m pytest -q demo/tests` and `npm --prefix web test`
