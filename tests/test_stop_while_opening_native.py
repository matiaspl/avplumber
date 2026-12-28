"""A group stops at once while its input still waits for a source that does not answer."""

import importlib.util
from pathlib import Path
import socket
import sys
import time

import pytest


@pytest.mark.parametrize("node", ["Input", "InputRec"])
@pytest.mark.parametrize("case", ["stop", "shutdown"])
def test_stop_while_opening(case, node, run_script):
    if importlib.util.find_spec("_avplumber") is None:
        pytest.skip("requires the native avplumber extension")
    result = run_script(Path(__file__).resolve(), case, node, timeout=25)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PASS {case}" in result.stdout


def run_case(case, node):
    import pyplumber.node
    from pyplumber import AVPlumber

    server = socket.create_server(("127.0.0.1", 0))   # takes the connection and never sends a byte
    server.settimeout(5)
    errors = []
    avp = AVPlumber()
    avp.on_exception = lambda *error: errors.append(error)
    avp.addNode(getattr(pyplumber.node, node)({
        "name": "input", "group": "input", "dst": "packets", "format": "mpegts",
        "url": f"tcp://127.0.0.1:{server.getsockname()[1]}", "initial_timeout": 20, "timeout": 20,
        "auto_restart": "group"}))
    group = avp.group("input")

    def opening():
        group.startNodes()
        connection = server.accept()[0]
        time.sleep(0.2)   # into the wait for the first bytes
        return connection

    if case == "stop":
        for _ in range(2):   # the stopped group starts again, without the pause after a failure
            connection = opening()
            group.stopNodes()
            connection.settimeout(3)
            assert connection.recv(1) == b"", "the input did not close its connection"
    connection = opening()
    started = time.monotonic()
    avp.shutdown()
    took = time.monotonic() - started
    assert took < 3, f"shutdown took {took:.1f} s"
    assert not errors, errors   # a stop is not a failure
    print(f"PASS {case} {took:.2f}", flush=True)


if __name__ == "__main__":
    run_case(*sys.argv[1:])
