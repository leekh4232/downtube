# -*- coding: utf-8 -*-
"""
GUI 앱이 쓰는 외부 도구 관리: ffmpeg·ffprobe·node 찾기와 자동 설치, yt-dlp 최신판 내려받기

- 앱을 Finder·탐색기에서 띄우면 PATH가 짧아 Homebrew 등에 깔린 도구를 못 찾으므로 흔한 설치 위치를 PATH 앞에 붙임
- 없으면 정적 빌드를 앱 데이터 폴더(~/.config/youtube-download/bin)에 받음
  - ffmpeg: Windows는 gyan.dev essentials, macOS는 martin-riedl.de 정식판(arm64·amd64)
  - node: nodejs.org 최신 LTS
- yt-dlp는 유튜브 변경에 맞춰 자주 고쳐지므로, 공식 배포 zip을 받아 두면 앱에 묶인 것보다 새 버전일 때 그쪽을 씀
  (이 모듈은 yt_dlp를 import 하지 않음: activate_ytdlp()가 import 전에 경로를 정해야 하기 때문)
"""

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

DATA = os.path.join(os.path.expanduser("~"), ".config", "youtube-download")
BIN = os.path.join(DATA, "bin")
YTDLP_ZIP = os.path.join(DATA, "yt-dlp.zip")
EXE = ".exe" if os.name == "nt" else ""
TOOLS = ("ffmpeg", "ffprobe", "node")
UA = {"User-Agent": "youtube-download-app"}


class Stop(Exception):
    pass


def _extra_dirs():
    dirs = [BIN]
    if getattr(sys, "frozen", False):
        dirs.append(os.path.join(getattr(sys, "_MEIPASS", ""), "bin"))
    if sys.platform == "darwin":
        dirs += ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"]
    elif os.name == "nt":
        la = os.environ.get("LOCALAPPDATA", "")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        dirs += [os.path.join(pf, "nodejs"), os.path.join(la, "Microsoft", "WinGet", "Links"),
                 os.path.join(os.path.expanduser("~"), "scoop", "shims"), r"C:\ProgramData\chocolatey\bin",
                 r"C:\ffmpeg\bin"]
    else:
        dirs += ["/usr/local/bin", "/usr/bin"]
    return dirs


def setup_path():
    """흔한 설치 위치를 PATH 앞에 붙임 (이미 있는 것은 그대로)"""
    cur = os.environ.get("PATH", "").split(os.pathsep)
    add = [d for d in _extra_dirs() if d and os.path.isdir(d) and d not in cur]
    os.environ["PATH"] = os.pathsep.join(add + cur)


def find(name):
    return shutil.which(name)


def version_of(name):
    """도구의 첫 줄 버전 문구. 실행이 안 되면 None"""
    path = find(name)
    if not path:
        return None
    arg = "--version" if name == "node" else "-version"
    try:
        r = subprocess.run([path, arg], capture_output=True, text=True, timeout=20)
        line = (r.stdout or r.stderr).strip().splitlines()
        return line[0][:80] if r.returncode == 0 and line else None
    except Exception:
        return None


def status():
    """{'ffmpeg': '버전 문구' | None, ...}"""
    setup_path()
    return {t: version_of(t) for t in TOOLS}


# ----------------------------------------------------------
# 내려받기
# ----------------------------------------------------------

def _get(url, dest, on_progress, stop, label):
    import requests
    with requests.get(url, stream=True, timeout=60, headers=UA) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done = 0
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                if stop and stop():
                    raise Stop()
                f.write(chunk)
                done += len(chunk)
                if total:
                    on_progress(f"{label} {done * 100 // total}%  ({done / 1e6:.0f}/{total / 1e6:.0f}MB)")
                else:
                    on_progress(f"{label} {done / 1e6:.0f}MB")


def _place(data_or_path, name):
    os.makedirs(BIN, exist_ok=True)
    dest = os.path.join(BIN, name + EXE)
    tmp = dest + ".part"
    if isinstance(data_or_path, bytes):
        with open(tmp, "wb") as f:
            f.write(data_or_path)
    else:
        shutil.copyfile(data_or_path, tmp)
    os.chmod(tmp, 0o755)
    os.replace(tmp, dest)
    return dest


def _arch():
    m = platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else "x64"


