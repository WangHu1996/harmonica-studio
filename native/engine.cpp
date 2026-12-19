// 音轨在启动前准备完毕。PortAudio 线程只访问固定地址、原子控制量和预分配的缓冲。
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <numbers>
#include <stdexcept>
#include <vector>
#include <memory>
#include "live.h"

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>

namespace py = pybind11;
using Pcm = py::array_t<float, py::array::c_style>;
using Frame = std::int64_t;
static_assert(std::atomic<Frame>::is_always_lock_free && std::atomic<float>::is_always_lock_free);

namespace {
// 预听有 16/44.1/48 kHz 多种源。控制线程预制多相窗函数滤波表，避免线性插值
// 给高音乐器引入镜像频率。等采样率、整帧偏移（录音和离线导出）直接读原值。
class Resampler {
    static constexpr int phases = 256;
    static constexpr int radius = 16;
    std::vector<std::array<float, 2 * radius>> table;

public:
    void prepare(double step, double offset) {
        if (step == 1. && offset == std::floor(offset)) return;
        constexpr double pi = std::numbers::pi;
        const double cutoff = std::min(1., 1. / step);
        table.resize(phases + 1);
        for (int k = 0; k <= phases; ++k) {
            double sum = 0.;
            for (int j = 0; j < 2 * radius; ++j) {
                const double x = j - radius + 1 - double(k) / phases;
                const double z = pi * x * cutoff;
                const double sinc = z == 0. ? 1. : std::sin(z) / z;
                const double w = .42 + .5 * std::cos(pi*x/radius) + .08 * std::cos(2*pi*x/radius);
                table[k][j] = static_cast<float>(sinc * w);
                sum += table[k][j];
            }
            for (auto& weight : table[k]) weight /= static_cast<float>(sum);
        }
    }

    float sample(const float* data, Frame length, int channels, double p) const noexcept {
        const auto a = static_cast<Frame>(p);
        if (table.empty()) return data[a * channels];
        const auto& weights = table[static_cast<int>((p - a) * phases + .5)];
        float result = 0;
        for (int j = 0; j < 2 * radius; ++j) {
            const Frame index = std::clamp<Frame>(a + j - radius + 1, 0, length - 1);
            result += weights[j] * data[index * channels];
        }
        return result;
    }
};

struct Track {
    py::object owner;  // 由控制线程持有 NumPy 引用，回调不访问 Python 对象。
    const float* data = nullptr;
    Frame length = 0;
    int channels = 0;
    double step = 1;
    double offset = 0;
    std::atomic<float> target{1};
    float gain = 1;
    Resampler resampler;
};

class Engine {
    static constexpr int MaxTracks = 8;
    std::array<Track, MaxTracks> tracks;
    int count = 0;
    const int rate, outputs, inputs, channel;
    const Frame length;
    py::object record_owner;
    float* recording = nullptr;
    std::atomic<Frame> cursor{0}, requested{-1}, watchdog{0};
    std::atomic<bool> paused{false}, expired{false};
    std::atomic<float> peak{0};
    std::atomic<int> glitches{0};
    bool sealed = false;
    std::unique_ptr<live::Monitor> monitor;
    live::Keyboard keys;
    std::unique_ptr<live::Monitor> insert;
    // 第一轨是口琴干音，先处理再推音量，伴奏始终旁通。
    void process_voice(Track& t, float* dst, Frame start, Frame frames, float goal, Frame ramp, float delta) noexcept {
        constexpr Frame size = 256;
        for (Frame at=0; at<frames; at+=size) {
            float dry[size]{}, processed[2*size]{};
            const Frame n = std::min(size, frames-at);
            for (Frame j=0; j<n; ++j) {
                const double p = (start+at+j)*t.step+t.offset;
                if (p>=0 && p<t.length) dry[j] = t.resampler.sample(t.data,t.length,1,p);
            }
            insert->process(dry,processed,outputs,n);
            for (Frame j=0; j<n; ++j) {
                if (at+j<ramp) t.gain = at+j+1==ramp ? goal : t.gain+delta;
                for (int c=0; c<outputs; ++c) dst[(at+j)*outputs+c] += processed[j*outputs+c]*t.gain;
            }
        }
        t.gain = goal;
    }

