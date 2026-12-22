from urllib.parse import parse_qs, urlsplit

from pyplumber.mpegts_transport import paced_udp_url


def test_paced_udp_output_may_catch_up_20_ms_at_the_mux_rate():
    query = parse_qs(urlsplit(paced_udp_url("udp://127.0.0.1:5600", 14_000_000)).query)
    assert query["bitrate"] == ["14000000"]
    assert query["burst_bits"] == ["280000"]
