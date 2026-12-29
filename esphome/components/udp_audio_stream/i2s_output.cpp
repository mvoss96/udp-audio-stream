#include "i2s_output.h"

#include <algorithm>

#include <esp_timer.h>
#include <freertos/task.h>

namespace esphome::udp_audio_stream {

static constexpr int OUTPUT_BLOCKS = 3;  // 7.5 ms

uint16_t I2sOutput::get_lead_ms() const { return (OUTPUT_BLOCKS * BLOCK_US + 999) / 1000; }

bool I2sOutput::start_output() {
  i2s_chan_config_t channel_config = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_AUTO, I2S_ROLE_MASTER);
  channel_config.dma_desc_num = OUTPUT_BLOCKS;
  channel_config.dma_frame_num = BLOCK_FRAMES;
  channel_config.auto_clear = true;
  i2s_std_config_t config = {
      .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(SAMPLE_RATE),
      .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO),
      .gpio_cfg = {.mclk = I2S_GPIO_UNUSED,
                   .bclk = static_cast<gpio_num_t>(this->bclk_pin_),
                   .ws = static_cast<gpio_num_t>(this->lrclk_pin_),
                   .dout = static_cast<gpio_num_t>(this->dout_pin_),
                   .din = I2S_GPIO_UNUSED},
  };
  const i2s_event_callbacks_t callbacks = {.on_sent = on_sent_};
  return i2s_new_channel(&channel_config, &this->channel_, nullptr) == ESP_OK &&
         i2s_channel_init_std_mode(this->channel_, &config) == ESP_OK &&
         i2s_channel_register_event_callback(this->channel_, &callbacks, this) == ESP_OK &&
         i2s_channel_enable(this->channel_) == ESP_OK &&
         xTaskCreate([](void *self) { static_cast<I2sOutput *>(self)->play_(); }, "uas_play", 4096, this, 19,
                     nullptr) == pdPASS;
}

/// Called when a block has left the output.
bool IRAM_ATTR I2sOutput::on_sent_(i2s_chan_handle_t, i2s_event_data_t *, void *context) {
  auto *self = static_cast<I2sOutput *>(context);
  portENTER_CRITICAL_ISR(&self->sent_lock_);
  self->sent_at_ = esp_timer_get_time();
  self->sent_blocks_++;
  portEXIT_CRITICAL_ISR(&self->sent_lock_);
  return false;
}

void I2sOutput::play_() {
  int16_t block[BLOCK_FRAMES * 2];
  int64_t written = 0;  // blocks
  while (true) {
    portENTER_CRITICAL(&this->sent_lock_);
    const int64_t sent_at = this->sent_at_, sent = this->sent_blocks_;
    portEXIT_CRITICAL(&this->sent_lock_);
    // The block with the number `sent` is leaving now, so the next one written comes after it
    written = std::max(written, sent + 1);
    this->parent_->render(sent_at + (written - sent) * BLOCK_US, block);
    if (this->parent_->get_outputs() == 1) {
      for (int i = BLOCK_FRAMES - 1; i >= 0; i--)
        block[i * 2] = block[i * 2 + 1] = block[i];
    }

    size_t size;
    i2s_channel_write(this->channel_, block, sizeof(block), &size, portMAX_DELAY);
    written++;
  }
}

}  // namespace esphome::udp_audio_stream
