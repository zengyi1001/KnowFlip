# 参与 KnowFlip

[使用说明](README.md) · [架构](docs/architecture.md) · [安全反馈](SECURITY.md)

## 报告问题

请写明 macOS 版本、芯片、DSH 版本、插件版本、操作步骤、期望和实际结果。排版问题请标注原页与阅读页位置，优先提供能公开分享的链接或最小合成示例。请勿提交原始私人文档、含身份信息的截图、密钥或完整日志。

## 开发环境

以下步骤用于开发者验证源码。桌面用户请直接[从 DSH 添加插件](docs/install.md)。

使用 Python 3.11 或 3.12、Node.js 22 和 npm。独立回读测试需要 Poppler 的 pdftotext，OCR 测试需要 Tesseract 和英文语言数据。在仓库根目录运行。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
python -m pip check
python -m unittest discover -s tests
node --test tests/*.test.mjs
npm pack --ignore-scripts
```

上述方式测试安装后的包。修改引擎后请重新安装。调试期间可用 `python -m pip install -e .`。模型测试使用模拟回复，无需配置任何真实密钥。

## 复现排版示例

```bash
python tools/demo_spread.py output/demo
```

打开生成的 `before.pdf` 和 `after.pdf`，对照状态图、下标公式、跨栏阅读顺序和页脚跳转。目录中还包含两张首页预览图。示例内容为原创，使用实际排版流程，转换时不请求模型。

## 提交改动

请让每次变更聚焦一个问题。修复解析或排版问题时补充会失败的回归用例，再验证修复。界面变更请检查窄屏、键盘操作与错误恢复。提交前核对暂存区，排除生成物、缓存、个人路径和原始论文。

## 一个仓库，一个开发入口

从 KnowFlip 的 `main` 创建短期分支，直接在这里提交代码、测试和公开文档，无需同步到其他仓库。保留 `paperflow` Python 模块名、`dsh-readpetal`、`READPETAL_*`、旧缓存和项目库标识，修改前先做升级验证。

音视频开发见[本机运行条件](docs/media.md)。脚本、基准清单与合成测试可以纳入版本管理。请将模型、原始材料、内部笔记和运行结果留在仓库外。发布稳定版时同步更新两个插件清单、Python 版本、许可与源码链接，以及发布说明。
