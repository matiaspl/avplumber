"""Broadcast MPEG-TS settings shared by AVP outputs and standalone FFmpeg workers."""
from urllib.parse import parse_qsl, urlencode, urlsplit


def mux_rate(video_bps):
    """Transport bits/sec including room for AAC, tables and encoder bursts."""
    if type(video_bps) is not int or not 0 <= video_bps <= 1_000_000_000:
        raise ValueError("video_bps must be an integer from 0 to 1000000000")
    return max(14_000_000, video_bps * 7 // 4)


def mux_options(rate):
    return {"muxrate": rate, "pcr_period": 20, "pes_payload_size": 0,
            "max_delay": 350000, "mpegts_flags": "+initial_discontinuity+resend_headers",
            "flush_packets": 1, "max_interleave_delta": 100000}


def paced_udp_url(url, rate):
    parsed = urlsplit(url)
    if parsed.scheme != "udp" or not parsed.hostname:
        raise ValueError("Expected a UDP destination for the MPEG-TS pacer")
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    # FFmpeg's sender drops from its schedule any sleep overshoot beyond the burst allowance. With
    # one datagram of it, macOS fell behind the mux rate until the send queue filled; 20 ms held it.
    # The muxer pads a gap in its input (a slow start, a stall) with that much time of null packets at
    # once. Sent at the mux rate they would stay queued, and the output late by the gap, for good: a
    # quarter more drains a 2 s backlog in 8 s. A short fifo_size is no cure: the padding overflows it.
    pace = rate * 5 // 4
    query.update(pkt_size=1316, bitrate=pace, burst_bits=pace // 50, buffer_size=8388608)
    return parsed._replace(query=urlencode(query)).geturl()


def broadcast_parameters(parameters, video_bps):
    rate = mux_rate(video_bps)
    url = parameters["url"]
    if urlsplit(url).scheme == "udp":
        url = paced_udp_url(url, rate)
    return {**parameters, "url": url, "format": "mpegts",
            "options": {**parameters.get("options", {}), **mux_options(rate), "mpegts_copyts": 1}}
