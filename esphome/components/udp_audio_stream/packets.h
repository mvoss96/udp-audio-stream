#pragma once

#include <cstddef>
#include <cstdint>

/// The messages of UDP Audio Stream as plain structures, see docs/protocol.md. Little-endian processors only.
namespace esphome::udp_audio_stream {

static constexpr uint8_t VERSION = 1;
static constexpr uint32_t SAMPLE_RATE = 48000;
static constexpr int PACKET_FRAMES = 240;
static constexpr int64_t PACKET_US = 5000;
static constexpr size_t NONCE_SIZE = 16;
static constexpr size_t TAG_SIZE = 16;
static constexpr size_t CLOCK_ID_SIZE = 6;

static constexpr uint64_t NO_ECHO = UINT64_MAX;
static constexpr int32_t NO_MARGIN = INT32_MAX;

enum Type : uint8_t { OPEN = 1, ACCEPT = 2, REJECT = 3, CLOSE = 4, AUDIO = 5, STATUS = 6 };
enum RejectReason : uint8_t { REJECT_VERSION = 1, REJECT_FORMAT = 2 };
enum CloseReason : uint8_t { CLOSE_STOPPED = 1, CLOSE_TAKEN_OVER = 2 };
enum State : uint8_t { STATE_OPEN = 1, STATE_PLAYING = 2 };

struct Header {
  uint8_t magic[2]{'U', 'A'};
  uint8_t version{VERSION};
  uint8_t type;
};

struct OpenMessage {
  Header header{.type = OPEN};
  uint8_t nonce[NONCE_SIZE];
  uint32_t sample_rate;
  uint16_t packet_frames;
  uint8_t channels;
  uint8_t bits;
  uint8_t wants_mic;
  uint8_t padding[39];
};

struct AcceptMessage {
  Header header{.type = ACCEPT};
  uint8_t nonce[NONCE_SIZE];
  uint8_t receiver_nonce[NONCE_SIZE];
  uint32_t session;
  uint16_t clock_epoch;
  uint8_t clock_id[CLOCK_ID_SIZE];
  uint8_t outputs;
  uint8_t needs_code;
  uint16_t output_lead_ms;
  uint8_t tag[TAG_SIZE]{};
};

struct RejectMessage {
  Header header{.type = REJECT};
  uint8_t nonce[NONCE_SIZE];
  uint8_t reason;
  uint8_t padding[3]{};
};

struct CloseMessage {
  Header header{.type = CLOSE};
  uint32_t session;
  uint8_t reason;
  uint8_t padding[3]{};
  uint8_t tag[TAG_SIZE]{};
};

struct AudioMessage {
  Header header{.type = AUDIO};
  uint32_t session;
  uint64_t frame;
  int64_t play_time;
  uint16_t clock_epoch;
  uint8_t channels;
  uint8_t padding[5];
  uint8_t tag[TAG_SIZE];
  int16_t samples[PACKET_FRAMES * 2];
};

struct StatusMessage {
  Header header{.type = STATUS};
  uint32_t session;
  uint16_t clock_epoch;
  uint8_t clock_id[CLOCK_ID_SIZE];
  uint64_t echo_frame;
  int64_t echo_rx_time;
  uint32_t packets_received;
  uint32_t packets_late;
  uint32_t gaps;
  uint32_t concealed_frames;
  int32_t min_margin_us;
  int16_t rate_ppm;
  int8_t rssi_dbm;
  uint8_t state;
  uint32_t number;
  uint8_t padding[4]{};
  uint8_t tag[TAG_SIZE]{};
};

static_assert(sizeof(OpenMessage) == 68);
static_assert(sizeof(AcceptMessage) == 68 && offsetof(AcceptMessage, tag) == 52);
static_assert(sizeof(RejectMessage) == 24);
static_assert(sizeof(CloseMessage) == 28 && offsetof(CloseMessage, tag) == 12);
static_assert(offsetof(AudioMessage, tag) == 32 && offsetof(AudioMessage, samples) == 48);
static_assert(sizeof(StatusMessage) == 80 && offsetof(StatusMessage, tag) == 64);

/// Time of a frame since the start of the stream in microseconds.
constexpr int64_t frame_time(uint64_t frame) { return static_cast<int64_t>(frame * 125 / 6); }

}  // namespace esphome::udp_audio_stream
