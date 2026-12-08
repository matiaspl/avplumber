#include "format_input.hpp"
#include "stream_output.hpp"

// Blackmagic DeckLink capture and playout. Both nodes drive FFmpeg's own `decklink` devices
// (libavdevice), so the FFmpeg in use must be built with `--enable-decklink` and the Blackmagic
// DeckLink SDK (see deps/ffmpeg/install-decklink-sdk.sh). The nodes add what the generic `input`
// and `output` nodes cannot: device-name addressing, checked option names, the leanings of a live
// SDI/HDMI signal (never time out, never end on loss of signal), and a device listing.

namespace {

// FFmpeg's decklink devices match the URL against BMDDeckLinkDisplayName or BMDDeckLinkDeviceHandle,
// not against a device index, so `device` is a name as printed by `list_devices` (or by
// `ffmpeg -sources decklink`). `url` is accepted as well because every other source node uses it.
std::string decklinkDevice(const Parameters &params, const char *node) {
    for (const char *key : {"device", "url"}) {
        if (params.count(key) == 0) continue;
        const json &value = params[key];
        if (!value.is_string()) {
            throw Error(std::string(node) + ": " + key + " must be the card name, not " + value.dump()
                        + " (names are listed by \"list_devices\": true and by `ffmpeg -sources decklink`)");
        }
        if (!value.get<std::string>().empty()) {
            return value.get<std::string>();
        }
    }
    throw Error(std::string(node) + ": device is mandatory, e.g. \"device\": \"DeckLink SDI 4K\""
                " (names are listed by \"list_devices\": true and by `ffmpeg -sources decklink`)");
}

void requireDecklinkDevice(bool input, const char *node) {
    const bool found = input
        ? av_find_input_format("decklink") != nullptr
        : av_guess_format("decklink", nullptr, nullptr) != nullptr;
    if (!found) {
        throw Error(std::string(node) + ": this FFmpeg has no decklink "
                    + (input ? "input" : "output") + " device; rebuild FFmpeg with --enable-decklink"
                    " and the Blackmagic DeckLink SDK (deps/ffmpeg/install-decklink-sdk.sh)");
    }
}

void logDecklinkDevices(bool input, const char *node) {
    requireDecklinkDevice(input, node);
    AVDeviceInfoList *list = nullptr;
    const int count = input
        ? avdevice_list_input_sources(av_find_input_format("decklink"), nullptr, nullptr, &list)
        : avdevice_list_output_sinks(av_guess_format("decklink", nullptr, nullptr), nullptr, nullptr, &list);
    if (count < 0) {
        avdevice_free_list_devices(&list);
        throw Error(std::string(node) + ": listing decklink devices failed: " + av::error2string(count));
    }
    logstream << "DeckLink " << (input ? "input" : "output") << " devices (use the quoted name as \"device\"):";
    for (int i = 0; i < count; ++i) {
        logstream << "  \"" << list->devices[i]->device_name << "\" " << list->devices[i]->device_description;
    }
    avdevice_free_list_devices(&list);
    throw Error(std::string(node) + ": list_devices listed the devices above; remove it to open one");
}

// A decklink device option: its libavdevice name, and the values an enumerated option accepts
// (empty: any value, the device checks it). Checking here turns a typo into a graph-build error
// that names the parameter, instead of a silently kept default.
struct DeviceOption {
    const char *name;
    std::initializer_list<const char *> values;
};

const DeviceOption kInputOptions[] = {
    {"raw_format", {"auto", "uyvy422", "yuv422p10", "argb", "bgra", "rgb10"}},
    {"video_input", {"unset", "sdi", "hdmi", "optical_sdi", "component", "composite", "s_video"}},
    {"audio_input", {"unset", "embedded", "aes_ebu", "analog", "analog_xlr", "analog_rca", "microphone"}},
    {"video_pts", {"audio", "video", "reference", "wallclock", "abs_wallclock"}},
    {"audio_pts", {"audio", "video", "reference", "wallclock", "abs_wallclock"}},
    {"timecode_format", {"none", "rp188vitc", "rp188vitc2", "rp188ltc", "rp188any", "vitc", "vitc2", "serial", "rp188hfr"}},
    {"signal_loss_action", {"none", "bars", "repeat"}},
    {"duplex_mode", {"unset", "half", "full", "one_sub_device_full", "one_sub_device_half", "two_sub_device_full", "four_sub_device_half"}},
    {"format_code", {}},
    {"channels", {}},
    {"audio_depth", {}},
    {"enable_klv", {}},
    {"wait_for_tc", {}},
    {"decklink_copyts", {}},
    {"timestamp_align", {}},
    {"queue_size", {}},
    {"teletext_lines", {}},
    {"list_formats", {}},
};

const DeviceOption kOutputOptions[] = {
    {"duplex_mode", {"unset", "half", "full", "one_sub_device_full", "one_sub_device_half", "two_sub_device_full", "four_sub_device_half"}},
    {"link", {"unset", "single", "dual", "quad"}},
    {"sqd", {}},
    {"level_a", {}},
    {"timing_offset", {}},
    {"preroll", {}},
    {"vanc_queue_size", {}},
    {"list_formats", {}},
};

std::string optionValueString(const json &value, const char *name, const char *node) {
    if (value.is_string()) return value.get<std::string>();
    if (value.is_boolean()) return value.get<bool>() ? "1" : "0";
    if (value.is_number()) return value.dump();
    throw Error(std::string(node) + ": " + name + " must be a string, a number or a boolean");
}

// Collects the device options the node names into a libavdevice `options` dictionary (as JSON, the
// form FormatInput's open() takes). `options` carries anything these nodes do not name, as it does
// for `input` and `output`.
void applyDeviceOptions(const Parameters &params, const DeviceOption *specs, size_t specs_count,
                        Parameters &options, const char *node) {
    if (params.count("options") > 0) {
        if (!params["options"].is_object()) {
            throw Error(std::string(node) + ": options must be an object");
        }
        for (auto &item : params["options"].items()) {
            options[item.key()] = item.value();
        }
    }
    for (size_t i = 0; i < specs_count; ++i) {
        const DeviceOption &spec = specs[i];
        if (params.count(spec.name) == 0) continue;
        const std::string value = optionValueString(params[spec.name], spec.name, node);
        if (spec.values.size() > 0) {
            bool known = false;
            std::string accepted;
            for (const char *allowed : spec.values) {
                known = known || value == allowed;
                if (!accepted.empty()) accepted += ", ";
                accepted += allowed;
            }
            if (!known) {
                throw Error(std::string(node) + ": " + value + " is not a valid " + spec.name
                            + " (expected one of " + accepted + ')');
            }
        }
        options[spec.name] = value;
    }
}

template <size_t N>
void applyDeviceOptions(const Parameters &params, const DeviceOption (&specs)[N], Parameters &options, const char *node) {
    applyDeviceOptions(params, specs, N, options, node);
}

}   // namespace

