"""On/off switches for the bots, read from environment variables (the VM's /opt/polyscript/.env in the cloud).

A disabled bot does not exit: the containers run with `--restart unless-stopped`, so an exit would restart
it in a loop. It idles instead, doing nothing, until it is stopped. The env file is only read when the
container starts, so after changing a flag recreate the container (redeploy, or docker rm + run).
"""
import os
import signal
import time

TURNAROUND_BOT = "TURNAROUND_BOT_ENABLED"   # default on: it is the bot that has always run
JUMP_BOT = "JUMP_BOT_ENABLED"               # default off


def is_enabled(name, default):
    """True/false from the env var; empty or unset gives the default. 1/true/yes/on (any case) mean on."""
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def idle_until_stopped(name, log=print):
    """Do nothing until SIGTERM/SIGINT (docker stop), so a disabled bot's container stays up quietly."""
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    log(f"disabled: {name} is not true; idling. Set {name}=1 and recreate the container to run it.")
    while not stop:
        time.sleep(1)
    log("stopped")
