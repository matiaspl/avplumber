"""Native regression: an output that `auto_restart` creates again, next to the encoders that run on.

Each output has streams of its own, freed with it. An encoder once kept a pointer to the parameters of
every stream it had been given, and wrote to all of them when the next output opened.
"""

import importlib.util
from pathlib import Path
import socket
import subprocess
import sys
import time

import pytest


@pytest.mark.parametrize("outputs", ["one", "two"])
def test_output_restarts(outputs, tmp_path, run_script, monkeypatch):
    if importlib.util.find_spec("_avplumber") is None:
        pytest.skip("requires the native avplumber extension")
    # Freed memory is overwritten, so that its use shows each time: macOS, glibc.
    monkeypatch.setenv("MallocScribble", "1")
    monkeypatch.setenv("MALLOC_PERTURB_", "85")
    result = run_script(Path(__file__).resolve(), outputs, tmp_path / "clip.mp4", timeout=50)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {outputs}" in result.stdout


def _listen(port=0):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen()
    server.settimeout(15)
    return server


def _receive(connection, size=100_000):
    connection.settimeout(5)
    data = b""
    while len(data) < size:
        part = connection.recv(65536)
        assert part, "the output closed the connection"
        data += part
    whole = data[:len(data) // 188 * 188]
    assert set(whole[::188]) == {0x47}, "not MPEG-TS packets"
    return whole


def _codecs(data):
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", "-"],
                           input=data, stdout=subprocess.PIPE, check=True)
    return set(probe.stdout.decode().split())


def _run(outputs, clip):
    from pyplumber import AVPlumber
    from pyplumber import node as n

    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
                    "-t", "45", "-c:v", "mpeg4", str(clip)], check=True)
    servers = [_listen() for _ in range(1 if outputs == "one" else 2)]
    avp = AVPlumber()
    nodes = [
        (n.InputRec, {"name": "input", "url": str(clip), "dst": "packets"}),
        (n.Demux, {"name": "demux", "src": "packets", "routing": {"v:0": "video_packets"}}),
        (n.DecVideo, {"name": "decode", "src": "video_packets", "dst": "video"}),
        (n.Realtime, {"name": "realtime", "src": "video", "dst": "timed"}),
        (n.ForceFPS, {"name": "rate", "src": "timed", "dst": "frames", "fps": "30/1"}),
        (n.EncVideo, {"name": "encoder", "src": "frames", "dst": "encoded", "codec": "mpeg2video",
                      "options": {"g": 15, "bf": 0, "b": "2M"}}),
    ]
    branches = ["encoded"]
    if outputs == "two":    # one encoder for both, and only the first of them fails
        branches = ["encoded0", "encoded1"]
        nodes.append((n.Split, {"name": "split", "src": "encoded", "dst": branches, "drop": True}))
    for i, (branch, server) in enumerate(zip(branches, servers)):
        url = f"tcp://127.0.0.1:{server.getsockname()[1]}"
        nodes += [
            (n.Mux, {"name": f"mux{i}", "src": [branch], "dst": f"muxed{i}", "ts_sort_wait": 0}),
            (n.Output, {"name": f"output{i}", "src": f"muxed{i}", "url": url, "format": "mpegts",
                        "auto_restart": "on"}),
        ]
    for cls, params in nodes:
        avp.addNode(cls({"group": "probe", **params}))
    try:
        avp.group("probe").startNodes()
        connections = [server.accept()[0] for server in servers]
        for connection in connections:
            assert _codecs(_receive(connection)) == {"mpeg2video"}
        for _ in range(2):
            # The output fails, and cannot connect again until somebody listens.
            port = servers[0].getsockname()[1]
            servers[0].close()
            connections[0].close()
            for _ in range(6):      # about a second each: an output gives up after 3
                if outputs == "two":
                    _receive(connections[1], 200_000)
                else:
                    time.sleep(1)
            servers[0] = _listen(port)
            connections[0] = servers[0].accept()[0]
            for connection in connections:
                assert _codecs(_receive(connection)) == {"mpeg2video"}
    finally:
        avp.shutdown()
    print(f"PASS {outputs}", flush=True)


if __name__ == "__main__":
    _run(sys.argv[1], sys.argv[2])
