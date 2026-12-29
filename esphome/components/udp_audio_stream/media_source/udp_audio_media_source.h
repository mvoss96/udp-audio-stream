#pragma once

#include <atomic>
#include <string>

#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include "esphome/components/media_source/media_source.h"
#include "esphome/components/udp_audio_stream/output.h"
#include "esphome/components/udp_audio_stream/udp_audio_stream.h"
#include "esphome/core/component.h"

namespace esphome::udp_audio_stream {

/// Plays through a media player, next to its other sources. A sender that starts takes the player over.
class UdpAudioMediaSource : public Component,
                            public media_source::MediaSource,
                            public Output,
                            public Parented<UdpAudioStream> {
 public:
  void setup() override { this->disable_loop(); }
  void loop() override;

  bool start_output() override;
  uint16_t get_lead_ms() const override;
  void on_session_changed() override { this->enable_loop_soon_any_context(); }

  bool play_uri(const std::string &uri) override;
  void handle_command(media_source::MediaSourceCommand command) override;
  bool can_handle(const std::string &uri) const override;
  void notify_audio_played(uint32_t frames, int64_t timestamp) override;

 protected:
  void play_();
  void reset_count_();

  TaskHandle_t task_{nullptr};
  bool is_requested_{false};
  std::atomic<bool> is_playing_{false};

  // Written by the speaker's task
  portMUX_TYPE played_lock_ = portMUX_INITIALIZER_UNLOCKED;
  int64_t played_{0};     // frames
  int64_t played_at_{0};  // when the last of them left the speaker, 0: none yet
};

}  // namespace esphome::udp_audio_stream
