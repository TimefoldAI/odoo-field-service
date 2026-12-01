"""Open a Cloudflare quick tunnel to the receiver and read its public URL.

A quick tunnel needs no Cloudflare account. Its URL changes at each start.
Cloudflare provides quick tunnels for tests, not for production use.

``cloudflared`` is used when it is installed. Otherwise the official image
runs through Docker.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

_logger = logging.getLogger(__name__)

#: cloudflared prints the URL of the quick tunnel in its start-up output.
_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")

CLOUDFLARED_IMAGE = "cloudflare/cloudflared:2026.11.0"
STARTUP_TIMEOUT = 60


class TunnelError(RuntimeError):
    """The tunnel could not be opened."""


@dataclass
class Tunnel:
    url: str
    process: subprocess.Popen
    #: Name of the container when the tunnel runs through Docker.
    container: str | None = field(default=None)

    def stop(self) -> None:
        """Stop the tunnel process, and the container if there is one.

        The end of the ``docker run`` client does not always stop the
        container, so the container is stopped by name.
        """
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
        if self.container and shutil.which("docker"):
            subprocess.run(
                ["docker", "stop", "--timeout", "5", self.container],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )


def _command(port: int) -> tuple[list[str], str, str | None]:
    """Return the cloudflared command, how it runs, and the container name if any."""
    if shutil.which("cloudflared"):
        return (
            ["cloudflared", "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
            "cloudflared",
            None,
        )
    if shutil.which("docker"):
        name = f"timefold-fsm-tunnel-{os.getpid()}"
        if sys.platform.startswith("linux"):
            # On Linux the container uses the host network, so it reaches a
            # receiver that listens on 127.0.0.1.
            network = ["--network", "host"]
            target = f"http://127.0.0.1:{port}"
        else:
            # Docker Desktop routes host.docker.internal to the host.
            network = ["--add-host", "host.docker.internal:host-gateway"]
            target = f"http://host.docker.internal:{port}"
        return (
            ["docker", "run", "--rm", "--name", name, *network, CLOUDFLARED_IMAGE,
             "tunnel", "--no-autoupdate", "--url", target],
            "docker",
            name,
        )
    raise TunnelError(
        "Could not open a tunnel: cloudflared and Docker are not installed.\n"
        "  Install cloudflared\n"
        "  (https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/"
        "downloads/)\n"
        "  or Docker (https://docs.docker.com/get-docker/).\n"
        "  Alternative: run 'timefold-fsm serve', expose it with a tool of your choice,\n"
        "  and run 'timefold-fsm button --url <public URL>'."
    )


def start(port: int, *, timeout: int = STARTUP_TIMEOUT) -> Tunnel:
    """Open a quick tunnel to ``port``. Return it when its URL is known."""
    command, how, container = _command(port)
    _logger.info("starting the tunnel with %s", how)
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    found: dict[str, str] = {}

    def read() -> None:
        for line in process.stdout:  # type: ignore[union-attr]
            match = _URL.search(line)
            if match and "url" not in found:
                found["url"] = match.group(0)
            _logger.debug("cloudflared: %s", line.rstrip())

    reader = threading.Thread(target=read, daemon=True)
    reader.start()

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if "url" in found:
            return Tunnel(url=found["url"], process=process, container=container)
        if process.poll() is not None:
            if container and shutil.which("docker"):
                subprocess.run(["docker", "rm", "-f", container],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            raise TunnelError(
                f"The tunnel stopped at once (exit code {process.returncode}). "
                f"Run the command yourself to see its output:\n  {' '.join(command)}"
            )
        time.sleep(0.3)

    Tunnel(url="", process=process, container=container).stop()
    raise TunnelError(
        f"The tunnel did not report a URL in {timeout} s.\n"
        "  Make sure that this network can reach Cloudflare."
    )
