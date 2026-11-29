"""下载 Tectonic 编译器到 vendor/bin/。

按当前平台从 GitHub Releases 获取（Windows exe / Linux musl 静态二进制）。
国内网络不畅时自动尝试镜像前缀。
"""
import platform
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
VENDOR_BIN = ROOT / "vendor" / "bin"
IS_WINDOWS = platform.system() == "Windows"
EXE = VENDOR_BIN / ("tectonic.exe" if IS_WINDOWS else "tectonic")

# 依次尝试的下载前缀（直接访问 GitHub 优先，失败则走镜像）
MIRRORS = [
    "https://github.com",
    "https://ghproxy.net/https://github.com",
    "https://gh-proxy.com/https://github.com",
]

API_LATEST = "https://api.github.com/repos/tectonic-typesetting/tectonic/releases/latest"


def platform_asset_name() -> str:
    if IS_WINDOWS:
        return "x86_64-pc-windows-msvc.zip"
    machine = platform.machine().lower()
    arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
    return f"{arch}-unknown-linux-musl.tar.gz"


def fetch(url: str, dest: Path, mirrors: list[str]) -> Path:
    import httpx

    last_err = None
    for mirror in mirrors:
        try:
            real_url = f"{mirror}/{url}" if mirror != mirrors[0] else url
            print(f"[tectonic] 下载: {real_url}")
            with httpx.Client(follow_redirects=True, timeout=120) as client:
                with client.stream("GET", real_url) as resp:
                    resp.raise_for_status()
                    total = int(resp.headers.get("content-length", 0))
                    done = 0
                    with open(dest, "wb") as f:
                        for chunk in resp.iter_bytes(1024 * 256):
                            f.write(chunk)
                            done += len(chunk)
                            if total:
                                print(f"\r[tectonic] {done / 1e6:.1f} / {total / 1e6:.1f} MB", end="")
                print()
            return dest
        except Exception as e:  # noqa: BLE001
            last_err = e
            print(f"[tectonic] 失败: {e}")
    raise RuntimeError(f"所有下载源均失败: {last_err}")


def main() -> None:
    if EXE.exists():
        print(f"[tectonic] 已存在: {EXE}")
        return
    VENDOR_BIN.mkdir(parents=True, exist_ok=True)

    import httpx

    with httpx.Client(timeout=30) as client:
        data = client.get(API_LATEST, headers={"User-Agent": "paper-translator"}).json()
    tag = data["tag_name"]
    print(f"[tectonic] 最新版本: {tag}")

    asset = next(
        a
        for a in data["assets"]
        if platform_asset_name() in a["name"]
        and a["name"].endswith((".zip", ".tar.gz"))
    )
    print(f"[tectonic] 资产: {asset['name']} ({asset['size'] / 1e6:.1f} MB)")

    ztmp = VENDOR_BIN / asset["name"]
    fetch(asset["browser_download_url"], ztmp, MIRRORS)
    if IS_WINDOWS:
        with zipfile.ZipFile(ztmp) as zf:
            member = next(m for m in zf.namelist() if m.endswith("tectonic.exe"))
            with zf.open(member) as src, open(EXE, "wb") as dst:
                shutil.copyfileobj(src, dst)
    else:
        with tarfile.open(ztmp) as tf:
            member = next(m for m in tf.getmembers() if m.name.endswith("/tectonic") or m.name == "tectonic")
            with tf.extractfile(member) as src, open(EXE, "wb") as dst:
                shutil.copyfileobj(src, dst)
        EXE.chmod(0o755)
    ztmp.unlink()

    print(f"[tectonic] 完成: {EXE}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print(f"[tectonic] 错误: {e}", file=sys.stderr)
        sys.exit(1)
