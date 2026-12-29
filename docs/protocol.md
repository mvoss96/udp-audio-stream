# UDP Audio Stream, protocol version 1

UDP Audio Stream (UAS) carries uncompressed audio from one sender to any number of receivers in a local network, with
a delay well below 100 ms. Receivers that read the same clock play in step. A receiver can be a single speaker, one
half of a stereo pair, a surround speaker or a headphone amplifier.

**Status: draft.** The packet layouts can still change.

Contents: [Roles](#1-roles) · [Common rules](#2-common-rules) · [Discovery](#3-discovery) ·
[Messages](#4-messages) · [Session](#5-session) · [Clock and schedule](#6-clock-and-schedule) ·
[Playback](#7-playback) · [Network](#8-network) · [Security](#9-security) · [Example packets](#10-example-packets)

## 1. Roles

| | Must | Is free to choose |
| --- | --- | --- |
| **Receiver** | announce itself, keep the session rules, name its clock, play every frame at its play time, report arrival times | hardware, operating system, Wi-Fi or cable, kind of audio output |
| **Sender** | keep the session rules, send one packet per receiver every 5 ms, give all receivers of a clock group the same play time for the same frame, react to clock breaks | source of the sound, which receiver plays which channel, how it computes the play times, user interface |

A receiver never learns whether its channel is left, right or a rear speaker. It only knows how many channels it gets.

## 2. Common rules

1. **Transport:** UDP over IPv4, unicast. The receiver listens on the port that it announces; the default is 6990. The
   sender uses one socket per receiver. The receiver answers to the address and port that `OPEN` came from.
2. **Byte order:** little-endian. Every field lies on a multiple of its size, so the layouts can be used as plain
   structures without packing.
3. **Header:** every message starts with the same four bytes.

   | Offset | Type | Field | Value |
   | --- | --- | --- | --- |
   | 0 | `uint8[2]` | `magic` | `UA` (0x55, 0x41) |
   | 2 | `uint8` | `version` | 1 |
   | 3 | `uint8` | `type` | 1 `OPEN`, 2 `ACCEPT`, 3 `REJECT`, 4 `CLOSE`, 5 `AUDIO`, 6 `STATUS` |

4. **Strict checks:** a message with the wrong magic, an unknown type or a length that does not match its type exactly
   is dropped without an answer. Padding is sent as 0 and not checked.
5. **Versions:** both sides must have the same version. Every change of a layout raises it. Only the four header bytes,
   the `nonce` at offset 4 of `OPEN` and `REJECT`, and the layout of `REJECT` stay the same in all versions.
6. **Audio format:** 48000 Hz, 16 bit signed, 240 frames (5 ms) per packet, one or two channels. A *frame* is one
   sample of every channel. The *frame time* of frame *n* is *n* × 1,000,000 / 48,000 µs, rounded down.
7. **Times** are microseconds in the receiver's clock.

## 3. Discovery

Receivers announce the service `_udpaudio._udp` with mDNS. Senders search for it and announce nothing. The instance name
is the name to show to the user. The port is the one in the SRV record.

| TXT key | Required | Example | Meaning |
| --- | --- | --- | --- |
| `id` | yes | `a1b2c3d4e5f6` | 12 hex digits, unique and permanent, for example the hardware address. Survives a change of name or address. |
| `ver` | yes | `1` | protocol version |
| `out` | yes | `2` | number of audio outputs, 1 or 2 |
| `model` | no | `Desk speaker` | model, for display |
| `fw` | no | `0.1.0` | software version of the receiver, for display |

A sender ignores receivers with a missing or unusable required key, and ignores unknown keys. It recognizes a receiver
by `id`, not by name. State such as "is playing" is not announced, because mDNS answers can be cached for a long time.
A running session does not depend on discovery.

## 4. Messages

### OPEN, sender to receiver, 24 bytes

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 1 |
| 4 | `uint32` | `nonce` | random number of this connection attempt |
| 8 | `uint32` | `sample_rate` | 48000 |
| 12 | `uint16` | `packet_frames` | 240 |
| 14 | `uint8` | `channels` | 1 or 2, at most `out` of the receiver |
| 15 | `uint8` | `bits` | 16 |
| 16 | `uint8[8]` | padding | makes the message as long as its answer |

### ACCEPT, receiver to sender, 24 bytes

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 2 |
| 4 | `uint32` | `nonce` | from `OPEN` |
| 8 | `uint32` | `session` | random number of the receiver, never 0 |
| 12 | `uint16` | `clock_epoch` | counter, raised at every break of the receiver's clock |
| 14 | `uint8[6]` | `clock_id` | identifies the clock, see [6.1](#61-the-receivers-clock) |
| 20 | `uint8` | `outputs` | number of audio outputs |
| 21 | `uint8[3]` | padding | |

### REJECT, receiver to sender, 12 bytes

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 3, `version` is the receiver's own |
| 4 | `uint32` | `nonce` | from `OPEN` |
| 8 | `uint8` | `reason` | 1 `VERSION`: other protocol version. 2 `FORMAT`: format or number of channels not possible |
| 9 | `uint8[3]` | padding | |

### CLOSE, both directions, 12 bytes

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 4 |
| 4 | `uint32` | `session` | the session that ends |
| 8 | `uint8` | `reason` | 1 `STOPPED`: the sender stops. 2 `TAKEN_OVER`: another sender uses the receiver now. 3 `NO_SESSION`: the receiver does not know this session |
| 9 | `uint8[3]` | padding | |

`STOPPED` and `TAKEN_OVER` are sent three times, 20 ms apart, because nobody confirms them.

### AUDIO, sender to receiver, 32 bytes + sound

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 5 |
| 4 | `uint32` | `session` | from `ACCEPT` |
| 8 | `uint64` | `frame` | number of the first frame since the start of the stream, a multiple of 240 |
| 16 | `int64` | `play_time` | when `frame` leaves the receiver's output. 0: not known yet, the packet is not played but its arrival is measured |
| 24 | `uint16` | `clock_epoch` | the epoch that `play_time` belongs to: the last one that the receiver reported |
| 26 | `uint8` | `channels` | as in `OPEN` |
| 27 | `uint8[5]` | padding | |
| 32 | `int16[]` | `samples` | 240 × `channels` values, channels alternating, left first |

### STATUS, receiver to sender, 56 bytes

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 6 |
| 4 | `uint32` | `session` | |
| 8 | `uint16` | `clock_epoch` | current epoch |
| 10 | `uint8[6]` | `clock_id` | as in `ACCEPT` |
| 16 | `uint64` | `echo_frame` | `frame` of the fastest packet since the last `STATUS`: the valid packet with the smallest arrival time minus frame time. 2⁶⁴ − 1: none |
| 24 | `int64` | `echo_rx_time` | arrival time of that packet |
| 32 | `uint32` | `packets_received` | valid `AUDIO` packets since the session began |
| 36 | `uint32` | `packets_late` | playable packets that arrived too late for their first frame |
| 40 | `uint32` | `gaps` | interruptions of the sound since the session began |
| 44 | `uint32` | `concealed_frames` | frames played as fade-out or silence because sound was missing |
| 48 | `int32` | `min_margin_us` | smallest reserve of the playable packets since the last `STATUS`: the time left before the first frame is handed to the audio output, negative when late. 2³¹ − 1: no playable packet |
| 52 | `int16` | `rate_ppm` | how much the sound is being stretched (+) or compressed (−) |
| 54 | `int8` | `rssi_dbm` | signal strength, 0: unknown |
| 55 | `uint8` | `state` | 1 `OPEN`: no playable sound. 2 `PLAYING` |

The counters only rise, so a lost `STATUS` does no harm.

## 5. Session

```mermaid
sequenceDiagram
    participant S as Sender
    participant R as Receiver
    S->>R: OPEN (nonce)
    R->>S: ACCEPT (session, clock_id, clock_epoch)
    loop about 300 ms
        S->>R: AUDIO (play_time = 0), every 5 ms
        R->>S: STATUS (echo_frame, echo_rx_time), every 100 ms
    end
    loop while sound is sent
        S->>R: AUDIO (play_time), every 5 ms
        R->>S: STATUS, every 100 ms
    end
    S->>R: CLOSE (STOPPED), 3 times
```

| Time limit | Value | Side |
| --- | --- | --- |
| repeat `OPEN` | every 100 ms | sender |
| give up `OPEN` | after 3 s | sender |
| `STATUS` | every 100 ms, from the first valid `AUDIO` to the end of the session | receiver |
| session expires | 5 s without a valid packet from the sender | receiver |
| receiver counts as lost | 5 s without `STATUS`, from the first `AUDIO` on | sender |
| ignore the `nonce` of a displaced sender | 5 s | receiver |
| `state` returns to `OPEN` | 500 ms without playable `AUDIO` | receiver |

### 5.1 Receiver

1. Without a valid clock, for example before the Wi-Fi is connected, the receiver does not answer `OPEN`.
2. An `OPEN` of another version is answered with `REJECT(VERSION)`, if it has at least 12 bytes. An `OPEN` with an
   unsupported format is answered with `REJECT(FORMAT)`.
3. Any other `OPEN` starts a session: a new random `session`, bound to the sender's address and port.
4. A repeated `OPEN` with the address and `nonce` of the running session is answered with the same `ACCEPT` again.
5. An `OPEN` from another address or with another `nonce` replaces the running session. The displaced sender gets
   `CLOSE(TAKEN_OVER)`. Its `nonce` is ignored for 5 s, so that a late repetition cannot win the receiver back.
6. `AUDIO` and `CLOSE` only count when `session`, address and port are those of the session. `AUDIO` with an unknown
   `session` is answered with `CLOSE(NO_SESSION)`, at most once per second.
7. `AUDIO` is *valid* when `channels` matches and `frame` is a multiple of 240. It is *playable* when, in addition,
   `clock_epoch` is the current one, `play_time` is not 0 and lies between 1 s in the past and the length of the
   receiver's buffer in the future.

### 5.2 Sender

| State | Event | Reaction |
| --- | --- | --- |
| opening | `ACCEPT` with the own `nonce` | start sending `AUDIO` |
| opening | `REJECT`, or 3 s without an answer | end |
| streaming | `STATUS` | update measurement and schedule |
| streaming | `CLOSE(TAKEN_OVER)` | end, without another attempt: otherwise two senders would fight |
| streaming | `CLOSE(NO_SESSION)`, or 5 s without `STATUS` | end: connection lost |
| streaming | the user stops | `CLOSE(STOPPED)` |

The stream runs on during silence. A `STATUS` whose `packets_received` is lower than in the one before was overtaken on
the way and is ignored.

## 6. Clock and schedule

### 6.1 The receiver's clock

A receiver has one clock: a microsecond counter that runs evenly. `clock_id` tells where it comes from.

| Clock | `clock_id` |
| --- | --- |
| clock of the Wi-Fi access point (TSF, the time in its beacons) | BSSID of the access point |
| another shared clock, for example PTP | an id of that clock |
| the receiver's own counter | six zero bytes |

Equal `clock_id` means equal clock; those receivers form a **clock group**. Receivers with six zero bytes are never
grouped, each one is a group of its own.

### 6.2 Schedule

For every clock group the sender keeps one number, `start`:

`play_time(frame) = start + frame time of frame`

All receivers of a group get the same `play_time` for the same `frame`. That alone keeps them in step.

How the sender finds `start` is up to it. The reference sender does this:

1. Every `STATUS` yields `echo_rx_time` minus the frame time of `echo_frame`. The smallest of these values from the last
   5 s belongs to a packet that did not have to wait anywhere: the receiver's *fastest arrival*. A receiver counts as
   soon as it has delivered three values.
2. The largest fastest arrival in a group, plus the chosen delay, is the wanted `start`.
3. `start` follows it with at most 500 µs per second. If they are more than 2 ms apart, it jumps.

This follows the clock of the sound source without measuring the sender's clock or the way back. It requires that the
sender sends every packet as soon as its frames exist.

While a group has no `start`, the sender sends `play_time` 0. A receiver that joins a playing group gets the group's
`start` at once.

### 6.3 Clock breaks

The receiver raises `clock_epoch` when its clock jumps or is replaced, for example when it moves to another access
point. From then on, packets with the old epoch are not playable. The sender sees the new epoch in the next `STATUS`,
discards the receiver's arrival values, assigns it to the group of its new `clock_id`, writes the new epoch into its
packets and sends `play_time` 0 until three new values have arrived.

### 6.4 Several clock groups

Every group has its own `start`, computed from its own arrivals. Between two groups the difference of their shortest
transit times remains as an error. The two speakers of a stereo pair should therefore use the same access point and band.

## 7. Playback

Required is the result: every frame at its play time to within about one frame, no frame twice, no catching up, soft
edges around gaps. The play time counts at the audio output, so a receiver has to include the delay of its own output
buffer. A receiver with two outputs that gets one channel plays it on both.

The reference receiver works in blocks of 120 frames:

- **Buffer:** a ring for 32 packets (160 ms). Order and repetition of packets do not matter.
- **Drift:** if the position is more than one frame away from the schedule, the next block is made from 119 or 121
  frames by linear interpolation.
- **Jump:** if it is more than 96 frames (2 ms) away, the sound fades out, moves and fades in. Frames that were already
  played are not repeated: the output stays silent until the schedule has passed them.
- **Gap:** when sound is missing, the last 240 frames are played backwards with a ramp down to silence. When sound is
  there again, it fades in over 240 frames, at the position that the clock demands.

## 8. Network

- **Volume** is applied by the sender to the samples, with a ramp over one packet. A receiver should have a configured
  limit that no sender can exceed. A sender should start quietly with a receiver it has not used before.
- **Delay:** the time from the arrival of the fastest packets to playback. 20 to 150 ms are useful, 40 ms is the default.
- **Priority:** the sender should mark its packets as voice, for example with DSCP 56. Access points are free to ignore it.
- **Load:** 200 packets per second and receiver, 0.8 Mbit/s for one channel and 1.6 Mbit/s for two. Multicast is not used
  for sound, because Wi-Fi neither confirms nor repeats it.

## 9. Security

Version 1 has neither encryption nor authentication. Everybody in the same network can use a receiver, and everybody who
can read the network traffic can hear the sound. What limits misuse:

- Every length is checked before a message is read, and no field sets the size of a buffer.
- No answer is longer than its request, and `STATUS` starts only after an `AUDIO` with the right `session`. An `OPEN`
  with a forged address therefore triggers a single packet.
- `AUDIO` and `CLOSE` need the `session` number and the address of the running sender.
- The receiver's own volume limit cannot be exceeded.

## 10. Example packets

For checking an implementation. `AUDIO` shows only the 32 bytes before the samples.

```
OPEN    55 41 01 01 44 33 22 11 80 bb 00 00 f0 00 01 10 00 00 00 00 00 00 00 00
ACCEPT  55 41 01 02 44 33 22 11 d4 c3 b2 a1 07 00 01 23 45 67 89 ab 02 00 00 00
REJECT  55 41 01 03 44 33 22 11 02 00 00 00
CLOSE   55 41 01 04 d4 c3 b2 a1 01 00 00 00
AUDIO   55 41 01 05 d4 c3 b2 a1 e0 01 00 00 00 00 00 00 40 42 0f 00 00 00 00 00 07 00 01 00 00 00 00 00
STATUS  55 41 01 06 d4 c3 b2 a1 07 00 01 23 45 67 89 ab e0 01 00 00 00 00 00 00 00 a6 0e 00 00 00 00 00 14 00 00 00 01 00 00 00 02 00 00 00 e0 01 00 00 24 fa ff ff ec ff c9 02
```

They stand for: nonce 0x11223344, session 0xA1B2C3D4, clock epoch 7, clock id 01:23:45:67:89:ab, one channel, two
outputs; `REJECT(FORMAT)`; `CLOSE(STOPPED)`; frame 480 with play time 1,000,000; and a `STATUS` with frame 480 arrived at
960,000, 20 packets received, 1 late, 2 gaps, 480 concealed frames, margin −1500 µs, rate −20 ppm, −55 dBm, `PLAYING`.
