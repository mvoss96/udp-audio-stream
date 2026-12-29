# UDP Audio Stream, protocol version 1

UDP Audio Stream (UAS) carries uncompressed audio from one sender to any number of receivers in a local network, with
a delay well below 100 ms. Receivers that read the same clock play in step. A receiver can be a single speaker, one
half of a stereo pair, a surround speaker, a headphone amplifier or a headset, whose microphone is sent back to the
sender. A receiver can require a code; then the sound is encrypted and only senders that know the code can play.

**Status: draft.** The packet layouts can still change.

Contents: [Roles](#1-roles) · [Common rules](#2-common-rules) · [Discovery](#3-discovery) ·
[Messages](#4-messages) · [Session](#5-session) · [Clock and schedule](#6-clock-and-schedule) ·
[Playback](#7-playback) · [Network](#8-network) · [Security](#9-security) · [Example packets](#10-example-packets)

## 1. Roles

| | Must | Is free to choose |
| --- | --- | --- |
| **Receiver** | announce itself, keep the session rules, protect its messages if it has a code, name its clock, play every frame at its play time, report arrival times, send its microphone only to a sender that asked for it | hardware, operating system, Wi-Fi or cable, kind of audio output |
| **Sender** | keep the session rules, use the code of a receiver that has one, send one packet per receiver every 5 ms, give all receivers of a clock group the same play time for the same frame, react to clock breaks | source of the sound, which receiver plays which channel, how it computes the play times, user interface |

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
   | 3 | `uint8` | `type` | 1 `OPEN`, 2 `ACCEPT`, 3 `REJECT`, 4 `CLOSE`, 5 `AUDIO`, 6 `STATUS`, 7 `MIC` |

4. **Strict checks:** a message with the wrong magic, an unknown type or a length that does not match its type exactly
   is dropped without an answer. Padding is sent as 0 and not checked.
5. **Versions:** both sides must have the same version. Every change of a layout raises it. Only the four header bytes,
   the 16 bytes of `nonce` at offset 4 of `OPEN` and `REJECT`, and the layout of `REJECT` stay the same in all versions.
6. **Audio format:** 48000 Hz, 16 bit signed, 240 frames (5 ms) per packet, one or two channels, one for a microphone. A *frame* is one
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
| `code` | yes | `1` | 1: the receiver needs a code. 0: it is open |
| `mic` | yes | `1` | 1: the receiver has a microphone, `code` is then 1 as well. 0: it has none |
| `model` | no | `Desk speaker` | model, for display |
| `fw` | no | `0.1.0` | software version of the receiver, for display |

A sender ignores receivers with a missing or unusable required key, and ignores unknown keys. It recognizes a receiver
by `id`, not by name, and stores the code under this `id`. State such as "is playing" is not announced, because mDNS
answers can be cached for a long time. A running session does not depend on discovery.

## 4. Messages

`tag` protects a message in a session with a code, see [Security](#9-security). In an open session it is sent as 0 and
not checked.

### OPEN, sender to receiver, 68 bytes

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 1 |
| 4 | `uint8[16]` | `nonce` | random bytes of this connection attempt, from a cryptographic random generator |
| 20 | `uint32` | `sample_rate` | 48000 |
| 24 | `uint16` | `packet_frames` | 240 |
| 26 | `uint8` | `channels` | 1 or 2, at most `out` of the receiver |
| 27 | `uint8` | `bits` | 16 |
| 28 | `uint8` | `wants_mic` | 1: the receiver shall send its microphone. 0: it shall not |
| 29 | `uint8[39]` | padding | makes the message as long as its answer |

### ACCEPT, receiver to sender, 68 bytes

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 2 |
| 4 | `uint8[16]` | `nonce` | from `OPEN` |
| 20 | `uint8[16]` | `receiver_nonce` | random bytes of this session, from a cryptographic random generator |
| 36 | `uint32` | `session` | random number of the receiver, never 0 |
| 40 | `uint16` | `clock_epoch` | counter, raised at every break of the receiver's clock |
| 42 | `uint8[6]` | `clock_id` | identifies the clock, see [6.1](#61-the-receivers-clock) |
| 48 | `uint8` | `outputs` | number of audio outputs |
| 49 | `uint8` | `needs_code` | 1: this session is protected with a code. 0: it is open |
| 50 | `uint16` | `output_lead_ms` | longest time between the moment when the receiver takes sound out of its buffer and playback, in milliseconds, see [6.5](#65-delay) |
| 52 | `uint8[16]` | `tag` | |

### REJECT, receiver to sender, 24 bytes

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 3, `version` is the receiver's own |
| 4 | `uint8[16]` | `nonce` | from `OPEN` |
| 20 | `uint8` | `reason` | 1 `VERSION`: other protocol version. 2 `FORMAT`: format or number of channels not possible, or `wants_mic` without a microphone |
| 21 | `uint8[3]` | padding | |

### CLOSE, both directions, 28 bytes

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 4 |
| 4 | `uint32` | `session` | the session that ends |
| 8 | `uint8` | `reason` | 1 `STOPPED`: the sender stops. 2 `TAKEN_OVER`: the receiver is used by another sender or another source of sound now, or was stopped by its user |
| 9 | `uint8[3]` | padding | |
| 12 | `uint8[16]` | `tag` | |

It is sent three times, 20 ms apart, because nobody confirms it.

### AUDIO, sender to receiver, 48 bytes + sound

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 5 |
| 4 | `uint32` | `session` | from `ACCEPT` |
| 8 | `uint64` | `frame` | number of the first frame since the start of the stream, a multiple of 240 |
| 16 | `int64` | `play_time` | when `frame` leaves the receiver's output. 0: not known yet, the packet is not played but its arrival is measured |
| 24 | `uint16` | `clock_epoch` | the epoch that `play_time` belongs to: the last one that the receiver reported |
| 26 | `uint8` | `channels` | as in `OPEN` |
| 27 | `uint8[5]` | padding | |
| 32 | `uint8[16]` | `tag` | |
| 48 | `int16[]` | `samples` | 240 × `channels` values, channels alternating, left first. Encrypted in a session with a code |

### STATUS, receiver to sender, 80 bytes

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
| 56 | `uint32` | `number` | 0 for the first `STATUS` of a session, then one more each time |
| 60 | `uint8[4]` | padding | |
| 64 | `uint8[16]` | `tag` | |

The counters only rise, so a lost `STATUS` does no harm. The sender ignores a `STATUS` whose `number` is not higher than
that of the last one: it was repeated or overtaken on the way.

### MIC, receiver to sender, 48 bytes + sound

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | | header | type 7 |
| 4 | `uint32` | `session` | |
| 8 | `uint64` | `frame` | number of the first frame, 0 for the first `MIC` of a session, then 240 more each time |
| 16 | `int64` | `capture_time` | when `frame` reached the microphone |
| 24 | `uint16` | `clock_epoch` | the epoch that `capture_time` belongs to |
| 26 | `uint8` | `channels` | 1 |
| 27 | `uint8[5]` | padding | |
| 32 | `uint8[16]` | `tag` | |
| 48 | `int16[]` | `samples` | 240 values, encrypted |

`play_time` and `capture_time` are times of the same clock. A sender can use this to remove the sound of the speaker from
that of the microphone.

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
        R->>S: MIC, every 5 ms, only if requested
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
| pending session expires | 5 s without its first valid `AUDIO` | receiver |
| `MIC` | every 5 ms, from the first valid `AUDIO` to the end of the session, if `wants_mic` was 1 | receiver |
| `state` returns to `OPEN` | 500 ms without playable `AUDIO` | receiver |

### 5.1 Receiver

1. Without a valid clock, for example before the Wi-Fi is connected, the receiver does not answer `OPEN`.
2. An `OPEN` of another version is answered with `REJECT(VERSION)`, if it has at least 20 bytes. An `OPEN` with an
   unsupported format, or with `wants_mic` 1 to a receiver without a microphone, is answered with `REJECT(FORMAT)`.
3. Any other `OPEN` creates a *pending* session: a new random `session` and `receiver_nonce`, bound to the sender's
   address and port. There is one pending session at most; a new one replaces it. A running session plays on.
4. A repeated `OPEN` with the address and `nonce` of the running or the pending session is answered with the same bytes
   again.
5. The first valid `AUDIO` of the pending session makes it the running one. If another session was running, its sender
   gets `CLOSE(TAKEN_OVER)`. So the newest sender wins, but only after it has proved that it received the `ACCEPT` and,
   with a code, that it knows the code.
6. A receiver that is stopped by its user, or plays another source of sound, sends `CLOSE(TAKEN_OVER)` and ends the
   session.
7. `AUDIO` and `CLOSE` only count when `session`, address and port are those of the running or the pending session and,
   with a code, the `tag` is right. Everything else is dropped without an answer.
8. `AUDIO` is *valid* when, in addition, `channels` matches and `frame` is a multiple of 240. It is *playable* when
   also `clock_epoch` is the current one, `play_time` is not 0 and lies between 1 s in the past and the length of the
   receiver's buffer in the future.
9. `MIC` is sent only in a running session whose `OPEN` had `wants_mic` 1. So nobody hears the microphone before proving
   that they know the code. A muted microphone sends silence.

### 5.2 Sender

| State | Event | Reaction |
| --- | --- | --- |
| opening | `ACCEPT` with the own `nonce` | check the code as in [9.3](#93-checks-of-the-sender), then start sending `AUDIO` |
| opening | `REJECT`, or 3 s without an answer | end |
| streaming | `STATUS` | update measurement and schedule |
| streaming | `MIC` | play it as in [7.1](#71-microphone). Drop it if it was not requested or `frame` is not a multiple of 240 |
| streaming | `CLOSE(TAKEN_OVER)` | end, without another attempt: otherwise two senders would fight |
| streaming | 5 s without `STATUS` | end: connection lost |
| streaming | the user stops | `CLOSE(STOPPED)` |

The stream runs on during silence. `frame` only rises within a session; no number is used for two different packets.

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
2. The largest fastest arrival in a group is the wanted `base`. `base` follows it with at most 500 µs per second. If they
   are more than 2 ms apart, it jumps.
3. `start` is `base` plus the [delay](#65-delay).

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

### 6.5 Delay

The delay is the time from the arrival of the fastest packets to playback. The sender uses the same delay for all
receivers, otherwise they would not stay in step. It can be fixed, or the sender adapts it to the network. The receivers
do not notice a difference: they follow the play times, as they do with a clock that runs wrong.

The delay consists of two parts. The first is the largest `output_lead_ms` of the receivers: some outputs always hold
several blocks of sound, and what arrives later than that cannot be played on time. The second is the reserve for packets
that arrive later than the fastest ones. Together they are at most 150 ms, because the buffer of a receiver holds 160 ms.

The reference sender adapts the reserve like this:

1. It starts with 40 ms and keeps at least this for 3 minutes.
2. Every `STATUS` with a `min_margin_us` tells the needed reserve: the reserve in use minus `min_margin_us`. It counts as at
   most 5 ms more than the reserve in use, so that a single long stall changes little.
3. The largest needed reserve of all receivers from the last 3 minutes, plus 5 ms, is the wanted one, within 15 to 100 ms.
4. The reserve rises with 2 ms per second and falls with 0.5 ms per second. It does not start to fall for less than 3 ms.

So the delay becomes up to 10 ms longer after a problem, more if the problem returns, and falls again after 3 minutes without
one. The wait is long because disturbances in a Wi-Fi network return: a delay that falls sooner has more gaps. It cannot
prevent the first gap, because the report comes afterwards. While it moves, the sound is stretched or compressed by up
to 0.2 %. For music without a picture a fixed, longer delay is therefore the better choice.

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

### 7.1 Microphone

The sender does the same in the other direction, in its own clock. It needs no `STATUS` for this, because the packets
arrive at the sender itself. The reference sender collects the arrivals of 60 packets (300 ms). From then on, the
smallest arrival time minus frame time of the last 5 s plus a fixed delay is the wanted `start`. It follows this value
as `base` in [6.2](#62-schedule) and plays with the same buffer, drift correction and fades as the receiver.

## 8. Network

- **Volume** is applied by the sender to the samples, with a ramp over one packet. A receiver should have a configured
  limit that no sender can exceed. A sender should start quietly with a receiver it has not used before.
- **Delay:** fixed values from 20 to 150 ms are useful, see [6.5](#65-delay).
- **Priority:** both sides should mark their packets as voice, for example with DSCP 56. Access points are free to ignore it.
- **Load:** 200 packets per second and receiver, 0.84 Mbit/s for one channel and 1.6 Mbit/s for two. A
  microphone adds the same as one channel. Multicast is not used
  for sound, because Wi-Fi neither confirms nor repeats it.

## 9. Security

A receiver either has a code or is open. With a code, all messages of a session are authenticated and the sound is
encrypted. Without one, everybody in the same network can play on it, and everybody who can read the network traffic
can hear the sound. A receiver with a microphone must have a code, otherwise it would let everybody in the network listen
to the room.

### 9.1 Code

A code has 16 characters from `0123456789ABCDEFGHJKMNPQRSTVWXYZ`, which is 80 bits. It is shown in groups of four, such as
`K7QF-0112-3456-789A`. When a person types it, upper and lower case are the same, hyphens and spaces are ignored, `O`
means `0`, and `I` and `L` mean `1`.

The code must come from a cryptographic random generator, never from a person. Whoever records a connection can try codes
against it at leisure; 80 random bits withstand that, a word or a short number does not.

Every receiver has its own code. The user enters it once in the sender.

### 9.2 Keys and tags

Both sides derive two keys for every session with HKDF-SHA256:

| HKDF input | Value |
| --- | --- |
| input key | the 16 characters of the code in ASCII, upper case, without hyphens |
| salt | `nonce` of `OPEN`, then `receiver_nonce` of `ACCEPT`, 32 bytes |
| info | `UDP Audio Stream 1` in ASCII |
| output | 32 bytes: 16 for messages from the sender, then 16 for messages from the receiver |

Each message with a `tag` is protected with AES-128-GCM and the key of its direction:

| GCM input | Value |
| --- | --- |
| nonce, 12 bytes | `type` as `uint32`, then a counter as `uint64`, both little-endian |
| counter | `AUDIO` and `MIC`: `frame`. `STATUS`: `number`. `CLOSE`: `reason`. `ACCEPT`: 0 |
| additional data | all bytes before `tag`. For `ACCEPT`, the complete `OPEN` stands before them |
| plaintext | `AUDIO` and `MIC`: the samples. All others: empty |
| tag | 16 bytes, written to `tag` |

Two different messages must never use the same key and nonce, because that breaks GCM. The rules for repeated `OPEN` (same
bytes again), `frame` and `number` ensure it.

### 9.3 Checks of the sender

| The sender has | `needs_code` | Reaction |
| --- | --- | --- |
| no code for this receiver | 1 | end: the receiver needs a code |
| a code for this receiver | 0 | end. Otherwise a forged receiver could switch the protection off |
| a code for this receiver | 1 | `tag` of `ACCEPT` is right: go on. It is wrong: end, wrong code |

### 9.4 What it does and does not cover

- Without the code nobody can play, take over a session, end it, listen or pretend to be the receiver. Recorded messages
  are useless in another session, because its keys depend on new random bytes from both sides.
- A receiver should show when it sends its microphone, for example with a light.
- Fields before the `tag`, such as signal strength and the counters, can be read by others but not changed.
- Somebody in the network can still disturb: by blocking the radio channel, or by sending many `OPEN` that keep pushing
  each other out of the pending place. A running session is not affected by `OPEN`.
- Whoever learns the code later can decrypt recorded sessions.
- mDNS is not protected. A forged announcement leads to a failed connection at most, if the sender has a code for this `id`.

### 9.5 Rules for all receivers

- Every length is checked before a message is read, and no field sets the size of a buffer.
- No answer is longer than its request, and `STATUS` starts only after a valid `AUDIO`. An `OPEN` with a forged address
  therefore triggers a single packet.
- The receiver's own volume limit cannot be exceeded.

## 10. Example packets

For checking an implementation. All of them belong to a session with the code `0123-4567-89AB-CDEF`. `AUDIO` and `MIC`
show only the first 64 bytes, with 16 of the 480 bytes of encrypted sound; all 240 samples are 1 in `AUDIO` and 2 in `MIC`.

```
OPEN    55 41 01 01 10 11 12 13 14 15 16 17 18 19 1a 1b 1c 1d 1e 1f 80 bb 00 00 f0 00 01 10 01 00 00 00
OPEN    00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
OPEN    00 00 00 00
ACCEPT  55 41 01 02 10 11 12 13 14 15 16 17 18 19 1a 1b 1c 1d 1e 1f 20 21 22 23 24 25 26 27 28 29 2a 2b
ACCEPT  2c 2d 2e 2f d4 c3 b2 a1 07 00 01 23 45 67 89 ab 02 01 08 00 5c 08 a3 c2 b3 ee c5 b2 78 56 4b 80
ACCEPT  f2 fd 98 e6
REJECT  55 41 01 03 10 11 12 13 14 15 16 17 18 19 1a 1b 1c 1d 1e 1f 02 00 00 00
CLOSE   55 41 01 04 d4 c3 b2 a1 01 00 00 00 f3 ca 57 f2 84 3e d1 8e bb 71 31 80 52 5e 64 ab
AUDIO   55 41 01 05 d4 c3 b2 a1 e0 01 00 00 00 00 00 00 40 42 0f 00 00 00 00 00 07 00 01 00 00 00 00 00
AUDIO   88 06 bc 7f 48 b1 da 98 4e 5b ea 2a 58 17 13 ae 27 78 0c 60 8f 76 14 ad dc 71 83 6c 66 7a 05 67
STATUS  55 41 01 06 d4 c3 b2 a1 07 00 01 23 45 67 89 ab e0 01 00 00 00 00 00 00 00 a6 0e 00 00 00 00 00
STATUS  14 00 00 00 01 00 00 00 02 00 00 00 e0 01 00 00 24 fa ff ff ec ff c9 02 09 00 00 00 00 00 00 00
STATUS  db ce c3 28 92 c8 14 39 12 f8 10 8c 0a 8f ac 71
MIC     55 41 01 07 d4 c3 b2 a1 f0 00 00 00 00 00 00 00 10 cd 0e 00 00 00 00 00 07 00 01 00 00 00 00 00
MIC     ee 2e 65 74 53 55 1c 84 1c fa 8a 92 2f 4d f4 0e 53 07 f9 53 b1 64 69 73 59 49 a8 0f de 48 63 e7
```

They stand for: `nonce` 10 to 1f, `receiver_nonce` 20 to 2f, session 0xA1B2C3D4, clock epoch 7, clock id
01:23:45:67:89:ab, one channel, two outputs, output lead 8 ms, `wants_mic` 1; `REJECT(FORMAT)`; `CLOSE(STOPPED)` from the sender; frame 480 with play time
1,000,000; a `STATUS` with number 9, frame 480 arrived at 960,000, 20 packets received, 1 late, 2 gaps, 480 concealed
frames, margin −1500 µs, rate −20 ppm, −55 dBm, `PLAYING`; and a `MIC` with
frame 240 and capture time 970,000.

The keys of this session:

```
from the sender    151a881bb7d0cd92fa189cafaa81ccab
from the receiver  765493ec68489c192cffc7f3caacfc00
```
