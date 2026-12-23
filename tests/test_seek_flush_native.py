"""Native test: seeking and pausing file inputs does not drain an edge from two threads at once.

A seek flushes the edges between a file input and its realtime node: the control thread empties them
while the nodes that consume them are paused. The queues take one consumer at a time, so a node
thread that still reads its input then aborts the process ("Concurrent (or re-entrant) enqueue or
dequeue operation detected"), or with NDEBUG corrupts the queue. A split's end-of-stream check, run
outside the node lock, was such a reader. The seeks run in a child process, since the failure takes the whole process down.
`follow` plays a file that is still being written."""

import subprocess
import sys
import textwrap

import pytest

pytest.importorskip("_avplumber")

CHILD = textwrap.dedent("""
    import random, sys, threading, time
    from pyplumber import AVPlumber
    from pyplumber import node as n

    url, follow, decks, rounds = sys.argv[1], sys.argv[2] == "1", int(sys.argv[3]), int(sys.argv[4])
    if follow:
        # A recording in progress: most of the file at once, the rest appended while it plays.
        data = open(url, "rb").read()
        url += ".growing.ts"
        head = len(data) // 4 // 188 * 188
        with open(url, "wb") as growing:
            growing.write(data[:head])
        def grow():
            with open(url, "ab") as growing:
                for at in range(head, len(data), 188 * 400):
                    growing.write(data[at:at + 188 * 400])
                    growing.flush()
                    time.sleep(0.05)
        threading.Thread(target=grow, daemon=True).start()

    avp = AVPlumber()
    errors = []
    avp.on_exception = lambda *error: errors.append(error)
    for i in range(decks):
        group = {"group": f"deck{i}"}
        source = {"name": f"input{i}", "url": url, "dst": f"packets{i}", "pause_team": f"pause{i}",
                  "frame_metadata": ["wallclock", "frame_ts"], **group}
        if follow:
            source["follow"] = True
        else:
            source["loop"] = True
        avp.addNode(n.InputRec(source))
        avp.addNode(n.Demux({"name": f"demux{i}", "src": f"packets{i}", "routing": {"v:0": f"video{i}"}, **group}))
        # The replay tap studio-engine puts on the compressed packets: a split, one output of which drops.
        avp.addNode(n.Split({"name": f"tap{i}", "src": f"video{i}", "dst": [f"picture{i}", f"record{i}"],
                             "drop": [f"record{i}"], **group}))
        avp.addNode(n.DecVideo({"name": f"decode{i}", "src": f"picture{i}", "dst": f"decoded{i}", **group}))
        avp.addNode(n.Realtime({"name": f"realtime{i}", "src": f"decoded{i}", "dst": f"timed{i}",
                                "team": f"clock{i}", **group}))
        avp.addNode(n.Pause({"name": f"hold{i}", "src": f"timed{i}", "dst": f"out{i}",
                             "team": f"pause{i}", **group}))

    done = threading.Event()
    frames = [0] * decks
    def drain(i, edge):
        while not done.is_set():
            if edge.tryGet(5) is not None:
                frames[i] += 1

    edges = [avp.getEdge(f"out{i}", "VideoFrame") for i in range(decks)]
    drains = [threading.Thread(target=drain, args=(i, edge)) for i, edge in enumerate(edges)]
    for thread in drains:
        thread.start()
    for i in range(decks):
        avp.group(f"deck{i}").startNodes()
    time.sleep(0.5)
    random.seed(1)
    for _ in range(rounds):
        i = random.randrange(decks)
        command = random.choice(["seek", "seek", "seek", "pause", "resume"])
        if command == "seek":
            avp.executeCommandsFromString(f"seek clock{i} now {random.randrange(0, 6000)}")
        elif command == "pause":
            avp.executeCommandsFromString(f"pause pause{i} now")
        else:
            avp.executeCommandsFromString(f"resume pause{i}")
        time.sleep(random.uniform(0, 0.02))

    # Every deck still plays: a seek leaves no node paused or edge flushing.
    for i in range(decks):
        avp.executeCommandsFromString(f"seek clock{i} now 1000")
        avp.executeCommandsFromString(f"resume pause{i}")
    before = list(frames)
    time.sleep(1)
    done.set()
    for thread in drains:
        thread.join()
    stalled = [i for i in range(decks) if frames[i] - before[i] < 5]
    avp.shutdown()
    assert not errors, errors
    assert not stalled, f"decks {stalled} gave no pictures after the last seek: {frames} {before}"
""")


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("seek-flush") / "clip.ts"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=50",
                    "-t", "60", "-c:v", "mpeg2video", "-g", "1", str(path)],
                   check=True, capture_output=True, timeout=60)
    return path


@pytest.mark.parametrize("follow", [False, True], ids=["loop", "follow"])
def test_seeking_and_pausing_several_decks(clip, follow):
    result = subprocess.run([sys.executable, "-c", CHILD, str(clip), str(int(follow)), "4", "600"],
                            capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, f"exit {result.returncode}:\n{result.stderr[-4000:]}"
