**ReadPetal 0.3.0** 是首个独立开源版本。将论文 PDF 重排为适合手机阅读的单栏 PDF，在阅读版与对应的原页之间来回跳转。

## 在 DSH 桌面版安装

打开「插件 → 添加插件」，选择「安装第三方插件」，在「包名或地址」中粘贴下面这一行。

```text
github:zengyi1001/ReadPetal
```

点击「安装 → 立即启用」，从侧边栏打开 ReadPetal。首次打开需要联网下载并校验本地排版组件，无需手动安装 Python。需要固定在本版时，下载下方的 `dsh-readpetal-0.3.0.tgz`，在同一输入框中填入文件完整路径。

## 从一篇论文开始

- 拖入本地 PDF 或粘贴 arXiv 链接，调整字号和行距，放大图表、公式并对照原页。
- 选择中文全文与章节导读、生词标注或知识闪卡。支持自定义术语表、闪卡 PDF 和 Anki TSV。
- 保存到「我的项目」，随时打开或重新生成。

**排版在本机完成，模型默认关闭。** 启用模型导读或知识闪卡后，解析出的正文可能全文发送至 DSH 配置的模型提供方，并产生费用。

桌面验证环境为 Apple 芯片 Mac 和 DSH 0.3.0-rc.1。当前不支持微信会话收发。单篇上限为 25 MiB、150 页，复杂公式、扫描件和表格请保留原页对照。

[安装与迁移](https://github.com/zengyi1001/ReadPetal/blob/v0.3.0/docs/install.md) · [使用指南](https://github.com/zengyi1001/ReadPetal/blob/v0.3.0/docs/guide.md) · [隐私说明](https://github.com/zengyi1001/ReadPetal/blob/v0.3.0/docs/privacy.md)

下方的 `ReadPetal-0.3.0-source.zip` 包含本版完整源码，`SHA256SUMS` 包含插件包及该源码包的校验值。项目自有代码按 [AGPL-3.0-only](https://github.com/zengyi1001/ReadPetal/blob/v0.3.0/LICENSE) 授权。
