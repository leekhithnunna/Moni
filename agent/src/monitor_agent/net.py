"""The one place agent HTTP clients are made, so TLS settings apply everywhere.

MONITOR_CA_FILE adds trust in one extra CA (e.g. scripts/make_dev_cert.py's
ca.pem for a LAN server). Certificates are always verified; there is no
switch to turn verification off.
"""

from __future__ import annotations

import ssl

import httpx

from monitor_agent import config


def ssl_context() -> ssl.SSLContext:
    """System/certifi-style default trust, plus MONITOR_CA_FILE if set."""
    ctx = ssl.create_default_context()
    ca = config.settings.ca_file
    if ca is not None:
        if not ca.is_file():
            raise FileNotFoundError(f"MONITOR_CA_FILE not found: {ca}")
        ctx.load_verify_locations(cafile=str(ca))
    return ctx


def make_client() -> httpx.Client:
    return httpx.Client(timeout=config.settings.http_timeout, verify=ssl_context())
