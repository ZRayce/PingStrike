# PingStrike

PingStrike is a zero-dependency, CLI-based multiplayer reflex game. A host server broadcasts cryptographic-random target strings at unpredictable intervals. Players race to type the exact target and press Enter. The server measures latency, reaction time, accuracy, streaks, scores, and a persistent global leaderboard.

The design goal is tactical-shooter intensity without graphical overhead: low memory, plain TCP, line-delimited JSON, no package manager, no database, and no hidden runtime services.

## Repository Structure

```text
PingStrike/
|-- README.md
|-- client.py
|-- server.py
|-- start_game.sh
|-- dist/
|   |-- PingStrike.exe
|   `-- PingStrike-Windows.zip
|-- tools/
|   `-- package_windows.py
|-- windows/
|   `-- PingStrikeLauncher.c
`-- tests/
    `-- test_core.py
```

Runtime files are created under `./data/` by default:

```text
data/
|-- leaderboard.json
`-- server.log
```

## Requirements

- Python 3.10 or newer
- Bash or POSIX-compatible shell for `start_game.sh`
- No third-party Python packages

## Fast Start on Windows

Download the repository ZIP from GitHub, extract it, then run:

```text
dist\PingStrike.exe
```

The launcher gives you three choices:

```text
1. Host server
2. Join server
3. Local bot demo
```

The executable is intentionally small. It starts the standard-library Python scripts in this repository instead of bundling a full Python runtime. Players need Python 3.10+ installed from python.org or the Microsoft Store.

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

Use `/board` to view the persistent global leaderboard during a match.

## Gameplay Systems

- **Difficulty tiers:** Targets ramp from `snap` to `ace` as rounds continue.
- **Streak multiplier:** Consecutive wins increase the multiplier up to a bounded cap.
- **Speed bonus:** Faster latency-adjusted reactions earn more points.
- **Precision bonus:** Longer targets are worth more.
- **Near-miss feedback:** Wrong submissions show mismatch count and remaining attempts.
- **Anti-spam guard:** Each player gets three submissions per round and a short input cooldown.
- **Accuracy tracking:** Session scoreboards and persistent leaderboard records include accuracy and best streaks.

## Local Two-Client Smoke Test

```bash
chmod +x start_game.sh
./start_game.sh
```

The script starts one local server and two bot clients. For real multiplayer, open separate terminals and run `client.py` manually.

## Build the Windows Launcher ZIP

The repository includes a tiny native Windows launcher written in C. Rebuild it with:

```bash
python3 tools/package_windows.py
```

On Windows, the script uses the first available compiler:

- MinGW `gcc`
- Microsoft `cl.exe`

Output:

```text
dist/PingStrike.exe
dist/PingStrike-Windows.zip
```

`PingStrike-Windows.zip` contains the launcher plus the Python game scripts in one player-ready bundle.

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
- **Small launcher:** the Windows executable is only a native menu that starts the scripts; it does not hide a heavy bundled runtime.
- **Resource control:** each connection owns one reader thread, sends are guarded by a per-client lock, sockets are closed explicitly, and the server shuts down cleanly on `Ctrl+C`.

## Security Assumptions

- Treat the game protocol as untrusted input. The server validates message type, line length, target length, player names, and round identifiers.
- Do not expose a plain TCP server to hostile networks. Use TLS, SSH tunneling, WireGuard, or a private LAN for real play.
- No secrets are hardcoded. TLS keys and certificates are supplied by file path at runtime.
- Leaderboard files are local server state. Back them up or rotate them like any other operational log.

## Testing

Syntax check:

```bash
python3 -m py_compile server.py client.py tools/package_windows.py
python3 -m unittest discover -s tests
```

Local smoke test:

```bash
./start_game.sh
```
