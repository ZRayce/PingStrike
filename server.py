#!/usr/bin/env python3
"""PingStrike TCP server.

This module hosts the multiplayer reflex loop, tracks latency, scores rounds,
and persists the global leaderboard as plain JSON. It uses only Python standard
library modules so it can run on constrained machines without package installs.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import secrets
import signal
import socket
import ssl
import string
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


MAX_LINE_BYTES = 4096
TARGET_MIN_LENGTH = 4
TARGET_MAX_LENGTH = 8
ROUND_TIMEOUT_SECONDS = 8.0
PING_INTERVAL_SECONDS = 2.0
MAX_SUBMISSIONS_PER_ROUND = 3
SUBMIT_COOLDOWN_MS = 75.0
TARGET_ALPHABET = string.ascii_letters + string.digits
ROUND_TIERS = ("snap", "burst", "breach", "clutch", "ace")


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp for logs and leaderboard metadata."""

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def monotonic_ns() -> int:
    """Return a monotonic nanosecond timestamp for local duration math."""

    return time.perf_counter_ns()


def clamp_text(value: Any, limit: int) -> str:
    """Convert untrusted input to a bounded string.

    Parameters:
        value: Any incoming JSON value.
        limit: Maximum returned character count.

    Returns:
        A stripped string capped to ``limit`` characters.
    """

    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def safe_player_name(raw_name: Any) -> str:
    """Normalize a player name for logs and leaderboard keys.

    Only a small portable character set is retained. This prevents terminal
    control characters, path separators, and oversized names from entering
    plain-text files.
    """

    text = clamp_text(raw_name, 16)
    cleaned = []
    for char in text:
        if char.isalnum() or char in ("_", "-"):
            cleaned.append(char)
    name = "".join(cleaned)
    return name or f"Player{secrets.randbelow(10000):04d}"


