// 离线分析的 C++ 实现：音高显著性、逐音半马尔可夫对齐和候选起音路径 DP。
// 输入输出都是 NumPy 数组，只在 Python 线程调用，不参与实时声卡回调。
#include <algorithm>
#include <array>
#include <cmath>
#include <complex>
#include <cstdint>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <thread>
#include <vector>

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

namespace py = pybind11;

namespace {

using Complex = std::complex<double>;

constexpr double kNegInf = -std::numeric_limits<double>::infinity();

// ---------- 4096 点实输入 FFT（Pack 成 2048 点复数 FFT） ----------
struct FftPlan {
    int n = 2048;
    std::vector<int> rev;
    std::vector<Complex> twiddle;
    explicit FftPlan(int size) : n(size), rev(size), twiddle(size) {
        int bits = 0;
        while ((1 << bits) < n) ++bits;
        for (int i = 0; i < n; ++i) {
            int r = 0;
            for (int b = 0; b < bits; ++b)
                if (i & (1 << b)) r |= 1 << (bits - 1 - b);
            rev[i] = r;
        }
        const double pi = 3.141592653589793238462643383279502884;
        for (int k = 0; k < n; ++k) twiddle[k] = std::exp(Complex(0.0, -2.0 * pi * k / n));
    }
    void fft(Complex* a) const {
        for (int i = 0; i < n; ++i)
            if (i < rev[i]) std::swap(a[i], a[rev[i]]);
        for (int len = 2; len <= n; len <<= 1) {
            const int half = len >> 1, step = n / len;
            for (int i = 0; i < n; i += len) {
                for (int j = 0; j < half; ++j) {
                    const Complex w = twiddle[j * step];
                    const Complex u = a[i + j], v = a[i + j + half] * w;
                    a[i + j] = u + v;
                    a[i + j + half] = u - v;
                }
            }
        }
    }
};

constexpr int kSize = 1536;
constexpr int kNfft = 4096;
constexpr int kBins = kNfft / 2 + 1;   // 2049
constexpr int kHop = 160;
constexpr int kRate = 16000;
constexpr int kBase = 38;
constexpr int kTop = 96;
constexpr int kPitch = kTop - kBase + 1;  // 59
constexpr int kHarmonics = 9;
constexpr int kSpecBins = 934;             // mag[:, 16:950]

const FftPlan& plan() {
    static const FftPlan value(2048);
    return value;
}

void rfft(const double* input, Complex* out, std::vector<Complex>& work) {
    const FftPlan& p = plan();
    const int half = kNfft / 2;
    for (int k = 0; k < half; ++k) work[k] = Complex(input[2 * k], input[2 * k + 1]);
    p.fft(work.data());
    const double pi = 3.141592653589793238462643383279502884;
    for (int k = 0; k <= half; ++k) {
        const int mirror = (half - k) & (half - 1);
        const Complex a = work[k & (half - 1)];
        const Complex b = std::conj(work[mirror]);
        const Complex even = 0.5 * (a + b);
        const Complex odd = Complex(0.0, -0.5) * (a - b);
        const double angle = -2.0 * pi * k / kNfft;
        out[k] = even + Complex(std::cos(angle), std::sin(angle)) * odd;
    }
}

// 每个候选音高的谐波查表（float 索引与小数部分）。
struct Grid {
    int index[kPitch][kHarmonics]{};
    double rem[kPitch][kHarmonics]{};
};

struct Tables {
    Grid grid[3];
    Grid off;
    double hpow[kHarmonics]{};
    double window[kSize]{};
};

const Tables& tables() {
    static const Tables t = [] {
        Tables value;
        const double pi = 3.141592653589793238462643383279502884;
        for (int i = 0; i < kSize; ++i)
            value.window[i] = 0.5 - 0.5 * std::cos(2.0 * pi * i / (kSize - 1));
        double freq[kPitch];
        for (int p = 0; p < kPitch; ++p) {
            const int midi = kBase + p;
            freq[p] = 440.0 * std::exp2((midi - 69) / 12.0) * kNfft / kRate;
        }
        auto build = [&](double detune, double half_shift) {
            Grid g;
            const int table_half = kNfft / 2 - 1;
            const double factor = std::exp2(detune / 12.0);
            for (int p = 0; p < kPitch; ++p) {
                for (int h = 0; h < kHarmonics; ++h) {
                    double b = freq[p] * (double(h + 1) - half_shift) * factor;
                    b = std::clamp(b, 0.0, double(table_half));
                    g.index[p][h] = int(b);
                    g.rem[p][h] = b - int(b);
                }
            }
            return g;
        };
        value.grid[0] = build(-0.17, 0.0);
        value.grid[1] = build(0.0, 0.0);
        value.grid[2] = build(0.17, 0.0);
        value.off = build(0.0, 0.5);
        for (int h = 0; h < kHarmonics; ++h) value.hpow[h] = std::pow(double(h + 1), -0.72);
        return value;
    }();
    return t;
}

struct SalienceWorker {
    const float* x;
    const float* y;
    int64_t len;
    double* ps;
    double* es;
    double* fs;
    std::vector<Complex> work, spectrumX, spectrumY;
    std::vector<double> in, mag, cum, whitened, spec, prevSpec;

