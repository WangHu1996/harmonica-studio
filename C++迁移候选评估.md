# C++ 迁移候选评估

> 更新（2026-12）：三个优先项（`note_times`、`salience`、`auto_align._path`）已迁入 `native/analyze.cpp`，Python 端保留 NumPy 回退与一致性对照。同一首《可不可以》的 `auto --no-video` 从 **15.4 秒降到 8.0 秒**（`notes.json` / `review_notes` 完全一致）。详见文末「迁移结果」。

本文回答「还有哪些部分适合迁移到 C++」。数据来自对一台开发机的实测（Windows 10、Python 3.9、NumPy 2.0.2、SciPy 1.13.1），样本为《可不可以》原曲（约 3 分 50 秒），用 `cProfile` 跑 `auto --no-video`，总耗时 **13.99 秒**。

## 已经迁入 C++ 的部分

| 位置 | 内容 |
| --- | --- |
| `native/engine.cpp` | 声卡回调、混音、变速/重采样、定位、双工采集、离线渲染 |
| `native/live.h` | 实时音高（`pitch`）、监听与插入效果链（EQ/压缩/混响、`Monitor`）、键盘发声（`Keyboard`） |
| `native/meter.cpp` | 峰值与 RMS 电平 |

实时回调路径已经在 C++，本轮讨论的是**离线分析与前处理**里的热点。

## 实测热点（13.99 秒）

| 函数 | 累计耗时 | 占比 | 说明 |
| --- | ---: | ---: | --- |
| `pitch_only.salience` | 3.83 s | 27% | 1536 点窗、4096 点 FFT、59 个音高 × 1–9 谐波 × 3 个走音采样，NumPy 单线程 |
| `auto_align.estimate` | 4.77 s | 34% | 其中 `model_features` 2.53 s（ONNX 推理 2.34 s，147 次单窗调用）、`_path` 1.18 s、`difference_audio` 0.70 s、`beat_grid` 0.26 s |
| `pitch_only.note_times` | 2.71 s | 19% | 内含 `rolling_best` 1.56 s、逐音 `sample` 0.33 s；Python 层循环大量小数组 |
| `pcm.decode` | 1.34 s | 10% | FFmpeg 子进程 + 读取 |
| 其余（量化、MIDI、读写、导出等） | ~1.3 s | 9% | 单次调用都在毫秒级 |

结论：**约 90% 的时间花在 `salience`、`note_times`、`auto_align` 和 ONNX 推理上**，其余部分迁 C++ 收益可以忽略。

## 迁移候选清单

### A. 推荐优先迁（纯数组计算、热点明显、收益可预期）

| 候选 | 现状耗时 | 为什么适合 | 预计收益 | 风险与验证 |
| --- | ---: | --- | --- | --- |
| `pitch_only.note_times` + `rolling_best` | 2.71 s | 逐音窗口上的小数组运算，Python 调度开销占大头；逻辑是纯数值 | 降到约 0.3–0.5 s，省 ~2.2 s | 低。对现有工程做逐音起止与量化结果对比（允许 1 个采样帧内的差异） |
| `pitch_only.salience` | 3.83 s | 密集浮点 + 大临时数组；C++ 可用 float32、分块复用缓冲、多线程 FFT | 预计 2–3 倍，省 ~2–2.5 s（4 线程） | 中。要点：窗口/谐波索引公式逐项照搬；Float32 舍入会让极少数临界音变化，需用 3–4 首歌对比 `notes.json` 的差异数量并在验收标准里写清楚 |
| `auto_align._path`（DP 前缀最大 + 回溯） | 1.18 s | 对整谱逐音的 (候选时刻 × 移调方案) 矩阵迭代，Python 循环次数多 | 降到约 0.3 s，省 ~0.9 s | 低中。回溯路径要与原实现逐项一致；用固定的 emission/holds 矩阵做单测 |

这三项合起来预计把这首 3 分 50 秒的歌从 **14 s 降到约 8–9 s**（分析部分）；全部 4 线程、float32 优化得好可到 7 s 左右。

### B. 可迁但不急（收益中等或已有更优替代）

| 候选 | 现状耗时 | 说明 |
| --- | ---: | --- |
| `features.difference_audio` | 0.70 s | SciPy STFT/ISTFT 加逐频点中位数；C++ 可做但 FFT 已在 C 层，收益有限 |
| `features.beat_grid` | 0.26 s | 频率低，不值得 |
| `voices.melody`（预渲染旋律 PCM） | 未在此 profile 中 | 播放启动时把 MIDI 事件合成为 PCM；全曲拉取时有点延迟。可把合成循环迁到 C++，或直接复用 `live::Keyboard` 的采样播放路径 |
| `review_audio` 的 DTW 拉伸、`practice_backing` | 未测 | 仅慢速练习时触发，非热点 |
| `recording.mixdown` / 混响卷积 | 9.5 s 音频约 38 ms | 已有 C++ 插入式效果链可替代卷积，保持现状即可 |