def json_dumps_line(payload: dict[str, Any]) -> bytes:
    """Encode a protocol message as one compact UTF-8 JSON line."""

    return (json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")


def mismatch_count(expected: str, actual: str) -> int:
    """Count character mismatches between two target strings.

    Parameters:
        expected: Server-generated round target.
        actual: Player-submitted answer.

    Returns:
        The number of substitutions plus missing or extra characters. This is
        used only for feedback; scoring still requires an exact match.
    """

    compared = min(len(expected), len(actual))
    substitutions = sum(1 for index in range(compared) if expected[index] != actual[index])
    return substitutions + abs(len(expected) - len(actual))


@dataclass(frozen=True)
class ScoreAward:
    """Calculated score payload for a winning submission."""

    points: int
    multiplier: float
    speed_bonus: int
    precision_bonus: int


def calculate_points(reaction_ms: float, streak: int, target_length: int) -> ScoreAward:
    """Calculate deterministic round points.

    Parameters:
        reaction_ms: Latency-adjusted reaction time in milliseconds.
        streak: Player streak after this win is applied.
        target_length: Number of characters in the round target.

    Returns:
        A ``ScoreAward`` containing total points and visible bonus components.
    """

    safe_reaction = max(0.0, reaction_ms)
    safe_streak = max(1, streak)
    safe_length = max(TARGET_MIN_LENGTH, min(TARGET_MAX_LENGTH, target_length))
    multiplier = 1.0 + min(safe_streak - 1, 12) * 0.25
    speed_bonus = max(0, int((1600.0 - safe_reaction) / 8.0))
    precision_bonus = (safe_length - TARGET_MIN_LENGTH) * 20
    points = int(round((100 + precision_bonus) * multiplier + speed_bonus))
    return ScoreAward(points=points, multiplier=round(multiplier, 2), speed_bonus=speed_bonus, precision_bonus=precision_bonus)


@dataclass(frozen=True)
class RoundSpec:
    """Generated round shape for one target broadcast."""

    target: str
    tier: str
    timeout_seconds: float


def generate_round_spec(round_id: int) -> RoundSpec:
    """Generate a round target and difficulty tier.

    The target length ramps slowly over time with a small random bump. This
    keeps early rounds readable while making late streaks feel sharper.
    """

    ramp = min(TARGET_MAX_LENGTH - TARGET_MIN_LENGTH, max(0, (round_id - 1) // 5))
    random_bump = secrets.randbelow(2)
    target_length = min(TARGET_MAX_LENGTH, TARGET_MIN_LENGTH + ramp + random_bump)
    target = "".join(secrets.choice(TARGET_ALPHABET) for _ in range(target_length))
    tier_index = min(len(ROUND_TIERS) - 1, target_length - TARGET_MIN_LENGTH)
    timeout_seconds = max(3.5, ROUND_TIMEOUT_SECONDS - (target_length - TARGET_MIN_LENGTH) * 0.65)
    return RoundSpec(target=target, tier=ROUND_TIERS[tier_index], timeout_seconds=timeout_seconds)


def accuracy_pct(hits: int, attempts: int) -> float:
    """Return hit accuracy as a percentage rounded for terminal display."""

    if attempts <= 0:
        return 0.0
    return round((hits / attempts) * 100.0, 1)


@dataclass
class ClientState:
    """Mutable state for one connected client.

    The server owns this object. ``send_lock`` serializes writes because pings,
    round events, and result broadcasts may originate from different threads.
    """

    client_id: str
    sock: socket.socket
    address: tuple[str, int]
    name: str
    connected_at: str = field(default_factory=utc_now)
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    pending_pings: dict[str, int] = field(default_factory=dict)
    rtt_ms: float = 0.0
    latency_ms: float = 0.0
    score: int = 0
    streak: int = 0
    best_streak: int = 0
    wins: int = 0
    attempts: int = 0
    hits: int = 0
    misses: int = 0
    total_reaction_ms: float = 0.0
    last_submit_ns: int = 0
    submissions_by_round: dict[int, int] = field(default_factory=dict)
    alive: bool = True


@dataclass
class ActiveRound:
    """State for one target broadcast.

    ``sent_ns_by_client`` stores the exact local send timestamp per client so
    reaction time is calculated against when that client was actually notified.
    """

    round_id: int
    target: str
    tier: str
    timeout_seconds: float
    created_ns: int
    sent_ns_by_client: dict[str, int] = field(default_factory=dict)
    closed: bool = False
    winner_id: str | None = None


class PingStrikeServer:
    """Host a PingStrike game over TCP sockets.

    Parameters:
        host: Interface address to bind.
        port: TCP port to listen on.
        data_dir: Directory containing leaderboard and server log files.
        ssl_context: Optional server-side TLS context.
    """

    def __init__(
        self,
        host: str,
        port: int,
        data_dir: Path,
        ssl_context: ssl.SSLContext | None,
    ) -> None:
        self.host = host
        self.port = port
        self.data_dir = data_dir
        self.ssl_context = ssl_context
        self.leaderboard_path = data_dir / "leaderboard.json"
        self.log_path = data_dir / "server.log"
        self.clients: dict[str, ClientState] = {}
        self.state_lock = threading.RLock()
        self.log_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.active_round: ActiveRound | None = None
        self.next_round_id = 1
        self.leaderboard = self.load_leaderboard()

    def load_leaderboard(self) -> dict[str, Any]:
        """Load persistent leaderboard data from disk.

        Returns:
            A dictionary with a top-level ``players`` object. Invalid or missing
            files produce an empty leaderboard instead of crashing the server.
        """

        self.data_dir.mkdir(parents=True, exist_ok=True)
        if not self.leaderboard_path.exists():
            return {"players": {}}
        try:
            with self.leaderboard_path.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            self.write_log("leaderboard_load_failed", error=str(exc))
            return {"players": {}}
        if not isinstance(loaded, dict) or not isinstance(loaded.get("players"), dict):
            return {"players": {}}
        return loaded

    def save_leaderboard(self) -> None:
        """Atomically persist leaderboard JSON.

        A temporary file plus ``os.replace`` avoids corrupting the leaderboard
        if the process exits mid-write.
        """

        self.data_dir.mkdir(parents=True, exist_ok=True)
        temp_path = self.leaderboard_path.with_suffix(".json.tmp")
        with temp_path.open("w", encoding="utf-8") as handle:
            json.dump(self.leaderboard, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temp_path, self.leaderboard_path)

    def write_log(self, event: str, **fields: Any) -> None:
        """Append one JSON Lines log record to the local server log."""

        record = {"ts": utc_now(), "event": event, **fields}
        line = json.dumps(record, separators=(",", ":"), ensure_ascii=True)
        with self.log_lock:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def send_json(self, client: ClientState, payload: dict[str, Any]) -> bool:
        """Send one protocol message to a client.

        Returns:
            ``True`` when the message was written, otherwise ``False`` after the
            client has been scheduled for removal.
        """

        if not client.alive:
            return False
        data = json_dumps_line(payload)
        try:
            with client.send_lock:
                client.sock.sendall(data)
            return True
        except OSError as exc:
            self.write_log("send_failed", client_id=client.client_id, error=str(exc))
            self.remove_client(client.client_id)
            return False

    def broadcast(self, payload: dict[str, Any], clients: list[ClientState] | None = None) -> None:
        """Send one message to all connected clients or to a supplied snapshot."""

        targets = clients if clients is not None else self.client_snapshot()
        for client in targets:
            self.send_json(client, payload)

    def client_snapshot(self) -> list[ClientState]:
        """Return a stable list of currently alive clients."""

        with self.state_lock:
            return [client for client in self.clients.values() if client.alive]

    def scoreboard(self) -> list[dict[str, Any]]:
        """Return session scores sorted for display."""

        with self.state_lock:
            rows = [
                {
                    "name": client.name,
                    "score": client.score,
                    "wins": client.wins,
                    "streak": client.streak,
                    "best_streak": client.best_streak,
                    "accuracy_pct": accuracy_pct(client.hits, client.attempts),
                    "latency_ms": round(client.latency_ms, 2),
                }
                for client in self.clients.values()
                if client.alive
            ]
        return sorted(rows, key=lambda row: (-row["score"], row["name"]))

    def leaderboard_top(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return persistent leaderboard entries sorted by total score."""

        players = self.leaderboard.get("players", {})
        rows = []
        for name, stats in players.items():
            if isinstance(stats, dict):
                rows.append(
                    {
                        "name": name,
                        "score": int(stats.get("score", 0)),
                        "wins": int(stats.get("wins", 0)),
                        "best_streak": int(stats.get("best_streak", 0)),
                        "accuracy_pct": float(stats.get("accuracy_pct", 0.0)),
                        "best_reaction_ms": stats.get("best_reaction_ms"),
                    }
                )
        return sorted(rows, key=lambda row: (-row["score"], row["name"]))[:limit]

    def leaderboard_player(self, name: str, connected_at: str) -> dict[str, Any]:
        """Return a mutable persistent player record with all current fields."""

        players = self.leaderboard.setdefault("players", {})
        return players.setdefault(
            name,
            {
                "score": 0,
                "wins": 0,
                "hits": 0,
                "attempts": 0,
                "best_streak": 0,
                "accuracy_pct": 0.0,
                "best_reaction_ms": None,
                "average_reaction_ms": None,
                "last_seen": connected_at,
            },
        )

    def update_leaderboard_miss(self, client: ClientState) -> None:
        """Persist one failed attempt for long-term accuracy tracking."""

        player = self.leaderboard_player(client.name, client.connected_at)
        player["attempts"] = int(player.get("attempts", 0)) + 1
        player["accuracy_pct"] = accuracy_pct(int(player.get("hits", 0)), int(player["attempts"]))
        player["last_seen"] = utc_now()
        self.save_leaderboard()

    def update_leaderboard(self, winner: ClientState, reaction_ms: float, points: int) -> None:
        """Apply a winning round and successful attempt to persistent JSON."""

        player = self.leaderboard_player(winner.name, winner.connected_at)
        player["score"] = int(player.get("score", 0)) + points
        player["wins"] = int(player.get("wins", 0)) + 1
        player["hits"] = int(player.get("hits", 0)) + 1
        player["attempts"] = int(player.get("attempts", 0)) + 1
        player["best_streak"] = max(int(player.get("best_streak", 0)), winner.best_streak)
        player["accuracy_pct"] = accuracy_pct(int(player["hits"]), int(player["attempts"]))
        player["last_seen"] = utc_now()
        best = player.get("best_reaction_ms")
        rounded_reaction = round(reaction_ms, 2)
        if best is None or rounded_reaction < float(best):
            player["best_reaction_ms"] = rounded_reaction
        current_average = player.get("average_reaction_ms")
        if current_average is None:
            player["average_reaction_ms"] = rounded_reaction
        else:
            wins = max(1, int(player["wins"]))
            player["average_reaction_ms"] = round(((float(current_average) * (wins - 1)) + rounded_reaction) / wins, 2)
        self.save_leaderboard()

    def add_client(self, raw_sock: socket.socket, address: tuple[str, int]) -> None:
        """Register a newly accepted socket and start its reader thread."""

        sock = raw_sock
        if self.ssl_context is not None:
            try:
                sock = self.ssl_context.wrap_socket(raw_sock, server_side=True)
            except ssl.SSLError as exc:
                raw_sock.close()
                self.write_log("tls_handshake_failed", address=str(address), error=str(exc))
                return

        sock.settimeout(None)
        client_id = secrets.token_hex(8)
        client = ClientState(
            client_id=client_id,
            sock=sock,
            address=address,
            name=f"Player{client_id[:4]}",
        )
        with self.state_lock:
            self.clients[client_id] = client

        self.write_log("client_connected", client_id=client_id, address=str(address))
        self.send_json(
            client,
            {
                "type": "welcome",
                "client_id": client_id,
                "message": "Connected to PingStrike.",
            },
        )

        thread = threading.Thread(target=self.client_reader, args=(client,), daemon=True)
        thread.start()

    def remove_client(self, client_id: str) -> None:
        """Remove a client and close its socket exactly once."""

        with self.state_lock:
            client = self.clients.pop(client_id, None)
        if client is None:
            return
        client.alive = False
        try:
            client.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            client.sock.close()
        except OSError:
            pass
        self.write_log("client_disconnected", client_id=client_id, name=client.name)

    def client_reader(self, client: ClientState) -> None:
        """Read and dispatch newline-delimited JSON messages for one client."""

        try:
            with client.sock.makefile("rb") as reader:
                while not self.stop_event.is_set() and client.alive:
                    line = reader.readline(MAX_LINE_BYTES + 1)
                    if not line:
                        break
                    if len(line) > MAX_LINE_BYTES:
                        self.send_json(client, {"type": "error", "error": "message_too_large"})
                        break
                    try:
                        payload = json.loads(line.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self.send_json(client, {"type": "error", "error": "invalid_json"})
                        continue
                    if isinstance(payload, dict):
                        self.handle_message(client, payload)
        except OSError as exc:
            self.write_log("client_reader_failed", client_id=client.client_id, error=str(exc))
        finally:
            self.remove_client(client.client_id)

    def handle_message(self, client: ClientState, payload: dict[str, Any]) -> None:
        """Validate and handle one client protocol message."""

        message_type = payload.get("type")
        if message_type == "join":
            old_name = client.name
            client.name = safe_player_name(payload.get("name"))
            self.write_log("client_joined", client_id=client.client_id, old_name=old_name, name=client.name)
            self.send_json(client, {"type": "joined", "name": client.name, "scoreboard": self.scoreboard()})
            return

        if message_type == "pong":
            nonce = clamp_text(payload.get("nonce"), 64)
            sent_ns = client.pending_pings.pop(nonce, None)
            if sent_ns is not None:
                rtt_ms = (monotonic_ns() - sent_ns) / 1_000_000.0
                client.rtt_ms = rtt_ms
                client.latency_ms = rtt_ms / 2.0
            return

        if message_type == "submit":
            self.handle_submit(client, payload)
            return

        if message_type == "leaderboard":
            self.send_json(client, {"type": "leaderboard", "leaderboard": self.leaderboard_top()})
            return

        self.send_json(client, {"type": "error", "error": "unknown_message_type"})

    def handle_submit(self, client: ClientState, payload: dict[str, Any]) -> None:
        """Score a player's submitted target for the active round."""

        received_ns = monotonic_ns()
        round_id = payload.get("round_id")
        answer = clamp_text(payload.get("answer"), 32)
        if not isinstance(round_id, int):
            self.send_json(client, {"type": "error", "error": "invalid_round_id"})
            return

        result_payload: dict[str, Any] | None = None
        miss_payload: dict[str, Any] | None = None
        rate_limited = False

        with self.state_lock:
            active = self.active_round
            if active is None or round_id != active.round_id:
                self.send_json(client, {"type": "late", "message": "No active matching round."})
                return
            if active.closed:
                self.send_json(client, {"type": "late", "message": "Round already closed."})
                return

            if client.last_submit_ns and (received_ns - client.last_submit_ns) / 1_000_000.0 < SUBMIT_COOLDOWN_MS:
                rate_limited = True
            client.last_submit_ns = received_ns
            if rate_limited:
                self.send_json(client, {"type": "error", "error": "submit_rate_limited"})
                return

            submissions = client.submissions_by_round.get(round_id, 0) + 1
            client.submissions_by_round[round_id] = submissions
            if submissions > MAX_SUBMISSIONS_PER_ROUND:
                client.streak = 0
                self.send_json(client, {"type": "error", "error": "round_submission_limit"})
                return

            sent_ns = active.sent_ns_by_client.get(client.client_id, active.created_ns)
            reaction_ms = max(0.0, ((received_ns - sent_ns) / 1_000_000.0) - client.latency_ms)
            client.attempts += 1

            if answer != active.target:
                client.streak = 0
                client.misses += 1
                distance = mismatch_count(active.target, answer)
                attempts_left = max(0, MAX_SUBMISSIONS_PER_ROUND - submissions)
                self.update_leaderboard_miss(client)
                miss_payload = {
                    "type": "miss",
                    "round_id": active.round_id,
                    "mismatches": distance,
                    "attempts_left": attempts_left,
                    "message": f"Incorrect target. {distance} mismatch(es). {attempts_left} attempt(s) left. Streak reset.",
                }
                self.write_log(
                    "round_miss",
                    client_id=client.client_id,
                    name=client.name,
                    round_id=active.round_id,
                    reaction_ms=round(reaction_ms, 2),
                    mismatches=distance,
                )
            else:
                active.closed = True
                active.winner_id = client.client_id
                new_streak = client.streak + 1
                award = calculate_points(reaction_ms, new_streak, len(active.target))
                client.streak = new_streak
                client.best_streak = max(client.best_streak, client.streak)
                client.hits += 1
                client.total_reaction_ms += reaction_ms
                points = award.points
                client.score += points
                client.wins += 1

                for other in self.clients.values():
                    if other.client_id != client.client_id:
                        other.streak = 0

                self.update_leaderboard(client, reaction_ms, points)
                result_payload = {
                    "type": "round_result",
                    "round_id": active.round_id,
                    "target": active.target,
                    "winner": client.name,
                    "reaction_ms": round(reaction_ms, 2),
                    "latency_ms": round(client.latency_ms, 2),
                    "tier": active.tier,
                    "streak": client.streak,
                    "multiplier": award.multiplier,
                    "speed_bonus": award.speed_bonus,
                    "precision_bonus": award.precision_bonus,
                    "points": points,
                    "scoreboard": self.scoreboard(),
                    "leaderboard": self.leaderboard_top(),
                }
                self.write_log(
                    "round_won",
                    client_id=client.client_id,
                    name=client.name,
                    round_id=active.round_id,
                    reaction_ms=round(reaction_ms, 2),
                    latency_ms=round(client.latency_ms, 2),
                    tier=active.tier,
                    streak=client.streak,
                    points=points,
                )

        if miss_payload is not None:
            self.send_json(client, miss_payload)
        if result_payload is not None:
            self.broadcast(result_payload)

    def ping_loop(self) -> None:
        """Continuously measure client round-trip time with ping/pong probes."""

        while not self.stop_event.wait(PING_INTERVAL_SECONDS):
            for client in self.client_snapshot():
                nonce = secrets.token_hex(8)
                client.pending_pings[nonce] = monotonic_ns()
                if len(client.pending_pings) > 8:
                    oldest_nonce = next(iter(client.pending_pings))
                    client.pending_pings.pop(oldest_nonce, None)
                self.send_json(client, {"type": "ping", "nonce": nonce})

    def game_loop(self) -> None:
        """Broadcast randomized targets at unpredictable intervals."""

        while not self.stop_event.is_set():
            delay = random.uniform(1.0, 5.0)
            if self.stop_event.wait(delay):
                break
            clients = self.client_snapshot()
            if not clients:
                continue

            spec = generate_round_spec(self.next_round_id)
            with self.state_lock:
                round_id = self.next_round_id
                self.next_round_id += 1
                active = ActiveRound(
                    round_id=round_id,
                    target=spec.target,
                    tier=spec.tier,
                    timeout_seconds=spec.timeout_seconds,
                    created_ns=monotonic_ns(),
                )
                self.active_round = active
                for client in clients:
                    for old_round_id in list(client.submissions_by_round):
                        if old_round_id < round_id - 4:
                            client.submissions_by_round.pop(old_round_id, None)

            for client in clients:
                sent_ns = monotonic_ns()
                with self.state_lock:
                    if self.active_round is active:
                        active.sent_ns_by_client[client.client_id] = sent_ns
                self.send_json(
                    client,
                    {
                        "type": "round",
                        "round_id": round_id,
                        "target": spec.target,
                        "tier": spec.tier,
                        "timeout_ms": int(spec.timeout_seconds * 1000),
                    },
                )

            self.write_log("round_started", round_id=round_id, target=spec.target, tier=spec.tier, players=len(clients))
            deadline = time.monotonic() + spec.timeout_seconds
            while time.monotonic() < deadline and not self.stop_event.is_set():
                with self.state_lock:
                    if active.closed:
                        break
                time.sleep(0.05)

            timeout_payload: dict[str, Any] | None = None
            with self.state_lock:
                if self.active_round is active and not active.closed:
                    active.closed = True
                    for client in self.clients.values():
                        client.streak = 0
                    timeout_payload = {
                        "type": "round_timeout",
                        "round_id": active.round_id,
                        "target": active.target,
                        "scoreboard": self.scoreboard(),
                        "leaderboard": self.leaderboard_top(),
                    }
            if timeout_payload is not None:
                self.write_log("round_timeout", round_id=round_id, target=spec.target, tier=spec.tier)
                self.broadcast(timeout_payload)

    def serve_forever(self) -> None:
        """Start listener, worker loops, and accept clients until shutdown."""

        ping_thread = threading.Thread(target=self.ping_loop, daemon=True)
        game_thread = threading.Thread(target=self.game_loop, daemon=True)
        ping_thread.start()
        game_thread.start()

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((self.host, self.port))
            listener.listen()
            listener.settimeout(1.0)
            self.write_log("server_started", host=self.host, port=self.port, tls=self.ssl_context is not None)
            print(f"PingStrike server listening on {self.host}:{self.port}", flush=True)

            while not self.stop_event.is_set():
                try:
                    client_sock, address = listener.accept()
                except socket.timeout:
                    continue
                except OSError as exc:
                    if not self.stop_event.is_set():
                        self.write_log("accept_failed", error=str(exc))
                    continue
                self.add_client(client_sock, address)

        self.shutdown_clients()
        self.write_log("server_stopped")

    def shutdown_clients(self) -> None:
        """Close all active client sockets during server shutdown."""

        for client in self.client_snapshot():
            self.send_json(client, {"type": "server_shutdown", "message": "Server is shutting down."})
            self.remove_client(client.client_id)


def build_ssl_context(certfile: str | None, keyfile: str | None) -> ssl.SSLContext | None:
    """Create a server TLS context when certificate files are supplied."""

    if not certfile and not keyfile:
        return None
    if not certfile or not keyfile:
        raise ValueError("--certfile and --keyfile must be supplied together")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=certfile, keyfile=keyfile)
    return context


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse CLI arguments for the PingStrike server."""

    parser = argparse.ArgumentParser(description="Host a PingStrike multiplayer reflex server.")
    parser.add_argument("--host", default="0.0.0.0", help="Interface to bind. Default: 0.0.0.0")
    parser.add_argument("--port", type=int, default=5050, help="TCP port to bind. Default: 5050")
    parser.add_argument("--data-dir", default="data", help="Directory for leaderboard and logs. Default: data")
    parser.add_argument("--certfile", help="Optional TLS certificate file.")
    parser.add_argument("--keyfile", help="Optional TLS private key file.")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    """Program entry point.

    Returns:
        Process exit code. ``0`` indicates a clean shutdown.
    """

    args = parse_args(argv)
    if args.port < 1 or args.port > 65535:
        print("port must be between 1 and 65535", file=sys.stderr)
        return 2

    try:
        ssl_context = build_ssl_context(args.certfile, args.keyfile)
    except (OSError, ssl.SSLError, ValueError) as exc:
        print(f"failed to configure TLS: {exc}", file=sys.stderr)
        return 2

    server = PingStrikeServer(
        host=args.host,
        port=args.port,
        data_dir=Path(args.data_dir),
        ssl_context=ssl_context,
    )

    def request_stop(_signum: int, _frame: Any) -> None:
        server.stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    try:
        server.serve_forever()
    except OSError as exc:
        server.write_log("server_failed", error=str(exc))
        print(f"server failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
