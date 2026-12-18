# 半音阶口琴动态谱工作流

给一个歌曲文件夹（`1=C` 的简谱 TXT、原曲、伴奏、背景图），在本机离线算出每个音的起止时间，
导出带节奏的 MIDI、逐音变色的双行简谱字幕和成片；还有一个本地校时页可以听、改、增删音符。

全程不联网、不做图片识别：简谱 TXT 是人工准备好的输入，音频分析和字幕渲染都在本机完成。

## 目录结构

Python 源码集中在 `src\`；`run.cmd` 会从那里启动，测试用 `python -m unittest discover -s test`。

```text
src/
├── harmonica.py   命令入口
├── core/          素材发现、工程文件、任务调度和命令参数
├── audio/         音频特征、谱面解析、自动对齐、节拍量化、回归评估和校准试听
├── exports/       MIDI、A4 简谱、ASS 字幕及 FFmpeg 视频导出
│   └── fonts/     简谱和字幕使用的字体
└── web/           本地工作台和校准服务
    └── static/    网页 HTML、CSS、JavaScript 和 MIDI 试听采样
test/              单元测试和流程测试
demo/sarabande/    真实长笛录音基准及 out/ 中的生成结果
run.cmd            Windows 启动脚本
```

## 数据流（一条命令）

```text
run.cmd auto 歌曲目录
  └─ harmonica.py           解析命令
     └─ workflow.run
        ├─ workflow._assets          找谱、原曲、伴奏、背景图
        ├─ workflow._generate
        │  ├─ pitch_only.align_recordings
        │  │  ├─ read_compact         紧凑谱 → 音名/音高/分行
        │  │  ├─ salience             10 ms 帧 × 59 音高的谐波与谱通量
        │  │  ├─ shared_offset        原曲→伴奏的固定偏移
        │  │  ├─ auto_align.estimate  移调、拍速、逐音起点
        │  │  ├─ note_times           半马尔可夫模型定每个音的起止
        │  │  ├─ features.beat_grid   拍长/相位复核（有 DTW 时）
        │  │  └─ quantize.quantize    吸附拍网格与标准时值
        │  ├─ subtitles.make_ass      notes.json → score.ass
        │  ├─ exports.midi.midi_bytes notes.json → melody.mid
        │  └─ subtitles.video         ASS + 伴奏 + 背景 → score.mp4
        └─ review.serve              另一次运行：本地校时页
  （单独命令）jianpu.render_file       notes.json → 简谱_1.png …
```

工程目录（新工程默认直接用歌曲目录）里的文件：

| 文件 | 内容 |
| --- | --- |
| `notes.json` | 逐音时间表、拍位、移调、工程签名、乐句及整曲校准状态。 [v1.0 字段说明](<notes.json 格式说明.md>) |
| `notes.csv` | 在工程页点击 MIDI 一栏的「导出 CSV」时，从最新保存的 JSON 生成，可直接用 Excel 打开 |
| `score.ass` | 双行动态谱字幕 |
| `melody.mid` | 与成片同零点、按标准拍位导出的旋律 MIDI |
| `score.mp4` | 成片（伴奏 + 背景 + 烧录字幕） |
| `score_recording.mp4` | 录音版成片（口琴录音 + 背景 + 字幕） |
| `简谱_1.png` … | 练习用简谱，A4 分页 PNG |
| `score_alpha.mov` | 透明底的纯谱子通道（ProRes 4444 + alpha，给剪辑软件叠背景用） |
| `score_alpha.webm` | 同一通道的 VP9 小体积预览 |
| `score_alpha_frames/` | 透明 PNG 序列（AE 勾 “PNG Sequence” 导入，体积最小） |
| `review-mixer.json` | 校时页的四路试听音量 |

## 每一步在做什么

1. **找素材**。只扫描歌曲目录顶层。优先选与歌曲目录同名的 `.txt`，没有同名文件时可自动使用唯一的 TXT。伴奏按「伴奏 / backing / off vocal / karaoke」识别，原曲按「原曲 / original」或剩余音频识别。背景图优先名字带「封面 / 背景」的图片，并排除谱面扫描件。只有一条音频时，原曲和伴奏用同一份。
2. **读谱**。紧凑谱固定 `1=C`，`#`/`b` 表示升降，`()`/`[]` 表示低、高八度，每行是一句。谱首单列 `全程#` 时，将全谱升半音并换算成固定 `1=C` 的谱面写法。
3. **声学特征**。`salience` 用 10 ms 一帧、59 个音高（CO5 起）计算谐波能量和，再取频带能量与谱通量；`shared_offset` 用波形互相关估计原曲到伴奏的固定偏移，偏移为 0 时两者共用一条时间轴。
4. **自动对齐**。`auto_align.estimate` 把谱面每个音的候选起音（谱通量峰）和 −36..+36 半音的移调一起做动态规划，代价里包含音高证据、时间顺序和跨度先验，输出实际移调、拍速和逐音起点。
5. **逐音定时**。`note_times` 在半马尔可夫模型上给每个音选起音和时值：起音用谱通量，时值优先发音时长、其次起音间距，句尾和明确休止单独处理。
6. **量化**。`quantize` 把起点吸附到「拍相位 + k/8 拍」的网格，时值取 0.125/0.25/0.375/0.5/0.75/1/1.5/2/3/4/6/8 拍里能放下的最近值，写进 `beat_start`/`beats`。加 `--no-quantize` 可保留原始音频时长。
7. **输出**。`make_ass` 生成字幕：数字、升降号、八度点、减时线/附点/延音线/休止 `0` 分两层绘制，金色副本按音长横向扫过；MIDI 用同一组拍位按 960 tick/拍写出；`video` 用 ffmpeg + libass 把字幕烧到伴奏和背景上。
8. **校时**。`review` 在回环地址起一个小服务，浏览器里可以拖动音块、Shift/Ctrl 多选、整组平移、删除、复制粘贴、Ctrl+滚轮缩放、Alt+滚轮平移；保存时按「逐音编号」或「整表」提交，服务端校验后写回 `notes.json`。下一次 `auto` 会复用 JSON 中保存的校时。

