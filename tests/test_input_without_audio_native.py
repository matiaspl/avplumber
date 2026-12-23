"""Native test: a source built with audio plays a clip that has no audio track, and then one that has."""
import subprocess
import time

import pytest

pytest.importorskip("_avplumber")

from pyplumber import AVPlumber
from pyplumber import node as n
from pyplumber.mixer.inputs import build_input


def test_a_clip_without_audio_plays_its_picture(tmp_path):
    silent, sounding = tmp_path / "silent.mov", tmp_path / "sounding.mov"
    picture = ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30:duration=3"]
    sound = ["-f", "lavfi", "-i", "sine=sample_rate=48000:duration=3", "-c:a", "pcm_s16le"]
    for path, extra in ((silent, []), (sounding, sound)):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *picture, *extra, "-c:v", "qtrle", str(path)],
                       check=True, capture_output=True, timeout=30)
    avp = AVPlumber()
    video, audio = build_input(avp, n, "t", str(silent), group="g", fps=30, has_audio=True, hwaccel=None)
    video, audio = avp.getEdge(video, "VideoFrame"), avp.getEdge(audio, "AudioSamples")

    def received(seconds):
        pictures = samples = 0
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            pictures += video.tryGet(5) is not None
            samples += audio.tryGet(0) is not None
        return pictures, samples

    try:
        avp.group("g").startNodes()
        pictures, samples = received(1)
        assert pictures > 15 and samples == 0
        avp.executeCommandsFromString(f'node.param.set input_t url "{sounding}"')
        avp.executeCommandsFromString("group.restart g")
        pictures, samples = received(1.5)
        assert pictures > 15 and samples > 10
    finally:
        avp.shutdown()
