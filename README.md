# UDP Audio Stream

A small protocol for wireless speakers in the home network: uncompressed sound over UDP with a delay well below 100 ms,
and several speakers in step. This repository holds the [specification](docs/protocol.md), a reference sender and a
reference receiver in Python.

**Status: draft.** The packet layouts can still change.

## What it does

- One sender, any number of receivers. Each receiver gets one or two channels, so stereo pairs and surround speakers work.
- Receivers that read the same clock, such as the clock of the Wi-Fi access point, play the same frame at the same time.
- Receivers are found with mDNS (`_udpaudio._udp`).
- A receiver can require a code. Then the sound is encrypted (AES-128-GCM), and only senders with the code can play.
- A receiver with a code can have a microphone, for headsets. It is sent back encrypted, and only to a sender that asks.
- 48 kHz, 16 bit, packets of 5 ms. Lost packets are faded out, never repeated.

## Try it

Python 3.11 or newer. The receiver writes what it would play into a WAV file, so nothing is audible and the result can
be compared with the source.

```
pip install .

uas-receive left.wav  --name "Desk left"  --port 6990 --outputs 1
uas-receive right.wav --name "Desk right" --port 6991 --outputs 1

uas-send                                              # list the receivers
uas-send music.wav "Desk left=left" "Desk right=right" --volume 0.5
```

The source must be a WAV file with 48 kHz and 16 bit. After the `=` stands what a receiver plays: `stereo`, `mono`,
`left`, `right` or the number of a channel in the file. End a receiver with Ctrl+C.

With `--code` at the end, a receiver makes up a code and prints it. The sender needs it to play there:

```
uas-receive left.wav --name "Desk left" --outputs 1 --code
uas-send music.wav "Desk left=left" --code "Desk left=K7QF-0112-3456-789A"
```

Pass the printed code to `--code` of the receiver to keep it for the next start.

`--microphone` adds the way back. The receiver sends a WAV file in place of a real microphone, and the sender writes what
arrives into another one:

```
uas-receive heard.wav --name Headset --microphone voice.wav --code
uas-send music.wav Headset --code Headset=K7QF-0112-3456-789A --microphone Headset=recorded.wav
```

## Code

| File in `src/uas` | Content |
| --- | --- |
| `packets.py` | the seven messages |
| `receiver.py` | session rules of the receiver |
| `playout.py` | buffer, drift correction and fades of the receiver |
| `sender.py` | connections, schedule and channels of the sender |
| `microphone.py` | buffer of the sender for a receiver's microphone |
| `schedule.py` | how a schedule follows the measured arrivals, for both directions |
| `security.py` | codes, keys, tags and encryption |
| `discovery.py` | mDNS |
| `receive.py`, `send.py` | the two programs with their sockets |

`packets.py`, `receiver.py`, `playout.py`, `sender.py` and `microphone.py` use neither sockets nor a clock of their own: packets and times
are passed in. The tests use this to run sender and receivers in virtual time, with jitter, loss, stalls and clocks that
run wrong, and to attack both sides with forged packets.

```
pip install pytest
python -m pytest
```

## Limits of the reference programs

- Codes on the command line are visible to other programs on the same computer.
- The receiver uses the computer's own clock. Two of them follow their schedules independently and are not a shared clock
  group.
- On Windows the sender does not mark its packets as voice. Windows refuses DSCP 56 through the normal socket option and
  needs its qWAVE library for it.
- The receiver has no audio output and no real microphone, only WAV files.

## License

MIT
