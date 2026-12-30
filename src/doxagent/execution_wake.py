"""Best-effort post-commit hints. Durable work is always read from SQLite."""
import asyncio
import logging
import socket
import sys
import time
from pathlib import Path

_failures = {}


def address(journal, lane):
    return str(Path(journal.path).with_suffix("." + lane + ".sock"))


def notify(journal, lane):
    if sys.platform != "linux" or not hasattr(journal, "path"):
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(b"1", address(journal, lane))
        return True
    except OSError as exc:
        now = time.monotonic()
        last, count = _failures.get(lane, (-60, 0))
        if now - last >= 60:
            logging.getLogger(__name__).warning(
                "wake_send_failed lane=%s errno=%s count=%s", lane, exc.errno, count + 1)
            last, count = now, -1
        _failures[lane] = last, count + 1
        return False  # The durable scan remains authoritative.


class Wake(asyncio.DatagramProtocol):
    def __init__(self):
        self.event = asyncio.Event()
        self.transport = None

    async def bind(self, journal, lane):
        if sys.platform == "linux" and hasattr(journal, "path"):
            # Caller holds this lane's exclusive process lock.
            path = address(journal, lane)
            try:
                if Path(path).is_socket():
                    Path(path).unlink()
                self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                    lambda: self, local_addr=path, family=socket.AF_UNIX
                )
            except OSError:
                logging.getLogger(__name__).warning("wake unavailable for %s", lane)

    async def repair(self, journal, lane):
        if sys.platform == "linux" and (not self.transport or self.transport.is_closing()
                                      or not Path(address(journal, lane)).is_socket()):
            self.close()
            await self.bind(journal, lane)

    def datagram_received(self, data, addr):
        self.event.set()

    async def wait(self, seconds):
        try:
            await asyncio.wait_for(self.event.wait(), seconds)
        except TimeoutError:
            pass
        signalled = self.event.is_set()
        self.event.clear()
        return signalled

    def close(self):
        if self.transport:
            self.transport.close()
            self.transport = None
