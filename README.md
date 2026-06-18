# PingStrike

PingStrike is a zero-dependency, CLI-based multiplayer reflex game. A host server broadcasts short cryptographic-random target strings at unpredictable intervals. Players race to type the exact target and press Enter. The server measures latency, reaction time, streaks, scores, and a persistent global leaderboard.

The design goal is tactical-shooter intensity without graphical overhead: low memory, plain TCP, line-delimited JSON, no package manager, no database, and no hidden runtime services.

## Repository Structure

```text
PingStrike/
├── README.md
├── client.py
├── server.py
└── start_game.sh
```

Runtime files are created under `./data/` by default:

```text
data/
├── leaderboard.json
└── server.log
```

## Requirements

- Python 3.10 or newer
- Bash or POSIX-compatible shell for `start_game.sh`
- No third-party Python packages

## Start a Server

```bash
python3 server.py --host 0.0.0.0 --port 5050
```

For local-only play:

```bash
python3 server.py --host 127.0.0.1 --port 5050
```

## Connect a Client

```bash
python3 client.py --host 127.0.0.1 --port 5050 --name Viper
```

When a target appears, type it exactly and press Enter:

```text
ROUND 7 TARGET: x7Vq
> x7Vq
```

Use `/quit` to leave.

## Local Two-Client Smoke Test

```bash
chmod +x start_game.sh
./start_game.sh
```

The script starts one local server and two bot clients. For real multiplayer, open separate terminals and run `client.py` manually.

## Optional TLS Transport

PingStrike avoids fake custom cryptography. Python's standard library does not ship an authenticated symmetric encryption protocol suitable for ad hoc socket games, so transport encryption is provided through `ssl` when certificate files are supplied.

Server:

```bash
python3 server.py --host 0.0.0.0 --port 5050 --certfile cert.pem --keyfile key.pem
```

Client with a trusted CA file:

```bash
python3 client.py --host example.com --port 5050 --name Viper --tls --cafile ca.pem
```

Client for local self-signed testing:

```bash
python3 client.py --host 127.0.0.1 --port 5050 --name Viper --tls --insecure-tls
```

## Frugal Design Philosophy

PingStrike is intentionally small:

- **Zero dependencies:** only `socket`, `threading`, `time`, `json`, `ssl`, and other Python standard-library modules.
- **Plain-text persistence:** leaderboard state is atomic JSON; server logs are JSON Lines.
- **Bounded protocol:** every message is one UTF-8 JSON line with strict size limits.
- **No database:** scores are updated in memory and flushed with `os.replace()` to avoid partial writes.
- **Resource control:** each connection owns one reader thread, sends are guarded by a per-client lock, sockets are closed explicitly, and the server shuts down cleanly on `Ctrl+C`.

## Security Assumptions

- Treat the game protocol as untrusted input. The server validates message type, line length, target length, player names, and round identifiers.
- Do not expose a plain TCP server to hostile networks. Use TLS, SSH tunneling, WireGuard, or a private LAN for real play.
- No secrets are hardcoded. TLS keys and certificates are supplied by file path at runtime.
- Leaderboard files are local server state. Back them up or rotate them like any other operational log.

## Testing

Syntax check:

```bash
python3 -m py_compile server.py client.py
```

Local smoke test:

```bash
./start_game.sh
```