    // 共享混音内核。实时输出在末端保护声卡，离线保留浮点余量供全曲统一衰减。
    void mix(float* dst, Frame start, Frame frames, bool realtime) noexcept {
        for (int k = 0; k < count; ++k) {
            auto& t = tracks[k];
            const float goal = t.target.load(std::memory_order_relaxed);
            const Frame ramp = std::min<Frame>(frames, rate / 200);
            const float delta = ramp ? (goal - t.gain) / static_cast<float>(ramp) : 0;
            if (k==0 && insert) {
                process_voice(t, dst, start, frames, goal, ramp, delta);
                continue;
            }
            for (Frame i = 0; i < frames; ++i) {
                if (i < ramp) t.gain = (i + 1 == ramp) ? goal : t.gain + delta;
                const double p = (start + i) * t.step + t.offset;
                if (p < 0 || p >= t.length) continue;
                for (int c = 0; c < outputs; ++c) {
                    const auto ch = t.channels == 1 ? 0 : c;
                    dst[i * outputs + c] += t.gain * t.resampler.sample(t.data + ch, t.length, t.channels, p);
                }
            }
            t.gain = goal;
        }
        if (realtime) {
            if (monitor) monitor->process(recording + start, dst, outputs, frames);
            keys.process(dst, outputs, rate, frames);
            for (Frame i = 0; i < frames * outputs; ++i)
                dst[i] = std::clamp(dst[i], -1.f, 1.f);
        }
    }

    int process(const float* in, float* out, Frame frames, unsigned long flags) noexcept {
        std::fill_n(out, frames * outputs, 0.f);
        if (watchdog.fetch_sub(frames) <= 0) {
            expired.store(true);
            return 2;  // paAbort
        }
        if (flags & (2u | 4u)) ++glitches;  // paInputOverflow / paOutputUnderflow
        const Frame seek = requested.exchange(-1);
        if (seek >= 0) {
            cursor.store(seek);
            if (insert) insert->reset();
        }
        if (paused.load()) return 0;
        const Frame start = cursor.load();
        const Frame take = std::min(frames, length - start);
        if (recording && in) {
            float highest = peak.load();
            for (Frame i = 0; i < take; ++i) {
                const float x = in[i * inputs + channel];
                recording[start + i] = x;
                highest = std::max(highest, std::abs(x));
            }
            peak.store(highest);
        }
        mix(out, start, take, true);
        cursor.store(start + take, std::memory_order_release);
        return start + take == length ? 1 : 0;  // paComplete / paContinue
    }

public:
    Engine(int sample_rate, Frame frames, int out, int in, int selected)
        : rate(sample_rate), outputs(out), inputs(in), channel(selected), length(frames) {
        if (rate < 8000 || rate > 192000 || length <= 0 || out < 1 || out > 2 ||
            in < 0 || selected < 0 || (in && selected >= in))
            throw std::invalid_argument("Invalid audio configuration");
        if (inputs) {
            monitor = std::make_unique<live::Monitor>(rate);
            Pcm samples(length);
            recording = samples.mutable_data();
            std::fill_n(recording, length, 0.f);
            record_owner = samples;
        }
        heartbeat();
    }

    void add(const Pcm& samples, float gain, double step, double offset) {
        if (sealed || count == MaxTracks || (samples.ndim() != 1 && samples.ndim() != 2) ||
            (samples.ndim() == 2 && samples.shape(1) != 2) || !samples.attr("flags").attr("aligned").cast<bool>() ||
            !std::isfinite(step) || step <= 0 || !std::isfinite(offset) || !std::isfinite(gain))
            throw std::invalid_argument("Invalid audio track or engine already started");
        auto& t = tracks[count++];
        t.owner = samples;
        t.data = samples.data();
        t.channels = static_cast<int>(samples.ndim());
        t.length = samples.shape(0);
        t.step = step;
        t.offset = offset;
        t.resampler.prepare(step, offset);
        t.gain = gain;
        t.target.store(gain);
    }

