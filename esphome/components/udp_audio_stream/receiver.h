#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "packets.h"
#include "playout.h"
#include "security.h"

namespace esphome::udp_audio_stream {

struct Address {
  uint32_t ip;
  uint16_t port;
  bool operator==(const Address &) const = default;
};

/// Session rules and playback, without a microphone.
///
/// Knows neither sockets nor clocks, so the same code runs on the device and in tests on a computer. All times are in
/// the receiver's own clock, in microseconds. Not safe for several tasks at once.
class Receiver {
 public:
  using Send = std::function<void(const void *data, size_t size, const Address &address)>;

  /// `max_volume` is a factor in 1/65536. `code` has 16 characters without hyphens; empty: everybody can play.
  /// `output_lead_ms` is the longest time between `render` and playback.
  Receiver(Send send, int outputs, uint32_t max_volume, std::string code, uint16_t output_lead_ms)
      : send_(std::move(send)),
        outputs_(outputs),
        max_volume_(max_volume),
        code_(std::move(code)),
        output_lead_ms_(output_lead_ms),
        playout_(outputs),
        output_lead_(output_lead_ms * 1000) {}

  /// Handle a packet that arrived at `now`. `data` is aligned to 8 bytes and is changed.
  void receive(uint8_t *data, size_t size, const Address &address, int64_t now);
  /// Send what is due and end a session whose sender is gone. Call it every few milliseconds.
  void tick(int64_t now);
  /// Write the next 120 frames. `play_time` is when the first of them leaves the output.
  void render(int64_t play_time, int64_t now, int16_t *block);
  /// Report that there is a clock now, or that it jumped or was replaced. All known play times become invalid.
  void break_clock(const uint8_t *clock_id);
  /// End the running session, for example because the user stopped the sound at the receiver.
  void stop(int64_t now);
  void set_rssi(int8_t rssi) { this->rssi_ = rssi; }
  bool is_open() const { return this->session_ != nullptr; }

 protected:
  struct Session {
    Address address;
    AcceptMessage accept;
    uint8_t channels;
    int64_t last_valid;
    std::unique_ptr<SessionKeys> keys;  // empty without a code
    uint32_t status_number{0};
    int64_t next_status{0};  // 0: no valid audio yet
    int64_t last_playable{INT64_MIN};
    uint32_t packets_received{0};
    uint32_t packets_late{0};
    uint64_t echo_frame{NO_ECHO};
    int64_t echo_rx_time{0};
    int32_t min_margin{NO_MARGIN};
  };
  struct DueClose {
    int64_t time;
    CloseMessage message;
    Address address;
  };

  std::unique_ptr<Session> *find_(uint32_t number, const Address &address);
  void on_open_(const OpenMessage &message, const Address &address, int64_t now);
  void on_close_(CloseMessage &message, const Address &address);
  void on_audio_(AudioMessage &message, size_t sound_size, const Address &address, int64_t now);
  void start_pending_(int64_t now);
  void send_away_(int64_t now);
  void send_reject_(const uint8_t *nonce, RejectReason reason, const Address &address);
  void send_status_(int64_t now);
  void end_session_();

  Send send_;
  int outputs_;
  uint32_t max_volume_;
  std::string code_;
  uint16_t output_lead_ms_;
  Playout playout_;
  std::unique_ptr<Session> session_;
  std::unique_ptr<Session> pending_;
  std::vector<DueClose> closes_;
  bool has_clock_{false};
  uint8_t clock_id_[CLOCK_ID_SIZE]{};
  uint16_t clock_epoch_{0};
  int64_t output_lead_;
  int8_t rssi_{0};
};

}  // namespace esphome::udp_audio_stream
