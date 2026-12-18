# 可选的本机双人配音服务

这个进程只在本机回环地址提供配音，使用 SoulX-Podcast-1.7B 和 G 版节奏。DSH 安装包不包含此服务，也不会下载或启动它。服务按需加载模型，完成后释放推理进程。已有其他语音服务时可直接用[工作台配置](../../docs/media.md)。

## 在 Apple 芯片 Mac 上运行

在仓库根目录使用 Python 3.12。新装需要约 5.9 GB 模型及其他依赖，请预留至少 12 GB 空间。准备工具按清单访问 PyPI、GitHub、Hugging Face 和 ModelScope。只处理有授权的材料。上游示例声音供本机评估，发布音频前需自行确认权利。

~~~sh
export PYTHONPATH="$PWD/src"
python3.12 -m services.soulx.audio_setup
python3.12 -m services.soulx.configure --connect
python3.12 -m services.soulx.server
~~~

如果已有旧版完整的本机语音环境，可跳过下载，将配置命令换成下面这条。它复用旧环境路径，请保留对应的模型、虚拟环境和解释器。

~~~sh
python3.12 -m services.soulx.configure --manifest "$HOME/.local/share/knowflip/media-v1.json" --connect
~~~

配置工具在 `~/.local/share/knowflip-soulx` 写入运行目录清单和随机 Token。`--connect` 只在工作台没有配置时登记服务。刷新工作台后生效。手工配置时选择「KnowFlip 双人对谈」，Base URL 填 `http://127.0.0.1:17863/v1`，Model ID 填 `SoulX-Podcast-1.7B`，密钥取自服务目录的 `token` 文件。不要将密钥粘贴到工单或提交到版本库。

前台运行时按 Ctrl+C 退出。启动脚本不注册后台任务。服务可独立于 DSH 运行，关闭 DSH 不会关闭它。端口冲突可为 configure 和 server 同时指定 `--port`。服务只允许单个合成任务，未授权请求返回 401，并发请求返回 409。

## 接口与缓存

`POST /v1/audio/dialogue` 使用 Bearer 认证，接收 JSON 字段 `model`、`speed`（slow、normal、fast）、`full`、`chapters`（零起始位置）、`sections`（语气）及 `turns`。每句包含 `speaker`（女或男）、`text`，可选 `cue` 和 `cue_after`。使用普通话参考音，每组最多八句共享上下文。SenseVoice 做读音检查，有差异时复录或标记。服务不需要原文、标题、来源编号、项目路径或 DSH 授权。

响应是换行分隔的 JSON。中间行的 `progress` 表示进度，最后一行包含 Base64 编码的 `mp3`、秒数 `duration` 和与台词等长的 `timing` 数组（每项至少有 `start`），失败时包含 `error`。合成语音声明由服务追加。进度和片段暂存在服务目录的 `cache` 子目录，正常完成时清除，异常遗留的断点在 24 小时后于下次启动或请求时清理。
