from urllib.parse import parse_qs, urlsplit

from pyplumber.mpegts_transport import paced_udp_url


def test_paced_udp_output_drains_a_backlog_and_may_catch_up_20_ms():
    query = parse_qs(urlsplit(paced_udp_url("udp://127.0.0.1:5600", 14_000_000)).query)
    assert query["bitrate"] == ["17500000"]   # above the mux rate, or a queued backlog never drains
    assert query["burst_bits"] == ["350000"]
