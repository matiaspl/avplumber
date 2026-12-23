"""Native test: filter_video takes `software_graph` for frames in CPU memory, and `graph` without it."""
import subprocess
import time

import pytest

pytest.importorskip("_avplumber")

from pyplumber import AVPlumber
from pyplumber import node as n


@pytest.mark.parametrize("software, size", [({"software_graph": "scale=32:18"}, (32, 18)), ({}, (64, 36))])
def test_cpu_frames_take_the_software_graph(tmp_path, software, size):
    clip = tmp_path / "clip.mov"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30",
                    "-frames:v", "5", "-c:v", "qtrle", str(clip)], check=True, capture_output=True, timeout=30)
    avp = AVPlumber()
    for node in (
        n.InputRec({"name": "input", "group": "g", "url": str(clip), "dst": "packets"}),
        n.Demux({"name": "demux", "group": "g", "src": "packets", "routing": {"v:0": "video"}}),
        n.DecVideo({"name": "decode", "group": "g", "src": "video", "dst": "decoded"}),
        n.FilterVideo({"name": "filter", "group": "g", "src": "decoded", "dst": "out", "graph": "scale=64:36",
                       "defer_preliminary_init": True, **software}),
    ):
        avp.addNode(node)
    out = avp.getEdge("out", "VideoFrame")
    try:
        avp.group("g").startNodes()
        deadline, frame = time.monotonic() + 10, None
        while frame is None and time.monotonic() < deadline:
            frame = out.tryGet(100)
        assert (frame.width, frame.height) == size
    finally:
        avp.shutdown()