def install_ffmpeg(on_progress=print, stop=None):
    """ffmpeg·ffprobe 정적 빌드를 BIN에 받음"""
    import requests
    work = tempfile.mkdtemp(prefix="tube_dep_")
    try:
        if os.name == "nt":
            z = os.path.join(work, "ffmpeg.zip")
            _get("https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip", z, on_progress, stop, "ffmpeg 받는 중")
            on_progress("ffmpeg 압축 푸는 중")
            with zipfile.ZipFile(z) as zf:
                for name in ("ffmpeg", "ffprobe"):
                    member = next(n for n in zf.namelist() if n.endswith(f"/bin/{name}.exe"))
                    _place(zf.read(member), name)
        elif sys.platform == "darwin":
            page = requests.get("https://ffmpeg.martin-riedl.de/", timeout=30, headers=UA).text
            arch = "arm64" if _arch() == "arm64" else "amd64"
            for name in ("ffmpeg", "ffprobe"):
                m = re.search(rf'/download/macos/{arch}/\d+_[\d.]+/{name}\.zip', page)
                if not m:
                    raise RuntimeError(f"{name} 내려받기 주소를 찾지 못했습니다")
                z = os.path.join(work, f"{name}.zip")
                _get("https://ffmpeg.martin-riedl.de" + m.group(0), z, on_progress, stop, f"{name} 받는 중")
                with zipfile.ZipFile(z) as zf:
                    member = next(n for n in zf.namelist() if os.path.basename(n) == name)
                    _place(zf.read(member), name)
        else:
            raise RuntimeError("이 운영체제는 자동 설치를 지원하지 않습니다. 패키지 관리자로 ffmpeg를 설치해 주세요")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    setup_path()
    for t in ("ffmpeg", "ffprobe"):
        if not version_of(t):
            raise RuntimeError(f"{t}를 받았지만 실행되지 않습니다")


def install_node(on_progress=print, stop=None):
    """nodejs.org 최신 LTS의 node 실행 파일만 BIN에 받음 (yt-dlp가 유튜브 서명 풀이에 씀)"""
    import requests
    idx = requests.get("https://nodejs.org/dist/index.json", timeout=30, headers=UA).json()
    v = next(x["version"] for x in idx if x.get("lts"))
    work = tempfile.mkdtemp(prefix="tube_dep_")
    try:
        if os.name == "nt":
            base = f"node-{v}-win-x64"
            z = os.path.join(work, "node.zip")
            _get(f"https://nodejs.org/dist/{v}/{base}.zip", z, on_progress, stop, "node 받는 중")
            with zipfile.ZipFile(z) as zf:
                _place(zf.read(f"{base}/node.exe"), "node")
        elif sys.platform == "darwin":
            base = f"node-{v}-darwin-{_arch()}"
            t = os.path.join(work, "node.tar.gz")
            _get(f"https://nodejs.org/dist/{v}/{base}.tar.gz", t, on_progress, stop, "node 받는 중")
            with tarfile.open(t) as tf:
                _place(tf.extractfile(f"{base}/bin/node").read(), "node")
        else:
            raise RuntimeError("이 운영체제는 자동 설치를 지원하지 않습니다. 패키지 관리자로 node를 설치해 주세요")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    setup_path()
    if not version_of("node"):
        raise RuntimeError("node를 받았지만 실행되지 않습니다")


# ----------------------------------------------------------
# yt-dlp
# ----------------------------------------------------------

def _vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "0"))


def zip_version(path=YTDLP_ZIP):
    try:
        with zipfile.ZipFile(path) as zf:
            m = re.search(r"__version__\s*=\s*'([^']+)'", zf.read("yt_dlp/version.py").decode())
            return m.group(1) if m else None
    except Exception:
        return None


def bundled_version():
    try:
        from importlib.metadata import version
        return version("yt-dlp")
    except Exception:
        return None


def activate_ytdlp():
    """받아 둔 yt-dlp가 앱에 묶인 것보다 새것이면 그것을 먼저 import 하게 함. 쓰는 버전을 돌려줌"""
    zv, bv = zip_version(), bundled_version()
    if zv and _vtuple(zv) > _vtuple(bv):
        sys.path.insert(0, YTDLP_ZIP)
        return zv
    return bv


def update_ytdlp(on_progress=print, stop=None):
    """공식 최신판(zip 형식 실행 파일)을 받아 둠. (받은 버전, 지금 쓰는 버전) 반환"""
    os.makedirs(DATA, exist_ok=True)
    tmp = YTDLP_ZIP + ".part"
    _get("https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp", tmp, on_progress, stop, "yt-dlp 받는 중")
    v = zip_version(tmp)
    if not v:
        os.remove(tmp)
        raise RuntimeError("받은 파일이 yt-dlp가 아닙니다")
    os.replace(tmp, YTDLP_ZIP)
    return v


def info_text():
    return json.dumps({"data": DATA, "bin": BIN, "ytdlp_zip": zip_version(), "bundled": bundled_version()},
                      ensure_ascii=False)
