"""LaTeX 解析核心：把 .tex 源码切分为「可翻译文本块」与「原样保留块」。

设计：
- 全文件扫描（含导言区，让 \\title 也能翻译）
- 数学环境/公式、注释、verbatim、\\cite/\\ref 等命令 → ⟦N⟧ 占位符（原文保存在 placeholders）
- \\section{...}、\\caption{...}、\\textbf{...} 等命令的参数参与翻译
- 段落（空行）、\\item、\\par、章节命令处切段
- 重建：按顺序拼接块，translate 块用译文替换

这样 LLM 只见到纯文本 + 占位符，公式/引用/图表引用绝不可能被破坏。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 命令清单

# 纯数学环境（整体占位，不翻译内部）
MATH_ENVS = {
    "equation", "align", "alignat", "gather", "multline",
    "eqnarray", "math", "displaymath", "split", "cases", "aligned",
    "gathered", "array", "smallmatrix", "matrix", "pmatrix", "bmatrix",
    "vmatrix", "Bmatrix", "Vmatrix", "subequations", "flalign", "dmath",
}

# 原样保留的环境
VERBATIM_ENVS = {
    "verbatim", "verbatim*", "lstlisting", "minted", "alltt",
    "filecontents", "filecontents*",
}

# 参数不翻译的命令（值 = 消费的 {} 组数量；None = 自动吞连续 [..]/{..} 组）
PROTECT_CMDS: dict[str, int | None] = {
    # 引用
    "cite": 1, "citep": 1, "citet": 1, "citealp": 1, "citealt": 1,
    "citeauthor": 1, "citeyear": 1, "citeyearpar": 1, "Citep": 1, "Citet": 1,
    "parencite": 1, "textcite": 1, "autocite": 1, "footcite": 1, "pzcite": 1,
    "nocite": 1, "bibitem": 1,
    # 交叉引用
    "ref": 1, "eqref": 1, "autoref": 1, "cref": 1, "Cref": 1, "pageref": 1,
    "label": 1, "vref": 1,
    # 链接与资源
    "url": 1, "email": 1, "doi": 1,
    "href": 2, "hyperref": None,
    "includegraphics": 1, "input": 1, "include": 1,
    "bibliography": 1, "bibliographystyle": 1,
    # 导言/格式定义
    "documentclass": 1, "usepackage": 1, "RequirePackage": 1,
    "graphicspath": 1, "usetikzlibrary": 1, "pgfplotsset": 1,
    "newcommand": None, "renewcommand": None, "providecommand": None,
    "DeclareMathOperator": None, "newenvironment": None, "renewenvironment": None,
    "setlength": 2, "addtolength": 2, "definecolor": 3,
    "vspace": 1, "hspace": 1,
    "rule": 2, "raisebox": 2, "phantom": 1, "hphantom": 1, "vphantom": 1,
    "scalebox": 2, "resizebox": 3, "rotatebox": 2, "adjustbox": 2,
    "tabularx": 2, "newcolumntype": 1, "setcounter": 2, "addtocounter": 2,
    "numberwithin": 2,
}

# 参数需要翻译的「结构」命令：\cmd{可翻译内容}
STRUCT_CMDS = {
    "title", "section", "subsection", "subsubsection", "paragraph",
    "subparagraph", "chapter", "part", "caption", "subcaption",
    "textbf", "textit", "emph", "texttt", "textrm", "textsf", "textsc",
    "textup", "textsl", "textnormal", "underline", "uline", "mbox",
    "textsuperscript", "textsubscript", "text", "textcolor",
    "footnote", "footnotetext",
}

# 作者信息保持原文（避免人名被翻译破坏）
KEEP_WHOLE_CMDS = {"author", "affiliation", "institute", "address", "date", "thanks"}

# 无参数、需在段落边界处理的结构命令
BREAK_CMDS = {"appendix", "maketitle", "tableofcontents", "listoffigures", "listoftables"}

CONTROL_RE = re.compile(r"\\([a-zA-Z]+)\*?|\\([^a-zA-Z])")
OPTARG_RE = re.compile(r"\s*\[[^\]]*\]")
COMMENT_RE = re.compile(r"%[^\n]*\n?")
BLANK_RE = re.compile(r"\n\s*\n")

PLACEHOLDER_FMT = "⟦{}⟧"
PLACEHOLDER_SCAN = re.compile("⟦(\\d+)⟧")


@dataclass
class Block:
    kind: str  # 'verbatim' | 'translate'
    text: str


@dataclass
class ParseResult:
    blocks: list[Block] = field(default_factory=list)
    placeholders: list[str] = field(default_factory=list)

    def placeholder(self, original: str) -> str:
        self.placeholders.append(original)
        return PLACEHOLDER_FMT.format(len(self.placeholders) - 1)


class _Scanner:
    def __init__(self, src: str) -> None:
        self.src = src
        self.i = 0
        self.n = len(src)
        self.res = ParseResult()
        self.buf: list[str] = []   # 当前 translate 块的碎片
        self.arg_depth = 0         # >0 表示在 STRUCT 命令参数内

    # ---------- 基础工具 ----------
    def eof(self) -> bool:
        return self.i >= self.n

    def emit_ph(self, text: str) -> None:
        """占位符进当前缓冲（不切段）。"""
        self.buf.append(self.res.placeholder(text))

    def flush(self) -> None:
        text = "".join(self.buf)
        self.buf = []
        if not text:
            return
        stripped = text.strip()
        # 纯空白 / 纯占位符 / 无字母内容 → 无需 LLM，占位符直接还原为原文
        residue = PLACEHOLDER_SCAN.sub("", stripped)
        if not residue.strip() or not re.search(r"[A-Za-z\u4e00-\u9fff]", residue):
            self.res.blocks.append(Block("verbatim", restore(text, self.res.placeholders)))
        else:
            self.res.blocks.append(Block("translate", text))

    def emit_verbatim_block(self, text: str) -> None:
        """整段原样（切段）。"""
        self.flush()
        self.res.blocks.append(Block("verbatim", text))

    # ---------- 消费各类结构 ----------
    def consume_group(self) -> str | None:
        """从当前位置消费一个 {...}（含嵌套），返回原文；不是 { 则返回 None。"""
        if self.eof() or self.src[self.i] != "{":
            return None
        depth = 0
        start = self.i
        while not self.eof():
            c = self.src[self.i]
            if c == "\\" and self.i + 1 < self.n:
                self.i += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    self.i += 1
                    return self.src[start : self.i]
            self.i += 1
        return self.src[start:]  # 未闭合：吞到结尾

    def consume_opt(self) -> str:
        m = OPTARG_RE.match(self.src, self.i)
        if m:
            self.i = m.end()
            return m.group(0)
        return ""

    def consume_groups_auto(self) -> str:
        """消费命令后的连续 [..] / {..} 组（用于 newcommand 等变参命令）。"""
        start = self.i
        for _ in range(6):
            j = self.i
            while j < self.n and self.src[j] in " \t\n":
                j += 1
            if j < self.n and self.src[j] in "[{":
                self.i = j
                if self.src[j] == "[":
                    self.consume_opt()
                else:
                    self.consume_group()
            else:
                break
        return self.src[start : self.i]

    def consume_protect_cmd(self, cmd_start: int, name: str) -> None:
        """参数整体占位的命令：占位符必须包含命令本身。

        消费模式（natbib 兼容）：可选参数最多 2 个 → 必选 {} 组（arity 个）→
        每组之间再吞可选参数（最多 1 个）。例如 \\citep[see][p.~3]{key}。
        """
        arity = PROTECT_CMDS.get(name)
        if arity is None:
            self.consume_groups_auto()
        else:
            self.consume_opt()
            self.consume_opt()
            for k in range(arity):
                if self.consume_group() is None:
                    break
                if k < arity - 1:
                    self.consume_opt()
        self.emit_ph(self.src[cmd_start : self.i])

    def consume_keep_whole(self, cmd_start: int) -> None:
        """author 等整体保留的命令。"""
        self.consume_opt()
        self.consume_group()
        self.emit_ph(self.src[cmd_start : self.i])

    def consume_math_env(self, cmd_start: int, env: str) -> None:
        m = re.compile(r"\\end\s*\{" + re.escape(env) + r"\*?\}").search(self.src, self.i)
        stop = m.end() if m else self.n
        self.emit_ph(self.src[cmd_start:stop])
        self.i = stop

    # ---------- 命令分发 ----------
    def handle_command(self) -> None:
        src = self.src
        cmd_start = self.i
        m = CONTROL_RE.match(src, self.i)
        if not m:
            self.buf.append("\\")
            self.i += 1
            return
        name = m.group(1)
        single = m.group(2)

        if single is not None:
            if single == "\\":  # \\ 换行（可带 \\[2mm] 间距参数）
                end = self.i + 2
                om = OPTARG_RE.match(src, end)
                if om:
                    end = om.end()
                self.emit_ph(src[cmd_start:end])
                self.i = end
                return
            if single in ("[", "("):  # \[...\] 与 \(...\)
                closer = "\\]" if single == "[" else "\\)"
                end = src.find(closer, self.i + 2)
                end = self.n if end == -1 else end + len(closer)
                self.emit_ph(src[cmd_start:end])
                self.i = end
                return
            # 转义字符 \% \{ \& 等
            self.emit_ph(src[cmd_start : self.i + 2])
            self.i += 2
            return

        end_of_name = m.end()

        if name == "begin":
            bm = re.compile(r"\s*\{([^}]*)\}(\s*\[[^\]]*\])?").match(src, end_of_name)
            if bm:
                env = bm.group(1).strip()
                if env in VERBATIM_ENVS:
                    em = re.compile(r"\\end\s*\{" + re.escape(env) + r"\}").search(src, bm.end())
                    stop = em.end() if em else self.n
                    self.emit_verbatim_block(src[cmd_start:stop])
                    self.i = stop
                    return
                if env in MATH_ENVS:
                    self.i = end_of_name
                    self.consume_math_env(cmd_start, env)
                    return
                # 其他环境（figure/table/center/tabular/abstract...）内容照常扫描
                self.emit_ph(src[cmd_start : bm.end()])
                self.i = bm.end()
                return
            self.i = end_of_name
            self.emit_ph(src[cmd_start:self.i])
            return

        if name == "end":
            em = re.compile(r"\s*\{([^}]*)\}").match(src, end_of_name)
            if em:
                self.emit_ph(src[cmd_start : em.end()])
                self.i = em.end()
                return
            self.i = end_of_name
            self.emit_ph(src[cmd_start:self.i])
            return

        if name == "par":
            self.i = end_of_name
            if self.arg_depth == 0:
                self.flush()
            self.emit_ph(src[cmd_start:end_of_name])
            return

        if name == "item":
            self.i = end_of_name
            if self.arg_depth == 0:
                self.flush()
            opt = self.consume_opt()
            self.emit_ph(src[cmd_start : self.i])
            return

        if name in BREAK_CMDS:
            self.i = end_of_name
            if self.arg_depth == 0:
                self.flush()
            self.emit_ph(src[cmd_start:self.i])
            return

        if name in KEEP_WHOLE_CMDS:
            self.i = end_of_name
            self.consume_keep_whole(cmd_start)
            return

        if name in PROTECT_CMDS:
            self.i = end_of_name
            self.consume_protect_cmd(cmd_start, name)
            return

        if name in STRUCT_CMDS:
            self.i = end_of_name
            if self.arg_depth == 0:
                self.flush()
            opt = self.consume_opt()
            if opt:
                self.emit_ph(opt)
            if self._open_arg_group():
                # \section{ 整体占位，LLM 只见参数文本
                self.emit_ph(src[cmd_start : end_of_name] + "{")
                self.arg_depth += 1
            else:
                # 没有参数（异常用法）：命令本身占位
                self.emit_ph(src[cmd_start:end_of_name])
            return

        # 未知命令：只占位命令本身（+星号），可选参数一并吞掉；花括号参数留在文本中
        self.i = end_of_name
        self.consume_opt()
        self.emit_ph(src[cmd_start:self.i])

    def _open_arg_group(self) -> bool:
        """跳过空白后若遇 { 则消费之，返回 True。"""
        j = self.i
        while j < self.n and self.src[j] in " \t\n":
            j += 1
        if j < self.n and self.src[j] == "{":
            self.i = j + 1  # 跳过 '{'
            return True
        return False

    # ---------- 主循环 ----------
    def run(self) -> ParseResult:
        src = self.src
        while not self.eof():
            c = src[self.i]

            if self.arg_depth > 0 and c == "}":
                # STRUCT 参数结束：最外层闭括号占位，防 LLM 破坏
                self.arg_depth -= 1
                self.i += 1
                if self.arg_depth == 0:
                    self.emit_ph("}")
                    self.flush()
                else:
                    self.buf.append("}")
                continue

            if self.arg_depth > 0 and c == "{":
                self.buf.append("{")
                self.arg_depth += 1
                self.i += 1
                continue

            if c == "%":
                m = COMMENT_RE.match(src, self.i)
                self.emit_ph(m.group(0))
                self.i = m.end()
                continue

            if c == "$":
                if src.startswith("$$", self.i):
                    end = src.find("$$", self.i + 2)
                    end = self.n if end == -1 else end + 2
                else:
                    end = self.i + 1
                    while end < self.n:
                        if src[end] == "\\":
                            end += 2
                            continue
                        if src[end] == "$":
                            end += 1
                            break
                        end += 1
                self.emit_ph(src[self.i : end])
                self.i = end
                continue

            if c == "\\":
                self.handle_command()
                continue

            # 段落切分：空行
            if c == "\n" and BLANK_RE.match(src, self.i):
                self.buf.append("\n")
                if self.arg_depth == 0:
                    self.flush()
                self.i += 1
                continue

            self.buf.append(c)
            self.i += 1

        self.flush()
        return self.res


def parse_tex(source: str) -> ParseResult:
    """解析 .tex 源码 → blocks + placeholders。"""
    return _Scanner(source).run()


# ---------------------------------------------------------------- 回填与校验

def extract_placeholders(text: str) -> set[int]:
    return {int(m) for m in PLACEHOLDER_SCAN.findall(text)}


# 以「\命令」结尾的占位符原文（如 \name、\method）——翻译后若紧跟 CJK 字符，
# XeTeX 会把中文字符吞进宏名（ctex 把 CJK 的 catcode 设为字母），导致 Undefined control sequence
_CMD_TAIL_RE = re.compile(r"\\[a-zA-Z]+\*?$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")


def restore(text: str, placeholders: list[str]) -> str:
    """占位符回填。占位符原文以 \\命令 结尾且译文里紧跟 CJK 字符时，补 {} 隔开宏名。

    例：译文 "\\name的整体流程" + ⟦N⟧→"\\name"  →  "\\name{}的整体流程"
    （原文里 \\name 后面是空格/标点，不存在这个问题；是翻译引入的拼接边界）
    """
    def _sub(m: re.Match) -> str:
        original = placeholders[int(m.group(1))]
        if _CMD_TAIL_RE.search(original):
            following = text[m.end(): m.end() + 1]
            if following and _CJK_RE.match(following):
                return original + "{}"
        return original

    return PLACEHOLDER_SCAN.sub(_sub, text)


def validate_translation(translated: str, expected: set[int]) -> bool:
    """校验译文占位符完整性（允许模型轻微改写括号形态的模糊恢复）。"""
    found = extract_placeholders(translated)
    if found == expected:
        return True
    if not expected:
        return not extract_placeholders(translated)  # 不允许凭空新增
    # 模糊恢复：⟦12⟧ 被写成 [12] / (12) / 【12】 等
    fuzzy = re.findall(r"[\[\(〈⟦【｛]\s*(\d{1,3})\s*[\]\)〉⟧】｝]", translated)
    nums = {int(x) for x in fuzzy}
    return nums == expected


def normalize_placeholders(translated: str, expected: set[int]) -> str:
    """把模糊形态的占位符统一回 ⟦N⟧。"""
    def _sub(m: re.Match) -> str:
        num = int(m.group(1))
        return PLACEHOLDER_FMT.format(num) if num in expected else m.group(0)

    return re.sub(r"[\[\(〈⟦【｛]\s*(\d{1,3})\s*[\]\)〉⟧】｝]", _sub, translated)
