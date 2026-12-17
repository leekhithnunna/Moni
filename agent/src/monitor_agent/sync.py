"""Push buffered events to the server (POST /events).

Only events recorded for the logged-in user are sent, and only while logged
in. A batch is marked synced only on HTTP 2xx, and a row that changed mid-upload
stays pending (buffer.mark_synced), so a closed event is always re-sent.
Network errors leave everything queued for the next round (offline-safe).
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import httpx

from monitor_agent import auth, buffer, net
from monitor_agent.config import settings

log = logging.getLogger(__name__)


class SyncStopped(Exception):
    """The server rejected the token; the agent has been logged out."""


def _post(
    client: httpx.Client, token: str, events: list[buffer.QueuedEvent]
) -> httpx.Response:
    return client.post(
        f"{settings.server_url}/events",
        json=[e.to_upload() for e in events],
        headers={"Authorization": f"Bearer {token}"},
    )


def _send_individually(
    client: httpx.Client,
    token: str,
    events: list[buffer.QueuedEvent],
    db_path: Path | None,
) -> int:
    """After a 422 on a batch: send one by one so a single bad event can't block
    the queue. Events the server rejects are marked -1 and kept locally."""
    sent = 0
    for event in events:
        resp = _post(client, token, [event])
        if resp.status_code == 422:
            log.error(
                "Server rejected event %s: %s", event.client_event_id, resp.text[:300]
            )
            buffer.mark_synced([event], db_path, status=buffer.SYNC_REJECTED)
            continue
        resp.raise_for_status()
        sent += buffer.mark_synced([event], db_path)
    return sent


def _check_login(client: httpx.Client, token: str, db_path: Path | None) -> None:
    """Nothing to upload: still ask the server whether this login is alive, so an
    admin's force-logout stops recording within one SYNC_INTERVAL."""
    try:
        resp = client.get(
            f"{settings.server_url}/api/me",
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.HTTPError as exc:
        log.debug("Login check skipped (server unreachable): %s", exc)
        return
    if resp.status_code == 401:
        buffer.set_logged_out(db_path)
        raise SyncStopped("Server ended this login (logout, revoke or expiry).")


def sync_once(client: httpx.Client, db_path: Path | None = None) -> int:
    """Upload all pending events for the logged-in user. Returns how many were marked synced.

    Raises httpx.HTTPError when the server can't be reached (try again later),
    and SyncStopped when the server says the token is no longer valid.
    """
    session = auth.current_session(db_path)
    if session is None:
        return 0
    owner, token = session
    total = 0
    while True:
        batch = buffer.get_unsynced(owner, settings.sync_batch_size, db_path)
        if not batch:
            if total == 0:
                _check_login(client, token, db_path)
            return total
        resp = _post(client, token, batch)
        if resp.status_code == 401:
            buffer.set_logged_out(db_path)
            raise SyncStopped(
                "Server ended this login (logout, revoke, password change or expiry)."
            )
        if resp.status_code == 422:
            total += _send_individually(client, token, batch, db_path)
            continue
        resp.raise_for_status()
        marked = buffer.mark_synced(batch, db_path)
        total += marked
        if marked == 0:
            return total  # everything changed mid-upload; pick it up next round


class SyncThread(threading.Thread):
    """Calls sync_once every SYNC_INTERVAL seconds until stop() is called."""

    def __init__(self, db_path: Path | None = None) -> None:
        super().__init__(name="monitor-sync", daemon=True)
        self.db_path = db_path
        self._stop_event = threading.Event()

    def run(self) -> None:
        with net.make_client() as client:
            while not self._stop_event.is_set():
                self.sync_now(client)
                self._stop_event.wait(settings.sync_interval)

    def sync_now(self, client: httpx.Client) -> None:
        try:
            sent = sync_once(client, self.db_path)
            if sent:
                log.info("Synced %d event(s) to %s", sent, settings.server_url)
        except SyncStopped as exc:
            log.warning("%s Recording stopped; log in again to resume.", exc)
        except httpx.HTTPError as exc:
            log.warning(
                "Sync failed, will retry in %ss: %s", settings.sync_interval, exc
            )
        except Exception:
            log.exception("Unexpected sync error; will retry")

    def stop(self) -> None:
        self._stop_event.set()
