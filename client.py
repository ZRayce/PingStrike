#!/usr/bin/env python3
"""PingStrike TCP client.

The client renders a minimal terminal interface, answers server pings, and
sends player submissions. It also includes a bot mode for local smoke tests.
"""

from __future__ import annotations

import argparse
import json
import random
import socket
import ssl
import sys
import threading
import time
from typing import Any


MAX_LINE_BYTES = 4096


def json_dumps_line(payload: dict[str, Any]) -> bytes:
    """Encode one compact JSON protocol message."""

    return (json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")


class PingStrikeClient:
    """Connect to a PingStrike server and manage terminal interaction.

    Parameters:
        host: Server host.
        port: Server TCP port.
        name: Player display name.
        use_tls: Whether to wrap the socket with TLS.
        cafile: Optional CA bundle for TLS verification.
        insecure_tls: Disable verification for local self-signed testing only.
    """

    def __init__(
        self,
        host: str,
        port: int,
        name: str,
        use_tls: bool,
        cafile: str | None,
        insecure_tls: bool,
    ) -> None:
        self.host = host
        self.port = port
        self.name = name
        self.use_tls = use_tls
        self.cafile = cafile
        self.insecure_tls = insecure_tls
        self.sock: socket.socket | None = None
        self.send_lock = threading.Lock()
        self.print_lock = threading.Lock()
        self.running = threading.Event()
        self.running.set()
        self.current_round_id: int | None = None
        self.current_target = ""
        self.round_lock = threading.Lock()

    def connect(self) -> None:
        """Open the TCP connection and send the join message."""

        raw_sock = socket.create_connection((self.host, self.port), timeout=10.0)
        raw_sock.settimeout(None)
        if self.use_tls:
            context = self.build_ssl_context()
            self.sock = context.wrap_socket(raw_sock, server_hostname=self.host)
        else:
            self.sock = raw_sock
        self.send_json({"type": "join", "name": self.name})

    def build_ssl_context(self) -> ssl.SSLContext:
        """Create a client TLS context using only Python standard library APIs."""

        if self.insecure_tls:
            context = ssl._create_unverified_context()
        else:
            context = ssl.create_default_context(cafile=self.cafile)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return context

    def send_json(self, payload: dict[str, Any]) -> None:
        """Send one JSON protocol message to the server."""

        if self.sock is None:
            raise RuntimeError("client is not connected")
        data = json_dumps_line(payload)
        with self.send_lock:
            self.sock.sendall(data)

    def reader_loop(self) -> None:
        """Read server messages until the connection closes."""

        if self.sock is None:
            raise RuntimeError("client is not connected")
        try:
            with self.sock.makefile("rb") as reader:
                while self.running.is_set():
                    line = reader.readline(MAX_LINE_BYTES + 1)
                    if not line:
                        break
                    if len(line) > MAX_LINE_BYTES:
                        self.write_line("server sent an oversized message; disconnecting")
                        break
                    try:
                        payload = json.loads(line.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self.write_line("server sent invalid JSON")
                        continue
                    if isinstance(payload, dict):
                        self.handle_message(payload)
        except OSError as exc:
            if self.running.is_set():
                self.write_line(f"connection error: {exc}")
        finally:
            self.running.clear()

    def handle_message(self, payload: dict[str, Any]) -> None:
        """Dispatch one validated server message."""

        message_type = payload.get("type")
        if message_type == "welcome":
            self.write_line(str(payload.get("message", "Connected.")))
            return

        if message_type == "joined":
            self.write_line(f"joined as {payload.get('name', self.name)}")
            self.print_scoreboard(payload.get("scoreboard", []))
            return

        if message_type == "ping":
            nonce = payload.get("nonce")
            if isinstance(nonce, str):
                self.send_json({"type": "pong", "nonce": nonce})
            return

        if message_type == "round":
            round_id = payload.get("round_id")
            target = payload.get("target")
            tier = payload.get("tier", "snap")
            if isinstance(round_id, int) and isinstance(target, str):
                with self.round_lock:
                    self.current_round_id = round_id
                    self.current_target = target
                self.write_line("")
                self.write_line(f"ROUND {round_id} [{tier}] TARGET: {target}")
                self.write_prompt()
            return

        if message_type == "miss":
            self.write_line(str(payload.get("message", "Miss.")))
            self.write_prompt()
            return

        if message_type == "late":
            self.write_line(str(payload.get("message", "Late submission.")))
            self.write_prompt()
            return

        if message_type == "round_result":
            self.write_line("")
            self.write_line(
                "WINNER {winner} | target={target} | reaction={reaction}ms | "
                "latency={latency}ms | tier={tier} | streak={streak} | "
                "x{multiplier} | speed+{speed} precision+{precision} | +{points}".format(
                    winner=payload.get("winner"),
                    target=payload.get("target"),
                    reaction=payload.get("reaction_ms"),
                    latency=payload.get("latency_ms"),
                    tier=payload.get("tier", "snap"),
                    streak=payload.get("streak"),
                    multiplier=payload.get("multiplier"),
                    speed=payload.get("speed_bonus", 0),
                    precision=payload.get("precision_bonus", 0),
                    points=payload.get("points"),
                )
            )
            self.print_scoreboard(payload.get("scoreboard", []))
            self.write_prompt()
            return

        if message_type == "leaderboard":
            self.print_leaderboard(payload.get("leaderboard", []))
            self.write_prompt()
            return

        if message_type == "round_timeout":
            self.write_line("")
            self.write_line(f"TIMEOUT | target was {payload.get('target')}")
            self.print_scoreboard(payload.get("scoreboard", []))
            self.write_prompt()
            return

        if message_type == "server_shutdown":
            self.write_line(str(payload.get("message", "Server shutdown.")))
            self.running.clear()
            return

        if message_type == "error":
            self.write_line(f"error: {payload.get('error', 'unknown')}")
            self.write_prompt()

    def print_scoreboard(self, rows: Any) -> None:
        """Render a compact session scoreboard."""

        if not isinstance(rows, list) or not rows:
            return
        self.write_line("SCOREBOARD")
        for index, row in enumerate(rows[:8], start=1):
            if not isinstance(row, dict):
                continue
            self.write_line(
                "{rank:>2}. {name:<16} score={score:<5} wins={wins:<3} "
                "streak={streak:<2} best={best:<2} acc={accuracy:>5}% latency={latency}ms".format(
                    rank=index,
                    name=str(row.get("name", "?"))[:16],
                    score=row.get("score", 0),
                    wins=row.get("wins", 0),
                    streak=row.get("streak", 0),
                    best=row.get("best_streak", 0),
                    accuracy=row.get("accuracy_pct", 0.0),
                    latency=row.get("latency_ms", 0),
                )
            )

    def print_leaderboard(self, rows: Any) -> None:
        """Render the persistent global leaderboard."""

        if not isinstance(rows, list) or not rows:
            self.write_line("leaderboard is empty")
            return
        self.write_line("GLOBAL LEADERBOARD")
        for index, row in enumerate(rows[:10], start=1):
            if not isinstance(row, dict):
                continue
            self.write_line(
                "{rank:>2}. {name:<16} score={score:<6} wins={wins:<4} "
                "best_streak={best:<3} acc={accuracy:>5}% best_rxn={reaction}ms".format(
                    rank=index,
                    name=str(row.get("name", "?"))[:16],
                    score=row.get("score", 0),
                    wins=row.get("wins", 0),
                    best=row.get("best_streak", 0),
                    accuracy=row.get("accuracy_pct", 0.0),
                    reaction=row.get("best_reaction_ms", "-"),
                )
            )

    def write_line(self, text: str) -> None:
        """Print one synchronized line without corrupting concurrent output."""

        with self.print_lock:
            print(text, flush=True)

    def write_prompt(self) -> None:
        """Write the input prompt after asynchronous server output."""

        with self.print_lock:
            print("> ", end="", flush=True)

    def interactive_loop(self) -> None:
        """Read player input and submit it against the latest active round."""

        self.write_line("Type the target exactly. Use /board for leaderboard or /quit to exit.")
        while self.running.is_set():
            try:
                answer = input("> ").strip()
            except (EOFError, KeyboardInterrupt):
                self.running.clear()
                break
            if not answer:
                continue
            if answer == "/quit":
                self.running.clear()
                break
            if answer == "/board":
                try:
                    self.send_json({"type": "leaderboard"})
                except OSError as exc:
                    self.write_line(f"failed to request leaderboard: {exc}")
                    self.running.clear()
                continue
            with self.round_lock:
                round_id = self.current_round_id
            if round_id is None:
                self.write_line("waiting for the next round")
                continue
            try:
                self.send_json({"type": "submit", "round_id": round_id, "answer": answer})
            except OSError as exc:
                self.write_line(f"failed to submit: {exc}")
                self.running.clear()
                break

    def bot_loop(self, min_ms: int, max_ms: int, mistake_rate: float) -> None:
        """Run a deterministic local smoke-test bot.

        The bot only exists to test two simultaneous clients from one shell
        script. Human play should use the normal interactive loop.
        """

        last_round_id: int | None = None
        while self.running.is_set():
            time.sleep(0.02)
            with self.round_lock:
                round_id = self.current_round_id
                target = self.current_target
            if round_id is None or round_id == last_round_id:
                continue
            last_round_id = round_id
            delay = random.uniform(min_ms / 1000.0, max_ms / 1000.0)
            time.sleep(delay)
            answer = target
            if random.random() < mistake_rate and target:
                answer = target[:-1] + ("Z" if target[-1] != "Z" else "Y")
            try:
                self.send_json({"type": "submit", "round_id": round_id, "answer": answer})
            except OSError:
                self.running.clear()

    def close(self) -> None:
        """Close the socket and stop the client."""

        self.running.clear()
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse CLI arguments for the PingStrike client."""

    parser = argparse.ArgumentParser(description="Connect to a PingStrike reflex server.")
    parser.add_argument("--host", default="127.0.0.1", help="Server host. Default: 127.0.0.1")
    parser.add_argument("--port", type=int, default=5050, help="Server port. Default: 5050")
    parser.add_argument("--name", default="Player", help="Player name. Portable chars recommended.")
    parser.add_argument("--tls", action="store_true", help="Use TLS for the server connection.")
    parser.add_argument("--cafile", help="CA file for TLS verification.")
    parser.add_argument("--insecure-tls", action="store_true", help="Disable TLS verification for local testing.")
    parser.add_argument("--bot", action="store_true", help="Run a local smoke-test bot instead of reading stdin.")
    parser.add_argument("--bot-min-ms", type=int, default=180, help="Bot minimum reaction in milliseconds.")
    parser.add_argument("--bot-max-ms", type=int, default=900, help="Bot maximum reaction in milliseconds.")
    parser.add_argument("--mistake-rate", type=float, default=0.12, help="Bot mistake rate from 0.0 to 1.0.")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    """Program entry point.

    Returns:
        Process exit code.
    """

    args = parse_args(argv)
    if args.port < 1 or args.port > 65535:
        print("port must be between 1 and 65535", file=sys.stderr)
        return 2
    if args.bot_min_ms < 0 or args.bot_max_ms < args.bot_min_ms:
        print("invalid bot timing range", file=sys.stderr)
        return 2
    if args.mistake_rate < 0.0 or args.mistake_rate > 1.0:
        print("mistake-rate must be between 0.0 and 1.0", file=sys.stderr)
        return 2

    client = PingStrikeClient(
        host=args.host,
        port=args.port,
        name=args.name,
        use_tls=args.tls,
        cafile=args.cafile,
        insecure_tls=args.insecure_tls,
    )
    try:
        client.connect()
    except OSError as exc:
        print(f"failed to connect: {exc}", file=sys.stderr)
        return 1

    reader = threading.Thread(target=client.reader_loop, daemon=True)
    reader.start()

    try:
        if args.bot:
            client.bot_loop(args.bot_min_ms, args.bot_max_ms, args.mistake_rate)
        else:
            client.interactive_loop()
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
