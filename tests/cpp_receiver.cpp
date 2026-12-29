// C interface of the ESPHome receiver, for the tests in Python.

#include <cstring>
#include <vector>

#include "receiver.h"

using namespace esphome::udp_audio_stream;

extern "C" {

using SendCallback = void (*)(const void *data, size_t size, uint32_t ip, uint16_t port);

Receiver *receiver_new(SendCallback send, int outputs, uint32_t max_volume, const char *code, uint16_t output_lead_ms) {
  auto forward = [send](const void *data, size_t size, const Address &to) { send(data, size, to.ip, to.port); };
  return new Receiver(forward, outputs, max_volume, code, output_lead_ms);
}

void receiver_delete(Receiver *receiver) { delete receiver; }

void receiver_receive(Receiver *receiver, const uint8_t *data, size_t size, uint32_t ip, uint16_t port, int64_t now) {
  std::vector<uint64_t> aligned(size / 8 + 1);
  memcpy(aligned.data(), data, size);
  receiver->receive(reinterpret_cast<uint8_t *>(aligned.data()), size, {ip, port}, now);
}

void receiver_stop(Receiver *receiver, int64_t now) { receiver->stop(now); }

void receiver_tick(Receiver *receiver, int64_t now) { receiver->tick(now); }

void receiver_render(Receiver *receiver, int64_t play_time, int64_t now, int16_t *block) {
  receiver->render(play_time, now, block);
}

void receiver_break_clock(Receiver *receiver, const uint8_t *clock_id) { receiver->break_clock(clock_id); }

bool receiver_is_open(Receiver *receiver) { return receiver->is_open(); }
}