    SalienceWorker(const float* xptr, const float* yptr, int64_t length, double* psptr,
                   double* esptr, double* fsptr)
        : x(xptr), y(yptr), len(length), ps(psptr), es(esptr), fs(fsptr),
          work(2048), spectrumX(kBins), spectrumY(kBins), in(kNfft), mag(kBins),
          cum(kBins + 34 + 1), whitened(kBins), spec(kSpecBins), prevSpec(kSpecBins) {}

    void transform(const float* src, int64_t fi, Complex* out) {
        std::fill(in.begin(), in.end(), 0.0);
        const int64_t start = fi * kHop - kSize / 2;
        const double* window = tables().window;
        for (int t = 0; t < kSize; ++t) {
            const int64_t idx = start + t;
            const double v = (idx >= 0 && idx < len) ? double(src[idx]) : 0.0;
            in[t] = v * window[t];
        }
        rfft(in.data(), out, work);
    }

    void make_spec(int64_t fi, double* specOut) {
        transform(x, fi, spectrumX.data());
        const Complex* yspec = nullptr;
        if (y != nullptr) {
            transform(y, fi, spectrumY.data());
            yspec = spectrumY.data();
        }
        double gain = 1.0;
        if (yspec != nullptr) {
            double num = 0.0, den = 0.0;
            for (int k = 0; k < kBins; ++k) {
                num += spectrumX[k].real() * yspec[k].real() + spectrumX[k].imag() * yspec[k].imag();
                den += yspec[k].real() * yspec[k].real() + yspec[k].imag() * yspec[k].imag();
            }
            gain = std::clamp(num / (den + 0.001), 0.2, 2.0);
        }
        for (int k = 0; k < kBins; ++k) {
            if (yspec != nullptr) {
                const double re = spectrumX[k].real() - gain * yspec[k].real();
                const double im = spectrumX[k].imag() - gain * yspec[k].imag();
                const double diff = std::hypot(re, im)
                                  - 0.09 * std::hypot(yspec[k].real(), yspec[k].imag());
                mag[k] = std::max(diff, 0.0);
            } else {
                mag[k] = std::hypot(spectrumX[k].real(), spectrumX[k].imag());
            }
        }
        const int pad = 17;
        const int psize = kBins + 2 * pad;
        cum[0] = 0.0;
        for (int j = 0; j < psize; ++j) {
            const int src = std::clamp(j - pad, 0, kBins - 1);
            cum[j + 1] = cum[j] + mag[src];
        }
        for (int c = 0; c < kBins; ++c) {
            const double smoothed = (cum[c + 35] - cum[c]) / 35.0;
            whitened[c] = mag[c] / std::sqrt(smoothed + 0.4);
        }
        for (int c = 0; c < kSpecBins; ++c) {
            specOut[c] = std::log1p(1.5 * mag[16 + c]);
        }
    }

