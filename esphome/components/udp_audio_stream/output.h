#pragma once

#include <cstdint>

namespace esphome::udp_audio_stream {

/// Where the sound goes. It asks for every block shortly before that block is played.
class Output {
 public:
  /// Called once the network is ready, before any sound arrives.
  virtual bool start_output() = 0;
  /// Longest time between taking a block and its playback, in milliseconds.
  virtual uint16_t get_lead_ms() const = 0;
  /// A sender started or stopped playing. Called on the receive task.
  virtual void on_session_changed() {}
};

}  // namespace esphome::udp_audio_stream
