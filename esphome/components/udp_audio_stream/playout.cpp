#include "playout.h"

#include <algorithm>
#include <cstring>

namespace esphome::udp_audio_stream {

static constexpr int MAX_DRIFT_FRAMES = 96;

void Playout::start() {
  this->clear();
  this->leave_sound_();
  this->played_until_ = 0;
  this->interrupted_ = false;
  this->gaps_ = 0;
  this->concealed_frames_ = 0;
  this->stretched_frames_ = 0;
  this->rendered_frames_ = 0;
}

void Playout::clear() {
  for (auto &packet : this->ring_)
    packet.number = -1;
  this->anchor_frame_ = -1;
}

void Playout::add(uint64_t frame, int64_t play_time, const int16_t *samples, int channels) {
  if (static_cast<int64_t>(frame) > this->anchor_frame_) {
    this->anchor_frame_ = frame;
    this->anchor_time_ = play_time;
  }

  const int64_t number = frame / PACKET_FRAMES;
  Packet &packet = this->ring_[number % RING_PACKETS];
  if (packet.number > number)
    return;
  packet.number = number;
  if (channels == this->outputs_) {
    memcpy(packet.samples, samples, PACKET_FRAMES * channels * sizeof(int16_t));
  } else {
    for (int i = 0; i < PACKET_FRAMES; i++)
      packet.samples[i * 2] = packet.samples[i * 2 + 1] = samples[i];
  }
}

void Playout::render(int64_t play_time, int16_t *block) {
  bool has_sound = false;
  if (this->position_ >= 0) {
    has_sound = this->continue_(play_time, block);
    if (!has_sound) {
      this->leave_sound_();
      this->interrupted_ = true;
      this->gaps_++;
    }
  }
  if (!has_sound && this->tail_position_ == FADE_FRAMES)
    has_sound = this->resume_(play_time, block);

  const size_t size = BLOCK_FRAMES * this->outputs_ * sizeof(int16_t);
  if (!has_sound) {
    if (this->tail_position_ < FADE_FRAMES) {
      memcpy(block, this->tail_ + this->tail_position_ * this->outputs_, size);
      this->tail_position_ += BLOCK_FRAMES;
    } else {
      memset(block, 0, size);
    }
    if (this->interrupted_)
      this->concealed_frames_ += BLOCK_FRAMES;
  }

  this->rendered_frames_ += BLOCK_FRAMES;
  const int kept = (FADE_FRAMES - BLOCK_FRAMES) * this->outputs_;
  memmove(this->history_, this->history_ + BLOCK_FRAMES * this->outputs_, kept * sizeof(int16_t));
  memcpy(this->history_ + kept, block, size);
}

int Playout::take_rate_ppm() {
  const int rate = static_cast<int64_t>(this->stretched_frames_) * 1000000 / std::max(this->rendered_frames_, 1);
  this->stretched_frames_ = 0;
  this->rendered_frames_ = 0;
  return rate;
}

/// Begin the fade-out: the last frames backwards, so that the signal continues without a step.
void Playout::leave_sound_() {
  if (this->position_ < 0)
    return;
  for (int i = 0; i < FADE_FRAMES; i++) {
    for (int output = 0; output < this->outputs_; output++) {
      const int sample = this->history_[(FADE_FRAMES - 1 - i) * this->outputs_ + output];
      this->tail_[i * this->outputs_ + output] = sample * (FADE_FRAMES - 1 - i) / (FADE_FRAMES - 1);
    }
  }
  this->tail_position_ = 0;
  this->position_ = -1;
}

/// The frame that the schedule demands at a time, in thousandths of a frame.
int64_t Playout::thousandths_at_(int64_t play_time) const {
  return this->anchor_frame_ * 1000 + (play_time - this->anchor_time_) * (SAMPLE_RATE / 1000);
}

/// Write the block at the current position. False when sound is missing or the schedule jumped.
bool Playout::continue_(int64_t play_time, int16_t *block) {
  if (this->anchor_frame_ < 0)
    return false;
  const int64_t drift = this->thousandths_at_(play_time) - this->position_ * 1000;
  if (drift > MAX_DRIFT_FRAMES * 1000 || drift < -MAX_DRIFT_FRAMES * 1000)
    return false;

  // Follow the schedule by squeezing one frame more or less into the block
  const int used = BLOCK_FRAMES + (drift > 1000 ? 1 : drift < -1000 ? -1 : 0);
  if (used == BLOCK_FRAMES) {
    if (!this->read_(this->position_, BLOCK_FRAMES, block))
      return false;
  } else {
    int16_t source[(BLOCK_FRAMES + 1) * MAX_OUTPUTS];
    if (!this->read_(this->position_, std::max(used, BLOCK_FRAMES), source))
      return false;
    for (int i = 0; i < BLOCK_FRAMES; i++) {
      const int16_t *from = source + i * used / BLOCK_FRAMES * this->outputs_;
      const int share = i * used % BLOCK_FRAMES;
      for (int output = 0; output < this->outputs_; output++) {
        const int sum = from[output] * (BLOCK_FRAMES - share) + from[output + this->outputs_] * share;
        block[i * this->outputs_ + output] = (sum + (sum < 0 ? -1 : 1) * BLOCK_FRAMES / 2) / BLOCK_FRAMES;
      }
    }
    this->stretched_frames_ += BLOCK_FRAMES - used;
  }
  this->play_(block, used);
  return true;
}

/// Write the first block after silence. False when there is nothing to play yet.
bool Playout::resume_(int64_t play_time, int16_t *block) {
  if (this->anchor_frame_ < 0)
    return false;
  const int64_t wanted = this->thousandths_at_(play_time) + 500;
  if (wanted < 0 || wanted / 1000 < this->played_until_ || !this->read_(wanted / 1000, BLOCK_FRAMES, block))
    return false;
  this->position_ = wanted / 1000;
  this->faded_in_ = 0;
  this->interrupted_ = false;
  this->play_(block, BLOCK_FRAMES);
  return true;
}

void Playout::play_(int16_t *block, int used) {
  this->position_ += used;
  this->played_until_ = this->position_;
  if (this->faded_in_ < FADE_FRAMES) {
    for (int i = 0; i < BLOCK_FRAMES * this->outputs_; i++)
      block[i] = block[i] * (this->faded_in_ + i / this->outputs_) / FADE_FRAMES;
    this->faded_in_ += BLOCK_FRAMES;
  }
}

/// Copy frames from the buffer. False unless all of them are there.
bool Playout::read_(int64_t first, int count, int16_t *samples) const {
  while (count > 0) {
    const int64_t number = first / PACKET_FRAMES;
    const Packet &packet = this->ring_[number % RING_PACKETS];
    if (packet.number != number)
      return false;
    const int inside = first % PACKET_FRAMES;
    const int part = std::min(count, PACKET_FRAMES - inside);
    memcpy(samples, packet.samples + inside * this->outputs_, part * this->outputs_ * sizeof(int16_t));
    samples += part * this->outputs_;
    first += part;
    count -= part;
  }
  return true;
}

}  // namespace esphome::udp_audio_stream
