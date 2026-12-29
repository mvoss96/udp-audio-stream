#include "udp_audio_media_source.h"

#include <cstring>

#include <esp_timer.h>

#include "esphome/core/log.h"

namespace esphome::udp_audio_stream {

static const char *const TAG = "udp_audio_stream.media_source";

static constexpr char URI_PREFIX[] = "udpaudio://";
static constexpr char PLAY_URI[] = "udpaudio://current";

// The I2S speaker of ESPHome holds 50 ms in its output and takes the next 10 ms at once
static constexpr int64_t QUEUE_US = 65000;
static constexpr int64_t SPEAKER_BUFFER_US = 10000;
static constexpr int64_t SPEAKER_OUTPUT_US = 50000;
static constexpr uint32_t START_TIMEOUT_MS = 5000;

uint16_t UdpAudioMediaSource::get_lead_ms() const { return (QUEUE_US + BLOCK_US + 999) / 1000; }

bool UdpAudioMediaSource::start_output() {
  // On core 0, whose timer ends the waits of this task. On core 1 of an ESP32-S3 it often woke up to 20 ms late.
  return xTaskCreatePinnedToCore([](void *self) { static_cast<UdpAudioMediaSource *>(self)->play_(); }, "uas_play", 4096,
                                 this, 18, &this->task_, 0) == pdPASS;
}

void UdpAudioMediaSource::loop() {
  this->disable_loop();
  const bool is_idle = this->get_state() == media_source::MediaSourceState::IDLE;
  if (!this->parent_->is_open()) {
    this->is_requested_ = false;
    this->is_playing_ = false;
    this->set_state_(media_source::MediaSourceState::IDLE);
  } else if (!is_idle) {
    if (!this->is_playing_) {
      this->reset_count_();
      this->is_playing_ = true;
      xTaskNotifyGive(this->task_);
    }
  } else if (!this->is_requested_) {
    // The player stops its current source and then calls play_uri()
    this->is_requested_ = true;
    this->request_play_uri_(PLAY_URI);
    this->set_timeout("start", START_TIMEOUT_MS, [this]() {
      if (this->is_requested_ && this->get_state() == media_source::MediaSourceState::IDLE) {
        ESP_LOGW(TAG, "The media player did not start");
        this->handle_command(media_source::MediaSourceCommand::STOP);
      }
    });
  }
}

bool UdpAudioMediaSource::can_handle(const std::string &uri) const { return uri.starts_with(URI_PREFIX); }

bool UdpAudioMediaSource::play_uri(const std::string &uri) {
  // Without a sender it stays idle. A failure would make a player with repeat try again without end.
  if (this->parent_->is_open()) {
    this->set_state_(media_source::MediaSourceState::PLAYING);
    // The player resets its count of frames after this call, so the first block has to wait for the next loop
    this->enable_loop();
  }
  return true;
}

void UdpAudioMediaSource::handle_command(media_source::MediaSourceCommand command) {
  if (command != media_source::MediaSourceCommand::STOP)
    return;
  this->is_requested_ = false;
  this->is_playing_ = false;
  if (this->parent_->is_open())
    this->parent_->stop_session();
  this->set_state_(media_source::MediaSourceState::IDLE);
}

void UdpAudioMediaSource::notify_audio_played(uint32_t frames, int64_t timestamp) {
  portENTER_CRITICAL(&this->played_lock_);
  this->played_ += frames;
  this->played_at_ = timestamp;
  portEXIT_CRITICAL(&this->played_lock_);
}

void UdpAudioMediaSource::reset_count_() {
  portENTER_CRITICAL(&this->played_lock_);
  this->played_ = 0;
  this->played_at_ = 0;
  portEXIT_CRITICAL(&this->played_lock_);
}

/// Keep the speaker's queue at a constant length. What the speaker has played tells when the next block is heard.
void UdpAudioMediaSource::play_() {
  const int outputs = this->parent_->get_outputs();
  const audio::AudioStreamInfo format(16, outputs, SAMPLE_RATE);
  const size_t size = BLOCK_FRAMES * outputs * sizeof(int16_t);
  int16_t block[BLOCK_FRAMES * MAX_OUTPUTS];
  int64_t written = 0;  // frames
  // Silence that the speaker put in when it ran empty and has not reported yet, and how much was written before it
  int64_t silence = 0, written_before = 0;
  int times_empty = 0;
  while (true) {
    if (!this->is_playing_) {
      // Not at each time, because writing a log message takes milliseconds
      if (times_empty > 0)
        ESP_LOGD(TAG, "Speaker ran empty %d times", times_empty);
      times_empty = 0;
      written = silence = 0;
      ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
      continue;
    }

    portENTER_CRITICAL(&this->played_lock_);
    const int64_t played = this->played_, played_at = this->played_at_;
    portEXIT_CRITICAL(&this->played_lock_);
    const int64_t queued = (written - played) * 125 / 6;
    if (played > written_before)
      silence = 0;
    int64_t play_time = played_at + queued + silence;
    const int64_t now = esp_timer_get_time();
    if (played_at == 0) {
      // Silence until the speaker reports its first buffer
      if (queued >= QUEUE_US + SPEAKER_BUFFER_US) {
        vTaskDelay(1);
        continue;
      }
      memset(block, 0, size);
    } else if (play_time >= now + QUEUE_US) {
      vTaskDelay(1);
      continue;
    } else {
      const int64_t missing = now + SPEAKER_OUTPUT_US - play_time;
      if (missing > 0) {
        times_empty++;
        play_time += missing;
        silence += missing;
        written_before = written;
      }
      this->parent_->render(play_time, block);
    }

    const auto *data = reinterpret_cast<const uint8_t *>(block);
    for (size_t done = 0; done < size && this->is_playing_;) {
      const size_t taken = this->write_output(data + done, size - done, 0, format);
      done += taken;
      if (taken == 0)
        vTaskDelay(1);
    }
    written += BLOCK_FRAMES;
  }
}

}  // namespace esphome::udp_audio_stream
