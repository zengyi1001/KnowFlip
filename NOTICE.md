# 第三方组件与示例

KnowFlip 0.4.0-rc.7 自有代码采用 [AGPL-3.0-only](LICENSE)。[主分支源码](https://github.com/zengyi1001/KnowFlip/tree/main)包含运行、安装与构建脚本。依赖与随包数据各有其授权条件。以下说明用于定位上游来源和许可文本。

- PDF 引擎依赖 [PyMuPDF](https://github.com/pymupdf/PyMuPDF) 和 MuPDF。上游提供 [GNU AGPLv3 和商业授权](https://artifex.com/licensing/)。桌面版在本机准备引擎时安装依赖。
- 本机工作台使用 [Flask](https://github.com/pallets/flask) 及其依赖。独立 CPython 运行时来自 [python-build-standalone](https://github.com/astral-sh/python-build-standalone)。具体版本及校验信息见[引导程序](integrations/dsh/bootstrap.py)与[依赖锁定文件](integrations/dsh/macos.lock)。
- 离线英汉词典包含从 [ECDICT](https://github.com/skywind3000/ECDICT) 筛选的释义。随包保留 [MIT 许可](src/paperflow/data/ECDICT-LICENSE.txt)。
- 数学字体使用 DejaVu Math TeX Gyre，随包保留[字体许可](src/paperflow/data/DejaVu-LICENSE.txt)。
- 首页与工作台对照图来自[原创双栏样稿](tools/demo_spread.py)及实际排版结果。外部论文链接仅供读者自行访问，仓库不附带相应论文文件。

## 可选音视频组件

公开订阅源解析使用 [defusedxml](https://github.com/tiran/defusedxml)。音视频扩展可选用 yt-dlp、faster-whisper、sherpa-onnx、MLX 和 [SoulX-Podcast](https://github.com/Soul-AILab/SoulX-Podcast)。插件包不包含推理服务。[独立服务](services/soulx/README.md)按[文件清单](services/soulx/data/audio-assets.json)准备可选组件。[本机准备工具](tools/prepare_soulx.py)及独立服务安装工具会在本机创建独立的 Apple 芯片适配副本，保留上游原始文件与许可。仓库和插件包不包含节目、模型权重或参考声音。使用、分发模型及生成音频前，请核对各组件的许可和素材授权。

[ReadPetal v0.3.0 对应源码](https://github.com/zengyi1001/KnowFlip/tree/v0.3.0)仍可从原标签取得。
