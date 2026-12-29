#pragma once

#include <cstdint>

#include "packets.h"

namespace esphome::udp_audio_stream {

static constexpr int BLOCK_FRAMES = 120;
static constexpr int64_t BLOCK_US = 2500;
static constexpr int RING_PACKETS = 32;
static constexpr int FADE_FRAMES = 240;
static constexpr int MAX_OUTPUTS = 2;

/// Turns received packets into a continuous sound: every frame at its play time, soft edges around gaps.
///
/// All times are in the receiver's clock, in microseconds. Whole numbers only, because some ESP32 have no floating-point
/// unit.
class Playout {
 public:
  explicit Playout(int outputs) : outputs_(outputs) { this->start(); }

  /// Forget the previous stream and reset the counters. A running fade-out still ends.
  void start();
  /// Drop all buffered sound, for example because its play times are no longer valid.
  void clear();
  /// Store a packet. One channel is copied to all outputs.
  void add(uint64_t frame, int64_t play_time, const int16_t *samples, int channels);
  /// Write the next block, 120 frames. `play_time` is when its first frame leaves the output.
  void render(int64_t play_time, int16_t *block);
  /// Return how much the sound was stretched (+) or compressed (-) since the last call.
  int take_rate_ppm();

  uint32_t get_gaps() const { return this->gaps_; }
  uint32_t get_concealed_frames() const { return this->concealed_frames_; }

 protected:
  struct Packet {
    int64_t number;  // -1: empty
    int16_t samples[PACKET_FRAMES * MAX_OUTPUTS];
  };

  void leave_sound_();
  int64_t thousandths_at_(int64_t play_time) const;
  bool continue_(int64_t play_time, int16_t *block);
  bool resume_(int64_t play_time, int16_t *block);
  void play_(int16_t *block, int used);
  bool read_(int64_t first, int count, int16_t *samples) const;

  int outputs_;
  Packet ring_[RING_PACKETS];
  int64_t anchor_frame_{-1};  // newest packet, -1: none
  int64_t anchor_time_{0};
  int64_t position_{-1};  // next frame to play, -1: silent
  int64_t played_until_{0};
  int faded_in_{0};
  bool interrupted_{false};
  int16_t history_[FADE_FRAMES * MAX_OUTPUTS]{};
  int16_t tail_[FADE_FRAMES * MAX_OUTPUTS]{};
  int tail_position_{FADE_FRAMES};  // FADE_FRAMES: no fade-out is running
  uint32_t gaps_{0};
  uint32_t concealed_frames_{0};
  int stretched_frames_{0};
  int rendered_frames_{0};
};

}  // namespace esphome::udp_audio_stream
