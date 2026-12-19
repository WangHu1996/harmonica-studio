#pragma once
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <numbers>
#include <vector>

namespace live {
// 在控制线程分析已发布的样本，避免在声卡回调内运行周期搜索。
inline double pitch(const float* pcm, int frames, int rate) {
    const int stride = std::max(1, rate / 12000);
    const int n = frames / stride;
    const double hz = double(rate) / stride;
    const int limit = std::min(n / 2, int(std::ceil(hz / 95)));
    std::vector<double> x(n), d(limit + 1);
    double power = 0;
    for (int i = 0; i < n; i++) {
        for (int k = 0; k < stride; ++k) x[i] += pcm[i * stride + k];
        x[i] /= stride;
        power += x[i] * x[i];
    }
    if (power <= n * .004 * .004) return 0;
    double total = 0, fundamental = 0;
    for (int lag = 1; lag <= limit; ++lag) {
        double diff = 0;
        for (int i = 0; i < n - limit; ++i) {
            double delta = x[i] - x[i + lag];
            diff += delta * delta;
        }
        total += diff;
        d[lag] = total ? diff * lag / total : 1;
        int mid = lag - 1;
        if (mid < std::max(2, int(hz / 2300))) continue;
        double a = d[mid-1], b = d[mid], c = d[lag];
        if (b < .18 && b < a && b <= c) {
            fundamental = hz / (mid + .5 * (a-c) / (a-2*b+c));
            break;
        }
    }
    // 伴奏串音可能产生虚假的低频共同周期，用加窗后的主峰复核。
    power = 0;
    for (int i = 0; i < n; i++) {
        x[i] *= .5 - .5 * std::cos(2 * std::numbers::pi * i / n);
        power += x[i] * x[i];
    }
    auto energy = [&](double f) {
        double c = 2 * std::cos(2 * std::numbers::pi * f / hz), a = 0, b = 0;
        for (double v : x) {
            double y = v + c*a - b;
            b = a;
            a = y;
        }
        return a*a + b*b - c*a*b;
    };
    double base = fundamental ? energy(fundamental) : 0;
    if (base <= power * n * .08) {
        double step = hz / (2*n), peak = 0, freq = 0;
        for (double f = 95; f <= 2300; f += step) {
            double value = energy(f);
            if (value > peak) { peak = value; freq = f; }
        }
        if (peak > power*n*.055 && base <= peak*.12) {
            double l = energy(freq-step), r = energy(freq+step);
            if (l+r < 2*peak) fundamental = freq + .5*step*(l-r)/(l-2*peak+r);
        }
    }
    return fundamental > 0 ? 69 + 12 * std::log2(fundamental / 440) : 0;
}

struct Delay {
    std::vector<float> data;
    size_t index = 0;
    float feedback = 0, damp = 0;
    float process(float input) noexcept {
        float y = data[index];
        damp += .6f * (y - damp);
        data[index] = input + feedback * damp;
        if (++index == data.size()) index = 0;
        return y;
    }
};

// 监听支路。分频后独立增益，峰值包络压缩，四条不同长度的阻尼反馈延迟线。
class Monitor {
    std::array<Delay, 4> lines;
    std::vector<float> pre;
    size_t pos = 0;
    std::atomic<int> delay{0};
    float low = 0, mid = 0, envelope = 0, volume = 0;
    float lf, hf, attack, release, smooth;
    std::atomic<float> level{0}, bass{1}, body{1}, treble{1}, threshold{1}, slope{0}, wet{0};
    std::array<std::atomic<float>,4> feedback{};
public:
    explicit Monitor(int rate) {
        auto pole = [rate](double freq) { return float(1-std::exp(-freq/rate)); };
        pre.resize(rate/5);
        lf = pole(2*std::numbers::pi*250);
        hf = pole(2*std::numbers::pi*3200);
        attack = pole(200);
        release = pole(10);
        smooth = pole(400);
        int i = 0;
        for (int ms : {29, 37, 43, 53}) lines[i++].data.resize(rate*ms/1000);
    }
    void set(int rate, float gain, float lo, float md, float hi, float db, float ratio, float mix, float decay, float ms) {
        if (!(ms>=0 && ms<=150 && gain>=0 && gain<=1 && std::abs(lo)<=12 && std::abs(md)<=12 && std::abs(hi)<=12 &&
              db>=-60 && db<=0 && ratio>=1 && ratio<=12 && mix>=0 && mix<=1 && decay>=.2 && decay<=5))
            throw std::invalid_argument("Invalid monitor settings");
        bass = std::pow(10.f, lo/20);
        body = std::pow(10.f, md/20);
        treble = std::pow(10.f, hi/20);
        threshold = std::pow(10.f, db/20);
        slope = 1 - 1/ratio;
        wet = mix;
        for (size_t i=0; i<lines.size(); ++i)
            feedback[i] = std::pow(.001f, float(lines[i].data.size())/(rate*decay));
        delay = int(std::round(ms*rate/1000));
        level = gain;
    }
    void reset() noexcept {
        low = mid = envelope = 0;
        std::fill(pre.begin(),pre.end(),0.f);
        for (auto& line : lines) {
            std::fill(line.data.begin(), line.data.end(), 0.f);
            line.damp = 0;
        }
    }
    void process(const float* dry, float* out, int channels, std::int64_t count) noexcept {
        const size_t offset = delay.load();
        const float gain = level.load(), lo = bass.load(), md = body.load(), hi = treble.load();
        const float knee = threshold.load(), comp = slope.load(), mix = wet.load();
        if (!gain && !volume) return;
        for (size_t j=0; j<lines.size(); ++j) lines[j].feedback = feedback[j].load();
        for (std::int64_t i=0; i<count; ++i) {
            volume += smooth * (gain-volume);
            low += lf*(dry[i]-low);
            mid += hf*(dry[i]-mid);
            float x = lo*low + md*(mid-low) + hi*(dry[i]-mid);
            float delta = std::abs(x)-envelope;
            envelope += (delta>0 ? attack : release)*delta;
            if (comp && envelope>knee) x *= std::pow(knee/envelope, comp);
            pre[pos] = x;
            const float send = pre[(pos+pre.size()-offset)%pre.size()];
            if (++pos==pre.size()) pos = 0;
            float left = lines[0].process(send)+lines[2].process(send);
            float right = lines[1].process(send)+lines[3].process(send);
            out[i*channels] += volume*(x + mix*.35f*left);
            if (channels==2) out[i*2+1] += volume*(x + mix*.35f*right);
        }
        if (!gain && volume<.00001f) {
            volume = 0;
            reset();
        }
    }
};

// 每键单生产者（控制线程）/单消费者（声卡）环形队列。保留短按的两个边沿。
// 队列溢出时下一次回调清空积压并执行松键，避免持续发声。
struct Key {
    std::array<int,64> events{};
    std::atomic<unsigned> head{0}, tail{0};
    std::atomic<bool> overflow{false};
    unsigned sequence = 0;
    int minimum = 0;
    double phase = 0, step = 0;
    int region = 0;
    float volume = 0;
    bool held = false;
};
struct Keyboard {
    std::array<Key,6> keys;
    std::vector<float> bank;
    double speed = 1;
    bool sustain = false;
    void event(int key, int pitch, unsigned seq) {
        if (key<1 || key>6 || pitch<0 || pitch>127 || !seq) throw std::invalid_argument("Invalid key");
        auto& k = keys[key-1];
        if (seq <= k.sequence) return;
        k.sequence = seq;
        unsigned end = k.tail.load(std::memory_order_relaxed);
        if (end-k.head.load(std::memory_order_acquire) >= k.events.size()) {
            k.overflow.store(true);
            return;
        }
        k.events[end%k.events.size()] = pitch;
        k.tail.store(end+1, std::memory_order_release);
    }
    void process(float* out, int channels, int rate, std::int64_t count) noexcept {
        for (auto& k : keys) {
            if (k.overflow.exchange(false)) {
                k.head.store(k.tail.load());
                k.held = false;
                k.minimum = 0;
            }
            unsigned next = k.head.load(std::memory_order_relaxed);
            const unsigned end = k.tail.load(std::memory_order_acquire);
            for (std::int64_t i=0; i<count; ++i) {
                if (!k.minimum && next!=end) {
                    int note = k.events[next++%k.events.size()];
                    k.head.store(next, std::memory_order_release);
                    k.held = note!=0;
                    if (note) {
                        // 只延长听觉包络，判定仍使用浏览器按下和释放的原始时刻。
                        k.minimum = rate/80;
                        k.phase = 0;
                        k.volume = 0;
                        k.region = std::clamp((note-18)/12,0,7);
                        int root = bank.empty() ? 69 : 24+12*k.region;
                        k.step = std::exp2((note-root)/12.) * speed * (bank.empty()?440:48000) / rate;
                    }
                }
                if (k.minimum) --k.minimum;
                if (!k.held && !k.volume) {
                    if (next==end) break;
                    continue;
                }
                k.volume = std::clamp(k.volume + (k.held?160.f:-32.f)/rate,0.f,1.f);
                float sample;
                if (bank.empty()) {
                    double p = k.phase;
                    sample = float(.31*(1-4*std::abs(p-.25-std::floor(p+.25))) + .075*std::sin(4*std::numbers::pi*p));
                } else {
                    if (sustain && k.phase>=79200) k.phase -= 48000;
                    size_t pos = size_t(k.phase) + k.region*96000;
                    if (pos+1>=bank.size() || k.phase>=96000) { k.held=false; k.volume=0; break; }
                    sample = .86f*std::lerp(bank[pos],bank[pos+1],float(k.phase-std::floor(k.phase)));
                }
                for (int c=0; c<channels; ++c) out[i*channels+c] += k.volume*sample;
                k.phase += k.step;
            }
        }
    }
};
}
