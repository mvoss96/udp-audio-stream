import esphome.codegen as cg
from esphome.components import media_source
import esphome.config_validation as cv
from esphome.const import CONF_ID

from .. import CONF_UDP_AUDIO_STREAM_ID, UdpAudioStream, udp_audio_stream_ns

AUTO_LOAD = ["audio"]
DEPENDENCIES = ["udp_audio_stream"]

UdpAudioMediaSource = udp_audio_stream_ns.class_("UdpAudioMediaSource", cg.Component, media_source.MediaSource)

CONFIG_SCHEMA = media_source.media_source_schema(UdpAudioMediaSource).extend(
    {cv.GenerateID(CONF_UDP_AUDIO_STREAM_ID): cv.use_id(UdpAudioStream)}
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await media_source.register_media_source(var, config)
    parent = await cg.get_variable(config[CONF_UDP_AUDIO_STREAM_ID])
    await cg.register_parented(var, parent)
    cg.add(parent.set_output(var))
