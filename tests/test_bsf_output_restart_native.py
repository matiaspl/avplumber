"""Native regression: a bitstream filter whose output fails, and another one that takes its place.

An output that cannot write its header frees its streams, and the filter runs on. It once kept a
pointer to such a stream and wrote to it with its first packet, and the next output's header lacked
what the filter changes in it.
"""

import importlib.util
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time

import pytest


@pytest.mark.parametrize("case", ["packets", "header"])
def test_bsf_output_is_replaced(case, tmp_path, run_script, monkeypatch):
    if importlib.util.find_spec("_avplumber") is None:
        pytest.skip("requires the native avplumber extension")
    # Freed memory is overwritten, so that its use shows each time: macOS, glibc.
    monkeypatch.setenv("MallocScribble", "1")
    monkeypatch.setenv("MALLOC_PERTURB_", "85")
    result = run_script(Path(__file__).resolve(), case, tmp_path, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {case}" in result.stdout


def _add_failing_output(avp, n):
    """MP4 needs an output that can seek: the socket opens, and writing the header fails."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
        receiver.bind(("127.0.0.1", 0))
        try:
            avp.addNode(n.Output({"name": "failing", "src": "muxed", "format": "mp4",
                                  "url": f"udp://127.0.0.1:{receiver.getsockname()[1]}"}), early_create=True)
        except RuntimeError as error:
            print("EXPECTED", error, flush=True)
        else:
            raise AssertionError("the output was expected to fail")


def _packets(avp, n, folder):
    """Packets pass the filter while there is no output, and reach the next one."""
    clip, out = folder / "clip.mp4", folder / "out.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
                    "-t", "20", "-c:v", "mpeg4", str(clip)], check=True)
    for cls, params in (
        (n.InputRec, {"name": "input", "url": str(clip), "dst": "packets"}),
        (n.Demux, {"name": "demux", "src": "packets", "routing": {"v:0": "video_packets"}}),
        (n.DecVideo, {"name": "decode", "src": "video_packets", "dst": "video"}),
        (n.Realtime, {"name": "realtime", "src": "video", "dst": "timed"}),
        (n.ForceFPS, {"name": "rate", "src": "timed", "dst": "frames", "fps": "30/1"}),
        (n.EncVideo, {"name": "encoder", "src": "frames", "dst": "encoded", "codec": "mpeg2video",
                      "options": {"g": 15, "bf": 0, "b": "2M"}}),
        (n.Bsf, {"name": "bsf", "src": "encoded", "dst": "filtered", "bsf": "dump_extra=freq=keyframe"}),
        (n.Mux, {"name": "mux", "src": ["filtered"], "dst": "muxed", "ts_sort_wait": 0}),
    ):
        avp.addNode(cls(params), early_create=True)
    _add_failing_output(avp, n)
    for name in ("mux", "bsf", "encoder", "rate", "realtime", "decode", "demux", "input"):
        avp.node(name).start()
    time.sleep(1)
    avp.addNode(n.Output({"name": "output", "src": "muxed", "url": str(out), "format": "matroska"}), start=True)
    time.sleep(2)
    avp.node("output").stopAndWait()
    probe = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries", "stream=nb_read_packets",
                            "-of", "csv=p=0", str(out)], stdout=subprocess.PIPE, check=True)
    assert int(probe.stdout.decode().strip().strip(",")) > 30


def _header(avp, n, folder):
    """The filter sets the gain in the header of an Opus stream."""
    out = folder / "out.mkv"
    for cls, params in (
        (n.AssumeAudioFormat, {"name": "format", "src": "raw", "dst": "samples", "sample_rate": 48000,
                               "sample_format": "fltp", "channel_layout": "stereo"}),
        (n.EncAudio, {"name": "encoder", "src": "samples", "dst": "encoded", "codec": "opus",
                      "options": {"strict": "experimental", "b": "128k"}}),
        (n.Bsf, {"name": "bsf", "src": "encoded", "dst": "filtered", "bsf": "opus_metadata=gain=513"}),
        (n.Mux, {"name": "mux", "src": ["filtered"], "dst": "muxed"}),
    ):
        avp.addNode(cls(params), early_create=True)
    _add_failing_output(avp, n)
    # live: Matroska does not write its header again at the end.
    avp.addNode(n.Output({"name": "output", "src": "muxed", "url": str(out), "format": "matroska",
                          "options": {"live": 1}}), start=True)
    avp.node("output").stopAndWait()
    data = out.read_bytes()
    head = data.index(b"OpusHead")
    assert struct.unpack_from("<h", data, head + 16) == (513,), "the header lacks what the filter sets"


def _run(case, folder):
    from pyplumber import AVPlumber
    from pyplumber import node as n

    avp = AVPlumber()
    {"packets": _packets, "header": _header}[case](avp, n, folder)
    avp.shutdown()
    print(f"PASS {case}", flush=True)


if __name__ == "__main__":
    import traceback
    try:
        _run(sys.argv[1], Path(sys.argv[2]))
    except BaseException:
        traceback.print_exc()
        # Do not reenter the failing graph's destructor after a test assertion.
        os._exit(1)