## 命令

```powershell
# 在浏览器中打开工作台（加 --no-browser 只打印地址）
.\run.cmd studio .\demo\sarabande\out

# 在独立窗口中打开工作台（Windows）
.\run.cmd studio .\demo\sarabande\out --window

# 生成或复用工程
.\run.cmd auto "test\可不可以"

# 只算时间和字幕，不压视频
.\run.cmd auto "test\可不可以" --no-video

# 丢弃保存的校时、重新分析（需确认没有人工改动）
.\run.cmd auto "test\可不可以" --reanalyze

# 打开校时页（--no-browser 只打印地址）
.\run.cmd review "test\可不可以"

# 用已有 notes.json 重出字幕/成片
.\run.cmd render "test\可不可以\notes.json" --video

# 导出透明纯谱子通道：PNG 序列 / ProRes 4444 / VP9 预览，任选其一或组合
.\run.cmd render "local\可不可以\notes.json" --alpha-png
.\run.cmd render "local\可不可以\notes.json" --alpha --alpha-preview

# 用动态视频做背景（不加 --background-video 时仍按原来的图片逻辑）
.\run.cmd auto "local\可不可以" --background-video "local\背景.mp4" --fps 60 --size 3840x2160

# 用口琴录音当音轨出一版（谱子、时间都不变，只是换声音）
.\run.cmd auto "local\可不可以" --record "可不可以录音 .mp3"

# 导出练习用简谱（每个小节按 4/4 分页，PNG 落在工程目录）
.\run.cmd jianpu "local\可不可以"
```

`auto` 还支持 `--bpm`（覆盖检测到的拍速）和 `--source-shift`（覆盖检测到的移调）。

## 本地工作台

