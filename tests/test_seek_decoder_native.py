"""Native test: after a seek a decoder gives no picture it decoded before it.

A decoder holds pictures: those it reorders, one per frame thread, and on NVDEC its surfaces. After a
seek the first of them ended the wait for the sought frame, and the rest followed it. The realtime
node set its clock by them, so a clip sought back a little skipped ahead to where it had been read to."""
import re
import subprocess
import time

import pytest

pytest.importorskip("_avplumber")

from pyplumber import AVPlumber
from pyplumber import node as n


def test_a_paused_clip_sought_back_plays_on_from_there(tmp_path):
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30",
                    "-t", "20", "-c:v", "mpeg4", "-g", "30", "-bf", "2", str(clip)],
                   check=True, capture_output=True, timeout=30)
    avp = AVPlumber()
    for node in (
        n.InputRec({"name": "input", "group": "g", "url": str(clip), "dst": "packets", "pause_team": "hold",
                    "frame_metadata": ["wallclock", "frame_ts"]}),
        n.Demux({"name": "demux", "group": "g", "src": "packets", "routing": {"v:0": "video"}}),
        n.DecVideo({"name": "decode", "group": "g", "src": "video", "dst": "decoded",
                    "options": {"threads": "8", "thread_type": "frame"}}),
        n.Pause({"name": "pause", "group": "g", "src": "decoded", "dst": "paused", "team": "hold",
                 "pass_on_seek": False}),
        n.Realtime({"name": "realtime", "group": "g", "src": "paused", "dst": "out", "team": "clock",
                    "negative_time_tolerance": 5}),
    ):
        avp.addNode(node)
    out = avp.getEdge("out", "VideoFrame")

    def at(frame):
        ticks, num, den = map(int, re.findall(r"-?\d+", repr(frame.pts)))
        return ticks * num / den

    def times(seconds):
        found, deadline = [], time.monotonic() + seconds
        while time.monotonic() < deadline:
            frame = out.tryGet(5)
            if frame is not None:
                found.append(at(frame))
        return found

    try:
        avp.group("g").startNodes()
        shown = times(3)
        assert len(shown) > 60
        avp.executeCommandsFromString("pause hold now")
        times(0.3)
        for target in (shown[-1], 1.0):
            avp.executeCommandsFromString(f"seek clock now {round(target * 1000)}")
            while out.tryGet(0) is not None:
                pass            # given before the seek
            avp.executeCommandsFromString("resume hold")
            after = times(0.5)
            avp.executeCommandsFromString("pause hold now")
            times(0.3)
            assert len(after) > 5
            assert target - 0.05 <= after[0] <= target + 0.05, (target, after[:20])
            assert max(b - a for a, b in zip(after, after[1:])) < 0.05, (target, after[:20])
    finally:
        avp.shutdown()
