"""Native test: a paused `pause` node lets the next frame through when its `pass_next` is set."""
import subprocess
import time

import pytest

pytest.importorskip("_avplumber")

from pyplumber import AVPlumber
from pyplumber import node as n


def test_a_paused_node_passes_one_frame_on_request(tmp_path):
    clip = tmp_path / "clip.mov"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30",
                    "-frames:v", "10", "-c:v", "qtrle", str(clip)], check=True, capture_output=True, timeout=30)
    avp = AVPlumber()
    for node in (
        n.InputRec({"name": "input", "group": "g", "url": str(clip), "dst": "packets"}),
        n.Demux({"name": "demux", "group": "g", "src": "packets", "routing": {"v:0": "video"}}),
        n.DecVideo({"name": "decode", "group": "g", "src": "video", "dst": "decoded"}),
        n.Pause({"name": "pause", "group": "g", "src": "decoded", "dst": "out", "team": "hold", "paused": True,
                 "pass_on_seek": False}),
    ):
        avp.addNode(node)
    out = avp.getEdge("out", "VideoFrame")

    def frames(seconds):
        count, deadline = 0, time.monotonic() + seconds
        while time.monotonic() < deadline:
            count += out.tryGet(5) is not None
        return count

    try:
        avp.group("g").startNodes()
        assert frames(0.5) == 1         # a node made paused shows its first picture
        assert frames(0.3) == 0
        avp.executeCommandsFromString("node.object.set pause pass_next true")
        assert frames(0.5) == 1
        avp.executeCommandsFromString("resume hold")
        assert frames(0.5) >= 7
    finally:
        avp.shutdown()
