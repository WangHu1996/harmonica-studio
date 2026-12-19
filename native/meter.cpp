// 电平计算只读调用方持有的单声道 float32 缓冲，不在声卡回调中调用 Python。
#include <algorithm>
#include <cmath>
#include <span>
#include <stdexcept>
#include <utility>

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

namespace py = pybind11;

static std::pair<float, double> measure(std::span<const float> samples) {
    float peak = 0;
    double sum = 0;
    for (float value : samples) {
        peak = std::max(peak, std::abs(value));
        sum += static_cast<double>(value) * value;
    }
    return {peak, samples.empty() ? 0.0 : std::sqrt(sum / samples.size())};
}

void bind_engine(py::module_& module);
void bind_analyze(py::module_& module);

PYBIND11_MODULE(_harmonica_native, module) {
    bind_engine(module);
    bind_analyze(module);
    module.def("levels", [](const py::array_t<float, py::array::c_style>& samples) {
        if (samples.ndim() != 1 || !samples.attr("flags").attr("aligned").cast<bool>()) {
            throw std::invalid_argument("Expected an aligned mono float32 vector");
        }
        const std::span<const float> view(samples.data(), static_cast<size_t>(samples.size()));
        py::gil_scoped_release release;
        return measure(view);
    }, py::arg("samples").noconvert());
}
