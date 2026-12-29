from esphome import pins
import esphome.codegen as cg
from esphome.components import esp32, socket
import esphome.config_validation as cv
from esphome.const import CONF_ID

DEPENDENCIES = ["esp32", "wifi"]
AUTO_LOAD = ["mdns", "socket"]

CONF_BCLK_PIN = "bclk_pin"
CONF_CODE = "code"
CONF_DOUT_PIN = "dout_pin"
CONF_LRCLK_PIN = "lrclk_pin"
CONF_MAX_VOLUME = "max_volume"
CONF_OUTPUTS = "outputs"

CODE_LETTERS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

UdpAudioStream = cg.esphome_ns.namespace("udp_audio_stream").class_("UdpAudioStream", cg.Component)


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
            cv.Required(CONF_BCLK_PIN): pins.internal_gpio_output_pin_number,
            cv.Required(CONF_LRCLK_PIN): pins.internal_gpio_output_pin_number,
            cv.Required(CONF_DOUT_PIN): pins.internal_gpio_output_pin_number,
            cv.Optional(CONF_OUTPUTS, default=2): cv.int_range(1, 2),
            cv.Optional(CONF_MAX_VOLUME, default="100%"): cv.percentage,
            cv.Optional(CONF_CODE): cv.sensitive(validate_code),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    socket.consume_sockets(1, "udp_audio_stream", socket.SocketType.UDP),
)


async def to_code(config):
    esp32.include_builtin_idf_component("esp_driver_i2s")
    esp32.add_idf_sdkconfig_option("CONFIG_LWIP_UDP_RECVMBOX_SIZE", 32)
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    cg.add(var.set_pins(config[CONF_BCLK_PIN], config[CONF_LRCLK_PIN], config[CONF_DOUT_PIN]))
    cg.add(var.set_outputs(config[CONF_OUTPUTS]))
    cg.add(var.set_max_volume(round(config[CONF_MAX_VOLUME] * 65536)))
    if CONF_CODE in config:
        cg.add(var.set_code(config[CONF_CODE]))
