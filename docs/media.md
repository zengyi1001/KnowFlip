# 音视频与中文双人播客

[返回首页](../README.md) · [隐私说明](privacy.md) · [开发环境](../CONTRIBUTING.md)

在「音视频处理」的导入框粘贴一条公开分享链接。优先试用带公开文字稿的 [Changelog](https://changelog.com/podcast/622)。还可识别小宇宙、Apple 播客、部分播客 RSS、哔哩哔哩和 YouTube。站点限制、登录要求、缺少字幕或本机模型都可能导致导入失败。请只处理有权使用的内容。

普通安装可以排版可读取的公开文字稿。视频提取、无字幕转写与中文双人播客依赖额外组件，以下实验在 Apple 芯片的 Mac 上进行。参考声音仅用于本机评估，发布音频前请确认相关授权。

## 论文也能生成播客

从「论文处理」打开 PDF，阅读版完成后选择「生成解读播客」。引用对应原论文页码。短文生成短解读，正文达到 3,800 单位的长论文按六节编稿并核对来源。语音时长检查与长节目一致。文字不足、来源编号无效或数字缺乏依据时可能拒绝交付。页码和引文用于查证，不能保证模型对结果、数学推导和限制条件的理解正确。未包含段落信息的旧项目需要先重新生成阅读版。

## 试用

1. 在带有语音组件的工作台里粘贴中文或英文节目的单集链接。两种输入都输出中文双人对谈。中文节目直接改编，英文节目用中文转述。可用 [Changelog Interviews 622](https://changelog.com/podcast/622) 测试。该站按节目页提供的段落与时间标记导入，跳过播放器提示和站点页脚。部分句子只对应几分钟前的片段起点。没有时间标记的节目会提示换一集。其他平台优先读取公开字幕，没有字幕时需配置本机转写模型。
2. 选择「生成中文播客」。普通独立工作台使用本机模型，[DSH 调试工作台](#dsh-编稿与-soulx-配音)使用桌面版的账号模型。整期编稿通常会发起数十次模型请求，含重试最多 120 次。在 DSH 中需单独确认，单集标题、原稿、摘记和对话稿可能发给默认模型提供方，按用量计费。不会附上媒体文件、导入链接或词表。节目里念出的链接仍可能出现在文字稿里。
3. 生成期间可以取消，已发出的模型请求无法撤回。成功后在播放器展开「话题目录」跳转。也可点击「对话与出处」中的时间跳转到对应台词。展开「原节目文字稿」核对原文。正文来自转写时还应核对原声。
4. 打开「对话与出处」后可选「修改台词」。编辑每句文字时可以展开对应的原文段落。重新配音只使用本机语音模型，仍会检查句长、来源编号和数字。修改内容需自行核对语义。失败时可在同一页面继续编辑，关闭页面会丢失未保存的修改。
5. 「下载 MP3」仅导出中文音频。「保存项目」同时保留对谈、原文依据及原有阅读版。重开无需重新调用模型。重新编稿会新建一个临时版本。已保存的短音频保持原样。要把旧项目改编成整期对谈，请选「重新编稿并配音」，核对后再保存。

同一个项目可以保留阅读版和播客。单独调整语速时，点击「按新语速重新配音」即可沿用已有稿件，不再次调用编稿模型。若首次配音失败，保留在当前页面的已完成稿件可用于重试。离开前请保存生成成功的版本。

## 整期改编的处理方式

- 根据有效文字量与时间标记判断节目长度。按汉字、数字各一单位，英文单词两单位估算。达到 3,800 单位，或时间标记跨度至少 15 分钟且达到 2,100 单位，进入整期流程。跨度够长但文本过少时提示补全。时间标记稀疏时，拆分后的段落保留原片段时间。
- 按原稿篇幅分段通读，提取带来源编号的要点，结合全文拟定话题顺序。至少五段有可用内容，并覆盖前、中、后段。每节再按连续原稿写问答或补充，上一句仅用于衔接。话题边界是估算值，可能跨越真正的转场。
- 排除近似重复、角色错位、部分不可靠数量。中文稿额外检查用词和对应原稿的重合程度。本机编稿路径在整稿偏短时对照提纲，优先选还没讲到的材料补充追问和解释。多次修改仍偏短或有内容被筛掉的章节标为待核对。请检查「对话与出处」中的原文片段和原声，尤其注意人名、数字、否定和不同说话人的立场。
- 交付前逐帧解码 MP3，整期音频必须在 300 到 900 秒之间，包含结尾的合成语音声明。不会通过拉长静音来补时长。稿件或成片不达标时显示原因。短回顾和早期短稿的重新配音保留原有规则。

## 本机运行条件

在 Apple Silicon 的独立 Python 3.12 环境验证。安装 `python -m pip install -e '.[media,local-dialogue]'`。DSH 通过宿主提供编稿模型。使用 SoulX 时仍需在工作台环境中安装与语音环境兼容的 MLX、PyAV 和本机回读组件。正式桌面安装程序尚未分发这些组件。

| 组件 | 模型目录环境变量 | 内容 |
| --- | --- | --- |
| 本机编稿 | READPETAL_QWEN_MODEL | [Qwen3.5-4B-4bit](https://huggingface.co/mlx-community/Qwen3.5-4B-4bit) 的本地 MLX 权重、配置和分词器 |
| 本机配音 | READPETAL_KOKORO_MODEL | [sherpa-onnx 的 Kokoro 1.1 中文多音色 INT8 包](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-int8-multi-lang-v1_1.tar.bz2) 中的 model.int8.onnx、voices.bin、tokens.txt、lexicon-zh.txt、lexicon-us-en.txt |
| 可选语音回读 | READPETAL_SENSEVOICE_MODEL | SenseVoice 的 model.int8.onnx 和 tokens.txt |
| 缺少原字幕时的语音识别 | READPETAL_WHISPER_MODEL | CTranslate2 Whisper 多语言模型 |

也可以将目录放入虚拟环境下的 share/readpetal，依次命名为 qwen、kokoro、sensevoice、whisper。权重由开发者单独准备，避免在导入时静默联网。可以用 `HF_HUB_OFFLINE=1 python -m flask --app paperflow.web run --host 127.0.0.1 --port 53148` 启动。不要把权重、音频、文字稿或评测产物提交到仓库。

## SoulX 本机双人合成

可在 Apple Silicon 上单独启用。沿用工作台「生成中文播客」「修改台词」和项目保存入口。模型分为三个环节。

- 没有字幕的中文节目用本机 SenseVoice 转写。独立工作台用本机 Qwen3.5 编稿，改稿重配音跳过编稿模型。
- [SoulX-Podcast](https://github.com/Soul-AILab/SoulX-Podcast/tree/5ac9c0e1cfe596396200c7d38e3fd53b7b3fbf4b) 读取角色和已校验的台词。每组最多八轮共享对话历史，组间重新使用普通话参考音。使用上游女声、男声示例，不取原节目嘉宾的声纹。样音限于本机评估，上线前需另行确认主播授权。
- 本机 SenseVoice 再次识别合成的台词。长句汉字匹配度低于 0.76 时单独复录，保留匹配度更高的一次。低于 0.5 则拦截。少于九个汉字的台词不计整句分。对书名号标明的中文作品名和台词里与标题重合的连续四字以上中文片段，单独核对读音。识别结果里多出的“儿”字也会触发检查。第一次不匹配会复录，仍未通过则标记该节供复核。同音替换仍可能漏检。最终文件经过解码、时长和大小检查。回读无法判断稿件是否符合原意，也不能判断语气、口音和接话是否自然。

### 安装与隔离

与工作台使用相同的 Python 3.12 和 arm64 架构。先按「本机运行条件」安装 media 和 local-dialogue，设置本机编稿模型、SenseVoice 及需要的转写模型。SoulX 使用单独环境加载 PyTorch 和 Transformers 4，复用工作台的 MLX、PyAV 与识别组件。以下操作在项目根目录进行。安装依赖和下载公开权重需要联网，合成阶段只读本机模型。

```sh
export READPETAL_SOULX_HOME="$HOME/.local/share/paperflow-soulx"
home="$READPETAL_SOULX_HOME"
mkdir -p "$home/cache/s3tokenizer"
git clone https://github.com/Soul-AILab/SoulX-Podcast.git "$home/upstream"
git -C "$home/upstream" checkout --detach 5ac9c0e1cfe596396200c7d38e3fd53b7b3fbf4b
python3.12 -m venv "$home/env"
"$home/env/bin/python" -m pip install torch==2.7.1 torchaudio==2.7.1 \
  transformers==4.57.1 diffusers==0.35.2 accelerate==1.10.1 \
  numpy==2.2.6 scipy librosa s3tokenizer==0.3.0 onnxruntime einops
python tools/prepare_soulx.py "$home"
```

1. 将 [SoulX-Podcast-1.7B](https://huggingface.co/Soul-AILab/SoulX-Podcast-1.7B/tree/7d381e3aa4f2ac9e23201b57957fd0499f8f2fd1) 的分片、配置、文本分词器、flow.pt、hift.pt、campplus.onnx 放到 `$home/base`。
2. 将 [CosyVoice2 语音分词器](https://www.modelscope.cn/models/iic/CosyVoice2-0.5B/resolve/master/speech_tokenizer_v2.onnx) 保存为 `$home/cache/s3tokenizer/speech_tokenizer_v2_25hz.onnx`。加载前校验 s3tokenizer 0.3.0 指定的 SHA-256，失败时停止任务。
3. 在工作台环境启动 `HF_HUB_OFFLINE=1 python -m flask --app paperflow.web run --host 127.0.0.1`。下载节目仍需访问节目站点。取消任务或关闭页面会停止后台推理，未保存的合成进度无法续跑。

准备工具仅在新的 engine/soulxpodcast 目录生成适配副本，保留 upstream 原样。MLX 从原始权重加载 Qwen3，用语音词表与结束符采样。Apple GPU 在可用时运行声学模型，声码器在 CPU 上运行。此路径与上游 CUDA 实现的输出可能不同。设置 READPETAL_SOULX_HOME 时优先使用此引擎。缺少组件时工作台停止提供合成，移除变量并重启独立工作台可恢复原来的语音配置。

## DSH 编稿与 SoulX 配音

本机开发入口在 macOS 的 DeepSeek Harness 0.3.0-rc.2 上验证，支持桌面版默认的 `deepseek-account` 账号模型。先按上文配置 SoulX，在 Python 3.12 工作台虚拟环境和 KnowFlip 仓库根目录执行以下命令。

```sh
PYTHONPATH=src HF_HUB_OFFLINE=1 python tools/dsh_podcast.py --port 53155
```

打开 `http://127.0.0.1:53155/readpetal/`，用 Ctrl+C 停止。调试服务使用临时 DSH 配置，读取桌面版的默认模型选择，由宿主解析现有凭据。只监听本机地址，无需重新登记桌面插件。独立工作台与桌面插件的项目存储互相隔离。`HF_HUB_OFFLINE` 只限制模型下载，导入和 DSH 编稿仍需联网。

### 可选的桌面接入

已按上文准备好可信的本机环境后，可在源码目录使用登记工具。普通桌面安装不需要运行此工具。环境目录是包含媒体依赖的 Python 虚拟环境，SoulX 另有自己的语音环境。先用以下命令检查。

```sh
PYTHONPATH=src python tools/link_media.py --check \
  --environment "$VIRTUAL_ENV" --soulx "$READPETAL_SOULX_HOME" \
  --sensevoice "$READPETAL_SENSEVOICE_MODEL" --whisper "$READPETAL_WHISPER_MODEL"
```

确认这些目录只包含自己信任的代码和模型后，去掉 `--check` 可在当前用户的 `~/.local/share/knowflip/media-v1.json` 登记目录。该文件只能由本人读写，工具不覆盖已有配置。插件下次启动时检查环境，媒体任务单独运行，排版引擎保持原有依赖。若要停用，移走该文件并在空闲时重新打开 DSH。调试工作台可通过 `KNOWFLIP_DEMO_AUDIO` 指定仅供本机试听的样例目录，内含 `preview.mp3` 和同名 JSON 台词及出处。仅放入可向本机工作台用户展示的材料。

### 按话题控制语气

DSH 在编排时判断题材、整期基调和各节语气。平实或严肃的讨论以节奏和停顿为主。SoulX 支持在合适的位置插入笑声、叹气或换气，敏感话题会限制标记。即使没有语气建议也能配音。请试听人名、数字、转场和表达态度，并回原声核实重要结论。
