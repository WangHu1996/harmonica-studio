"""单声道采样块的峰值、均方根。可选原生模块只处理已采集的数据。"""
import os

import numpy as np


def numpy_levels(samples):
    if not len(samples):
        return 0., 0.
    peak = np.max(np.abs(samples))
    rms = np.sqrt(np.mean(np.square(samples, dtype=np.float64)))
    return float(peak), float(rms)


native_levels = None
if os.getenv("HARMONICA_DISABLE_NATIVE") != "1":
    try:
        from ._harmonica_native import levels as native_levels
    except ImportError:
        pass  # 尚未构建扩展，或当前解释器无法加载该二进制。

BACKEND = "native" if native_levels else "numpy"


def levels(samples):
    """输入是有限值的 float32 PCM；非连续视图在此处规范化，声卡回调不做这些工作。"""
    block = np.require(samples, dtype=np.float32, requirements=["C", "A"])
    if block.ndim != 1:
        raise ValueError("电平计算要求单声道数据")
    return native_levels(block) if BACKEND == "native" else numpy_levels(block)
