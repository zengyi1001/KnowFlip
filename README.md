# KnowFlip

**让没时间读完的论文、听完的播客和看完的视频，变成手机阅读版或中文双人对谈。**

在「论文处理」里读单栏 PDF，点开公式或回到原页。在「音视频处理」里读带时间点的文字稿，跳回原节目。两种材料都能在同一项目里制作中文播客。排版默认不调用大模型，配音服务可自行选择。

![KnowFlip 工作台中的双栏原稿和手机单栏阅读版](docs/workbench.jpg)

<p align="center">
  <a href="#安装到-dsh"><strong>安装到 DSH</strong></a> ·
  <a href="#试读一篇论文">试读</a> ·
  <a href="docs/media.md">中文播客</a> ·
  <a href="docs/guide.md">使用指南</a> ·
  <a href="docs/privacy.md">隐私与模型</a> ·
  <a href="#交流与反馈">交流与反馈</a>
</p>

## 安装到 DSH

在 DSH 桌面版打开 **插件 → 添加插件**。如有提示，选「安装第三方插件」。将下面这一行复制到「包名或地址」。

```text
github:zengyi1001/KnowFlip
```

点击 **安装 → 立即启用**，从侧边栏打开 **KnowFlip**。首次打开会联网下载并校验排版组件。看到双栏与单栏对照页就可以开始了，无需手动克隆仓库或安装 Python。

KnowFlip 原名 ReadPetal。上面的地址跟随 `main` 分支，沿用插件标识 `dsh-readpetal` 和同一工作台的本地项目库。需要稳定版可下载 [ReadPetal v0.3.0](https://github.com/zengyi1001/KnowFlip/releases/tag/v0.3.0)，该版仅含论文功能。[其他安装方式、旧版迁移与故障排查 →](docs/install.md)

## 试读一篇论文

1. 拖入一份 PDF，或粘贴这个 [arXiv 示例链接](https://arxiv.org/pdf/2505.13975) 后点击「导入」。
2. 选择字号、行距，保留「附上原文对照」。点开预览中的图表，检查图注、公式和跨栏顺序。
3. 下载阅读版发到自己的手机。以后还想改设置，先在工作台点击「保存项目」。

**看清一条公式**　[放大双栏样稿](src/paperflow/static/preview-before.jpg) · [放大手机单栏版](src/paperflow/static/preview-after.jpg)

图中的原创样稿讲解插件如何安全停止。对比两页图 1 下方的请求计数公式，可以看到下标和正文间距的变化。右图是引擎实际输出的第一页。[复现这组对照](CONTRIBUTING.md#复现排版示例)

## 想读懂这一章，或记住一个知识点

在「学习工具」里按需选择，各项可以单独开启。

| 想做什么 | 打开哪一项 | 在哪里看 |
| --- | --- | --- |
| 先了解作者的观点和理由 | 全文与章节导读 | 原摘要前、各章标题下的中文导读，可展开原文依据 |
| 理解术语在文中的含义 | 生词标注 | 段落下的中文释义，支持自定义术语表 |
| 检查自己是否真正理解 | 知识闪卡 | 中文问答和出处，可翻面复习、下载 PDF 或导出到 Anki |

<details>
<summary><strong>试一张知识卡</strong>　插件停止接收请求后，为什么还不能立即关闭文件？</summary>

正在执行的任务可能仍在使用它。例如预览已经生成，另一项任务还在读取同一个文件来建立文本索引。等所有任务释放文件后再关闭，才能避免中断读取。

依据为[双栏样稿第 4.2.2 节](src/paperflow/static/preview-before.jpg)。这张卡片为说明用例，实际生成的卡片会附上原句和页码。

</details>

本地词典无需模型。生成中文导读、语境释义和知识问答需开启「使用 DSH 默认模型」。**导读和闪卡会把解析出的文字发给你配置的模型提供方，可能覆盖全文并产生费用。** [查看发送范围与关闭方法](docs/privacy.md)

## 把论文讲给自己听

打开「学习工具 → 论文解读播客」并确认，选择对谈风格，从顶部导入一篇论文。阅读版就绪后自动编稿和配音。未配置音频模型时只生成中文对谈稿。两位主播会讨论研究问题、方法、实验结果和适用限制。点「对话与出处」查看对应段落，保留原文附录时可以直接跳到原页。生成后记得保存项目，阅读版和音频会保存在一起。

## 从一段访谈开始

![音视频工作台中的分享链接和中文双人播客设置](docs/media-workbench.jpg)

在「音视频处理」里粘贴 [Changelog Interviews 第 622 期](https://changelog.com/podcast/622)，可导出原始文字稿 TXT，也可以下载适合手机的 PDF。点击时间标记可以回到原来的段落。其他平台能否导入，取决于公开字幕、站点访问限制和本机组件。

**先看稿，再决定要不要听。** 把中文或英文长节目整理成 5 到 15 分钟的中文对谈。查看每句话的出处，修改台词，导出 TXT 或保存到项目。确认 DSH 编稿后，论文正文或节目文字稿可能全文发给模型提供方并消耗额度。

在右上角打开 **设置 → 音频模型**，填写 Base URL、Model ID 和 Token。可接入支持 MP3 的 OpenAI 兼容语音接口，也可单独部署本机 SoulX 双人配音服务。论文和音视频共用设置。确认配音后，台词会发送到所选服务，可能产生费用。[配置与失败恢复](docs/media.md)

## 导入前须知

- 每份文件最多 25 MiB、150 页。带可选中文字的 PDF 效果通常更好。扫描件、密集数学推导和复杂表格请保留原页对照。
- 当前入口是 DSH 桌面插件，暂不支持微信会话收发。手机阅读使用导出的 PDF。
- 生成失败、导读不完整或找不到上次的文件？查看[使用指南](docs/guide.md)和[常见问题](docs/faq.md)。

## 交流与反馈

如果你对 KnowFlip 有任何想法或建议，欢迎用微信扫码联系我。

<p align="center">
  <img src="docs/wechat.jpg" width="288" alt="KnowFlip 作者的个人微信名片，扫码添加好友">
</p>

遇到排版问题，欢迎[提交 Issue](https://github.com/zengyi1001/KnowFlip/issues/new)，注明原文和阅读版的页码。请勿上传私人论文。想一起改进 KnowFlip？参阅[贡献指南](CONTRIBUTING.md)，欢迎提交 [Pull Request](https://github.com/zengyi1001/KnowFlip/pulls)。

## 开源许可

KnowFlip 的自有代码按 [GNU Affero General Public License v3.0 only](LICENSE)（`AGPL-3.0-only`）授权，按现状提供，不附带担保。字体、词典及依赖遵循各自许可。

[版本说明](CHANGELOG.md) · [架构与验证](docs/architecture.md) · [参与开发](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [第三方组件](NOTICE.md)
