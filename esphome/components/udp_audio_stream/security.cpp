#include "security.h"

#include <cstdlib>
#include <cstring>

#include "packets.h"

namespace esphome::udp_audio_stream {

static constexpr size_t KEY_SIZE = 16;
static constexpr size_t HASH_SIZE = 32;
static constexpr size_t AEAD_NONCE_SIZE = 12;
static constexpr size_t MAX_SOUND_SIZE = sizeof(AudioMessage::samples);

/// None of the calls that are checked with this can fail with correct arguments and enough memory.
static void require(psa_status_t status) {
  if (status != PSA_SUCCESS)
    abort();
}

void fill_random(void *data, size_t size) {
  require(psa_crypto_init());
  require(psa_generate_random(static_cast<uint8_t *>(data), size));
}

static void hmac(const uint8_t *key, size_t key_size, const uint8_t *data, size_t size, uint8_t *hash) {
  psa_key_attributes_t attributes = PSA_KEY_ATTRIBUTES_INIT;
  psa_set_key_type(&attributes, PSA_KEY_TYPE_HMAC);
  psa_set_key_usage_flags(&attributes, PSA_KEY_USAGE_SIGN_MESSAGE);
  psa_set_key_algorithm(&attributes, PSA_ALG_HMAC(PSA_ALG_SHA_256));
  psa_key_id_t id;
  require(psa_import_key(&attributes, key, key_size, &id));
  size_t written;
  require(psa_mac_compute(id, PSA_ALG_HMAC(PSA_ALG_SHA_256), data, size, hash, HASH_SIZE, &written));
  psa_destroy_key(id);
}

static psa_key_id_t import_aes_key(const uint8_t *key, psa_key_usage_t usage) {
  psa_key_attributes_t attributes = PSA_KEY_ATTRIBUTES_INIT;
  psa_set_key_type(&attributes, PSA_KEY_TYPE_AES);
  psa_set_key_usage_flags(&attributes, usage);
  psa_set_key_algorithm(&attributes, PSA_ALG_GCM);
  psa_key_id_t id;
  require(psa_import_key(&attributes, key, KEY_SIZE, &id));
  return id;
}

/// Message type and counter.
static void write_aead_nonce(uint8_t *nonce, const uint8_t *message, uint64_t counter) {
  const uint32_t type = reinterpret_cast<const Header *>(message)->type;
  memcpy(nonce, &type, sizeof(type));
  memcpy(nonce + sizeof(type), &counter, sizeof(counter));
}

SessionKeys::SessionKeys(const std::string &code, const uint8_t *sender_nonce, const uint8_t *receiver_nonce) {
  require(psa_crypto_init());
  uint8_t salt[2 * NONCE_SIZE];
  memcpy(salt, sender_nonce, NONCE_SIZE);
  memcpy(salt + NONCE_SIZE, receiver_nonce, NONCE_SIZE);

  // HKDF-SHA256. Its output is as long as one hash, so the second step has a single round with the number 1.
  static constexpr uint8_t INFO[] = "UDP Audio Stream 1\x01";
  uint8_t extracted[HASH_SIZE], keys[HASH_SIZE];
  hmac(salt, sizeof(salt), reinterpret_cast<const uint8_t *>(code.data()), code.size(), extracted);
  hmac(extracted, sizeof(extracted), INFO, sizeof(INFO) - 1, keys);
  this->sender_key_ = import_aes_key(keys, PSA_KEY_USAGE_DECRYPT);
  this->receiver_key_ = import_aes_key(keys + KEY_SIZE, PSA_KEY_USAGE_ENCRYPT);
}

SessionKeys::~SessionKeys() {
  psa_destroy_key(this->sender_key_);
  psa_destroy_key(this->receiver_key_);
}

void SessionKeys::seal(uint8_t *message, size_t clear_size, uint64_t counter, const uint8_t *context,
                       size_t context_size) const {
  uint8_t nonce[AEAD_NONCE_SIZE];
  write_aead_nonce(nonce, message, counter);
  uint8_t additional[sizeof(OpenMessage) + sizeof(StatusMessage)];
  if (context_size != 0)
    memcpy(additional, context, context_size);
  memcpy(additional + context_size, message, clear_size);
  // In steps, because psa_aead_encrypt fails without data to encrypt on ESP32 with AES hardware
  psa_aead_operation_t operation = PSA_AEAD_OPERATION_INIT;
  size_t written, tag_size;
  require(psa_aead_encrypt_setup(&operation, this->receiver_key_, PSA_ALG_GCM));
  require(psa_aead_set_nonce(&operation, nonce, sizeof(nonce)));
  require(psa_aead_update_ad(&operation, additional, context_size + clear_size));
  require(psa_aead_finish(&operation, nullptr, 0, &written, message + clear_size, TAG_SIZE, &tag_size));
}

bool SessionKeys::unseal(uint8_t *message, size_t clear_size, uint64_t counter, size_t sound_size) const {
  uint8_t nonce[AEAD_NONCE_SIZE];
  write_aead_nonce(nonce, message, counter);
  uint8_t *tag = message + clear_size, *sound = tag + TAG_SIZE;
  size_t written;
  if (sound_size == 0) {
    // In steps for the same reason as in seal()
    psa_aead_operation_t operation = PSA_AEAD_OPERATION_INIT;
    require(psa_aead_decrypt_setup(&operation, this->sender_key_, PSA_ALG_GCM));
    require(psa_aead_set_nonce(&operation, nonce, sizeof(nonce)));
    require(psa_aead_update_ad(&operation, message, clear_size));
    const bool is_genuine = psa_aead_verify(&operation, nullptr, 0, &written, tag, TAG_SIZE) == PSA_SUCCESS;
    psa_aead_abort(&operation);
    return is_genuine;
  }

  // The library expects the tag behind the encrypted data
  uint8_t sealed[MAX_SOUND_SIZE + TAG_SIZE];
  memcpy(sealed, sound, sound_size);
  memcpy(sealed + sound_size, tag, TAG_SIZE);
  return psa_aead_decrypt(this->sender_key_, PSA_ALG_GCM, nonce, sizeof(nonce), message, clear_size, sealed,
                          sound_size + TAG_SIZE, sound, sound_size, &written) == PSA_SUCCESS;
}

}  // namespace esphome::udp_audio_stream
