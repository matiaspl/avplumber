#pragma once

#include <string>

extern "C" {
#include <libavformat/avformat.h>
#include <libavutil/dict.h>
#include <libavutil/error.h>
}

namespace avp {
// Called only for a paced UDP write which failed with ENOMEM.
// AVIO caches the error and skips subsequent writes, even after the
// sender drains. Drop the failed datagram and allow the next write.
inline void resumeUdpAfterOverflow(AVIOContext *io) {
    if (io && io->error == AVERROR(ENOMEM)) io->error = 0;
}

// Give `ctx`, whose UDP `url` failed to send, a new socket in the middle of its stream. Clearing the
// error is not enough here: the thread of a paced sender (bitrate=) ends at the first datagram the
// system refuses. The old socket stays when a new one cannot be opened. Returns 0 or an AVERROR.
inline int reopenUdp(AVFormatContext *ctx, const std::string &url, const AVDictionary *options) {
    AVDictionary *left = nullptr;   // avio_open2 takes out the options it knows
    av_dict_copy(&left, options, 0);
    AVIOContext *io = nullptr;
    const int result = avio_open2(&io, url.c_str(), AVIO_FLAG_WRITE, &ctx->interrupt_callback, &left);
    av_dict_free(&left);
    if (result < 0) return result;
    avio_close(ctx->pb);
    ctx->pb = io;
    return 0;
}
} // namespace avp
