# Network analyzer

Reads the packets between the services, and turns them into numbers that tell a bad network from slow code. The agent asks for them with the tool `analyze_network`.

**Status:** working (Stage 3)

```
nginx ──┐ capture (tcpdump)
v1    ──┼───► pipes, never a file ──► analyzer ──► Prometheus ──► analyze_network
v2    ──┘
```

## Why

When 5% of the packets of v2 get lost, v2 gets slow, and its own numbers look exactly like those of a bad release. Both rows below are real measurements from this system:

| | Time that 95% of the requests stay under | Packets sent again |
|---|---|---|
| v1 | 44 ms | 0% |
| v2, with a good release on a bad network | 588 ms | 4 to 5% on its connections to Nginx and Postgres |

A rollback would hide this problem and not repair it.

## What it measures, for every connection between two services

| Number | What it tells |
|---|---|
| Packets sent again | They got lost on the way. Inside one computer this is usually 0 |
| Time to open a connection | Only the network. The operating system answers, and the program there does not even notice |
| Time from a question to the first byte of the answer | The network and the program together |
| Refused, no answer, broken off | A wrong port, nobody there, or a connection that was cut |
| How the encryption ended | For example `certificate_expired`, as the client said it |
| Bytes to an address that is not one of our services | Data that leaves the system. For encrypted connections also the name that was asked for |

It never keeps a packet, and it never looks at what is inside a request or an answer. From the start of an encrypted connection it reads only the name of the server and how the greeting ended.

## Rights

- Each capture shares the network of one container and has one right, `NET_RAW`: it may listen. It cannot change the network, and has no access to Docker.
- The analyzer has no rights at all. It reads a pipe and answers Prometheus.
- The captures notice when their container is gone, and stop. Without that, a dead network looks like a peaceful one. The tool then says that packets were not captured.

## Is it right?

The check opens 120 real connections, loses 4% of the packets on purpose, and compares every packet with [tshark](https://www.wireshark.org/docs/man-pages/tshark.html), the program behind Wireshark:

```powershell
docker compose run --rm --build network-analyzer-check                          # about 30 seconds
docker compose run --rm network-analyzer-check python -m pytest -q              # the tests
docker compose up -d --build network-analyzer                                   # captures and analyzer
```

## Files

| File | Purpose |
|---|---|
| `capture/capture.sh` | tcpdump for one container. Also writes down which address belongs to which service |
| `app/packets.py` | Reads the format of tcpdump |
| `app/connections.py` | Follows each connection: lost, late, refused, broken off |
| `app/tls.py` | The start of an encrypted connection. A modern greeting does not fit into one packet, so it puts the packets together first |
| `app/report.py` | Names instead of addresses, and the numbers for Prometheus |

## Limits

- Only IPv4 and TCP.
- A packet that got lost before the capture, and that nothing came after, only looks like a slow answer.
- In an encrypted connection nobody outside can see where an answer starts. So there is no answer time for HTTPS.

The ideas to follow packets by connection, and to read the server name from the first message of an encrypted one, come from an older packet analyzer that reads saved files. No code is copied from it.
