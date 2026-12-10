"""Choosing where the workspace listens, as pure functions (no Streamlit, no argument parser), so the rules can be tested without starting anything.

THE ADDRESS IS THE FIRST DEFENCE. A server that listens on 'localhost' can only be reached from this computer. One that listens on your Tailscale address can only be reached through your
Tailscale network (not from the Wi-Fi, not from the internet). One that listens on 0.0.0.0 can be reached from every network this computer is on. The login (workspace/auth.py) is the second
defence; it does not replace choosing the address well.

RULES (plan_bind)
  nothing asked for        -> localhost (this computer only; no password needed)
  --tailscale              -> the IPv4 address Tailscale gave this computer (100.64.0.0/10), found with 'tailscale ip -4'; if it can not be found, it stops and says why
  --host <address>         -> that address, which must be an IP address (not a name) so that nothing can resolve it to somewhere unexpected
  0.0.0.0 or ::            -> refused unless --allow-all-interfaces is also given
  anything but localhost   -> refused unless a usable password is set
"""
from __future__ import annotations

import ipaddress
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from workspace import authcore as core

TAILSCALE_COMMANDS = ("tailscale",)


class LaunchError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


@dataclass(frozen=True)
class BindPlan:
    address: str                 # what Streamlit is told to listen on
    kind: str                    # 'local' | 'tailscale' | 'host' | 'all'
    urls: tuple = ()             # where to open it
    notes: tuple = field(default_factory=tuple)


def tailscale_paths(env=None) -> list:
    """The places a tailscale command might be: BZW_TAILSCALE if you set it (for an unusual install, and for tests - then nothing else is tried), otherwise the name on PATH and the
    standard Windows install folders."""
    env = os.environ if env is None else env
    if (env.get("BZW_TAILSCALE") or "").strip():
        return [env["BZW_TAILSCALE"].strip()]
    out = list(TAILSCALE_COMMANDS)
    for var in ("ProgramFiles", "ProgramFiles(x86)"):
        base = env.get(var)
        if base:
            out.append(str(Path(base) / "Tailscale" / "tailscale.exe"))
    return out


def parse_tailscale_output(text) -> str | None:
    """The first line of `tailscale ip -4` output that is a Tailscale address, or None."""
    for line in str(text or "").splitlines():
        s = line.strip()
        if s and core.is_tailscale_ip(s):
            return s
    return None


def find_tailscale_ip(runner=None, env=None) -> str:
    """The IPv4 address Tailscale gave this computer. runner(command_list) -> (returncode, stdout) can be replaced in tests. Raises LaunchError with the reason and the way out."""
    def run(cmd):
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return p.returncode, p.stdout
    runner = runner or run
    tried, last_error = [], ""
    for exe in tailscale_paths(env):
        try:
            code, out = runner([exe, "ip", "-4"])
        except FileNotFoundError:
            tried.append(exe)
            continue
        except Exception as e:                                      # noqa: BLE001
            last_error = f"{type(e).__name__}"
            continue
        ip = parse_tailscale_output(out)
        if code == 0 and ip:
            return ip
        last_error = "tailscale ran but gave no Tailscale address (is it signed in and connected?)"
    if tried and not last_error:
        raise LaunchError("Tailscale is not installed (no tailscale command was found). Install it from tailscale.com/download on this PC and on your phone, sign in to the same account on both, "
                          "then run this again. Or give the address yourself:  --host 100.x.y.z")
    raise LaunchError((last_error or "The Tailscale address could not be found") + ". Open the Tailscale app, make sure it is connected, then run this again. Or give the address yourself:  --host 100.x.y.z")


def plan_bind(tailscale: bool = False, host: str | None = None, allow_all: bool = False, settings: core.Settings | None = None, port: int = 8502,
              runner=None, env=None) -> BindPlan:
    """Decide where to listen (see the module notes). Raises LaunchError for anything that must not happen."""
    if tailscale and host:
        raise LaunchError("Give either --tailscale or --host, not both.")
    if not tailscale and not host:
        return BindPlan("localhost", "local", (f"http://localhost:{port}",), ())
    notes = []
    if tailscale:
        address, kind = find_tailscale_ip(runner, env), "tailscale"
    else:
        try:
            ip = ipaddress.ip_address(host.strip())
        except ValueError:
            raise LaunchError(f"'{host}' is not an IP address. Give the address itself (for example 100.101.102.103), not a name: a name can point somewhere you did not expect.")
        address = str(ip)
        if ip.is_unspecified:
            if not allow_all:
                raise LaunchError(f"{address} means 'every network this computer is on' (home Wi-Fi, a café, a VPN). That is almost never what you want. Use --tailscale, or give one address with "
                                  "--host. If you really mean all interfaces, add --allow-all-interfaces.")
            kind = "all"
            notes.append("LISTENING ON EVERY NETWORK INTERFACE. Anyone who can reach this computer on any network can see the sign-in page.")
        elif ip.is_loopback:
            return BindPlan(address, "local", (f"http://{'[' + address + ']' if ip.version == 6 else address}:{port}",), ())
        else:
            kind = "tailscale" if core.is_tailscale_ip(address) else "host"
            if kind == "host":
                notes.append(f"{address} is not a Tailscale address: anyone on that network can reach the sign-in page, and the connection is not encrypted.")
    if settings is None or not settings.present:
        raise LaunchError("This would make the workspace reachable from other devices, and no password is set. Run  python scripts/set_password.py  first, then run this again.")
    if settings.problem:
        raise LaunchError(f"The password setting is damaged ({settings.problem}). Run  python scripts/set_password.py --replace  first.")
    shown = f"[{address}]" if ":" in address else address
    urls = (f"http://{shown}:{port}",) if kind != "all" else (f"http://localhost:{port}", f"http://<this computer's address>:{port}")
    return BindPlan(address, kind, urls, tuple(notes))
