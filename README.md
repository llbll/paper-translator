<div align="center">

# 📖 Paper Translator

**arXiv / LaTeX 源码级论文翻译 · PDF 保留排版翻译 · 数据不出本机**

本地运行的学术论文翻译工具，对标 [幻觉翻译 (hjfy.top)](https://hjfy.top) 的开源实现。
支持任意 OpenAI 兼容服务商与中转平台（智谱 GLM / DeepSeek / Kimi / OpenAI / aihub 等）。

License: Apache License 2.0

</div>

---

## ✨ 特性一览

| | 🧪 LaTeX 源码路线 | 📄 PDF 排版路线 |
|---|---|---|
| **输入** | arXiv 链接 / ID、`.zip`/`.tex` 源码包 | `.pdf` 文件 |
| **原理** | 源码逐段翻译后重新编译 | 版面分析 + 原位替换 |
| **输出** | 排版一致的中文 PDF + 原文 PDF | 单语译文 PDF + 双语对照 PDF |
| **引擎** | 自研流水线 + Tectonic 编译 | [BabelDOC](https://github.com/funstory-ai/BabelDOC) |

**核心能力**

- 🔒 **公式/引用零破坏**——LaTeX 解析器将数学环境、`\cite/\ref/\label`、图表全部替换为占位符后再翻译，带回填校验；解析器带逐字节重建测试
- 🛠️ **编译自动修复链**——宏包选项冲突（Option Clash）、pdflatex 时代的老式字体包、`microtype` 冲突、缺字体宏包（如 `bbm`）等 arXiv 论文常见编译坑全自动处理
- 🖥️ **三模式对照预览**——原文 / 译文 / 中英文左右分屏；PDF.js 无边框渲染；**内容感知页对齐**（中英页数不一一对应也能精准对齐，基于每页文本 token 的单调最优映射）+ 同步滚动 + 缩放
- 🔌 **三协议适配**——OpenAI 兼容（chat/completions）、OpenAI Responses、Anthropic 兼容（/v1/messages），模型列表自动获取
- 📦 **工程化**——任务队列与实时进度、译文按内容 hash 缓存（重跑零消耗）、编译失败兜底（交付翻译后源码 zip）、多文件项目 `\input` 引用保持有效

## 🏗️ 架构

```mermaid
flowchart TB
    subgraph 输入
        A1[arXiv 链接/ID]
        A2[LaTeX zip/tex]
        A3[PDF 文件]
    end
    subgraph LaTeX 源码路线
        B1[下载/解包源码] --> B2[tex_parser 占位符保护] --> B3[LLM 逐段翻译] --> B4[回填 + ctex 注入] --> B5[Tectonic 编译]
    end
    subgraph PDF 排版路线
        C1[BabelDOC 独立工作进程] --> C2[版面分析 → 翻译 → 排版]
    end
    A1 & A2 --> B1
    A3 --> C1
    B5 --> D1[译文 PDF + 原文 PDF]
    C2 --> D2[单语 PDF + 双语 PDF]
    D1 & D2 --> E[对照预览页 /view.html]
```

## 🚀 快速开始

```bash
# 1. 安装依赖（Python 3.10+）
pip install -r requirements.txt

# 2. 下载 LaTeX 编译器 Tectonic（约 30MB，一次性）
python scripts/setup_tectonic.py

# 3. 启动网页版
python server.py
# 打开 http://127.0.0.1:8900
```

首次启动进入 **设置页**：选择接口协议、填入 Base URL 与 API Key、点「⟳ 获取模型列表」选择模型 → 「测试连接」→ 保存。之后在翻译页粘贴 arXiv 链接即可。

> 免费起步推荐智谱 GLM（`glm-4-flash` 免费额度）；已有 aihub 等中转平台 key 的直接选「自定义」填入地址即可。

## 🖥️ 使用

### 网页版

- **翻译页**：粘贴 arXiv 链接，或拖入 `.pdf` / `.zip` / `.tex` 文件
- **任务页**：实时进度、日志、产物下载；任务完成后自动跳转对照预览页
- **预览页**：`/view.html?task=<id>`——顶部三按钮切换 **原文 / 译文 / 中英文**；中英文为左右分屏，支持同步滚动（⟳）、一键对齐（⇇，以译文为准）、缩放（−/＋/适宽）

### 命令行

```bash
python cli.py test                      # 测试 API 连通性
python cli.py arxiv 2410.04924          # arXiv → 译文 PDF + 原文 PDF + 对照预览
python cli.py file paper.pdf            # PDF → 单语 + 双语 PDF
python cli.py file source.zip --mock    # mock 模式自检流水线（不消耗 token）
```

## 🪟 Windows 一键软件（免 Python）

**直接下载**：[Releases 页](https://github.com/llbll/paper-translator/releases) → `PaperTranslator-win64.zip`（约 313MB），解压双击 `PaperTranslator.exe` 即可。

不想装 Python？用 PyInstaller 打包成独立软件（Tectonic 编译器、PDF.js、全部依赖内置）：

```bash
python scripts/build_windows.py         # 输出 dist/PaperTranslator-win64.zip
```

- 解压后双击 **`PaperTranslator.exe`**：托盘常驻 + 自动打开浏览器，数据保存在 `%LOCALAPPDATA%\PaperTranslator`
- 打包模式同样支持 `PAPER_API_KEY` 等环境变量，托盘菜单可退出
- 首次运行可能触发 Windows Defender 提示（未签名 exe），选择「仍要运行」即可

## 🧩 浏览器插件（arXiv 一键翻译）

`extension/` 目录附带 Chrome/Edge 扩展：在 arXiv 论文页（摘要页 / PDF 页）右下角注入「🌐 中文全文翻译」按钮，一键提交到本地服务并自动打开对照预览页；工具栏弹窗支持任意链接快速提交。

安装：扩展管理页（`chrome://extensions`）→ 开发者模式 → 「加载已解压的扩展程序」→ 选择 `extension` 文件夹。详见 [`extension/安装说明.md`](extension/安装说明.md)。

> 插件是本地服务的快捷入口，翻译仍由本地 Paper Translator 完成。

## ⚙️ 配置

配置持久化在 `config.json`（网页设置页写入），**该文件已列入 `.gitignore`，不会被提交**。
所有键均可被环境变量覆盖（云部署用）：

| 键 | 环境变量 | 说明 |
|---|---|---|
| `base_url` | `PAPER_BASE_URL` | API 地址（含 `/v1` 等前缀） |
| `api_key` | `PAPER_API_KEY` | 密钥（接口返回时脱敏） |
| `model` | `PAPER_MODEL` | 模型名 |
| `protocol` | `PAPER_PROTOCOL` | `openai` / `openai_responses` / `anthropic` |
| `concurrency` | — | LLM 并发请求数（默认 6） |
| `output_dir` | — | 产物输出目录 |

数据目录（译文缓存、任务历史、产物）默认在项目根目录，容器部署时设 `PAPER_DATA_DIR` 指向持久化挂载（如魔搭 `/mnt/workspace/data`）。

## ☁️ 免费部署

工具需要 Python 后端 + BabelDOC 版面模型 + Tectonic 编译，纯静态托管无法运行。仓库自带 `Dockerfile`（监听 7860，数据持久化到 `PAPER_DATA_DIR`，中文字体与模型镜像已内置）。

| 平台 | 规格 | 说明 |
|---|---|---|
| **[魔搭创空间](https://modelscope.cn)**（国内推荐） | 免费 2核/16G，`/mnt/workspace` 持久化 | 新建创空间 → Docker → 关联 GitHub 仓库；变量里配 `PAPER_API_KEY` |
| **[Hugging Face Spaces](https://huggingface.co/spaces)** | 免费 2核/16G，无持久磁盘 | Docker 导入；Secrets 配 `PAPER_API_KEY`；闲置 48h 休眠 |
| **本地 Docker** | — | `docker build -t paper-translator . && docker run -p 7860:7860 -e PAPER_API_KEY=sk-xxx paper-translator` |

## 🔬 工作原理

### LaTeX 路线：为什么公式不会坏

解析器（`app/core/tex_parser.py`）以状态机扫描 `.tex`，把**不该翻译的东西**全部替换为 `⟦N⟧` 占位符：

```
原文：  We achieve $F_1 = 91.2$ and cite \cite{vaswani2017}.
        ↓ 解析
翻译块： We achieve ⟦0⟧ and cite ⟦1⟧.
占位符： ⟦0⟧ → $F_1 = 91.2$   ⟦1⟧ → \cite{vaswani2017}
        ↓ LLM 只翻译纯文本
译文：  我们取得了 ⟦0⟧ 并引用了 ⟦1⟧.
        ↓ 回填
结果：  我们取得了 $F_1 = 91.2$ 并引用了 \cite{vaswani2017}.
```

被保护的内容：数学环境（`$...$`、`equation/align/...`）、引用家族（`\cite/\ref/\label/\href/...`）、图表（`\includegraphics`、figure/table 环境骨架）、注释、verbatim；`\section/\caption/\textbf` 等命令的**参数**参与翻译。译文回填后校验占位符完整性，丢失则重试、仍失败则该段保留原文。

编译阶段自动处理 arXiv 论文常见问题：Option Clash（收集冲突选项前置 `PassOptionsToPackage` 重试）、`times` 等老式字体包（替换为 Liberation/Times New Roman）、`microtype` 冲突（禁用）、缺字体宏包（注入降级定义）、注释掉的 `\documentclass` 变体。

### 中英页对齐：页数不一致也能对

对译文与原文的每一页分别提取文本 token（保留的引用编号、方法名、数字等），以**单调不减约束的动态规划**求全局最优页映射——译文第 12 页会正确映射到原文第 10 页（而不是死板的页码对页码），一键对齐与连续同步滚动都基于这张映射表。

### PDF 路线：独立工作进程

BabelDOC 的字体内嵌/清理步骤在 Windows 服务进程内会死锁（上游缺陷），因此以独立子进程运行 `scripts/babeldoc_worker.py`（stdout 输出 JSON 进度事件，父进程施加总超时），并跳过大 CJK 字体的纯 Python 子集化（产物大几 MB，换回分钟级等待）。

## 🧪 测试

```bash
python -I scripts/test_tex_parser.py        # 解析器正确性 + 逐字节重建校验
python -I scripts/test_tex_parser_edge.py   # 15 个边界用例（natbib/嵌套/verbatim/表格...）
python -I scripts/smoke_test.py             # mock 全流水线（不消耗 token）
```

## ❓ FAQ

- **扫描版 PDF？** 无文本层，无法翻译（BabelDOC 会检测并报错）
- **个别论文编译失败？** 会回退提供翻译后源码 zip；极少数冷门宏包 Tectonic 不支持，错误摘要会显示在任务日志里
- **token 消耗？** 译文按内容 hash 缓存（`PAPER_DATA_DIR/.cache/`），重跑与中断续跑不重复计费
- **编译首次很慢？** Tectonic 首次联网下载宏包（`XDG_CACHE_HOME` 可持久化），之后秒级
- **PDF 产物偏大？** 跳过了 fontTools 子集化（大 CJK 字体下需数分钟），产物多几 MB

## 🙏 致谢

- [BabelDOC](https://github.com/funstory-ai/BabelDOC)（funstory-ai）——PDF 排版路线引擎
- [Tectonic](https://github.com/tectonic-typesetting/tectonic)——自包含 LaTeX 编译器
- [PDF.js](https://github.com/mozilla/pdf.js)——网页 PDF 渲染
- [幻觉翻译 hjfy.top](https://hjfy.top)——产品设计参考