Windows 上双击 `run.cmd`，或把歌曲目录拖到 `run.cmd` 上，会打开「口琴动态谱」独立窗口。窗口使用 Microsoft Edge WebView2 Runtime 显示原有界面。旧环境可以在仓库目录运行 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` 安装窗口依赖。缺少 WebView2 Runtime 或 pywebview 时会用浏览器打开。 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/#download)

如需用浏览器，运行 `.\run.cmd studio [歌曲目录]`。独立窗口和浏览器共用绑定在 `127.0.0.1` 的本地服务，音频、工程和产物都保存在本机。关闭独立窗口会同时停止服务。浏览器模式可点「停止本地工作台」，或在终端按 Ctrl+C。

- **工程**。Windows 上首次选择歌曲时，优先从 `E:\wanghu\harmonica\harmonica-resource` 开始。请选择 `ACG` 或 `流行` 下的具体歌曲目录。歌曲目录旁的「打开」会载入工程并打开资源管理器。选择歌曲目录、输出目录或素材后，工程文件列表随即更新，点击「打开」会使用本机默认程序。
- **入库工程**。新工程的 `notes.json`、`melody.mid`、`score.ass`、简谱和视频默认与音频放在同一个歌曲目录里。旧音轨路径失效时，工作台会在歌曲目录里重新匹配原曲和伴奏。「原曲+伴奏」可以供两路共用。已有工程仍可使用 `自动出谱` 或 `out` 中的文件，也可以手动指定输出目录。
- **生成 MIDI**。工程页标出已有 MIDI。工程与原曲文件名一致时，如果选中了同一系列下另一曲名的 TXT，工程页会提示核对。重新生成前需要确认备份，旧版 MIDI、时间表和字幕会保存在输出目录的 `backups/midi-…/`。整曲校准后会锁定当前输出目录的生成操作。生成后可单独导出 CSV。
- **校准 MIDI**。生成 MIDI 后可进入。逐句确认，全部乐句确认后可确认整曲，系统会自动更新 `melody.mid`。
- **乐句练习**。整曲确认后可从顶部导航进入。可选起始和结束乐句，连续练习选定范围。可独立选择试听音色。有伴奏时默认播放，跟练、听基准或回放时可调伴奏音量，也可关闭伴奏。
- **导出**。可选择背景图片或视频，工程页和导出页共用同一路径。基于保存的 `notes.json` 预览样式，可为动态谱和打印简谱选「谱面字体」。批量导出默认勾选简谱 PDF、伴奏视频和录音视频，简谱图片（PNG）和透明字幕可按需勾选。

## 真实录音基准

`demo/sarabande` 收录巴赫《A 小调长笛帕蒂塔》（BWV 1013）〈萨拉班德〉开头约 9.5 秒的独奏录音，`demo/sarabande/out` 保存生成的工程、MIDI、简谱和视频。测试从录音和 20 音的简谱重新生成 MIDI，再用独立的 MusicNet 标注检查音高和起止时间。 [片段来源及基准说明](demo/sarabande/README.md)

```powershell
.\run.cmd review .\demo\sarabande\out
.\run.cmd auto .\demo\sarabande --out .\demo\sarabande\out --export jianpu
python -m unittest discover -s test -p test_pipeline.py -v
```

## 用人工定稿改善自动 MIDI

新歌第一次点 **生成动态谱（MIDI）** 时，会使用从四首人工定稿统计出的拍位和音长分布。在节拍稳定、起音集中在半拍附近的曲子里，程序用它修正声学起音的细碎偏差。节拍较弱或细分较多时保留原有量化。已有校准工程继续使用保存的时间。

积累新定稿后，可以从仓库根目录运行逐曲留一验证。每轮用其余歌曲估计分布，再从待测歌曲的音频和 TXT 重新生成 MIDI，和该曲定稿比较。脚本只读取标记为「已校准」、且导出的 MIDI 与工程一致的歌曲；发现两份定稿不一致会提示核对。

```powershell
.\run.cmd evaluate local
```

要用全部定稿更新默认统计文件，在同一命令末尾加 `--save-profile src\audio\rhythm_profile.json`。统计文件仅包含各类拍位和音长的频率及歌曲数。原有歌曲若需试听新算法，可以给 `auto` 指定新的 `--out` 目录。

## 工程签名与复用

没有 `format_version` 的旧工程可以直接打开和导出，保存校准或复用工程生成 MIDI 时会补写 `v1.0`。带有其他格式版本的工程会提示当前支持的版本。

`notes.json` 里的 `auto_inputs` 记录谱、原曲、伴奏、背景图的文件哈希，以及 `bpm`、`source_shift` 两个覆盖值：

- 完全一致 → 复用保存的逐音时间与人工校时，只重出字幕和视频；
- 输入变了但还没有人工校时 → 在网页确认重新生成后，重新分析并备份旧版；
- 输入变了且有人工校时 → 报错，要求换一个 `--out` 目录，避免覆盖校时结果。

## 练习用简谱

`jianpu` 按校准和练习页面的乐句顺序排谱，每句另起一行并在左侧标注乐句编号。句间空拍用 `0` 写在前一句末尾，长乐句可续行和跨页。每行保留所在小节号，同一小节中也可以换句，小节线仍画在原有拍位。减时线、附点、延音线和跨小节连音线沿用简谱记法，页眉写实际调号、速度和拍号。输出为 A4 分页 PNG 或 PDF。

## 校时页速查

- 遇到 170 / 85 这类倍速识别，在「节拍网格」点「减半 ×0.5」或「加倍 ×2」。每次按当前 BPM 换算拍位和时值，音符起止秒数和乐句确认状态保持原样。打开节拍器和叠听 MIDI 核对，点「保存校时」后，已校准的工程会同步更新 `melody.mid`。只想慢放练习时用「播放速度」。
- 拖动音块中间改位置，拖右边缘改时值。时值按标准拍长吸附，遇到时间舍入差时贴住下一音的起点。
- 选中单个音，在「同音记法」中切换等音写法，例如 `b1` 和 `(7)`。切换后可保存校时，试听音高、时值和校准状态保持原样。半音或八度调整后默认优先采用自然音写法。
- Shift/Ctrl 点选或 Ctrl 拖框多选，拖动任一个整组平移；Delete 删除，Ctrl+C/V 复制粘贴，Ctrl+A 全选本句，Esc 取消，空格播放/暂停；
- Ctrl+滚轮缩放时间轴、Shift+滚轮改纵向高度、Alt+滚轮或 ◀/▶ 平移；「回到本句」回到当前乐句；
- 金色扫色、简谱时值记号、`0` 休止都在字幕里画出；「下载标准节奏 MIDI」导出与成片一致的事件表。

## 依赖

- Python 3.9+，`numpy`、`scipy`、`mido`、`Pillow`、`onnxruntime`（`pip install -r requirements.txt`）
- 旋律分析用的 Basic Pitch ONNX 模型随仓库分发，由 ONNX Runtime 在本机离线推理。 [模型来源、校验值和许可证](src/audio/models/basic_pitch/README.md)
- FFmpeg 用于音频解码和视频渲染。可随项目分发对应平台的 9.1 ZIP，也可使用系统安装的 FFmpeg。
- 导出页各平台均可选仓库随附的 Liberation Sans Bold 和 Noto Sans CJK SC。Windows 默认使用可用的 Arial 粗体，并提供已安装的微软雅黑粗体。谱面字体适用于样式预览、动态谱和打印简谱的数字与升降记号。中文页眉和角标使用 Noto Sans CJK SC。 [字体来源和许可证](src/exports/fonts/README.md)

### FFmpeg 9.1 平台包

```text
vendor/ffmpeg/ffmpeg-9.1-windows-x64.zip
vendor/ffmpeg/ffmpeg-9.1-macos-x64.zip
vendor/ffmpeg/ffmpeg-9.1-macos-arm64.zip
vendor/ffmpeg/ffmpeg-9.1-linux-x64.zip
vendor/ffmpeg/ffmpeg-9.1-linux-arm64.zip
```

保留自己平台的一份 ZIP 即可。第一次生成 MIDI、试听或导出视频时，应用会从 ZIP 取出 FFmpeg 到系统用户缓存，后续直接复用。网页和命令行使用同一规则，优先采用 `FFMPEG` 指定的路径。Windows 也兼容项目根目录的 `ffmpeg.exe` 和原有的 `.venv/ffmpeg-path.txt`。没有匹配 ZIP 时会搜索系统 `PATH`。

用 `python tools/package_ffmpeg.py` 构建全部平台包，或追加平台名（例如 `windows-x64`）只构建对应包。脚本会核对上游下载的 SHA-256，并将二进制、许可证和来源记录写入 ZIP。Windows 采用 Gyan 9.1 Essentials，macOS 采用 Martin Riedl 9.1，Linux 采用 BtbN 的 9.1 发布分支构建，面向使用 glibc 2.28 或更新版本的发行版。生成的 ZIP 由 Git 忽略，可随对应平台的发布包交付。 [打包脚本与固定来源](tools/package_ffmpeg.py)

## 更多

实现细节（音高显著性、动态规划、半马尔可夫定时、拍网格、ASS 事件、视频合成）见[技术实现说明](技术实现说明.md)。

## 当前版本要点

### 命令行
```powershell
.\run.cmd auto "local\可不可以"                 # 分析 + 字幕 + MIDI（不出片）
.\run.cmd auto "local\可不可以" --all           # 全流程：视频 + 简谱 + PNG 序列
.\run.cmd auto "local\可不可以" --export jianpu,alpha   # 只导出指定部分
.\run.cmd auto "local\可不可以" --record "录音.mp3"     # 录音版视频
.\run.cmd render "…\notes.json" --alpha-png --fps 60 --size 2560x1440
.\run.cmd jianpu "歌曲目录" --pdf
.\run.cmd preview "…\notes.json" --style 大字 --fit 模糊铺底
```
- `--fps 24/25/30/50/60`、`--size WxH` 作用于视频、透明通道与 PNG 序列；
- `--badge` 在成片左上角常驻 `歌名 · ♩=BPM · 1=调`；
- 进度来自 ffmpeg `-progress`，按已编码时长实时换算。

### 校准页
- 自动保存：默认每 10 分钟、保留 20 份（页面顶部可改，0 = 关闭）；
  备份写在工程目录 `backups/notes_YYYYmmdd-HHMMSS.json`；
- 彩色乐句方块在播放进度条上方，两行按时间对齐。点进度线或拖动圆点按秒定位，点方块跳到该句开头。黄色待确认，绿色已确认，在「乐句校准」一行可确认当前句；
- 乐句校准区内可以保存当前句的节奏、套用选中的模板，或删除该模板；
- 波形下方可从默认的「节奏」切换到「音高」。纵轴每格一个半音，按导出的 MIDI 音高排布。纵拖音块改音高，横拖改起音，拖右边缘改时值；
- 校准页默认开启「叠听 MIDI」。口琴1是旧版合成音，口琴2是本地采样。校准页保存时会记住音色，两种口琴导出为同一个 GM 口琴编号，实际声音由 MIDI 播放器决定。 [采样来源](src/web/static/midi_tones/README.md)
- 「保存校时」可保存部分进度。全部乐句确认后，点「确认整曲已校准」会保存校时并更新 `melody.mid`。改动一个乐句会撤销该句和整曲确认，改动节拍网格或原曲微调会撤销全曲的乐句确认；
- `notes.json` 用 `calibrated_phrases` 保存已确认的乐句编号，用 `calibrated` 保存整曲确认。音符保存音高、谱面标签、乐句和成片时间。有精确拍位时附拍位和拍长，伴奏音高不同时附 `backing_pitch`。工程重新写入时会清理旧字段；
- 选中音可直接用 ♭/♯/±8 改音高。插入音符时填写谱面音高，MIDI 试听沿用该句的移调。编辑支持撤销和重做。
- 复制粘贴不会新增乐句，节奏按实际音长排布；八度用上下点显示。

### 练习范围

从「乐句练习」进入默认选中全曲。点时间轴上的乐句编号可单练一句，拖动左右手柄按乐句选取连续范围，也可以使用起止下拉框。点「全曲」恢复整首。校准页的「练习本句」直接打开当前句。

### 口琴录音练习

在「乐句练习」里把「练习方式」切到「口琴录音」，选好起止乐句和速度。可先「听基准」，再点「开始录音练习」，允许工作台使用系统默认麦克风。建议戴耳机，避免伴奏进入录音。倒数三拍后，简谱从右向左经过金线，音块宽度表示时值。下方绿色表示音高匹配，橙色提示音高偏差。慢练时伴奏与参考音保持原调。

「吹奏八度」默认自动识别。在整段录音中统一选用谱面、高八度或低八度，单个音吹错八度仍会扣分。开始前优先参考工程 MIDI 的八度。录完后可以手动切换八度，对同一次演奏重新评分，也可用「听基准」核对所选音高。

每个音满分 100 分。音准占 50 分，允许约 65 音分偏差。起音占 20 分，前后 100 毫秒内满分，偏差达到 240 毫秒时起音分为零。音长占 30 分，正确音高的累计时长达到目标的 70% 至 125% 即可拿满音长分。换气允许短暂停顿，连续同音可轻吐重新起音。识别以单音为主。

练习结束或中途点「停止」可查看已练部分的分数并回放原声。回放区点击乐句编号听整句，点击简谱按钮或对照图的「基准」音块听单音。拖动进度条或对照图可定位，播放中松开后从新位置续播。时间显示为实际录音时长。切换选段后点「返回录音范围」可找回最近一次录音。

录音仅保存在当前页面内存中，刷新或离开页面后清除。若无法录音，请检查 Windows 麦克风隐私设置和默认输入设备。

### 键盘乐句练习

- 选好起始和结束乐句与速度，听三拍倒数后用左手 **D F G**、右手 **H J K** 跟着落块练习。连续同音在同一轨逐次点按，旋律上行通常向右、下行向左，跳进可以跨轨。单句和连练使用同一套落轨。短块点按，长块按到白色尾端到线时松键。实际发声音高沿用校准后的 MIDI。
- 起始与结束相同即可单句练习。连续练习保留原有句间休止，伴奏从首句起点同步播放。每个练习范围的最近一次记录保留在当前页面，可回放、试听基准，对照起止时间、漏按和多按。
- 按键和长音松键时显示 PERFECT、GOOD、NORMAL 或 MISS，落块轨道同步亮起。练习中显示分数和连击，结算显示起音判定分布、最高连击及最终等级。
- 每句最后一个音和至少三拍的音需要长按，起音占 80%，松键占 20%。其他音点按，只判起音。PERFECT、GOOD、NORMAL 的误差上限，起音依次为 35、80、150 毫秒，松键依次为 90、150、220 毫秒。成绩满分 1,000,000，SSS、SS、S、A、B、C 的分数线依次为满分的 98%、95%、90%、80%、70%、60%，低于 60% 为 D。