    void frame(int64_t fi, bool emit) {
        const Tables& tb = tables();
        make_spec(fi, spec.data());
        double flux = 0.0;
        if (fi > 0) {
            double sum = 0.0;
            for (int c = 0; c < kSpecBins; ++c)
                sum += std::max(spec[c] - prevSpec[c], 0.0);
            flux = sum / double(kSpecBins);
        }
        if (emit) {
            for (int p = 0; p < kPitch; ++p) {
                double total = 0.0;
                for (int h = 0; h < kHarmonics; ++h) {
                    double best = -std::numeric_limits<double>::infinity();
                    for (int g = 0; g < 3; ++g) {
                        const int idx = tb.grid[g].index[p][h];
                        const double rem = tb.grid[g].rem[p][h];
                        const double v = whitened[idx] * (1.0 - rem) + whitened[idx + 1] * rem;
                        if (v > best) best = v;
                    }
                    const int oi = tb.off.index[p][h];
                    const double orr = tb.off.rem[p][h];
                    const double off = whitened[oi] * (1.0 - orr) + whitened[oi + 1] * orr;
                    total += (best - 0.65 * off) * tb.hpow[h];
                }
                ps[fi * kPitch + p] = total;
            }
            double sq = 0.0;
            for (int k = 20; k < 1000; ++k) sq += mag[k] * mag[k];
            es[fi] = std::sqrt(sq / 980.0);
            fs[fi] = flux;
        }
        prevSpec.swap(spec);
    }

