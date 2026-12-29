"""Program uas-send: plays a WAV file on one or more receivers."""

import argparse
import socket
import sys
import time
import wave

import numpy as np

from .discovery import Found, find
from .net import clock, create_wav, local_address, read_wav
from .packets import PACKET_FRAMES, PACKET_US, VERSION
from .playout import BLOCK_US
from .sender import Connection, ConnectionState, Sender

MAX_BACKLOG = 20  # packets
VOICE_DSCP = 56


class Link:
    """Socket and connection to one receiver. The sound of its microphone goes to `recording`."""

    def __init__(
        self,
        sender: Sender,
        name: str,
        address: tuple[str, int],
        part: str,
        volume: float,
        code: str | None = None,
        recording: wave.Wave_write | None = None,
    ):
        self.name = name
        self._recording = recording
        self._recording_due = clock()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if sys.platform != "win32":  # Windows refuses this value here and needs its qWAVE library instead
            self._socket.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, VOICE_DSCP << 2)
        self._socket.connect(address)
        self._socket.setblocking(False)
        self.connection: Connection = sender.connect(self._send, clock(), part, volume, code, recording is not None)

    def _send(self, data: bytes) -> None:
        try:
            self._socket.send(data)
        except OSError:
            pass  # counts as a lost packet

    def record(self) -> None:
        """Write the microphone's sound up to now."""
        while self._recording and self._recording_due <= clock():
            block = self.connection.microphone.render(self._recording_due)
            self._recording.writeframesraw(block.tobytes())
            self._recording_due += BLOCK_US

    def receive(self) -> None:
        while True:
            try:
                data = self._socket.recv(2048)
            except BlockingIOError:
                return
            except ConnectionError:  # nobody listens there; the connection notices by its own time limits
                continue
            self.connection.receive(data, clock())


def play(sender: Sender, links: list[Link], samples: np.ndarray) -> None:
    """Send all samples in real time, then stop the receivers. Return early when no receiver is left."""
    while any(link.connection.state is ConnectionState.OPENING for link in links):
        _exchange(sender, links)
        time.sleep(0.005)

    due = clock()
    packets = len(samples) // PACKET_FRAMES
    number = 0
    while number < packets and any(link.connection.state is ConnectionState.STREAMING for link in links):
        time.sleep(max(due - clock(), 0) / 1_000_000)
        backlog = (clock() - due) // PACKET_US
        if backlog > MAX_BACKLOG:
            sender.skip(backlog)
            number += backlog
            due += backlog * PACKET_US
            continue
        _exchange(sender, links)
        sender.write(samples[number * PACKET_FRAMES : (number + 1) * PACKET_FRAMES], clock())
        number += 1
        due += PACKET_US

    # The receivers still have to play what is on its way
    end = clock() + sender.delay_us
    while clock() < end:
        _exchange(sender, links)
        time.sleep(0.005)
    for link in links:
        if link.connection.state is not ConnectionState.CLOSED:
            link.connection.close(clock())
    while sender.connections:
        _exchange(sender, links)
        time.sleep(0.005)


def _exchange(sender: Sender, links: list[Link]) -> None:
    for link in links:
        link.receive()
        link.record()
    sender.tick(clock())


def choose(target: str, receivers: list[Found]) -> Found:
    """Return the receiver with this name or id."""
    matches = [found for found in receivers if target in (found.name, found.id)]
    if len(matches) != 1:
        raise SystemExit(f"{len(matches)} receivers are called {target}")
    if matches[0].version != VERSION:
        raise SystemExit(f"{target} speaks protocol version {matches[0].version}, this program {VERSION}")
    return matches[0]


def main() -> None:
    parser = argparse.ArgumentParser(description="Play a WAV file on UDP Audio Stream receivers.")
    parser.add_argument("file", nargs="?", help="WAV file, 48 kHz and 16 bit; without it, list the receivers")
    parser.add_argument(
        "receivers",
        nargs="*",
        metavar="receiver[=part]",
        help="name or id, and what it plays: stereo, mono, left, right or the number of a channel in the file",
    )
    parser.add_argument(
        "--code", action="append", default=[], metavar="receiver=code", help="code of a receiver; may be repeated"
    )
    parser.add_argument(
        "--microphone",
        action="append",
        default=[],
        metavar="receiver=file",
        help="WAV file for the sound of a receiver's microphone; may be repeated",
    )
    parser.add_argument("--volume", type=float, default=0.25, help="factor from 0 to 1")
    parser.add_argument(
        "--delay", type=int, help="delay in milliseconds, 20 to 150; without it, the shortest the network allows"
    )
    parser.add_argument("--address", help="own IPv4 address, for computers with several network adapters")
    args = parser.parse_args()
    if not 0 <= args.volume <= 1 or args.delay is not None and not 20 <= args.delay <= 150:
        parser.error("volume or delay is out of range")

    found = find(args.address or local_address())
    if args.file is None:
        for receiver in found:
            notes = ("  needs a code" if receiver.needs_code else "") + ("  microphone" if receiver.has_mic else "")
            print(
                f"{receiver.name}  id {receiver.id}  outputs {receiver.outputs}  "
                f"{receiver.address}:{receiver.port}{notes}"
            )
        return
    if not args.receivers:
        parser.error("name at least one receiver")

    codes = dict(entry.rpartition("=")[::2] for entry in args.code)
    recordings = {name: create_wav(file, 1) for name, _, file in (entry.partition("=") for entry in args.microphone)}
    samples = read_wav(args.file)
    sender = Sender(samples.shape[1], None if args.delay is None else args.delay * 1000)
    links = []
    for argument in args.receivers:
        target, _, part = argument.partition("=")
        receiver = choose(target, found)
        part = part or ("stereo" if receiver.outputs == 2 else "mono")
        try:
            address = (receiver.address, receiver.port)
            links.append(
                Link(sender, receiver.name, address, part, args.volume, codes.get(target), recordings.get(target))
            )
        except ValueError as error:
            parser.error(str(error))

    try:
        play(sender, links, samples)
    except KeyboardInterrupt:
        for link in links:
            link.connection.close(clock())
        while sender.connections:
            sender.tick(clock())
            time.sleep(0.005)

    for recording in recordings.values():
        recording.close()
    for link in links:
        status = link.connection.status
        counts = f"{status.gaps} gaps, {status.packets_late} late packets" if status else "no report"
        print(f"{link.name}: {link.connection.reason}, {counts}")
    print(f"delay {sender.delay_us / 1000:.0f} ms")


if __name__ == "__main__":
    main()
