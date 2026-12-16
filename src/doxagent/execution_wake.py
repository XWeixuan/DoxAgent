"""Best-effort post-commit hints. Durable work is always read from SQLite."""
import asyncio
import socket
import sys
from pathlib import Path


def address(journal, lane):
    return str(Path(journal.path).with_suffix("." + lane + ".sock"))


def notify(journal, lane):
    if sys.platform != "linux" or not hasattr(journal, "path"):
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(b"1", address(journal, lane))
    except OSError:
        pass  # Receiver down or already has pending signals.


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
                import logging
                logging.getLogger(__name__).warning("wake unavailable for %s", lane)

    def datagram_received(self, data, addr):
        self.event.set()

    async def wait(self, seconds):
        try:
            await asyncio.wait_for(self.event.wait(), seconds)
        except TimeoutError:
            pass
        self.event.clear()

    def close(self):
        if self.transport:
            self.transport.close()