    void run(int64_t begin, int64_t end) {
        if (begin > 0) frame(begin - 1, false);
        for (int64_t fi = begin; fi < end; ++fi) frame(fi, true);
    }
};

py::tuple salience(py::array_t<float, py::array::c_style> x_arr, py::object backing_obj,
                   py::object offset_obj) {
    if (x_arr.ndim() != 1 || x_arr.size() <= 0)
        throw std::invalid_argument("salience expects a mono float32 signal");
    const int64_t len = x_arr.size();
    const int64_t frames = len / kHop + 1;
    std::vector<float> aligned;
    bool has_offset = !offset_obj.is_none();
    int64_t offset = 0;
    const float* y = nullptr;
    if (has_offset) {
        if (backing_obj.is_none())
            throw std::invalid_argument("salience needs backing when offset is given");
        auto y_arr = backing_obj.cast<py::array_t<float, py::array::c_style>>();
        if (y_arr.ndim() != 1)
            throw std::invalid_argument("salience expects a mono float32 backing");
        offset = offset_obj.cast<int64_t>();
        const int64_t ylen = y_arr.size();
        aligned.assign(static_cast<size_t>(len), 0.0f);
        const int64_t a = std::max<int64_t>(0, -offset);
        const int64_t b = std::min<int64_t>(len, ylen - offset);
        if (b > a)
            std::copy(y_arr.data() + a + offset, y_arr.data() + b + offset, aligned.begin() + a);
        y = aligned.data();
    }
    py::array_t<double> ps(std::vector<py::ssize_t>{frames, kPitch});
    py::array_t<double> es(std::vector<py::ssize_t>{frames});
    py::array_t<double> fs(std::vector<py::ssize_t>{frames});
    double* ps_ptr = ps.mutable_data();
    double* es_ptr = es.mutable_data();
    double* fs_ptr = fs.mutable_data();
    const float* x = x_arr.data();
    {
        py::gil_scoped_release release;
        tables();  // 预热查表，避免首个线程里初始化静态数据
        unsigned threads = std::thread::hardware_concurrency();
        if (!threads) threads = 1;
        threads = std::min<unsigned>(threads, 8u);
        threads = std::min<unsigned>(threads, static_cast<unsigned>(frames));
        std::vector<SalienceWorker> workers;
        workers.reserve(threads);
        for (unsigned t = 0; t < threads; ++t)
            workers.emplace_back(x, y, len, ps_ptr, es_ptr, fs_ptr);
        std::vector<std::thread> pool;
        for (unsigned t = 0; t < threads; ++t) {
            const int64_t begin = frames * t / threads;
            const int64_t end = frames * (t + 1) / threads;
            pool.emplace_back([&workers, t, begin, end] { workers[t].run(begin, end); });
        }
        for (auto& thread : pool) thread.join();
    }
    return py::make_tuple(ps, es, fs);
}

// ---------- rolling_best：与 NumPy 版本相同的块前缀/后缀最大值 ----------
std::vector<int> rolling_best(const double* values, int n, int width) {
    const int pad = (width - n % width) % width;
    const int total = n + pad;
    const int blocks = total / width;
    std::vector<double> padded(static_cast<size_t>(total), kNegInf);
    std::copy(values, values + n, padded.begin());
    std::vector<int> left(static_cast<size_t>(total)), right(static_cast<size_t>(total));
    for (int b = 0; b < blocks; ++b) {
        const int base = b * width;
        double mx = kNegInf;
        int last = base;
        for (int j = 0; j < width; ++j) {
            const int gi = base + j;
            if (padded[gi] >= mx) {
                mx = padded[gi];
                last = gi;
            }
            left[gi] = last;
        }
        mx = kNegInf;
        int first = base + width - 1;
        for (int j = width - 1; j >= 0; --j) {
            const int gi = base + j;
            if (padded[gi] >= mx) {
                mx = padded[gi];
                first = gi;
            }
            right[gi] = first;
        }
    }
    std::vector<int> result(static_cast<size_t>(n));
    for (int i = 0; i < n; ++i) result[i] = left[i];
    if (width <= n) {
        for (int i = width - 1; i < n; ++i) {
            const int cand = right[i - width + 1];
            const int other = left[i];
            result[i] = (values[cand] > values[other]) ? cand : other;
        }
    }
    return result;
}

py::array_t<double> note_times(py::array_t<double, py::array::c_style> rel_arr,
                               py::array_t<double, py::array::c_style> loud_arr,
                               py::array_t<double, py::array::c_style> attack_arr,
                               py::array_t<std::int64_t, py::array::c_style> keys_arr,
                               double earliest,
                               py::array_t<std::int64_t, py::array::c_style> fixed_arr) {
    if (rel_arr.ndim() != 2 || loud_arr.ndim() != 1 || attack_arr.ndim() != 1 ||
        keys_arr.ndim() != 1 || fixed_arr.ndim() != 1)
        throw std::invalid_argument("note_times received unexpected array shapes");
    const int64_t m = rel_arr.shape(0);
    const int64_t K = rel_arr.shape(1);
    const int64_t n = keys_arr.size();
    if (loud_arr.size() != m || attack_arr.size() != m + 1 || fixed_arr.size() != n)
        throw std::invalid_argument("note_times received mismatched lengths");
    py::array_t<double> out(std::vector<py::ssize_t>{n, 3});
    const double* rel = rel_arr.data();
    const double* loud = loud_arr.data();
    const double* attack = attack_arr.data();
    const std::int64_t* keys = keys_arr.data();
    const std::int64_t* fixed = fixed_arr.data();
    {
        py::gil_scoped_release release;
        if (n <= 0) {
            // 没有音符时返回空表。
        } else {
            for (int64_t i = 0; i < n; ++i)
                if (keys[i] < 1 || keys[i] >= K - 1)
                    throw std::invalid_argument("Pitch outside supported melody range");
            std::vector<std::int32_t> starts(static_cast<size_t>(n * (m + 1))), ends(static_cast<size_t>(n * (m + 1)));
            std::vector<double> prev(static_cast<size_t>(m + 1), 0.0), previous_best(static_cast<size_t>(m + 1));
            std::vector<double> best(static_cast<size_t>(m + 1)), base(static_cast<size_t>(m + 1));
            std::vector<double> integral(static_cast<size_t>(m + 1)), values(static_cast<size_t>(m + 1));
            std::vector<std::int32_t> start_idx(static_cast<size_t>(m + 1)), end_idx(static_cast<size_t>(m + 1));
            struct Class { int lo, hi; double slope, intercept; };
            const Class classes[] = {{6, 14, -0.30, 4.2}, {15, 48, 0.0, 0.0},
                                     {49, 150, 0.014, -0.672}, {151, 850, 0.035, -3.822}};
            for (int64_t note = 0; note < n; ++note) {
                const int64_t k = keys[note];
                integral[0] = 0.0;
                for (int64_t t = 0; t < m; ++t) {
                    const double* row = rel + t * K;
                    double match = row[k];
                    const double side = std::max(row[k - 1], row[k + 1]);
                    match = std::max(match, 0.60 * side);
                    if (k - 12 >= 0) match = std::max(match, 0.68 * row[k - 12]);
                    if (k + 12 < K) match = std::max(match, 0.68 * row[k + 12]);
                    const double emission = (1.7 * match - 0.72) * loud[t] - 0.75 * (1.0 - loud[t]);
                    integral[t + 1] = integral[t] + emission;
                }
                double pb = kNegInf;
                std::int32_t eidx = 0;
                for (int64_t i = 0; i <= m; ++i) {
                    pb = std::max(pb, prev[i]);
                    if (prev[i] == pb) eidx = std::int32_t(i);
                    previous_best[i] = pb;
                    end_idx[i] = eidx;
                }
                if (note > 0) {
                    double envelope = kNegInf;
                    std::int32_t nidx = 0;
                    for (int64_t i = 0; i <= m; ++i) {
                        const double linear = prev[i] + 0.08 * double(i);
                        envelope = std::max(envelope, linear);
                        if (linear == envelope) nidx = std::int32_t(i);
                        if (envelope - 0.08 * double(i) >= previous_best[i] - 5.0)
                            end_idx[i] = nidx;
                        previous_best[i] = std::max(envelope - 0.08 * double(i), previous_best[i] - 5.0);
                    }
                }
                for (int64_t i = 0; i <= m; ++i) base[i] = previous_best[i] + attack[i] - integral[i];
                if (note == 0 && earliest != 0.0) {
                    const std::int64_t limit = std::int64_t(std::nearbyint(earliest / 0.01));
                    const std::int64_t stop = std::min<std::int64_t>(std::max<std::int64_t>(limit, 0), m + 1);
                    for (int64_t i = 0; i < stop; ++i) base[i] = kNegInf;
                }
                if (fixed[note] >= 0) {
                    for (int64_t i = 0; i <= m; ++i)
                        if (i != fixed[note]) base[i] = kNegInf;
                }
                std::fill(best.begin(), best.end(), kNegInf);
                std::fill(start_idx.begin(), start_idx.end(), std::int32_t(0));
                for (const Class& c : classes) {
                    if (m < c.lo) continue;
                    for (int64_t i = 0; i <= m; ++i) values[i] = base[i] + c.slope * double(i);
                    const std::vector<int> k0 = rolling_best(values.data(), int(m + 1), c.hi - c.lo + 1);
                    for (int64_t e = c.lo; e <= m; ++e) {
                        const int idx = k0[static_cast<size_t>(e - c.lo)];
                        const double cand = values[static_cast<size_t>(idx)] + integral[e] - c.slope * double(e) - c.intercept;
                        if (cand > best[e]) {
                            best[e] = cand;
                            start_idx[e] = std::int32_t(idx);
                        }
                    }
                }
                std::copy(start_idx.begin(), start_idx.end(), starts.begin() + note * (m + 1));
                std::copy(end_idx.begin(), end_idx.end(), ends.begin() + note * (m + 1));
                prev.swap(best);
            }
            int64_t end = 0;
            double value = prev[0];
            for (int64_t i = 1; i <= m; ++i)
                if (prev[i] > value) {
                    value = prev[i];
                    end = i;
                }
            if (!std::isfinite(prev[end]))
                throw std::invalid_argument("The recording is too short for the supplied note sequence.");
            double* out_ptr = out.mutable_data();
            for (int64_t note = n - 1; note >= 0; --note) {
                const std::int32_t* st = starts.data() + note * (m + 1);
                const std::int32_t* en = ends.data() + note * (m + 1);
                const std::int64_t start = st[end];
                double sum = 0.0;
                const int64_t k = keys[note];
                for (int64_t t = start; t < end; ++t) sum += rel[t * K + k];
                const double strength = end > start ? sum / double(end - start)
                                                    : std::numeric_limits<double>::quiet_NaN();
                out_ptr[note * 3 + 0] = double(start) * 0.01;
                out_ptr[note * 3 + 1] = double(end) * 0.01;
                out_ptr[note * 3 + 2] = strength;
                end = en[start];
            }
        }
    }
    return out;
}

// ---------- auto_align._path：逐音 DP ----------
py::object path(py::array_t<double, py::array::c_style> emission_arr,
                py::array_t<double, py::array::c_style> holds_arr,
                py::array_t<std::int64_t, py::array::c_style> ticks_arr,
                py::array_t<std::int64_t, py::array::c_style> keys_arr,
                py::array_t<std::int64_t, py::array::c_style> shifts_arr,
                bool trace) {
    if (emission_arr.ndim() != 2 || holds_arr.ndim() != 2 || ticks_arr.ndim() != 1 ||
        keys_arr.ndim() != 1 || shifts_arr.ndim() != 1)
        throw std::invalid_argument("path received unexpected array shapes");
    const int64_t E = emission_arr.shape(0), P = emission_arr.shape(1);
    const int64_t L = ticks_arr.size(), N = keys_arr.size(), S = shifts_arr.size();
    if (holds_arr.shape(0) != E + 1)
        throw std::invalid_argument("path holds length mismatch");
    const double* emission = emission_arr.data();
    const double* holds = holds_arr.data();
    const std::int64_t* ticks = ticks_arr.data();
    const std::int64_t* keys = keys_arr.data();
    const std::int64_t* shifts = shifts_arr.data();
    for (int64_t i = 0; i < L; ++i)
        if (ticks[i] < 0 || ticks[i] >= E)
            throw std::invalid_argument("path tick out of range");
    for (int64_t s = 0; s < S; ++s)
        for (int64_t n = 0; n < N; ++n) {
            const std::int64_t p = keys[n] + shifts[s];
            if (p < 0 || p >= P) throw std::invalid_argument("path pitch out of range");
        }
    auto emission_at = [&](int64_t row, int64_t pitch) { return emission[row * P + pitch]; };
    if (!trace) {
        py::array_t<double> scores(std::vector<py::ssize_t>{S});
        double* out_scores = scores.mutable_data();
        {
            py::gil_scoped_release release;
            std::vector<double> prev(static_cast<size_t>(L * S));
            for (int64_t i = 0; i < L; ++i)
                for (int64_t s = 0; s < S; ++s)
                    prev[i * S + s] = emission_at(ticks[i], keys[0] + shifts[s]);
            std::vector<double> prefix(static_cast<size_t>(L * S)), best(static_cast<size_t>(L * S)), integral(static_cast<size_t>(L * S));
            std::vector<int32_t> min_distance(static_cast<size_t>(L));
            {
                int64_t j = -1;
                for (int64_t i = 0; i < L; ++i) {
                    const int64_t target = ticks[i] - 7;
                    while (j + 1 < L && ticks[j + 1] <= target) ++j;
                    min_distance[i] = int32_t(j);
                }
            }
            for (int64_t n = 1; n < N; ++n) {
                for (int64_t s = 0; s < S; ++s) prefix[s] = prev[s];
                for (int64_t i = 1; i < L; ++i)
                    for (int64_t s = 0; s < S; ++s)
                        prefix[i * S + s] = std::max(prefix[(i - 1) * S + s], prev[i * S + s]);
                for (int64_t i = 0; i < L; ++i)
                    for (int64_t s = 0; s < S; ++s) {
                        const int32_t md = min_distance[i];
                        best[i * S + s] = md < 0 ? kNegInf : prefix[md * S + s] - 0.9;
                    }
                for (int64_t i = 0; i < L; ++i)
                    for (int64_t s = 0; s < S; ++s)
                        integral[i * S + s] = holds[ticks[i] * P + keys[n - 1] + shifts[s]];
                const int64_t maxlag = std::min<int64_t>(18, L - 1);
                for (int64_t lag = 1; lag <= maxlag; ++lag) {
                    for (int64_t i = 0; i + lag < L; ++i) {
                        const int64_t elapsed = ticks[i + lag] - ticks[i];
                        const double penalty = 0.0017 * double(std::max<int64_t>(elapsed - 150, 0));
                        for (int64_t s = 0; s < S; ++s) {
                            double diff = integral[(i + lag) * S + s] - integral[i * S + s];
                            diff = std::clamp(diff, -0.9, 0.75);
                            double v = prev[i * S + s] + diff - penalty;
                            if (elapsed < 7) v = kNegInf;
                            if (v > best[(i + lag) * S + s]) best[(i + lag) * S + s] = v;
                        }
                    }
                }
                std::vector<double> next(static_cast<size_t>(L * S));
                for (int64_t i = 0; i < L; ++i)
                    for (int64_t s = 0; s < S; ++s)
                        next[i * S + s] = best[i * S + s] + emission_at(ticks[i], keys[n] + shifts[s]);
                prev.swap(next);
            }
            for (int64_t s = 0; s < S; ++s) {
                double value = prev[s];
                for (int64_t i = 1; i < L; ++i) value = std::max(value, prev[i * S + s]);
                out_scores[s] = value;
            }
        }
        return scores;
    }
    py::array_t<std::int64_t> result(std::vector<py::ssize_t>{N});
    {
        py::gil_scoped_release release;
        std::vector<double> prev(static_cast<size_t>(L * S));
        for (int64_t i = 0; i < L; ++i)
            for (int64_t s = 0; s < S; ++s)
                prev[i * S + s] = emission_at(ticks[i], keys[0] + shifts[s]);
        std::vector<double> prefix(static_cast<size_t>(L * S)), best(static_cast<size_t>(L * S)), integral(static_cast<size_t>(L * S));
        std::vector<int32_t> min_distance(static_cast<size_t>(L));
        {
            int64_t j = -1;
            for (int64_t i = 0; i < L; ++i) {
                const int64_t target = ticks[i] - 7;
                while (j + 1 < L && ticks[j + 1] <= target) ++j;
                min_distance[i] = int32_t(j);
            }
        }
        std::vector<std::vector<int32_t>> links;
        std::vector<int32_t> parent(static_cast<size_t>(L)), source(static_cast<size_t>(L));
        for (int64_t n = 1; n < N; ++n) {
            for (int64_t s = 0; s < S; ++s) prefix[s] = prev[s];
            for (int64_t i = 1; i < L; ++i)
                for (int64_t s = 0; s < S; ++s)
                    prefix[i * S + s] = std::max(prefix[(i - 1) * S + s], prev[i * S + s]);
            {
                std::int32_t latest = 0;
                for (int64_t i = 0; i < L; ++i) {
                    if (prev[i * S] == prefix[i * S]) latest = int32_t(i);
                    source[i] = latest;
                }
                for (int64_t i = 0; i < L; ++i)
                    parent[i] = source[min_distance[i] < 0 ? 0 : static_cast<size_t>(min_distance[i])];
            }
            for (int64_t i = 0; i < L; ++i)
                for (int64_t s = 0; s < S; ++s) {
                    const int32_t md = min_distance[i];
                    best[i * S + s] = md < 0 ? kNegInf : prefix[md * S + s] - 0.9;
                }
            for (int64_t i = 0; i < L; ++i)
                for (int64_t s = 0; s < S; ++s)
                    integral[i * S + s] = holds[ticks[i] * P + keys[n - 1] + shifts[s]];
            const int64_t maxlag = std::min<int64_t>(18, L - 1);
            for (int64_t lag = 1; lag <= maxlag; ++lag) {
                for (int64_t i = 0; i + lag < L; ++i) {
                    const int64_t elapsed = ticks[i + lag] - ticks[i];
                    const double penalty = 0.0017 * double(std::max<int64_t>(elapsed - 150, 0));
                    for (int64_t s = 0; s < S; ++s) {
                        double diff = integral[(i + lag) * S + s] - integral[i * S + s];
                        diff = std::clamp(diff, -0.9, 0.75);
                        double v = prev[i * S + s] + diff - penalty;
                        if (elapsed < 7) v = kNegInf;
                        if (s == 0 && v > best[(i + lag) * S]) parent[i + lag] = int32_t(i);
                        if (v > best[(i + lag) * S + s]) best[(i + lag) * S + s] = v;
                    }
                }
            }
            std::vector<double> next(static_cast<size_t>(L * S));
            for (int64_t i = 0; i < L; ++i)
                for (int64_t s = 0; s < S; ++s)
                    next[i * S + s] = best[i * S + s] + emission_at(ticks[i], keys[n] + shifts[s]);
            prev.swap(next);
            links.push_back(parent);
        }
        int64_t end = 0;
        double value = prev[0];
        for (int64_t i = 1; i < L; ++i)
            if (prev[i * S] > value) {
                value = prev[i * S];
                end = i;
            }
        if (!std::isfinite(prev[end * S]))
            throw std::invalid_argument("Recording too short for the supplied score.");
        std::vector<int64_t> nodes;
        nodes.push_back(end);
        for (auto it = links.rbegin(); it != links.rend(); ++it) nodes.push_back((*it)[static_cast<size_t>(nodes.back())]);
        std::int64_t* out = result.mutable_data();
        for (int64_t i = 0; i < N; ++i) out[i] = ticks[static_cast<size_t>(nodes[size_t(N - 1 - i)])];
    }
    return result;
}

}  // namespace

void bind_analyze(py::module_& module) {
    module.def("salience", &salience, py::arg("x"), py::arg("backing"), py::arg("offset"));
    module.def("note_times", &note_times, py::arg("rel"), py::arg("loud"), py::arg("attack"),
               py::arg("keys"), py::arg("earliest"), py::arg("fixed"));
    module.def("path", &path, py::arg("emission"), py::arg("holds"), py::arg("ticks"),
               py::arg("keys"), py::arg("shifts"), py::arg("trace") = false);
}
