"""Native test: a recording's seek table gives where each picture is in the file, with sound too.

libavformat's interleaving held pictures back until the sound for them came, and wrote several at once:
they shared one position, taken before any was written. Played backwards, which goes from one position to
the one before, a replay with sound showed one picture in five."""
import struct
import subprocess
import time

import pytest

pytest.importorskip("_avplumber")

from pyplumber import AVPlumber
from pyplumber import node as n


def test_each_picture_has_its_own_place_in_the_seek_table(tmp_path):
    clip, output = tmp_path / "clip.mkv", tmp_path / "output.ts"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
                    "-f", "lavfi", "-i", "sine=sample_rate=48000", "-t", "4", "-c:v", "mpeg4", "-g", "1", "-c:a", "aac",
                    str(clip)], check=True, capture_output=True, timeout=30)
    avp = AVPlumber()
    for node in (
        n.InputRec({"name": "input", "group": "g", "url": str(clip), "dst": "packets"}),
        n.Demux({"name": "demux", "group": "g", "src": "packets", "routing": {"v:0": "video", "a:0": "audio"}}),
        n.DecVideo({"name": "decode", "group": "g", "src": "video", "dst": "decoded"}),
        n.DecAudio({"name": "decode_audio", "group": "g", "src": "audio", "dst": "samples"}),
        n.EncVideo({"name": "encode", "group": "g", "src": "decoded", "dst": "encoded", "codec": "mpeg4",
                    "options": {"g": "1"}}),
        n.EncAudio({"name": "encode_audio", "group": "g", "src": "samples", "dst": "encoded_audio", "codec": "aac"}),
        n.Mux({"name": "mux", "group": "g", "src": ["encoded", "encoded_audio"], "dst": "muxed", "ts_sort_wait": 0}),
        n.Output({"name": "output", "group": "g", "src": "muxed", "format": "mpegts", "url": str(output),
                  "seek_table": f"{output}+seek"}),
    ):
        avp.addNode(node)
    try:
        avp.group("g").startNodes()
        deadline, size = time.monotonic() + 15, -1
        while time.monotonic() < deadline:
            time.sleep(0.5)
            now = output.stat().st_size if output.exists() else 0
            if now == size > 0:
                break
            size = now
    finally:
        avp.shutdown()
    data = (tmp_path / "output.ts+seek").read_bytes()
    table = [struct.unpack_from("<qQ", data, at)[1] for at in range(0, len(data) // 16 * 16, 16)]
    found = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pos",
                            "-of", "csv=p=0", str(output)], check=True, capture_output=True, text=True, timeout=30)
    places = [int(line.strip(",")) for line in found.stdout.split()]
    assert len(table) > 100
    # Nothing but the stream's own tables (PAT, PMT, SDT) and sound held back come before the picture.
    wrong = [(at, place) for at, place in zip(table, places) if not 0 <= place - at <= 4096]
    assert len(set(table)) == len(table) and not wrong, (len(table), len(set(table)), wrong[:5])