// Capture: raw SDI/HDMI packets (v210 or uyvy422 video, PCM audio) for `dec_video`/`dec_audio`.
// A live source: FormatInput does the opening and reading, and the node never ends on its own — a
// card without a signal still delivers frames (signal_loss_action), and losing the signal must not
// look like the end of a file.
class DeckLinkInput: public NodeSingleOutput<av::Packet>, public IStreamsInput,
                     public ReportsFinishByFlag, public IStoppable, public IInterruptible,
                     public IReturnsObjects {
protected:
    FormatInput input_;
public:
    DeckLinkInput(std::unique_ptr<Sink<av::Packet>> &&sink):
        NodeSingleOutput<av::Packet>(std::move(sink)),
        input_([this]() { this->finished_ = true; }) {
    }
    virtual av::FormatContext& formatContext() override {
        return input_.ctx();
    }
    virtual size_t streamsCount() override {
        return input_.ctx().streamsCount();
    }
    virtual av::Stream stream(size_t id) override {
        return input_.ctx().stream(id);
    }
    virtual void discardAllStreams() override {
        input_.discardAllStreams();
    }
    virtual void enableStream(size_t index) override {
        input_.enableStream(index);
    }
    virtual void process() override {
        av::Packet pkt = input_.read();
        if (pkt.isNull()) {
            // Live: only a stop or a device failure ends the reads here.
            this->finished_ = true;
            return;
        }
        if (!usablePacket(pkt)) return;
        if (input_.aborted() || this->finished_) return;
        this->sink_->put(pkt);
    }
    virtual void stop() override {
        logstream << "Stopping decklink_input";
        input_.abort();
        this->finished_ = true;
    }
    virtual void interrupt() override {
        stop();
    }
    virtual ~DeckLinkInput() {
        input_.close();
    }
    virtual Parameters getObject(const std::string name) override {
        if (name == "streams") {
            return input_.streams();
        } else if (name == "programs") {
            return input_.programs();
        } else {
            throw Error("decklink_input: unknown object to get: " + name);
        }
    }
    static std::shared_ptr<DeckLinkInput> create(NodeCreationInfo &nci) {
        const Parameters &params = nci.params;
        if (params.value("list_devices", false)) {
            logDecklinkDevices(true, "decklink_input");
        }
        std::shared_ptr<Edge<av::Packet>> edge = nci.edges.find<av::Packet>(params["dst"]);
        return std::make_shared<DeckLinkInput>(make_unique<EdgeSink<av::Packet>>(edge));
    }
    virtual void init(EdgeManager &edges, const Parameters &params) override {
        NodeSingleOutput<av::Packet>::init(edges, params);
        requireDecklinkDevice(true, "decklink_input");
        Parameters open = params;
        open["url"] = decklinkDevice(params, "decklink_input");
        open["format"] = "decklink";
        Parameters options;
        applyDeviceOptions(params, kInputOptions, options, "decklink_input");
        // On loss of signal the card keeps calling back at the last mode's rate. "repeat" keeps
        // sending frames whatever raw_format is (bars are 8-bit only), so the graph keeps running
        // and the node's blocking read returns, which is also what lets a stop finish.
        if (options.count("signal_loss_action") == 0) {
            options["signal_loss_action"] = "repeat";
        }
        open["options"] = options;
        // A live capture never ends by itself: neither the open nor a read may time out.
        if (params.count("timeout") == 0) {
            open["timeout"] = -1;
        }
        if (params.count("initial_timeout") == 0) {
            open["initial_timeout"] = -1;
        }
        input_.open(open);
        std::shared_ptr<Edge<av::Packet>> edge = edges.find<av::Packet>(params["dst"]);
        edge->setProducer(this->shared_from_this());
    }
};

