# UDP Audio Stream

A small protocol for wireless speakers in the home network: uncompressed sound over UDP with a delay well below 100 ms,
and several speakers in step. This repository holds the [specification](docs/protocol.md), a reference sender and a
reference receiver in Python, and a receiver for ESP32 as an ESPHome component.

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

The sender finds the shortest delay that the network allows and makes it a little longer after problems. It becomes
shorter again after 3 minutes without one. `--delay 60` uses a fixed one of 60 ms.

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

## Speaker with an ESP32

`esphome/components/udp_audio_stream` turns an ESP32 with an I2S amplifier or converter into a receiver.
[`esphome/example.yaml`](esphome/example.yaml) is a complete configuration. It takes the component from the folder next to
it. In a configuration of your own, load it from GitHub:

```yaml
external_components:
  - source: github://mvoss96/udp-audio-stream
    components: [udp_audio_stream]
```

| Option | Meaning |
| --- | --- |
| `bclk_pin`, `lrclk_pin`, `dout_pin` | pins of the I2S output, required without a [media player](#as-a-source-of-a-media-player) |
| `outputs` | `1` for a single speaker, `2` for stereo. Default `2` |
| `max_volume` | how loud volume 100 % of the sender is. Default `100%` |
| `code` | 16 characters, written like the codes of `uas-receive`. Without it everybody in the network can play |
| `task_stack_in_psram` | saves 8 KB of internal memory. Default `false` |

- The clock is the one of the Wi-Fi access point, so all speakers at the same access point play in step.
- `power_save_mode: none` is needed. Otherwise the chip sleeps between packets and they arrive late.
- Wi-Fi 6 is switched off, because access points then delay the packets.
- There is no microphone. A sender that asks for one is rejected.

### As a source of a media player

A radio or another device with a media player does not give up its I2S output. There, UDP Audio Stream is one more source
of ESPHome's `speaker_source` player, and the pins are left out:

```yaml
udp_audio_stream:
  outputs: 1

media_source:
  - platform: udp_audio_stream
    id: udp_source

media_player:
  - platform: speaker_source
    media_pipeline:
      speaker: my_speaker
      sources:
        - udp_source
```

- A sender that starts to play takes the player over from the other source. Stopping the player, or playing something else
  on it, ends the session of the sender.
- The volume of the player and the one of the sender both apply.
- ESPHome's I2S speaker holds 50 ms of sound and takes the next 10 ms at once. The receiver therefore asks for the sound 68 ms
  before playback instead of 8 ms, and the delay is longer by that much.
- The sound buffer of 31 KB is kept in PSRAM if there is any. `task_stack_in_psram: true` moves another 8 KB there.

Tested on the ESP32-C5, ESP32, ESP32-C3 and ESP32-S3, so far without an amplifier or converter: the gaps come from the
reports of the receivers, and nobody has listened to the output yet. With encrypted stereo about 80 % of the processor of
the C5 stays idle. In one home network, with the sender on a network cable, a delay of 40 ms had no gaps in 55 s on
5 GHz. On 2.4 GHz it had 16 gaps in 48 s, and 60 ms had none in 30 s. With six receivers and 100 ms, two on 5 GHz had no
gaps in 60 s and four on 2.4 GHz had 0, 0, 3 and 7.

As a source of a media player it is tested in a [web radio](https://github.com/mvoss96/esphome-webradio) with an ESP32-S3
on 2.4 GHz, at volume 0. The sender was a PC under load. A delay of 140 ms had 1 gap in 40 s and 120 ms had 15. In ten
sessions of 10 to 14 s with an adaptive delay the speaker ran empty once.

## Code

| File in `src/uas` | Content |
| --- | --- |
| `packets.py` | the seven messages |
| `receiver.py` | session rules of the receiver |
| `playout.py` | buffer, drift correction and fades of the receiver |
| `sender.py` | connections, schedule and channels of the sender |
| `microphone.py` | buffer of the sender for a receiver's microphone |
| `schedule.py` | how a schedule follows the measured arrivals, for both directions, and the adaptive delay |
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

`packets.h`, `security.cpp`, `playout.cpp` and `receiver.cpp` of the ESPHome component do not need an ESP32 either. With
`--cpp` the tests compile them with `g++` and run against them instead of `receiver.py`, and the same packets go to both
receivers to compare sound and reports. This needs the development files of Mbed TLS 3.

```
python -m pytest --cpp
```

## Limits of the reference programs

- Codes on the command line are visible to other programs on the same computer.
- The receiver in Python uses the computer's own clock. Two of them follow their schedules independently and are not a shared clock
  group.
- On Windows the sender does not mark its packets as voice. Windows refuses DSCP 56 through the normal socket option and
  needs its qWAVE library for it.
- The receiver in Python has no audio output and no real microphone, only WAV files.

## License

MIT
