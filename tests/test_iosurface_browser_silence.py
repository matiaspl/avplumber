"""macOS: a page's audio socket never falls silent, also for a page that may not use an AudioWorklet."""
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

import pytest

DEMO = pathlib.Path(__file__).resolve().parents[1] / "demos/iosurface-browser"
ELECTRON = DEMO / "node_modules/electron/dist/Electron.app/Contents/MacOS/Electron"


@pytest.mark.skipif(sys.platform != "darwin" or not ELECTRON.exists()
                    or not (DEMO / "build/Release/iosurface_browser.node").exists(),
                    reason="needs macOS and demos/iosurface-browser set up")
def test_a_data_page_sends_silence_at_the_rate_of_the_clock():
    # Not tmp_path: a Unix socket's path has room for 103 characters.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        surfaces, audio = f"{directory}/page.sock", f"{directory}/audio.sock"
        with socket.socket(socket.AF_UNIX) as mixer, socket.socket(socket.AF_UNIX) as client:
            mixer.bind(surfaces)
            mixer.listen(1)
            browser = subprocess.Popen([str(ELECTRON), "."], cwd=DEMO, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, env={
                **os.environ, "AVP_SURFACE_SOCKET": surfaces, "AVP_SURFACE_AUDIO_SOCKET": audio,
                "AVP_SURFACE_URL": "data:text/html,<body></body>", "AVP_SURFACE_WIDTH": "64",
                "AVP_SURFACE_HEIGHT": "64", "AVP_SURFACE_FPS": "30"})
            try:
                deadline = time.monotonic() + 20
                while client.connect_ex(audio) and time.monotonic() < deadline:
                    time.sleep(0.1)
                client.settimeout(5)
                # The page's load holds up the timers: the first bytes come late, with a burst that catches up.
                assert client.recv(1 << 20)
                settled = time.monotonic() + 1
                while time.monotonic() < settled:
                    assert client.recv(1 << 20), "the page closed its audio socket"
                started, received = time.monotonic(), 0
                while time.monotonic() - started < 3:
                    data = client.recv(1 << 20)
                    assert data and not any(data)
                    received += len(data)
                assert received / (48000 * 2 * 4) == pytest.approx(3, abs=0.45)
            finally:
                browser.terminate()
                browser.wait(10)
