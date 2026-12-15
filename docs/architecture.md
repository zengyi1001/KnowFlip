# 阅读版如何生成

[返回首页](../README.md) · [本地构建与测试](../CONTRIBUTING.md) · [数据流与隐私](privacy.md)

## 从宿主到 PDF

1. [客户端](../integrations/dsh/client.js)提供 DSH 侧边栏入口。桌面[插件入口](../integrations/dsh/index.js)按需启动独立的本机进程，用 Unix 套接字连接工作台。首次启动由[引导程序](../integrations/dsh/bootstrap.py)校验运行时与依赖。
2. [解析器](../src/paperflow/parser.py)基于 PyMuPDF 获取页面文字、图像、坐标与字体信息。阅读顺序、段落边界和章节识别由本项目处理。部分复杂区域沿用原图，以保留精细字形。
3. [移动端排版](../src/paperflow/mobile.py)生成单栏 PDF，安排正文、图注和细节页。启用原文对照时保留原页，并写入文档内跳转链接。
4. [生成流程](../src/paperflow/application.py)和[输出检查](../src/paperflow/quality.py)回读生成文件，检查内容与页面。严重异常可能触发回退或阻止下载。自动检查无法判断所有阅读顺序和语义错误。

## 可选的学习步骤

[模型桥接](../integrations/dsh/model.js)通过 DSH 使用默认模型。[学习模块](../src/paperflow/model_study.py)组织分批输入，检查中文输出与引用，按可用结果生成导读和问答。原句匹配只能确认依据存在，还需读者核对观点是否被准确概括。没有模型时仍可排版并使用本地词典。

[项目管理](../src/paperflow/static/projects.js)使用工作台本地存储。引擎包名、部分缓存与存储标识沿用 `paperflow`，以便同一工作台继续读取已有项目。

## 如何复核质量

| 检查对象 | 可复现的检查 | 仍需人工确认 |
| --- | --- | --- |
| 正文和跨栏 | 合成双栏、跨页段落，使用 Poppler 独立提取输出文字 | 多栏脚注、特殊阅读方向 |
| 公式和图表 | 对照裁切范围、图像像素、表格数值和跳转位置 | 手机上字号、下标是否可辨 |
| 导读和知识卡 | 用模拟模型检查中文输出、来源匹配和失败处理 | 结论是否完整、限制是否遗漏 |
| 桌面插件 | 入口加载、请求转发、引擎启动与退出、包文件检查 | 不同芯片、宿主版本和网络环境 |

测试使用合成材料与模拟回复。自动测试通过数量不能换算成真实论文的保真率或模型准确率。

## 从节目到文字稿与中文播客

[链接识别](../src/paperflow/share.py)提取公开链接，[导入任务](../src/paperflow/import_jobs.py)在子进程内获取字幕或调用本机转写。时间标记随文字稿进入阅读版。[整期编排](../src/paperflow/episode.py)和[脚本复核](../src/paperflow/episode_editor.py)处理原文依据，[语气控制](../src/paperflow/direction.py)向[本机合成](../src/paperflow/soulx.py)提供表演提示。修改已生成的台词可以跳过编稿直接重配音。参见[运行条件](media.md)。
