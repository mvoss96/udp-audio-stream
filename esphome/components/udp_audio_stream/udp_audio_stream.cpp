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
  // Holds 31 KB of sound, in PSRAM if there is any
  auto *memory = RAMAllocator<Receiver>().allocate(1);
  if (memory == nullptr) {
    this->mark_failed();
    return;
  }
  this->receiver_ = new (memory)
      Receiver(send, this->outputs_, this->max_volume_, this->code_, this->output_->get_lead_ms());
  this->mutex_ = xSemaphoreCreateMutex();

  sockaddr_in own{};
  own.sin_family = AF_INET;
  own.sin_port = htons(PORT);
  this->socket_ = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
  if (this->socket_ < 0 || bind(this->socket_, reinterpret_cast<sockaddr *>(&own), sizeof(own)) != 0 ||
      !this->output_->start_output()) {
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
  if (!this->task_.create([](void *self) { static_cast<UdpAudioStream *>(self)->receive_(); }, "uas_receive", 8192,
                          this, 17, this->task_stack_in_psram_))
    this->mark_failed();
}

void UdpAudioStream::dump_config() {
  ESP_LOGCONFIG(TAG,
                "UDP Audio Stream:\n"
                "  Outputs: %d\n"
                "  Code: %s\n"
                "  Task stack in PSRAM: %s",
                this->outputs_, YESNO(!this->code_.empty()), YESNO(this->task_stack_in_psram_));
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

void UdpAudioStream::render(int64_t play_time, int16_t *block) {
  xSemaphoreTake(this->mutex_, portMAX_DELAY);
  this->receiver_->render(play_time + this->clock_offset_, esp_timer_get_time() + this->clock_offset_, block);
  xSemaphoreGive(this->mutex_);
}

void UdpAudioStream::stop_session() {
  xSemaphoreTake(this->mutex_, portMAX_DELAY);
  this->receiver_->stop(esp_timer_get_time() + this->clock_offset_);
  this->is_open_ = false;
  xSemaphoreGive(this->mutex_);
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

    if (now >= next_reading) {
      this->update_clock_();
      next_reading = now + CLOCK_READING_US;
    }
    xSemaphoreTake(this->mutex_, portMAX_DELAY);
    if (size > 0)
      this->receiver_->receive(packet, size, {from.sin_addr.s_addr, from.sin_port}, now + this->clock_offset_);
    this->receiver_->tick(now + this->clock_offset_);
    const bool is_open = this->receiver_->is_open();
    const bool has_changed = this->is_open_.exchange(is_open) != is_open;
    xSemaphoreGive(this->mutex_);
    if (has_changed)
      this->output_->on_session_changed();
  }
}

/// Compare the local time with the access point's time (TSF, sent in every beacon).
/// The Wi-Fi functions take several milliseconds, so they are called without the mutex that render() needs.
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
  wifi_ap_record_t record;
  const bool has_record = (has_jumped || this->clock_readings_++ % READINGS_PER_ACCESS_POINT_CHECK == 0) &&
                          esp_wifi_sta_get_ap_info(&record) == ESP_OK;

  xSemaphoreTake(this->mutex_, portMAX_DELAY);
  this->clock_offset_ = offset;
  if (has_record) {
    this->receiver_->set_rssi(record.rssi);
    if (has_jumped || memcmp(record.bssid, this->access_point_, CLOCK_ID_SIZE) != 0) {
      memcpy(this->access_point_, record.bssid, CLOCK_ID_SIZE);
      this->receiver_->break_clock(record.bssid);
      this->has_clock_ = true;
    }
  }
  xSemaphoreGive(this->mutex_);
}

}  // namespace esphome::udp_audio_stream
