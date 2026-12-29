#pragma once

#include <string>

#include <driver/i2s_std.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>

#include "esphome/core/component.h"
#include "receiver.h"

namespace esphome::udp_audio_stream {

/// Receiver of UDP Audio Stream with an I2S output. Its clock is the one of the Wi-Fi access point.
class UdpAudioStream : public Component {
 public:
  void setup() override;
  void dump_config() override;
  // After mDNS
  float get_setup_priority() const override { return setup_priority::LATE; }

  void set_pins(int bclk, int lrclk, int dout) {
    this->bclk_pin_ = bclk;
    this->lrclk_pin_ = lrclk;
    this->dout_pin_ = dout;
  }
  void set_outputs(int outputs) { this->outputs_ = outputs; }
  void set_max_volume(uint32_t max_volume) { this->max_volume_ = max_volume; }
  void set_code(const std::string &code) { this->code_ = code; }

 protected:
  static bool on_sent_(i2s_chan_handle_t channel, i2s_event_data_t *event, void *context);
  bool start_output_();
  void announce_();
  void play_();
  void receive_();
  void update_clock_();

  int bclk_pin_, lrclk_pin_, dout_pin_;
  int outputs_;
  uint32_t max_volume_;
  std::string code_;

  int socket_{-1};
  i2s_chan_handle_t channel_;
  std::unique_ptr<Receiver> receiver_;

  // Guards the receiver and the offset, which both tasks use
  SemaphoreHandle_t mutex_;
  int64_t clock_offset_{0};  // access point time minus local time
  bool has_clock_{false};
  uint8_t access_point_[CLOCK_ID_SIZE]{};
  uint32_t clock_readings_{0};

  // Written by the I2S interrupt
  portMUX_TYPE sent_lock_ = portMUX_INITIALIZER_UNLOCKED;
  int64_t sent_at_{0};
  int64_t sent_blocks_{0};
};

}  // namespace esphome::udp_audio_stream
