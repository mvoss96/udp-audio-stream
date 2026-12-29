"""Program uas-receive: plays into a WAV file as if the file were a sound output."""

import argparse
import select
import socket
from collections.abc import Callable, Iterator

import numpy as np

from .discovery import announce
from .net import clock, create_wav, local_address, read_wav
from .packets import PACKET_FRAMES, PACKET_US
from .playout import BLOCK_FRAMES, BLOCK_US, FADE_FRAMES
from .receiver import Receiver
from .security import new_code

DEFAULT_PORT = 6990
FADE_BLOCKS = FADE_FRAMES // BLOCK_FRAMES


def packets_of(voice: np.ndarray) -> Iterator[np.ndarray]:
    """Yield the first channel of a recording in packets, then silence."""
    for start in range(0, len(voice) - PACKET_FRAMES + 1, PACKET_FRAMES):
        yield voice[start : start + PACKET_FRAMES, 0]
    while True:
        yield np.zeros(PACKET_FRAMES, np.int16)


def run(
    sock: socket.socket,
    receiver: Receiver,
    write: Callable[[np.ndarray], None],
    once: bool = False,
    voice: Iterator[np.ndarray] | None = None,
) -> None:
    """Serve senders. Sound is written while a session is open; with `once`, return after the first one.

    `voice` yields the packets of the microphone.
    """
    sock.setblocking(False)
    due = clock()
    mic_due = due
    blocks_left = 0
    while True:
        select.select([sock], [], [], max(due - clock(), 0) / 1_000_000)
        while True:
            try:
                data, address = sock.recvfrom(2048)
            except BlockingIOError:
                break
            except ConnectionResetError:  # Windows reports here that an earlier answer was not deliverable
                continue
            receiver.receive(data, address, clock())
        receiver.tick(clock())

        while mic_due <= clock():
            if voice and receiver.is_recording:
                receiver.record(next(voice), mic_due - PACKET_US)
            mic_due += PACKET_US

        while due <= clock():
            block = receiver.render(due, due)
            due += BLOCK_US
            if receiver.is_open:
                blocks_left = FADE_BLOCKS
            elif blocks_left > 0:
                blocks_left -= 1
                if once and blocks_left == 0:
                    write(block)
                    return
            else:
                continue
            write(block)


def main() -> None:
    parser = argparse.ArgumentParser(description="Receive UDP Audio Stream and write the sound to a WAV file.")
    parser.add_argument("file", help="WAV file to write")
    parser.add_argument("--name", default=socket.gethostname(), help="name in the sender's list")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--outputs", type=int, choices=(1, 2), default=2)
    parser.add_argument("--max-gain", type=float, default=1.0, help="factor from 0 to 1 that limits the volume")
    parser.add_argument("--address", help="own IPv4 address, for computers with several network adapters")
    parser.add_argument(
        "--microphone", metavar="FILE", help="WAV file that takes the place of a microphone; needs --code"
    )
    parser.add_argument("--once", action="store_true", help="exit when the first session ends")
    parser.add_argument(
        "--code", nargs="?", const="new", help="let only senders with this code play; without a value, make up a code"
    )
    args = parser.parse_args()
    code = new_code() if args.code == "new" else args.code

    voice = packets_of(read_wav(args.microphone)) if args.microphone else None
    address = args.address or local_address()

    def send(data: bytes, to: tuple[str, int]) -> None:
        try:
            sock.sendto(data, to)
        except OSError:
            pass  # counts as a lost packet

    try:
        receiver = Receiver(send, args.outputs, max_gain=args.max_gain, code=code, has_mic=args.microphone is not None)
    except ValueError as error:
        parser.error(str(error))

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock, create_wav(args.file, args.outputs) as file:
        sock.bind((address, args.port))
        with announce(args.name, address, args.port, args.outputs, code is not None, voice is not None):
            print(f"{args.name} is ready at {address}:{args.port}" + (f", code {code}" if code else ""), flush=True)
            try:
                run(sock, receiver, lambda block: file.writeframesraw(block.tobytes()), args.once, voice)
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
