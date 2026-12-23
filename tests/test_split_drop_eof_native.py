"""Native test: a stream ends although an output of a split that drops is full and has no reader.

The split waited for room for the end-of-stream marker there, holding its lock: the other output never
ended, and a pause of the clip, which takes the lock of every node, never returned. The pause runs in a
child process, since a hang cannot be undone."""
import subprocess
import sys
import textwrap

import pytest

pytest.importorskip("_avplumber")

CHILD = textwrap.dedent("""
    import os, sys, threading, time
    from pyplumber import AVPlumber
    from pyplumber import node as n

    avp = AVPlumber()
    group = {"group": "clip"}
    avp.edges.planCapacity("record", 4)
    avp.addNode(n.InputRec({"name": "input", "url": sys.argv[1], "dst": "packets", "pause_team": "pause",
                            "frame_metadata": ["wallclock", "frame_ts"], **group}))
    avp.addNode(n.Demux({"name": "demux", "src": "packets", "routing": {"v:0": "video"}, **group}))
    avp.addNode(n.DecVideo({"name": "decode", "src": "video", "dst": "decoded", **group}))
    avp.addNode(n.Split({"name": "tap", "src": "decoded", "dst": ["picture", "record"], "drop": ["record"], **group}))
    avp.addNode(n.Realtime({"name": "realtime", "src": "picture", "dst": "timed", "team": "clock", **group}))
    avp.addNode(n.Pause({"name": "hold", "src": "timed", "dst": "out", "team": "pause", "sync_team": "clock", **group}))
    out, done, frames = avp.getEdge("out", "VideoFrame"), threading.Event(), []
    def drain():
        while not done.is_set():
            if out.tryGet(5) is not None:
                frames.append(1)
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    avp.group("clip").startNodes()
    time.sleep(2)
    pause = threading.Thread(target=avp.executeCommandsFromString, args=("pause pause now",), daemon=True)
    pause.start()
    pause.join(5)
    if pause.is_alive():
        print("the pause hangs", file=sys.stderr, flush=True)
        os._exit(3)
    done.set()
    reader.join()
    avp.shutdown()
    assert len(frames) >= 25, len(frames)
""")


def test_a_clip_with_an_unread_tap_can_be_paused_at_its_end(tmp_path):
    clip = tmp_path / "clip.ts"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30:duration=1",
                    "-c:v", "mpeg2video", "-g", "1", str(clip)], check=True, capture_output=True, timeout=30)
    result = subprocess.run([sys.executable, "-c", CHILD, str(clip)], capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, f"exit {result.returncode}:\n{result.stderr[-3000:]}"