// Playout: raw packets from `mux` (v210 video, PCM s16le audio), written to the card by FFmpeg's
// decklink muxer, which schedules each frame on the card's own clock.
class DeckLinkOutput: public StreamOutput {
public:
    using StreamOutput::StreamOutput;
protected:
    virtual void configureOutput(const Parameters &params, std::string &format, std::string &url, av::Dictionary &options) override {
        if (params.value("list_devices", false)) {
            logDecklinkDevices(false, "decklink_output");
        }
        requireDecklinkDevice(false, "decklink_output");
        url = decklinkDevice(params, "decklink_output");
        format = "decklink";
        Parameters mapped;
        applyDeviceOptions(params, kOutputOptions, mapped, "decklink_output");
        av::Dictionary mapped_dict = parametersToDict(mapped);
        for (auto &item : mapped_dict) {
            options.set(std::string(item.key()), std::string(item.value()));
        }
        logstream << "decklink_output: " << url << ": the device plays in real time and buffers about a"
                  << " second of video, so the graph must deliver packets at the signal rate";
    }
public:
    static std::shared_ptr<DeckLinkOutput> create(NodeCreationInfo &nci) {
        return build<DeckLinkOutput>(nci);
    }
};

DECLNODE(decklink_input, DeckLinkInput);
DECLNODE(decklink_output, DeckLinkOutput);
