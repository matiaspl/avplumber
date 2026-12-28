"""The Metal backend selection and its node mapping (no native module needed)."""
import os
from types import SimpleNamespace

import pytest

from pyplumber.mixer.backend import mixer_backend
from pyplumber.mixer.backends.metal import MetalMixerBackend
from pyplumber.mixer.config import ConfigError


def test_metal_backend_is_selectable():
    backend = mixer_backend("metal")
    assert isinstance(backend, MetalMixerBackend)
    assert backend.name == "metal"
    assert backend.hardware_format == "metal"


def test_metal_backend_returns_metal_nodes():
    calls = []
    api = SimpleNamespace(
        MetalCompositor=lambda params: calls.append(("compositor", params)) or "compositor",
        MetalRectOverlay=lambda params: calls.append(("overlay", params)) or "overlay",
    )
    backend = MetalMixerBackend()
    assert backend.compositor({"name": "c"}, api=api) == "compositor"
    assert backend.source_compositor({}, api=api) == "overlay"
    assert calls == [("compositor", {"name": "c"}), ("overlay", {})]


def test_metal_backend_builds_the_keyer_and_uploads_wipes():
    from pyplumber import node
    from pyplumber.mixer.color import Color
    backend = MetalMixerBackend()
    keyer = backend.compositor({"name": "k"}, keyer=True)
    assert isinstance(keyer, node.MetalKeyer)
    assert keyer.parameters["type"] == "metal_keyer"
    # CPU alpha decode; the MetalUpload node that follows makes the VideoToolbox frames.
    assert backend.wipe_upload(None) == "format=bgra"
    assert backend.wipe_upload(Color.parse("sdr")) == (
        "setparams=color_trc=bt709:color_primaries=bt709:colorspace=bt709:range=tv,format=bgra")


def test_metal_backend_returns_a_transition_node():
    from pyplumber import node
    transition = MetalMixerBackend().transition({"name": "t", "src": ["a", "b"], "dst": "out"})
    assert isinstance(transition, node.MetalTransition)
    assert transition.parameters["type"] == "metal_transition"


def test_tap_monitor_uses_the_iosurface_sink_on_metal(tmp_path):
    from pyplumber.mixer.color import Color
    from pyplumber.mixer.dmabuf_outputs import tap_monitor

    calls = []
    api = SimpleNamespace(
        IOSurfaceSink=lambda params: calls.append(params) or params,
        OneToMany=lambda params: params,
        FilterVideo=lambda params: params,
    )
    avp = SimpleNamespace(addNode=lambda node: None,
                          edges=SimpleNamespace(planCapacity=lambda *args: None))
    primary = tap_monitor(avp, api, MetalMixerBackend(), str(tmp_path), "program", "src",
                          Color.parse("sdr"), "bgra", "g", "hw")
    assert primary == "monitor_program_through"
    assert calls and calls[0]["socket"].endswith("program.sock")
    assert "hwaccel" not in calls[0]


def test_tap_monitor_without_through_reads_the_program_directly(tmp_path):
    """A monitor-only show has no output behind the tap: an unwired through edge would block it."""
    from pyplumber.mixer.color import Color
    from pyplumber.mixer.dmabuf_outputs import tap_monitor

    nodes, calls = [], []
    api = SimpleNamespace(
        IOSurfaceSink=lambda params: calls.append(params) or params,
        OneToMany=lambda params: nodes.append(params) or params,
        FilterVideo=lambda params: params,
    )
    avp = SimpleNamespace(addNode=lambda node: None,
                          edges=SimpleNamespace(planCapacity=lambda *args: None))
    primary = tap_monitor(avp, api, MetalMixerBackend(), str(tmp_path), "program", "src",
                          Color.parse("sdr"), "bgra", "g", "hw", through=False)
    assert primary is None
    assert nodes == []
    assert calls[0]["src"] == "src"
    assert "subscription" not in calls[0]


def test_metal_default_codec_takes_the_bgra_canvas():
    from pyplumber.mixer.color import default_codec
    # h264_videotoolbox accepts NV12 only; the metal canvas is BGRA VideoToolbox frames.
    assert default_codec("bgra", "metal") == "hevc_videotoolbox"
    assert default_codec("p010le", "metal") == "hevc_videotoolbox"
    assert default_codec("nv12", "cuda") == "h264_nvenc"


