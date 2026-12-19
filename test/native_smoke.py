"""CTest 从本次构建目录加载扩展，不能误用旧的已安装版本或 NumPy 回退。"""
import math
import sys
from pathlib import Path

import numpy as np

if __name__ == "__main__":
    sys.path.insert(0, sys.argv[1])
    import _harmonica_native as native

    assert Path(native.__file__).resolve().parent == Path(sys.argv[1]).resolve()
    samples = np.array([0., -.75, .5, 1.], dtype=np.float32)
    peak, rms = native.levels(samples)
    assert peak == 1 and math.isclose(rms, np.sqrt(np.mean(samples.astype(float)**2)))
    assert native.levels(samples[:0]) == (0., 0.)
    for bad in (samples.astype(float), samples[::2], samples.reshape(2, 2)):
        try:
            native.levels(bad)
        except (TypeError, ValueError):
            continue
        raise AssertionError("invalid PCM accepted")

    mixer = native.AudioEngine(48000, 4)
    mixer.add(samples, .5)
    mixer.add(np.ones((4, 2), dtype="float32"), .25)
    np.testing.assert_allclose(mixer.render(), np.repeat((samples*.5+.25)[:, None], 2, axis=1))
