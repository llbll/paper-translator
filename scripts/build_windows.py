"""一键构建 Windows 版：PyInstaller onedir 打包 → dist/PaperTranslator-win64.zip

用法：python scripts/build_windows.py
输出：dist/PaperTranslator/（解压/直接运行 PaperTranslator.exe）
"""
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
NAME = "PaperTranslator"


def main() -> None:
    if sys.platform != "win32":
        print("仅在 Windows 上构建")
        sys.exit(1)

    tectonic = ROOT / "vendor" / "bin" / "tectonic.exe"
    if not tectonic.exists():
        print("未找到 tectonic.exe，先执行 python scripts/setup_tectonic.py")
        sys.exit(1)

    sep = os.pathsep
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--name", NAME,
        "--noconsole",
        # 随包资源
        "--add-data", f"app/web{sep}app/web",
        "--add-data", f"vendor/bin/tectonic.exe{sep}vendor/bin",
        # 重依赖全量收集（含 DLL/数据/元数据）
        "--collect-all", "babeldoc",
        "--collect-all", "onnxruntime",
        "--collect-all", "pymupdf",
        "--collect-all", "uvicorn",
        "--collect-all", "tiktoken",
        "--collect-all", "pystray",
        "--collect-all", "PIL",
        # babeldoc 不需要 torch 系（推理走 onnxruntime），排除后包体小 2GB+
        "--exclude-module", "torch",
        "--exclude-module", "torchvision",
        "--exclude-module", "timm",
        "--exclude-module", "matplotlib",
        "--exclude-module", "PyQt5",
        "--exclude-module", "tkinter",
        "launcher.py",
    ]
    print("PyInstaller 打包中（5-15 分钟）…")
    subprocess.run(cmd, check=True, cwd=str(ROOT))

    out_dir = DIST / NAME
    if not (out_dir / f"{NAME}.exe").exists():
        print("构建产物异常：未找到 exe")
        sys.exit(1)

    zip_path = DIST / f"{NAME}-win64"
    shutil.make_archive(str(zip_path), "zip", out_dir)
    print(f"✓ 完成: {out_dir}")
    print(f"✓ 压缩包: {zip_path}.zip")


if __name__ == "__main__":
    main()