def test_a_metal_browser_source_with_audio_gets_its_audio_socket(tmp_path, monkeypatch):
    """The publisher owns the audio socket; the mixer connects to it as a client."""
    from pyplumber.mixer import dmabuf_inputs
    monkeypatch.delenv("AVP_MIXER_BROWSER_LOG", raising=False)
    monkeypatch.setattr(dmabuf_inputs, "electron_binary", lambda: "/bin/true")
    envs = []
    monkeypatch.setattr(dmabuf_inputs.subprocess, "Popen",
                        lambda argv, **kwargs: envs.append(kwargs["env"]) or SimpleNamespace())
    options = SimpleNamespace(dmabuf_socket_dir=str(tmp_path / "sockets"))
    windows = [{"id": "page0", "url": "about:blank", "width": 640, "height": 360, "fps": 30, "audio": True},
               {"id": "page1", "url": "about:blank", "width": 640, "height": 360, "fps": 30, "audio": False}]
    dmabuf_inputs.open_iosurface_windows(windows, options)
    sockets = str(tmp_path / "sockets")
    assert envs[0]["AVP_SURFACE_SOCKET"] == f"{sockets}/page0.sock"
    assert envs[0]["AVP_SURFACE_AUDIO_SOCKET"] == f"{sockets}/page0-audio.sock"
    assert "AVP_SURFACE_AUDIO_SOCKET" not in envs[1]
    assert os.path.isdir(sockets)   # the publisher creates its socket here


def test_metal_browser_inputs_use_the_iosurface_source():
    from pyplumber.mixer.dmabuf_inputs import iosurface_browser_input_nodes
    calls = []
    api = SimpleNamespace(
        IOSurfaceSource=lambda params: calls.append(("source", params)) or "src",
        SmoothTimestamps=lambda params: calls.append(("smooth", params)) or "smooth",
        RepeatLastFrame=lambda params: calls.append(("hold", params)) or "hold",
    )
    nodes, edge = iosurface_browser_input_nodes(
        api, prefix="input_0", socket="/tmp/m/page.sock", fps=30,
        source_group="g", processing_group="g", hold=True)
    assert [kind for kind, _ in calls] == ["source", "smooth", "hold"]
    assert nodes == ["src", "smooth", "hold"]
    assert edge == "input_0_held"
    source = calls[0][1]
    assert source["zero_copy"] is True and source["socket"] == "/tmp/m/page.sock"
    assert calls[1][1]["src"] == "input_0_surface" and calls[1][1]["dst"] == "input_0_frames"
    assert calls[2][1]["src"] == "input_0_frames" and calls[2][1]["dst"] == "input_0_held"


def _metal_bus(monkeypatch, rendition, backend=None):
    """Builds one source bus and returns its nodes by name."""
    from pyplumber.mixer import application, aux
    from pyplumber.mixer.config import MixerConfig, Scene, Source, parse_aux_buses
    cfg = MixerConfig(1920, 1080, 30, (Source("a", "video", "a.mp4"),), (Scene("one", ()),))
    (bus,) = parse_aux_buses([{"id": "view", "mode": "external", "renditions": [{"id": "r", **rendition}],
                               "layout": {"cells": [{"role": "source", "source": 0, "x": 0, "y": 0, "w": 960, "h": 540}]},
                               "layouts": []}], cfg)
    built = []

    class Api:
        def __getattr__(self, kind):
            return lambda params: (kind, params)

    avp = SimpleNamespace(addNode=lambda node, **_: built.append(node),
                          edges=SimpleNamespace(planCapacity=lambda *_: None))
    mixer = SimpleNamespace(name="mixer", latency_ms=80, backend=backend or MetalMixerBackend(),
                            add_aux_destination=lambda *_: None,
                            canvas_compositor=lambda params, api: api.MetalCompositor(params))
    monkeypatch.setattr(application, "add_nodes", lambda avp, api, specs, **_: built.extend(specs))
    result = aux.AuxBus(avp, Api(), mixer, cfg, bus)
    result.build(SimpleNamespace(audio_router_node=""))
    return result, {params["name"]: (kind, params) for kind, params in built}


UDP_HEVC = {"codec": "hevc_videotoolbox", "target": "udp://127.0.0.1:5600"}


def test_a_metal_bus_goes_out_as_hevc_over_udp(monkeypatch):
    bus, nodes = _metal_bus(monkeypatch, UDP_HEVC)
    assert bus.listener is None
    # The BGRA canvas reaches the encoder without a conversion.
    assert nodes["aux_view_fps"][1]["src"] == "aux_view_out"
    assert nodes["aux_view_format"][1]["real_pixel_format"] == "bgra"
    assert nodes["aux_view_encoder"][1]["codec"] == "hevc_videotoolbox"
    kind, output = nodes["aux_view_output"]
    assert (kind, output["url"], output["auto_restart"]) == ("BroadcastMpegtsOutput", "udp://127.0.0.1:5600", "off")


