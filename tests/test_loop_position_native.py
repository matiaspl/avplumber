"""Native test: a recording that loops with one continuous timeline is paused and sought where it is shown.

Each pass's timestamps go on from the last one's. The picture's place in the file was taken from them:
from the second pass on it lay after the end of the file, and a pause, which seeks to the picture shown,
or a change of direction went to the last picture instead. So it did where the recorder had corrected its
clock: the picture was found again by its wall-clock time."""
import re
import struct
import subprocess
import time

import pytest

pytest.importorskip("_avplumber")

from pyplumber import AVPlumber
from pyplumber import node as n


def record(path, history):
    """Two seconds of keyframes, with the tables a replay recording has: where each picture is in the
    file, and the wall-clock time the file began."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30", "-t", "2",
                    "-c:v", "mpeg4", "-g", "1", "-muxdelay", "0", "-muxpreload", "0", str(path)],
                   check=True, capture_output=True, timeout=30)
    packets = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=pts_time,pos", "-of", "csv=p=0", str(path)],
                             check=True, capture_output=True, text=True, timeout=30).stdout.split()
    table = [packet.split(",")[:2] for packet in packets]
    start = float(table[0][0])
    path.with_name("seek").write_bytes(b"".join(
        struct.pack("<qq", round((float(pts) - start) * 1000), int(pos)) for pts, pos in table))
    path.with_name("history").write_bytes(b"".join(
        struct.pack("<4q", at, 0, behind - 1_700_000_000_000, 0) for at, behind in history))


# The recorder may correct its clock once the sound has come: a wall-clock time is then in the file twice.
@pytest.mark.parametrize("history", [[(0, 0)], [(0, 0), (1000, 600)]], ids=["one clock", "corrected clock"])
def test_a_looping_recording_is_paused_where_it_is_on_a_later_pass(tmp_path, history):
    clip = tmp_path / "clip.ts"
    record(clip, history)
    avp = AVPlumber()
    for name in ("packets", "video", "decoded", "paused"):
        avp.executeCommandsFromString(f"queue.plan_capacity {name} 3")
    for node in (
        n.InputRec({"name": "input", "group": "g", "url": str(clip), "dst": "packets", "pause_team": "hold",
                    "loop": True, "loop_continuous_ts": True, "frame_metadata": ["wallclock", "frame_ts"],
                    "seek_table": str(tmp_path / "seek"), "ts_offsets": str(tmp_path / "history")}),
        n.Demux({"name": "demux", "group": "g", "src": "packets", "routing": {"v:0": "video"}}),
        n.DecVideo({"name": "decode", "group": "g", "src": "video", "dst": "decoded"}),
        n.Pause({"name": "pause", "group": "g", "src": "decoded", "dst": "paused", "team": "hold",
                 "sync_team": "clock", "pass_on_seek": False}),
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
        shown = times(2.8)
        assert 2.3 < shown[-1] < 3
        for _ in range(2):          # the second pause comes on a later pass, after a seek
            avp.executeCommandsFromString("pause hold now")
            shown += times(0.1)
            avp.executeCommandsFromString("resume hold")
            after = times(2.4)
            assert abs(after[0] - shown[-1] % 2) < 0.1, (shown[-3:], after[:5])
            assert all(0 < b - a < 0.05 for a, b in zip(after, after[1:])), after     # and still one timeline
            shown = after
    finally:
        avp.shutdown()
