![ReadPetal · 让每一页都更好读。双栏原稿与手机单栏阅读版。](docs/readpetal.jpg)

<p align="center">
  <a href="#安装到-dsh"><strong>安装到 DSH</strong></a> ·
  <a href="#试读一篇论文">试读</a> ·
  <a href="docs/guide.md">使用指南</a> ·
  <a href="docs/privacy.md">隐私与模型</a> ·
  <a href="#交流与反馈">交流与反馈</a>
</p>

**ReadPetal 把论文 PDF 重新排成适合手机阅读的单栏 PDF。** 读完左栏不用再把页面拖回顶部。遇到一个看不清的下标，可以点开公式放大，或从页脚跳回原文，连同上下文一起核对。

在 Mac 上通过 DeepSeek Harness（DSH）导入、预览和下载，生成的 PDF 可以带到手机上读。**排版在本机完成，默认不调用模型。**

## 安装到 DSH

在 DSH 桌面版打开 **插件 → 添加插件**。如有提示，选「安装第三方插件」。将下面这一行复制到「包名或地址」。

```text
github:zengyi1001/ReadPetal
```

点击 **安装 → 立即启用**，从侧边栏打开 **ReadPetal**。首次打开会联网下载并校验排版组件。看到双栏与单栏对照页就可以开始了，无需手动克隆仓库或安装 Python。

已验证的桌面环境为 Apple 芯片 Mac 和 DSH 0.3.0-rc.1。也可以从[正式发布页](https://github.com/zengyi1001/ReadPetal/releases/latest)下载插件包。[其他安装方式、旧版迁移与故障排查 →](docs/install.md)

## 试读一篇论文

1. 拖入一份 PDF，或粘贴这个 [arXiv 示例链接](https://arxiv.org/pdf/2505.13975) 后点击「导入」。
2. 选择字号、行距，保留「附上原文对照」。点开预览中的图表，检查图注、公式和跨栏顺序。
3. 下载阅读版发到自己的手机。以后还想改设置，先在工作台点击「保存项目」。

![ReadPetal 工作台。左侧选择学习工具，右侧对照双栏样稿和实际转换出的手机第一页。](docs/workbench.jpg)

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

## 导入前须知

- 每份文件最多 25 MiB、150 页。带可选中文字的 PDF 效果通常更好。扫描件、密集数学推导和复杂表格请保留原页对照。
- 当前入口是 DSH 桌面插件，暂不支持微信会话收发。手机阅读使用导出的 PDF。
- 生成失败、导读不完整或找不到上次的文件？查看[使用指南](docs/guide.md)和[常见问题](docs/faq.md)。

## 交流与反馈

你平时怎么在手机上读论文？有哪些地方读起来还不顺手？欢迎加我的个人微信聊聊，添加时请备注 **ReadPetal**。

<p align="center">
  <img src="docs/wechat.png" width="196" height="196" alt="用微信扫一扫，添加 ReadPetal 作者为好友">
  <br>
  <sub>在手机上可先保存二维码，再用微信「扫一扫」从相册选择。</sub>
</p>

遇到排版问题，欢迎[提交 Issue](https://github.com/zengyi1001/ReadPetal/issues/new)，注明原文和阅读版的页码。请勿上传私人论文。想一起改进 ReadPetal？参阅[贡献指南](CONTRIBUTING.md)，欢迎提交 [Pull Request](https://github.com/zengyi1001/ReadPetal/pulls)。

## 开源许可

ReadPetal 的自有代码按 [GNU Affero General Public License v3.0 only](LICENSE)（`AGPL-3.0-only`）授权，按现状提供，不附带担保。字体、词典及依赖遵循各自许可。

[版本说明](CHANGELOG.md) · [架构与验证](docs/architecture.md) · [参与开发](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [第三方组件](NOTICE.md)