def test_the_program_encoder_goes_before_the_buses(monkeypatch):
    """VideoToolbox serves every encoder of the host: all keep up with live pictures, the program first."""
    from pyplumber.mixer import application
    from pyplumber.mixer.config import Rendition

    bus = _metal_bus(monkeypatch, UDP_HEVC)[1]["aux_view_encoder"][1]
    built = []
    monkeypatch.setattr(application, "add_nodes", lambda avp, api, specs, **_: built.extend(specs))
    rendition = Rendition("pgm", "udp://127.0.0.1:5601", 1920, 1080, 30, codec="hevc_videotoolbox")
    application._build_renditions(None, None, SimpleNamespace(output_format=None), [rendition], "program",
                                  canvas=(1920, 1080), working_format="bgra", backend=MetalMixerBackend())
    program = next(params for _, params in built if params["name"] == "pgm_encoder")
    assert program["high_priority"] is True and "high_priority" not in bus
    assert program["options"]["realtime"] == bus["options"]["realtime"] == 1


def test_only_the_metal_backend_builds_a_udp_bus(monkeypatch):
    with pytest.raises(ConfigError, match="metal backend"):
        _metal_bus(monkeypatch, UDP_HEVC, backend=SimpleNamespace(name="cuda"))
    with pytest.raises(ConfigError, match="metal backend"):
        _metal_bus(monkeypatch, {"port": 5010})


@pytest.mark.parametrize("rendition", [
    {"codec": "hevc_videotoolbox", "port": 5010}, {"codec": "h264_nvenc", "target": "udp://127.0.0.1:5600"},
    {"codec": "hevc_videotoolbox", "target": "/tmp/bus.ts"}])
def test_other_bus_targets_are_refused(monkeypatch, rendition):
    with pytest.raises(ConfigError, match="aux rendition must be"):
        _metal_bus(monkeypatch, rendition)


def test_a_metal_alpha_source_is_converted_and_uploaded_with_its_alpha():
    from pyplumber.mixer import alpha

    built = []
    avp = SimpleNamespace(addNode=built.append)
    api = SimpleNamespace(FilterVideo=lambda p: ("FilterVideo", p), MetalUpload=lambda p: ("MetalUpload", p))
    source = SimpleNamespace(id="s04", alpha_spec=SimpleNamespace(still=False))
    out = alpha.add_metal_upload(avp, api, 4, source, "paced", group="input_4", fps="30/1", graph="format=bgra")
    (convert, c), (upload, u) = built
    assert (convert, c["src"], c["graph"]) == ("FilterVideo", "paced", "format=bgra")
    assert (upload, u["src"], u["dst"], u["name"]) == ("MetalUpload", c["dst"], out, alpha.upload_node(4))
    assert {c["group"], u["group"]} == {"input_4"}

    source.alpha_spec.still = True
    with pytest.raises(NotImplementedError, match="s04"):
        alpha.add_metal_upload(avp, api, 4, source, "paced", group="input_4", fps="30/1", graph="format=bgra")


def test_a_metal_browser_page_is_changed_over_its_control_socket():
    import json
    import socket
    import tempfile
    import threading

    from pyplumber.mixer import dmabuf_inputs

    asked = []

    def window(server):
        for answer in ({"ok": True, "url": "https://a.test"}, {"ok": False, "error": "ERR_NAME_NOT_RESOLVED"}):
            client, _ = server.accept()
            with client, client.makefile("rw") as stream:
                asked.append(json.loads(stream.readline()))
                stream.write(json.dumps(answer) + "\n")
                stream.flush()

    # Not tmp_path: a Unix socket's path has room for about 100 characters.
    with tempfile.TemporaryDirectory(dir="/tmp") as sockets, socket.socket(socket.AF_UNIX) as server:
        server.bind(dmabuf_inputs.iosurface_control_socket(sockets, "s04"))
        server.listen()
        thread = threading.Thread(target=window, args=(server,), daemon=True)
        thread.start()
        request = {"op": "navigate", "url": "https://a.test"}
        assert dmabuf_inputs.iosurface_request(sockets, "s04", request, timeout=5)["url"] == "https://a.test"
        with pytest.raises(RuntimeError, match="s04: ERR_NAME_NOT_RESOLVED"):
            dmabuf_inputs.iosurface_request(sockets, "s04", {"op": "reload"}, timeout=5)
        thread.join(5)
        assert asked == [request, {"op": "reload"}]
        with pytest.raises(TimeoutError, match="s05"):
            dmabuf_inputs.iosurface_request(sockets, "s05", {"op": "reload"}, timeout=0.2)
