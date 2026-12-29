#include "receiver.h"

#include <algorithm>
#include <cstring>

namespace esphome::udp_audio_stream {

static constexpr int64_t STATUS_US = 100000;
static constexpr int64_t SESSION_TIMEOUT_US = 5000000;
static constexpr int64_t SOUND_TIMEOUT_US = 500000;
static constexpr int64_t MAX_LATE_US = 1000000;
static constexpr int64_t MAX_AHEAD_US = RING_PACKETS * PACKET_US;
static constexpr int CLOSE_REPEATS = 3;
static constexpr int64_t CLOSE_PAUSE_US = 20000;
static constexpr uint64_t MAX_FRAME = 1ULL << 50;  // 700 years, keeps the arithmetic in range

void Receiver::receive(uint8_t *data, size_t size, const Address &address, int64_t now) {
  if (size < sizeof(Header) || data[0] != 'U' || data[1] != 'A')
    return;
  const auto *header = reinterpret_cast<const Header *>(data);
  if (header->version != VERSION) {
    // The header and the nonce of OPEN stay the same in all versions
    if (header->type == OPEN && size >= sizeof(Header) + NONCE_SIZE)
      this->send_reject_(data + sizeof(Header), REJECT_VERSION, address);
    return;
  }

  if (header->type == OPEN && size == sizeof(OpenMessage)) {
    this->on_open_(*reinterpret_cast<const OpenMessage *>(data), address, now);
  } else if (header->type == CLOSE && size == sizeof(CloseMessage)) {
    this->on_close_(*reinterpret_cast<CloseMessage *>(data), address);
  } else if (header->type == AUDIO && size > offsetof(AudioMessage, samples)) {
    auto &message = *reinterpret_cast<AudioMessage *>(data);
    const size_t sound_size = size - offsetof(AudioMessage, samples);
    if (message.channels <= 2 && sound_size == message.channels * PACKET_FRAMES * sizeof(int16_t))
      this->on_audio_(message, sound_size, address, now);
  }
}

void Receiver::tick(int64_t now) {
  std::erase_if(this->closes_, [&](const DueClose &close) {
    if (close.time > now)
      return false;
    this->send_(&close.message, sizeof(close.message), close.address);
    return true;
  });

  if (this->pending_ && now - this->pending_->last_valid > SESSION_TIMEOUT_US)
    this->pending_.reset();
  if (!this->session_)
    return;
  if (now - this->session_->last_valid > SESSION_TIMEOUT_US) {
    this->end_session_();
  } else if (this->session_->next_status <= now) {
    this->send_status_(now);
  }
}

void Receiver::render(int64_t play_time, int64_t now, int16_t *block) {
  this->output_lead_ = play_time - now;
  this->playout_.render(play_time, block);
  if (this->max_volume_ != 65536) {
    for (int i = 0; i < BLOCK_FRAMES * this->outputs_; i++)
      block[i] = static_cast<int64_t>(block[i]) * this->max_volume_ / 65536;
  }
}

void Receiver::break_clock(const uint8_t *clock_id) {
  memcpy(this->clock_id_, clock_id, CLOCK_ID_SIZE);
  this->has_clock_ = true;
  this->clock_epoch_++;
  this->playout_.clear();
  if (this->session_)
    this->session_->echo_frame = NO_ECHO;
}

void Receiver::stop(int64_t now) {
  if (!this->session_)
    return;
  this->send_away_(now);
  this->end_session_();
}

/// Return the running or the pending session with this number and sender.
std::unique_ptr<Receiver::Session> *Receiver::find_(uint32_t number, const Address &address) {
  for (auto *session : {&this->session_, &this->pending_}) {
    if (*session && (*session)->accept.session == number && (*session)->address == address)
      return session;
  }
  return nullptr;
}

void Receiver::on_open_(const OpenMessage &message, const Address &address, int64_t now) {
  if (!this->has_clock_)
    return;
  if (message.sample_rate != SAMPLE_RATE || message.packet_frames != PACKET_FRAMES || message.bits != 16 ||
      message.wants_mic != 0 || message.channels < 1 || message.channels > this->outputs_) {
    this->send_reject_(message.nonce, REJECT_FORMAT, address);
    return;
  }

  for (auto *session : {&this->session_, &this->pending_}) {
    if (*session && (*session)->address == address &&
        memcmp((*session)->accept.nonce, message.nonce, NONCE_SIZE) == 0) {
      this->send_(&(*session)->accept, sizeof(AcceptMessage), address);
      return;
    }
  }

  auto session = std::make_unique<Session>();
  session->address = address;
  session->channels = message.channels;
  session->last_valid = now;
  AcceptMessage &accept = session->accept;
  memcpy(accept.nonce, message.nonce, NONCE_SIZE);
  fill_random(accept.receiver_nonce, NONCE_SIZE);
  do {
    fill_random(&accept.session, sizeof(accept.session));
  } while (accept.session == 0);
  accept.clock_epoch = this->clock_epoch_;
  memcpy(accept.clock_id, this->clock_id_, CLOCK_ID_SIZE);
  accept.outputs = this->outputs_;
  accept.needs_code = !this->code_.empty();
  accept.output_lead_ms = this->output_lead_ms_;
  if (accept.needs_code) {
    session->keys = std::make_unique<SessionKeys>(this->code_, message.nonce, accept.receiver_nonce);
    session->keys->seal(reinterpret_cast<uint8_t *>(&accept), offsetof(AcceptMessage, tag), 0,
                        reinterpret_cast<const uint8_t *>(&message), sizeof(message));
  }
  this->pending_ = std::move(session);
  this->send_(&this->pending_->accept, sizeof(AcceptMessage), address);
}

void Receiver::on_close_(CloseMessage &message, const Address &address) {
  auto *session = this->find_(message.session, address);
  if (session == nullptr)
    return;
  const auto &keys = (*session)->keys;
  if (keys && !keys->unseal(reinterpret_cast<uint8_t *>(&message), offsetof(CloseMessage, tag), message.reason))
    return;
  if (session == &this->pending_) {
    this->pending_.reset();
  } else {
    this->end_session_();
  }
}

/// Tell the running session's sender that it has lost the receiver.
void Receiver::send_away_(int64_t now) {
  CloseMessage close{};
  close.session = this->session_->accept.session;
  close.reason = CLOSE_TAKEN_OVER;
  if (this->session_->keys)
    this->session_->keys->seal(reinterpret_cast<uint8_t *>(&close), offsetof(CloseMessage, tag), close.reason);
  for (int i = 0; i < CLOSE_REPEATS; i++)
    this->closes_.push_back({now + i * CLOSE_PAUSE_US, close, this->session_->address});
}

/// Make the pending session the running one. Its first audio proved that the sender got the ACCEPT.
void Receiver::start_pending_(int64_t now) {
  if (this->session_)
    this->send_away_(now);
  this->session_ = std::move(this->pending_);
  this->session_->next_status = now + STATUS_US;
  this->playout_.start();
}

void Receiver::on_audio_(AudioMessage &message, size_t sound_size, const Address &address, int64_t now) {
  auto *found = this->find_(message.session, address);
  if (found == nullptr || message.channels != (*found)->channels || message.frame % PACKET_FRAMES != 0 ||
      message.frame > MAX_FRAME)
    return;
  const auto &keys = (*found)->keys;
  if (keys && !keys->unseal(reinterpret_cast<uint8_t *>(&message), offsetof(AudioMessage, tag), message.frame,
                            sound_size))
    return;
  if (found == &this->pending_)
    this->start_pending_(now);

  Session &session = *this->session_;
  session.last_valid = now;
  session.packets_received++;
  if (session.echo_frame == NO_ECHO ||
      now - frame_time(message.frame) < session.echo_rx_time - frame_time(session.echo_frame)) {
    session.echo_frame = message.frame;
    session.echo_rx_time = now;
  }

  if (message.play_time == 0 || message.clock_epoch != this->clock_epoch_ || message.play_time <= now - MAX_LATE_US ||
      message.play_time > now + MAX_AHEAD_US)
    return;
  session.last_playable = now;
  const int32_t margin = message.play_time - now - this->output_lead_;
  session.min_margin = std::min(session.min_margin, margin);
  if (margin < 0)
    session.packets_late++;
  this->playout_.add(message.frame, message.play_time, message.samples, message.channels);
}

void Receiver::send_reject_(const uint8_t *nonce, RejectReason reason, const Address &address) {
  RejectMessage reject{};
  memcpy(reject.nonce, nonce, NONCE_SIZE);
  reject.reason = reason;
  this->send_(&reject, sizeof(reject), address);
}

void Receiver::send_status_(int64_t now) {
  Session &session = *this->session_;
  StatusMessage status{};
  status.session = session.accept.session;
  status.clock_epoch = this->clock_epoch_;
  memcpy(status.clock_id, this->clock_id_, CLOCK_ID_SIZE);
  status.echo_frame = session.echo_frame;
  status.echo_rx_time = session.echo_rx_time;
  status.packets_received = session.packets_received;
  status.packets_late = session.packets_late;
  status.gaps = this->playout_.get_gaps();
  status.concealed_frames = this->playout_.get_concealed_frames();
  status.min_margin_us = session.min_margin;
  status.rate_ppm = this->playout_.take_rate_ppm();
  status.rssi_dbm = this->rssi_;
  status.state = session.last_playable >= now - SOUND_TIMEOUT_US ? STATE_PLAYING : STATE_OPEN;
  status.number = session.status_number++;
  if (session.keys)
    session.keys->seal(reinterpret_cast<uint8_t *>(&status), offsetof(StatusMessage, tag), status.number);
  this->send_(&status, sizeof(status), session.address);
  session.echo_frame = NO_ECHO;
  session.echo_rx_time = 0;
  session.min_margin = NO_MARGIN;
  session.next_status = std::max(session.next_status + STATUS_US, now);
}

void Receiver::end_session_() {
  this->session_.reset();
  this->playout_.start();
}

}  // namespace esphome::udp_audio_stream
