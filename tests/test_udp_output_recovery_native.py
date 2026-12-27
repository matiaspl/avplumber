"""Native regression: a UDP output outlives a network that refuses its datagrams for a while.

A connected UDP socket on the loopback reports an error while nobody listens on its port, as an
unconnected one does without a route to its host. The outage lasts longer than the time after which
an output gives up on any other protocol, and the output is set to end the whole graph if it fails.
"""

import importlib.util
from pathlib import Path
import socket
import subprocess
import sys
import time

import pytest


@pytest.mark.parametrize("sender", ["direct", "paced"])
def test_udp_output_recovers(sender, tmp_path, run_script):
    if importlib.util.find_spec("_avplumber") is None:
        pytest.skip("requires the native avplumber extension")
    result = run_script(Path(__file__).resolve(), sender, tmp_path / "clip.mp4", timeout=40)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {sender}" in result.stdout


def _listen(port=0):
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.bind(("127.0.0.1", port))
    receiver.settimeout(5)
    return receiver


def _receive(receiver, count):
    data = b"".join(receiver.recv(2048) for _ in range(count))
    assert set(data[::188]) == {0x47}, "not whole MPEG-TS packets"


def _run(sender, clip):
    from pyplumber import AVPlumber
    from pyplumber import node as n

    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
                    "-t", "20", "-c:v", "mpeg4", str(clip)], check=True)
    receiver = _listen()
    port = receiver.getsockname()[1]
    url = f"udp://127.0.0.1:{port}?connect=1&pkt_size=1316"
    options = {}
    if sender == "paced":   # a thread of FFmpeg's sends, and it ends at the first error
        url += "&bitrate=5000000&burst_bits=100000"
        options = {"muxrate": 4000000}
    avp = AVPlumber()
    for cls, params in (
        (n.InputRec, {"name": "input", "url": str(clip), "dst": "packets"}),
        (n.Demux, {"name": "demux", "src": "packets", "routing": {"v:0": "video_packets"}}),
        (n.DecVideo, {"name": "decode", "src": "video_packets", "dst": "video"}),
        (n.Realtime, {"name": "realtime", "src": "video", "dst": "timed"}),
        (n.ForceFPS, {"name": "rate", "src": "timed", "dst": "frames", "fps": "30/1"}),
        (n.EncVideo, {"name": "encoder", "src": "frames", "dst": "encoded", "codec": "mpeg2video",
                      "options": {"g": 15, "bf": 0, "b": "2M"}}),
        (n.Mux, {"name": "mux", "src": ["encoded"], "dst": "muxed", "ts_sort_wait": 0}),
        (n.Output, {"name": "output", "src": "muxed", "url": url, "format": "mpegts", "options": options,
                    "auto_restart": "panic"}),
    ):
        avp.addNode(cls({"group": "probe", **params}))
    try:
        avp.group("probe").startNodes()
        _receive(receiver, 20)
        receiver.close()
        time.sleep(5)
        assert avp.manager.shouldWork, "the output ended the graph"
        receiver = _listen(port)
        _receive(receiver, 20)
        time.sleep(2)   # it stays up
        _receive(receiver, 20)
        assert avp.manager.shouldWork
    finally:
        avp.shutdown()
    print(f"PASS {sender}", flush=True)


if __name__ == "__main__":
    _run(sys.argv[1], sys.argv[2])
