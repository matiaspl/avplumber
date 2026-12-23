"""Native test: a connected page that draws nothing new costs its receiver no processor time."""
import os
import socket
import sys
import tempfile
import time

import pytest

pytest.importorskip("_avplumber")
if sys.platform != "darwin":
    pytest.skip("iosurface_source is macOS-only", allow_module_level=True)

from pyplumber import AVPlumber
from pyplumber import node as n


def test_an_idle_connection_does_not_spin():
    # Not tmp_path: a Unix socket's path has room for 103 characters.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = f"{directory}/page.sock"
        avp = AVPlumber()
        avp.addNode(n.IOSurfaceSource({"name": "page", "socket": path, "dst": "frames", "group": "g"}))
        try:
            avp.group("g").startNodes()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as producer:
                deadline = time.monotonic() + 5
                while not os.path.exists(path) and time.monotonic() < deadline:
                    time.sleep(0.01)
                producer.connect(path)
                time.sleep(0.3)
                used = time.process_time()
                time.sleep(1)
                used = time.process_time() - used
            assert used < 0.4, f"{used:.2f} s of processor time in 1 s"
        finally:
            avp.shutdown()
