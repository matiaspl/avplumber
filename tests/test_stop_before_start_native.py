"""A group stopped after its input has opened, but before it was started, opens it again."""

import importlib.util
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest


@pytest.mark.parametrize("node", ["Input", "InputRec"])
def test_start_after_a_stop_before_the_start(node, run_script, tmp_path):
    if importlib.util.find_spec("_avplumber") is None:
        pytest.skip("requires the native avplumber extension")
    clip = tmp_path / "clip.ts"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=30", "-frames:v", "30",
                    "-c:v", "mpeg2video", str(clip)], check=True, capture_output=True, timeout=30)
    result = run_script(Path(__file__).resolve(), node, str(clip), timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout


def run_case(node, clip):
    import pyplumber.node
    from pyplumber import AVPlumber

    creating, go_on = threading.Event(), threading.Event()
    errors = []

    class Reader(pyplumber.node.PythonNode):
        """Reads the input's packets. The group is created up to this node, after its input."""
        packets = 0

        def python_node_created(self, wrapper):
            super().python_node_created(wrapper)
            creating.set()
            assert go_on.wait(5), "the creation was not let go on"

        def process(self):
            if avp.getEdge("packets", "Packet").tryGet(10) is not None:
                self.packets += 1

    avp = AVPlumber()
    avp.on_exception = lambda *error: errors.append(error)
    avp.addNode(getattr(pyplumber.node, node)({"name": "input", "group": "test", "url": clip, "dst": "packets"}))
    reader = Reader({"name": "reader", "group": "test", "src": "packets", "data_type": "Packet"})
    avp.addNode(reader)
    group = avp.group("test")
    group.startNodes()
    assert creating.wait(5), "the group was not created"
    group.stopNodes()
    group.startNodes()
    go_on.set()
    deadline = time.monotonic() + 5
    while reader.packets < 30:      # the whole clip
        assert time.monotonic() < deadline, f"only {reader.packets} packets after the second start"
        time.sleep(0.01)
    avp.shutdown()
    assert not errors, errors
    print("PASS", flush=True)


if __name__ == "__main__":
    run_case(*sys.argv[1:])
