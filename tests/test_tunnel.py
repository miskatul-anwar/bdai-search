"""A slow or failing connection to the AI server must not hold up the rest of the app."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
import threading
import time

from app import tunnel as tunnel_module
from app.config import settings
from app.tunnel import PASSWORD_VAR, SSHOllamaTunnel, write_askpass


def make(monkeypatch) -> tuple[SSHOllamaTunnel, list]:
    """A tunnel whose ssh process runs but never opens the port."""
    started: list = []
    real = subprocess.Popen

    def fake(cmd, **kwargs):
        started.append(real([sys.executable, "-c", "import time; time.sleep(30)"], stderr=subprocess.PIPE))
        return started[-1]

    monkeypatch.setattr(tunnel_module.subprocess, "Popen", fake)
    cfg = dataclasses.replace(settings, ssh_host="h", ssh_user="u", ssh_password="p", local_ollama_port=11498)
    return SSHOllamaTunnel(cfg), started


def test_checking_the_connection_does_not_wait_for_an_attempt(monkeypatch) -> None:
    tunnel, started = make(monkeypatch)
    attempt = threading.Thread(target=tunnel.start, args=(3.0,))
    attempt.start()
    while not started:
        time.sleep(0.01)
    begin = time.monotonic()
    assert tunnel.is_alive() is False
    assert time.monotonic() - begin < 0.5
    attempt.join()


def test_waiting_requests_share_a_failed_attempt(monkeypatch) -> None:
    tunnel, started = make(monkeypatch)
    threads = [threading.Thread(target=tunnel.start, args=(1.0,)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(started) == 1
    assert "Timed out" in (tunnel.last_error or "")


def test_password_helper_prints_the_password_exactly_and_does_not_store_it(tmp_path) -> None:
    password = "a@b!c%PATH%^&|<>'\"$x"
    helper = write_askpass(tmp_path)
    result = subprocess.run([str(helper), "prompt"], env={**os.environ, PASSWORD_VAR: password}, capture_output=True, text=True)
    assert result.stdout.rstrip("\n") == password
    assert password not in helper.read_text()
