"""安装 git hooks（提交前自动扫描密钥）。用法：python scripts/install_hooks.py"""
import shutil
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
src = ROOT / "scripts" / "pre-commit"
dst = ROOT / ".git" / "hooks" / "pre-commit"

if not (ROOT / ".git").exists():
    raise SystemExit("不是 git 仓库")

shutil.copy2(src, dst)
dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
print(f"✓ 已安装 pre-commit 钩子：{dst}")
print("  以后提交若包含 sk- 密钥或 config.json 会被自动拒绝")
