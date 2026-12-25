"""Zero-trace SSH local port-forward tunnel for remote Ollama (SERVER.md compliant)."""

from __future__ import annotations

import atexit
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from app.config import Settings


# Signing in took 12 s on a busy line, so leave a wide margin.
CONNECT_TIMEOUT = 40.0
RETRY_AFTER = 15.0
PASSWORD_VAR = "BDAI_SSH_PASSWORD"


def write_askpass(folder: Path) -> Path:
    """Write the helper that ssh runs to get the password. The password itself stays out of the file.

    Windows' own ssh.exe can't run a shell script, so it gets a batch file, which Git's ssh runs too.
    """
    if os.name == "nt":
        path = folder / "ap.cmd"
        # Delayed expansion prints the value as it is, whatever special characters it holds.
        path.write_text(f"@echo off\r\nsetlocal EnableDelayedExpansion\r\necho(!{PASSWORD_VAR}!\r\n", newline="")
    else:
        path = folder / "ap.sh"
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' \"${PASSWORD_VAR}\"\n")
    os.chmod(path, 0o700)
    return path


class SSHOllamaTunnel:
    """Forwards 127.0.0.1:<local_port> -> remote 127.0.0.1:<remote_port> via ssh -N -L.

    - Uses a temporary SSH_ASKPASS script inside a TemporaryDirectory (mode 0o700)
      that is deleted immediately after the tunnel connects.
    - Never installs SSH keys, never opens an interactive shell, never writes remote files.
    - Only manages and terminates its own subprocess PID.
    """

    def __init__(self, cfg: Settings) -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._tmp_dir: str | None = None
        self._last_error: str | None = None
        self._started_at: float | None = None
        self._failed_at: float | None = None
        atexit.register(self.stop)

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def local_port(self) -> int:
        return self._cfg.local_ollama_port

    def _port_open(self, timeout: float = 0.4) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", self._cfg.local_ollama_port), timeout=timeout):
                return True
        except OSError:
            return False

    def is_alive(self) -> bool:
        # Called from the event loop: must not wait for the lock, which start() holds while connecting.
        proc = self._proc
        if proc is None or self._started_at is None or proc.poll() is not None:
            return False
        return self._port_open()

    def _cleanup_tmp_dir(self) -> None:
        if self._tmp_dir:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._tmp_dir = None

    def start(self, wait_timeout: float = CONNECT_TIMEOUT) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._port_open():
                return True
            # Requests that queued up behind a failed attempt share its result instead of each trying again.
            if self._failed_at is not None and time.monotonic() - self._failed_at < RETRY_AFTER:
                return False

            self._stop_locked()
            self._failed_at = None

            if not (self._cfg.ssh_host and self._cfg.ssh_user and self._cfg.ssh_password):
                self._last_error = "SSH credentials not configured in .env"
                return False

            # If something unrelated already occupies local_port, fail clearly.
            if self._port_open():
                self._last_error = f"Local port {self._cfg.local_ollama_port} is already in use"
                return False

            tmp_dir = tempfile.mkdtemp(prefix="et_ssh_")
            os.chmod(tmp_dir, 0o700)
            self._tmp_dir = tmp_dir
            askpass_path = write_askpass(Path(tmp_dir))

            env = os.environ.copy()
            env["SSH_ASKPASS"] = str(askpass_path)
            env[PASSWORD_VAR] = self._cfg.ssh_password
            env["SSH_ASKPASS_REQUIRE"] = "force"
            env["DISPLAY"] = env.get("DISPLAY") or ":0"

            cmd = [
                "ssh",
                "-N",
                "-T",
                "-L",
                f"127.0.0.1:{self._cfg.local_ollama_port}:127.0.0.1:{self._cfg.remote_ollama_port}",
                "-p",
                str(self._cfg.ssh_port),
                "-o",
                "StrictHostKeyChecking=accept-new",
                "-o",
                "ExitOnForwardFailure=yes",
                "-o",
                "ServerAliveInterval=30",
                "-o",
                "ServerAliveCountMax=3",
                "-o",
                "ConnectTimeout=20",
                "-o",
                "LogLevel=ERROR",
                f"{self._cfg.ssh_user}@{self._cfg.ssh_host}",
            ]

            try:
                proc = subprocess.Popen(
                    cmd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )
            except Exception as exc:
                self._last_error = f"Failed to launch ssh: {exc}"
                self._cleanup_tmp_dir()
                return False

            self._proc = proc
            deadline = time.monotonic() + wait_timeout
            connected = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    err = (proc.stderr.read() if proc.stderr else b"").decode("utf-8", errors="replace").strip()
                    self._last_error = err or f"ssh exited with code {proc.returncode}"
                    break
                if self._port_open(timeout=0.3):
                    connected = True
                    break
                time.sleep(0.2)

            # Always delete the askpass script as soon as handshake succeeds or fails.
            self._cleanup_tmp_dir()

            if connected:
                self._last_error = None
                self._started_at = time.monotonic()
                return True

            if self._last_error is None:
                self._last_error = f"Timed out waiting for SSH tunnel on 127.0.0.1:{self._cfg.local_ollama_port}"
            self._stop_locked()
            self._failed_at = time.monotonic()
            return False

    def ensure_connected(self) -> bool:
        if self.is_alive():
            return True
        return self.start()

    def _stop_locked(self) -> None:
        if self._proc is not None:
            proc = self._proc
            self._proc = None
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except OSError:
                    pass
            if proc.stderr:
                try:
                    proc.stderr.close()
                except OSError:
                    pass
        self._cleanup_tmp_dir()
        self._started_at = None

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def status(self) -> dict[str, object]:
        alive = self.is_alive()
        uptime = round(time.monotonic() - self._started_at, 1) if (alive and self._started_at) else None
        return {
            "connected": alive,
            "local_port": self._cfg.local_ollama_port,
            "remote_host": self._cfg.ssh_host,
            "remote_port": self._cfg.ssh_port,
            "remote_ollama_port": self._cfg.remote_ollama_port,
            "default_model": self._cfg.ollama_model,
            "uptime_seconds": uptime,
            "last_error": self._last_error,
        }
