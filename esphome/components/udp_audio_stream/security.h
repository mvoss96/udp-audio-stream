#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

#include <psa/crypto.h>

namespace esphome::udp_audio_stream {

/// Fill a buffer from the cryptographic random generator.
void fill_random(void *data, size_t size);

/// The two keys of one session.
class SessionKeys {
 public:
  /// `code` has 16 characters without hyphens.
  SessionKeys(const std::string &code, const uint8_t *sender_nonce, const uint8_t *receiver_nonce);
  ~SessionKeys();
  SessionKeys(const SessionKeys &) = delete;
  SessionKeys &operator=(const SessionKeys &) = delete;

  /// Write the tag of a message without sound. `clear_size` is the offset of the tag. `context` stands before the
  /// message in the authenticated data.
  void seal(uint8_t *message, size_t clear_size, uint64_t counter, const uint8_t *context = nullptr,
            size_t context_size = 0) const;

  /// Check the tag of a message from the sender and decrypt the sound behind it in place.
  bool unseal(uint8_t *message, size_t clear_size, uint64_t counter, size_t sound_size = 0) const;

 protected:
  psa_key_id_t sender_key_{0};
  psa_key_id_t receiver_key_{0};
};

}  // namespace esphome::udp_audio_stream
