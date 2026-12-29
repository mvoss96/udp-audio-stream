from esphome import pins
import esphome.codegen as cg
from esphome.components import esp32, psram, socket
import esphome.config_validation as cv
from esphome.const import CONF_ID, CONF_PLATFORM, CONF_TASK_STACK_IN_PSRAM
import esphome.final_validate as fv

DEPENDENCIES = ["esp32", "wifi"]
AUTO_LOAD = ["mdns", "socket"]

CONF_BCLK_PIN = "bclk_pin"
CONF_CODE = "code"
CONF_DOUT_PIN = "dout_pin"
CONF_I2S_OUTPUT_ID = "i2s_output_id"
CONF_LRCLK_PIN = "lrclk_pin"
CONF_MAX_VOLUME = "max_volume"
CONF_OUTPUTS = "outputs"
CONF_UDP_AUDIO_STREAM_ID = "udp_audio_stream_id"

CODE_LETTERS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

udp_audio_stream_ns = cg.esphome_ns.namespace("udp_audio_stream")
UdpAudioStream = udp_audio_stream_ns.class_("UdpAudioStream", cg.Component)
I2sOutput = udp_audio_stream_ns.class_("I2sOutput")


def validate_code(value):
    """Return the 16 characters of a code without hyphens."""
    code = cv.string_strict(value).upper().replace("-", "").replace(" ", "")
    code = code.replace("O", "0").replace("I", "1").replace("L", "1")
    if len(code) != 16 or not set(code) <= set(CODE_LETTERS):
        raise cv.Invalid("A code has 16 letters and digits. uas-receive makes one up with --code")
    return code


CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(UdpAudioStream),
            cv.GenerateID(CONF_I2S_OUTPUT_ID): cv.declare_id(I2sOutput),
            cv.Inclusive(CONF_BCLK_PIN, "i2s"): pins.internal_gpio_output_pin_number,
            cv.Inclusive(CONF_LRCLK_PIN, "i2s"): pins.internal_gpio_output_pin_number,
            cv.Inclusive(CONF_DOUT_PIN, "i2s"): pins.internal_gpio_output_pin_number,
            cv.Optional(CONF_OUTPUTS, default=2): cv.int_range(1, 2),
            cv.Optional(CONF_MAX_VOLUME, default="100%"): cv.percentage,
            cv.Optional(CONF_CODE): cv.sensitive(validate_code),
            cv.Optional(CONF_TASK_STACK_IN_PSRAM): psram.validate_task_stack_in_psram,
        }
    ).extend(cv.COMPONENT_SCHEMA),
    socket.consume_sockets(1, "udp_audio_stream", socket.SocketType.UDP),
)


def validate_output(config):
    """Require exactly one output: the I2S pins or a media source."""
    sources = fv.full_config.get().get("media_source", [])
    has_source = any(source[CONF_PLATFORM] == "udp_audio_stream" for source in sources)
    if has_source == (CONF_BCLK_PIN in config):
        raise cv.Invalid("Use either the I2S pins or a media_source with platform udp_audio_stream")
    return config


FINAL_VALIDATE_SCHEMA = validate_output


async def to_code(config):
    esp32.include_builtin_idf_component("esp_driver_i2s")
    esp32.add_idf_sdkconfig_option("CONFIG_LWIP_UDP_RECVMBOX_SIZE", 32)
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    if CONF_BCLK_PIN in config:
        pins_used = [config[pin] for pin in (CONF_BCLK_PIN, CONF_LRCLK_PIN, CONF_DOUT_PIN)]
        output = cg.new_Pvariable(config[CONF_I2S_OUTPUT_ID], *pins_used)
        await cg.register_parented(output, var)
        cg.add(var.set_output(output))
    cg.add(var.set_outputs(config[CONF_OUTPUTS]))
    cg.add(var.set_max_volume(round(config[CONF_MAX_VOLUME] * 65536)))
    if CONF_CODE in config:
        cg.add(var.set_code(config[CONF_CODE]))
    if config.get(CONF_TASK_STACK_IN_PSRAM):
        cg.add(var.set_task_stack_in_psram(True))
        psram.request_external_task_stack()