### C. 不建议迁

- **`features.model_features`**：实际计算已是由 `onnxruntime`（C++）完成，Python 只有滑窗与插值。应做的是**批量推理**（当前 147 次单窗 `run`，可尝试一次送 N 个窗口）和线程数调优，不是「迁 C++」。把 onnxruntime C++ 接进现有扩展反而增加构建依赖。
- **`pcm.decode` / `stereo` / `read_pcm`**：主要耗时是 FFmpeg 子进程启动与解码，迁 C++ 得自己接解码库（libav），不划算；更有效的是缓存解码结果或减少重复解码。
- **字幕 ASS 生成、简谱 PNG（Pillow）、MIDI 导出、工程读写、Web 服务**：单次毫秒级到几十毫秒，迁移没有收益，反而失去 Python 的调试与改版便利。
- **前端 `timeline.ts` / 画布绘制**：运行在浏览器里，属于界面逻辑；如遇卡顿应优化绘制（已用峰值缓存），而不是搬进 C++/WASM。
- **`quantize`、`rhythm_prior`、`evaluate_timing`、`transcribe` 的编排**：逻辑重、计算轻，保持 Python 更易维护。

## 建议的路线

1. **先做 `note_times` + `rolling_best`**：投入小、热点集中、最容易验证（逐音时值与现有工程对比）。
2. **再做 `salience`**：收益最大但需要数值验收标准（建议在 `tools/benchmark.py` 里加入 `salience`、`note_times`、`align_path` 三项，做成可长期对比的基准）。
3. **然后 `auto_align._path`**。
4. **不迁 `model_features`，改为批处理试验**（先只用 Python 侧把多次 `session.run` 合并成批，测速后再决定是否继续）。
5. 把 `voices.melody` 的合成循环并入现有的 `live::Keyboard` 路径，减少播放启动前的 Python 工作。

## 验收与约束

- **一致性**：每次迁移都要对 3–4 个现有工程跑完整 `auto`，比较 `notes.json` 的音高/起止、`melody.mid` 的时值以及 `score.ass` 的行数；允许浮点误差导致的极少量差异，但需记录并解释。
- **接口约定**：C++ 函数只做无副作用的数值计算（输入 NumPy 视图，输出数组），不持有 GIL 释放外的 Python 对象；与 `native/engine.cpp` 一样保持「回调内不分配、不调用 Python」的实时路径约定。
- **线程**：离线分析可以使用多线程（与 `onnxruntime` 的 3 线程协调，避免过订阅）；实时路径不使用动态线程。
- **构建**：新增代码放进现有 `native/` 与 `CMakeLists.txt`，没有扩展时 Python 端保留 NumPy 回退（与现在电平、试听的降级策略一致）。


## 迁移结果（已完成）

- 
ative/analyze.cpp 提供 salience、
ote_times（含 
olling_best）、path 三个函数，经 _harmonica_native 导出；salience 在离线分析中按 CPU 线程拆分帧，FFT 用 4096 点实输入（2048 点复数 FFT）自实现，全部浮点运算为 double。
- Python 端：pitch_only.salience / 
ote_times 与 uto_align._path 在扩展可用时调用 C++，否则回退到保留的 _salience_numpy / _note_times_numpy / _path_numpy（HARMONICA_DISABLE_NATIVE 之外的路径不受影响）。
- 一致性（	est/test_analyze.py）：salience 与 NumPy 版最大绝对差约 3e-13；note_times 的起止与三位小数强度逐一相同；path 的分数与回溯路径完全一致。真实歌曲《可不可以》的输出 
otes.json、
eview_notes 与 NumPy 版完全一致。
- 实测（同一台机器，非 profile，改前改后同一命令）：NumPy 回退 **15.41 s** → C++ **8.00 s**。分析部分的剩余热点为 eatures.model_features（ONNX 推理约 2.3 s，147 次单窗调用）和 pcm.decode（FFmpeg 子进程约 1.35 s）；salience 与 
ote_times 已不再出现在 profile 前部。
- 构建：cmake --build build/native --config Release --parallel 会编译 
ative/analyze.cpp；cmake --install build/native --config Release --prefix src 安装到 src/audio。没有扩展时自动使用 NumPy 回退。
- 测试：全量 python -m unittest discover -s test 共 97 项通过（新增 4 项分析一致性测试）。