    void effects(float level, float low, float mid, float high, float threshold, float ratio, float wet,
                 float decay, float predelay) {
        if (!inputs && !insert) {
            if (sealed || !count || tracks[0].channels!=1) throw std::invalid_argument("Expected mono voice");
            insert = std::make_unique<live::Monitor>(rate);
        }
        (inputs ? monitor : insert)->set(rate,level,low,mid,high,threshold,ratio,wet,decay,predelay);
    }

    void keyboard(const Pcm& bank, bool sustain, double speed) {
        if (sealed || bank.ndim()!=1 || !(speed>=.5 && speed<=1)) throw std::invalid_argument("Invalid bank");
        keys.bank.assign(bank.data(),bank.data()+bank.size());
        keys.sustain = sustain;
        keys.speed = speed;
    }
    void key(int number, int pitch, unsigned seq) { keys.event(number, pitch, seq); }

    void gain(int index, float value) {
        if (index < 0 || index >= count || !std::isfinite(value) || value < 0 || value > 8)
            throw std::invalid_argument("Invalid track gain");
        tracks[index].target.store(value);
    }

    void seek(Frame frame) {
        if (inputs || frame < 0 || frame > length) throw std::invalid_argument("Invalid playback seek");
        requested.store(frame);
    }

    void pause(bool state) {
        if (inputs) throw std::invalid_argument("Cannot pause capture");
        paused.store(state);
    }

    void heartbeat() { watchdog.store(8LL * rate); }

    py::dict status() const {
        py::dict d;
        d["position"] = cursor.load(std::memory_order_acquire);
        d["overruns"] = glitches.load();
        d["expired"] = expired.load();
        d["peak"] = peak.load();
        return d;
    }

    py::object samples() const {
        if (!recording) throw std::invalid_argument("No input");
        return record_owner;
    }

    Pcm render() {
        if (sealed || inputs) throw std::invalid_argument("Expected offline mixer");
        sealed = true;
        Pcm output({static_cast<py::ssize_t>(length), static_cast<py::ssize_t>(outputs)});
        auto* ptr = output.mutable_data();
        {
            py::gil_scoped_release release;
            std::fill_n(ptr, length * outputs, 0.f);
            mix(ptr, 0, length, false);
        }
        return output;
    }

    // PortAudio 的 C 回调 ABI。时间信息只由宿主使用，参数指针不解引用。
    static int callback(const void* input, void* output, unsigned long frames,
                        const void*, unsigned long flags, void* user) noexcept {
        return static_cast<Engine*>(user)->process(static_cast<const float*>(input),
                                                  static_cast<float*>(output), frames, flags);
    }

    std::uintptr_t data_ptr() {
        sealed = true;
        return reinterpret_cast<std::uintptr_t>(this);
    }
};
}  // namespace

void bind_engine(py::module_& module) {
    module.def("pitch", [](const Pcm& data, int rate) {
        if (data.ndim()!=1 || data.size()>8192 || data.size()<256 || rate<8000 || rate>192000)
            throw std::invalid_argument("Invalid pitch window");
        py::gil_scoped_release release;
        return live::pitch(data.data(), int(data.size()), rate);
    });
    py::class_<Engine>(module, "AudioEngine")
        .def(py::init<int, Frame, int, int, int>(), py::arg("rate"), py::arg("frames"),
             py::arg("outputs") = 2, py::arg("inputs") = 0, py::arg("channel") = 0)
        .def("add", &Engine::add, py::arg("samples").noconvert(), py::arg("gain") = 1.f,
             py::arg("step") = 1., py::arg("offset") = 0.)
        .def("effects", &Engine::effects)
        .def("keyboard", &Engine::keyboard)
        .def("key", &Engine::key)
        .def("gain", &Engine::gain)
        .def("pause", &Engine::pause)
        .def("seek", &Engine::seek)
        .def("status", &Engine::status)
        .def("heartbeat", &Engine::heartbeat)
        .def("render", &Engine::render)
        .def_property_readonly("samples", &Engine::samples)
        .def_property_readonly("userdata", &Engine::data_ptr)
        .def_property_readonly("callback", [](const Engine&) {
            return reinterpret_cast<std::uintptr_t>(&Engine::callback);
        });
}
