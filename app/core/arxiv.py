"""arXiv 源码获取：链接/ID → 下载 e-print → 解包。

支持输入：
- https://arxiv.org/abs/2410.12345 / 2410.12345v2 / arXiv:2401.01409
- 本地 zip / tar.gz 源码包
- 单个 .tex 文件
"""
from __future__ import annotations

import re
import shutil
import tarfile
import tempfile
import zipfile
from pathlib import Path

import httpx

ARXIV_ID_RE = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")


def normalize_arxiv_id(source: str) -> str:
    """从链接或字符串中提取规范 arXiv ID（含版本号如有）。"""
    source = source.strip()
    m = ARXIV_ID_RE.search(source)
    if not m:
        raise ValueError(f"无法从输入中识别 arXiv ID: {source!r}")
    return m.group(1) + (m.group(2) or "")


def download_arxiv_source(arxiv_id: str, dest_dir: Path) -> Path:
    """下载 arXiv e-print（tar.gz 或 zip 或单文件）到 dest_dir，返回下载文件路径。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    url = f"https://arxiv.org/e-print/{arxiv_id}"
    out = dest_dir / f"{arxiv_id}.src"
    with httpx.Client(follow_redirects=True, timeout=180, headers={"User-Agent": "paper-translator/0.1"}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        out.write_bytes(resp.content)
    return out


def extract_archive(archive: Path, dest_dir: Path) -> Path:
    """解包 e-print 到 dest_dir，返回内容目录。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    data = archive.read_bytes()

    # gzip tar / tar
    try:
        if archive.suffix == ".tar" or (archive.suffix == ".src" and data[:2] == b"\x1f\x8b"):
            with tarfile.open(archive) as tf:
                tf.extractall(dest_dir)
            return dest_dir
    except tarfile.TarError:
        pass

    # zip
    try:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                # 修复 Windows 下非 UTF-8 文件名乱码
                name = info.filename
                try:
                    name.encode("cp437")
                    fixed = name.encode("cp437").decode("gbk")
                    if fixed != name:
                        info.filename = fixed
                except UnicodeError:
                    pass
                zf.extract(info, dest_dir)
            return dest_dir
    except zipfile.BadZipFile:
        pass

    # 裸 .tex 单文件
    if archive.suffix in (".tex", ".ltx"):
        target = dest_dir / archive.name
        shutil.copy2(archive, target)
        return dest_dir

    raise ValueError(f"无法识别的源码包格式: {archive}")


def find_main_tex(src_dir: Path) -> Path:
    """定位主 .tex 文件：优先含 \\documentclass 的文件。"""
    candidates = sorted(p for p in src_dir.rglob("*.tex") if not p.name.startswith("."))
    if not candidates:
        raise FileNotFoundError("源码包中没有找到 .tex 文件")

    with_docclass = []
    for p in candidates:
        try:
            head = p.read_text(encoding="utf-8", errors="ignore")[:20000]
        except OSError:
            continue
        if re.search(r"\\documentclass(\[.*?\])?\{", head, re.S):
            with_docclass.append(p)

    pool = with_docclass or candidates
    # 文件名 main/paper 命中加分；单文件直接返回
    pool.sort(key=lambda p: (p.name.lower() not in ("main.tex", "paper.tex", "article.tex"),))
    return pool[0]


def fetch_arxiv_project(source: str, work_root: Path) -> tuple[Path, Path, str]:
    """一站式：source（arXiv 链接/ID/本地包/单个 tex）→ 工作目录。

    返回 (src_dir, main_tex_path, arxiv_id)，arxiv_id 本地文件时为空串。
    """
    work_root.mkdir(parents=True, exist_ok=True)
    s = source.strip()

    p = Path(s) if (":" not in s[:10] or Path(s).exists()) else None
    if p and p.exists():
        if p.suffix == ".tex":
            src_dir = work_root / "src"
            src_dir.mkdir(exist_ok=True)
            shutil.copy2(p, src_dir / p.name)
            return src_dir, src_dir / p.name, ""
        if p.suffix in (".zip", ".tar", ".gz", ".tgz", ".src"):
            src_dir = work_root / "src"
            extract_archive(p, src_dir)
            return src_dir, find_main_tex(src_dir), ""
        raise ValueError(f"不支持的文件类型: {p.name}")

    arxiv_id = normalize_arxiv_id(s)
    dl_dir = work_root / "download"
    archive = download_arxiv_source(arxiv_id, dl_dir)
    src_dir = work_root / "src"
    extract_archive(archive, src_dir)
    return src_dir, find_main_tex(src_dir), arxiv_id


def get_paper_title(arxiv_id: str) -> str:
    """通过 arXiv API 取论文标题（失败返回 ID）。"""
    clean = re.match(r"\d{4}\.\d{4,5}", arxiv_id)
    if not clean:
        return arxiv_id
    try:
        with httpx.Client(timeout=30, headers={"User-Agent": "paper-translator/0.1"}) as client:
            resp = client.get(f"https://export.arxiv.org/api/query?id_list={clean.group(0)}")
            resp.raise_for_status()
        m = re.search(r"<title>(.*?)</title>", resp.text, re.S)
        titles = re.findall(r"<title>(.*?)</title>", resp.text, re.S)
        if len(titles) >= 2:
            title = re.sub(r"\s+", " ", titles[1]).strip()
            if title:
                return title
    except Exception:  # noqa: BLE001
        pass
    return arxiv_id
