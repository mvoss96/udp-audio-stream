#pragma once

#include <atomic>
#include <string>

#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

#include "esphome/core/component.h"
#include "esphome/core/static_task.h"
#include "output.h"
#include "receiver.h"

namespace esphome::udp_audio_stream {

/// Receiver of UDP Audio Stream. Its clock is the one of the Wi-Fi access point.
class UdpAudioStream : public Component {
 public:
  void setup() override;
  void dump_config() override;
  // After mDNS
  float get_setup_priority() const override { return setup_priority::LATE; }

  void set_output(Output *output) { this->output_ = output; }
  void set_outputs(int outputs) { this->outputs_ = outputs; }
  void set_max_volume(uint32_t max_volume) { this->max_volume_ = max_volume; }
  void set_code(const std::string &code) { this->code_ = code; }
  void set_task_stack_in_psram(bool task_stack_in_psram) { this->task_stack_in_psram_ = task_stack_in_psram; }

  int get_outputs() const { return this->outputs_; }
  /// Whether a sender plays. Can be called on any task, like the two functions below.
  bool is_open() const { return this->is_open_; }
  /// Write the next 120 frames. `play_time` is when the first of them leaves the output, in local time.
  void render(int64_t play_time, int16_t *block);
  /// Send the sender away.
  void stop_session();

 protected:
  void announce_();
  void receive_();
  void update_clock_();

  Output *output_;
  int outputs_;
  uint32_t max_volume_;
  std::string code_;
  bool task_stack_in_psram_{false};

  StaticTask task_;
  int socket_{-1};
  Receiver *receiver_;
  std::atomic<bool> is_open_{false};

  // Guards the receiver and the offset
  SemaphoreHandle_t mutex_;
  int64_t clock_offset_{0};  // access point time minus local time
  bool has_clock_{false};
  uint8_t access_point_[CLOCK_ID_SIZE]{};
  uint32_t clock_readings_{0};
};

}  // namespace esphome::udp_audio_stream
