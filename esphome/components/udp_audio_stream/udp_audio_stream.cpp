#include "udp_audio_stream.h"

#include <cstring>

#include <esp_timer.h>
#include <esp_wifi.h>
#include <freertos/task.h>
#include <lwip/sockets.h>
#include <mdns.h>
#include <soc/soc_caps.h>

#include "esphome/core/application.h"
#include "esphome/core/helpers.h"
#include "esphome/core/log.h"

namespace esphome::udp_audio_stream {

static const char *const TAG = "udp_audio_stream";

static constexpr uint16_t PORT = 6990;
static constexpr int OUTPUT_BLOCKS = 3;  // 7.5 ms
static constexpr int64_t CLOCK_READING_US = 50000;
static constexpr int64_t CLOCK_JUMP_US = 1000;
static constexpr uint32_t READINGS_PER_ACCESS_POINT_CHECK = 10;

void UdpAudioStream::setup() {
  auto send = [this](const void *data, size_t size, const Address &address) {
    sockaddr_in to{};
    to.sin_family = AF_INET;
    to.sin_addr.s_addr = address.ip;
    to.sin_port = address.port;
    sendto(this->socket_, data, size, 0, reinterpret_cast<sockaddr *>(&to), sizeof(to));
  };
  this->receiver_ = std::make_unique<Receiver>(send, this->outputs_, this->max_volume_, this->code_);
  this->mutex_ = xSemaphoreCreateMutex();

  sockaddr_in own{};
  own.sin_family = AF_INET;
  own.sin_port = htons(PORT);
  this->socket_ = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
  if (this->socket_ < 0 || bind(this->socket_, reinterpret_cast<sockaddr *>(&own), sizeof(own)) != 0 ||
      !this->start_output_()) {
    this->mark_failed();
    return;
  }
  // The receive task also has to send reports and ends sessions when nothing arrives
  const timeval timeout = {.tv_sec = 0, .tv_usec = 5000};
  setsockopt(this->socket_, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
  // DSCP 56, which access points treat as voice
  const int voice = 56 << 2;
  setsockopt(this->socket_, IPPROTO_IP, IP_TOS, &voice, sizeof(voice));

#if SOC_WIFI_HE_SUPPORT
  // Without Wi-Fi 6, because access points serve several of its devices as a group, which delays the packets
  wifi_protocols_t protocols = {.ghz_2g = WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G | WIFI_PROTOCOL_11N,
                                .ghz_5g = WIFI_PROTOCOL_11A | WIFI_PROTOCOL_11N};
  esp_wifi_set_protocols(WIFI_IF_STA, &protocols);
#endif

  this->announce_();
  xTaskCreate([](void *self) { static_cast<UdpAudioStream *>(self)->play_(); }, "uas_play", 4096, this, 19, nullptr);
  xTaskCreate([](void *self) { static_cast<UdpAudioStream *>(self)->receive_(); }, "uas_receive", 8192, this, 17,
              nullptr);
}

void UdpAudioStream::dump_config() {
  ESP_LOGCONFIG(TAG,
                "UDP Audio Stream:\n"
                "  Outputs: %d\n"
                "  Code: %s",
                this->outputs_, YESNO(!this->code_.empty()));
}

void UdpAudioStream::announce_() {
  char id[MAC_ADDRESS_BUFFER_SIZE];
  get_mac_address_into_buffer(id);
  const std::string version = to_string(VERSION), outputs = to_string(this->outputs_);
  mdns_txt_item_t texts[] = {
      {"id", id},                   {"ver", version.c_str()},
      {"out", outputs.c_str()},     {"code", this->code_.empty() ? "0" : "1"},
      {"mic", "0"},
  };
  const std::string name(App.get_friendly_name().empty() ? App.get_name() : App.get_friendly_name());
  const esp_err_t error = mdns_service_add(name.c_str(), "_udpaudio", "_udp", PORT, texts, std::size(texts));
  if (error != ESP_OK)
    ESP_LOGW(TAG, "mDNS failed: %s", esp_err_to_name(error));
}

bool UdpAudioStream::start_output_() {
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
         i2s_channel_enable(this->channel_) == ESP_OK;
}

/// Called when a block has left the output.
bool IRAM_ATTR UdpAudioStream::on_sent_(i2s_chan_handle_t, i2s_event_data_t *, void *context) {
  auto *self = static_cast<UdpAudioStream *>(context);
  portENTER_CRITICAL_ISR(&self->sent_lock_);
  self->sent_at_ = esp_timer_get_time();
  self->sent_blocks_++;
  portEXIT_CRITICAL_ISR(&self->sent_lock_);
  return false;
}

void UdpAudioStream::play_() {
  int16_t block[BLOCK_FRAMES * 2];
  int64_t written = 0;  // blocks
  while (true) {
    portENTER_CRITICAL(&this->sent_lock_);
    const int64_t sent_at = this->sent_at_, sent = this->sent_blocks_;
    portEXIT_CRITICAL(&this->sent_lock_);
    // The block with the number `sent` is leaving now, so the next one written comes after it
    written = std::max(written, sent + 1);
    const int64_t play_time = sent_at + (written - sent) * BLOCK_US;

    xSemaphoreTake(this->mutex_, portMAX_DELAY);
    this->receiver_->render(play_time + this->clock_offset_, esp_timer_get_time() + this->clock_offset_, block);
    xSemaphoreGive(this->mutex_);
    if (this->outputs_ == 1) {
      for (int i = BLOCK_FRAMES - 1; i >= 0; i--)
        block[i * 2] = block[i * 2 + 1] = block[i];
    }

    size_t size;
    i2s_channel_write(this->channel_, block, sizeof(block), &size, portMAX_DELAY);
    written++;
  }
}

void UdpAudioStream::receive_() {
  // Longer than any message, so that a packet that is too long keeps a wrong length
  alignas(8) static uint8_t packet[sizeof(AudioMessage) + 8];
  int64_t next_reading = 0;
  while (true) {
    sockaddr_in from;
    socklen_t from_size = sizeof(from);
    const int size =
        recvfrom(this->socket_, packet, sizeof(packet), 0, reinterpret_cast<sockaddr *>(&from), &from_size);
    const int64_t now = esp_timer_get_time();

    xSemaphoreTake(this->mutex_, portMAX_DELAY);
    if (now >= next_reading) {
      this->update_clock_();
      next_reading = now + CLOCK_READING_US;
    }
    if (size > 0)
      this->receiver_->receive(packet, size, {from.sin_addr.s_addr, from.sin_port}, now + this->clock_offset_);
    this->receiver_->tick(now + this->clock_offset_);
    xSemaphoreGive(this->mutex_);
  }
}

/// Compare the local time with the access point's time (TSF, sent in every beacon).
void UdpAudioStream::update_clock_() {
  int64_t shortest = INT64_MAX, offset = 0;
  for (int i = 0; i < 3; i++) {
    const int64_t before = esp_timer_get_time();
    const int64_t access_point_time = esp_wifi_get_tsf_time(WIFI_IF_STA);
    const int64_t after = esp_timer_get_time();
    if (access_point_time == 0)
      return;  // not connected
    if (after - before < shortest) {
      shortest = after - before;
      offset = access_point_time - (before + after) / 2;
    }
  }

  const bool has_jumped = !this->has_clock_ || std::abs(offset - this->clock_offset_) > CLOCK_JUMP_US;
  this->clock_offset_ = offset;
  if (!has_jumped && this->clock_readings_++ % READINGS_PER_ACCESS_POINT_CHECK != 0)
    return;

  wifi_ap_record_t record;
  if (esp_wifi_sta_get_ap_info(&record) != ESP_OK)
    return;
  this->receiver_->set_rssi(record.rssi);
  if (has_jumped || memcmp(record.bssid, this->access_point_, CLOCK_ID_SIZE) != 0) {
    memcpy(this->access_point_, record.bssid, CLOCK_ID_SIZE);
    this->receiver_->break_clock(record.bssid);
    this->has_clock_ = true;
  }
}

}  // namespace esphome::udp_audio_stream
