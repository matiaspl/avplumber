"""Native test: seeking and pausing file inputs does not drain an edge from two threads at once.

A seek flushes the edges between a file input and its realtime node: the control thread empties them
while the nodes that consume them are paused. The queues take one consumer at a time, so a node
thread that still reads its input then aborts the process ("Concurrent (or re-entrant) enqueue or
dequeue operation detected"), or with NDEBUG corrupts the queue. A split's end-of-stream check, run
outside the node lock, was such a reader. The seeks run in a child process, since the failure takes the whole process down.
`follow` plays a file that is still being written.

With `sound`, each deck also decodes, resamples and paces an audio track on the picture's clock. A seek
wakes the nodes that wait for input; the resampler took that for the end of the stream and finished,
which left its decoder paused, the input stuck on a full queue, and the next seek waiting for ever."""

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
    sound = sys.argv[5] == "1"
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
        avp.addNode(n.Demux({"name": f"demux{i}", "src": f"packets{i}", "routing": {
            "v:0": f"video{i}", **({"a:0": f"audio{i}"} if sound else {})}, **group}))
        # The replay tap studio-engine puts on the compressed packets: a split, one output of which drops.
        avp.addNode(n.Split({"name": f"tap{i}", "src": f"video{i}", "dst": [f"picture{i}", f"record{i}"],
                             "drop": [f"record{i}"], **group}))
        avp.addNode(n.DecVideo({"name": f"decode{i}", "src": f"picture{i}", "dst": f"decoded{i}", **group}))
        avp.addNode(n.Realtime({"name": f"realtime{i}", "src": f"decoded{i}", "dst": f"timed{i}",
                                "team": f"clock{i}", **group}))
        avp.addNode(n.Pause({"name": f"hold{i}", "src": f"timed{i}", "dst": f"out{i}",
                             "team": f"pause{i}", **group}))
        if sound:
            avp.addNode(n.DecAudio({"name": f"decode_audio{i}", "src": f"audio{i}", "dst": f"samples{i}", **group}))
            avp.addNode(n.ResampleAudioForwardChannels({
                "name": f"resample{i}", "src": f"samples{i}", "dst": f"resampled{i}",
                "dst_sample_rate": 48000, "dst_sample_format": "fltp", "compensation": 0, **group}))
            avp.addNode(n.Realtime({"name": f"realtime_audio{i}", "src": f"resampled{i}", "dst": f"heard{i}",
                                    "team": f"clock{i}", "master": False, **group}))

    done = threading.Event()
    frames, samples = [0] * decks, [0] * decks
    def drain(count, i, edge):
        while not done.is_set():
            if edge.tryGet(5) is not None:
                count[i] += 1

    drains = [threading.Thread(target=drain, args=(count, i, avp.getEdge(f"{name}{i}", kind)))
              for count, name, kind in [(frames, "out", "VideoFrame")] + [(samples, "heard", "AudioSamples")] * sound
              for i in range(decks)]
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
    before, heard = list(frames), list(samples)
    def waiting(count, since):
        return [i for i in range(decks) if count[i] - since[i] < 5]
    deadline = time.monotonic() + 5     # the sound may resynchronize with the picture first
    while time.monotonic() < deadline and (waiting(frames, before) or sound and waiting(samples, heard)):
        time.sleep(0.05)
    stalled, silent = waiting(frames, before), waiting(samples, heard) if sound else []
    done.set()
    for thread in drains:
        thread.join()
    avp.shutdown()
    assert not errors, errors
    assert not stalled, f"decks {stalled} gave no pictures after the last seek: {frames} {before}"
    assert not silent, f"decks {silent} gave no sound after the last seek: {samples} {heard}"
""")


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("seek-flush") / "clip.ts"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=50",
                    "-f", "lavfi", "-i", "sine=sample_rate=48000",
                    "-t", "60", "-c:v", "mpeg2video", "-g", "1", "-c:a", "aac", str(path)],
                   check=True, capture_output=True, timeout=60)
    return path


@pytest.mark.parametrize("follow, sound", [(False, False), (True, False), (False, True)],
                         ids=["loop", "follow", "sound"])
def test_seeking_and_pausing_several_decks(clip, follow, sound):
    result = subprocess.run([sys.executable, "-c", CHILD, str(clip), str(int(follow)), "4", "600", str(int(sound))],
                            capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, f"exit {result.returncode}:\n{result.stderr[-4000:]}"
