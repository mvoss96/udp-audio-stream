#pragma once

#include <driver/i2s_std.h>
#include <freertos/FreeRTOS.h>

#include "esphome/core/helpers.h"
#include "output.h"
#include "udp_audio_stream.h"

namespace esphome::udp_audio_stream {

/// An I2S output with a very short buffer, used by nothing else.
class I2sOutput : public Output, public Parented<UdpAudioStream> {
 public:
  I2sOutput(int bclk, int lrclk, int dout) : bclk_pin_(bclk), lrclk_pin_(lrclk), dout_pin_(dout) {}

  bool start_output() override;
  uint16_t get_lead_ms() const override;

 protected:
  static bool on_sent_(i2s_chan_handle_t channel, i2s_event_data_t *event, void *context);
  void play_();

  int bclk_pin_, lrclk_pin_, dout_pin_;
  i2s_chan_handle_t channel_;

  // Written by the I2S interrupt
  portMUX_TYPE sent_lock_ = portMUX_INITIALIZER_UNLOCKED;
  int64_t sent_at_{0};
  int64_t sent_blocks_{0};
};

}  // namespace esphome::udp_audio_stream
