# -*- coding: utf-8 -*-
"""
유튜브 받기 앱 빌드 (PyInstaller)

  python build_app.py [--out 폴더] [--venv-only]

- 빌드용 가상환경을 app/.build/venv 에 만들고 필요한 패키지를 넣음 (처음 한 번만 오래 걸림)
- macOS: dist/유튜브 받기.app (+ 배포용 zip), Windows: dist/유튜브 받기.exe (파일 하나)
- 배포용 파일(downtube-macos-arm64.zip, downtube-windows-x64.exe)과 해시 파일(.sha256)도 dist 에 만듦
  앱의 자동 업데이트(updater.py)가 릴리스에서 이 이름으로 찾으므로 이름을 바꾸지 않음
- 다른 운영체제용은 만들 수 없음 (PyInstaller는 지금 운영체제용만 만듦). 릴리스용은 GitHub Actions가 두 운영체제에서 만듦
- 경로에 대괄호([ ])가 있는 폴더에서는 PyInstaller가 만든 앱이 실행되지 않음. 대괄호가 없는 경로로 복사해 빌드할 것
- 빌드 뒤 결과물로 --selftest 를 돌려 엔진·Qt·yt-dlp가 제대로 묶였는지 확인함
"""

import argparse
import hashlib
import os
import plistlib
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, "..", "scripts"))
BUILD = os.path.join(HERE, ".build")
VENV = os.path.join(BUILD, "venv")
DIST = os.path.join(HERE, "dist")
NAME = "유튜브 받기"
PACKAGES = ["PySide6", "pyinstaller", "yt-dlp[default]", "mutagen", "requests", "tqdm", "send2trash", "pillow"]
WIN = os.name == "nt"
MAC = sys.platform == "darwin"


def vpy():
    return os.path.join(VENV, "Scripts", "python.exe") if WIN else os.path.join(VENV, "bin", "python")


def run(cmd, **kw):
    print("$", " ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def ensure_venv():
    if not os.path.exists(vpy()):
        os.makedirs(BUILD, exist_ok=True)
        run([sys.executable, "-m", "venv", VENV])
    run([vpy(), "-m", "pip", "install", "-q", "-U", "pip"])
    run([vpy(), "-m", "pip", "install", "-q", "-U", *PACKAGES])


def app_version():
    with open(os.path.join(HERE, "tube_app.py"), encoding="utf-8") as f:
        return re.search(r'APP_VERSION = "([^"]+)"', f.read()).group(1)


def build():
    icon = os.path.join(BUILD, "icon.png")
    run([vpy(), os.path.join(HERE, "tube_app.py"), "--make-icon", icon], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    cmd = [vpy(), "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--name", NAME, "--icon", icon,
           "--paths", SCRIPTS, "--paths", HERE, "--hidden-import", "deps",
           "--collect-all", "yt_dlp_ejs", "--copy-metadata", "yt-dlp",
           "--exclude-module", "tkinter", "--exclude-module", "PySide6.QtWebEngineCore",
           "--distpath", DIST, "--workpath", os.path.join(BUILD, "work"), "--specpath", BUILD]
    if WIN:
        cmd.append("--onefile")
    if MAC:
        cmd += ["--osx-bundle-identifier", "com.hossam.youtube-download"]
    run(cmd + [os.path.join(HERE, "tube_app.py")])
    if MAC:
        app = os.path.join(DIST, f"{NAME}.app")
        plist = os.path.join(app, "Contents", "Info.plist")
        with open(plist, "rb") as f:
            info = plistlib.load(f)
        # 창을 가려도 받기가 느려지지 않게 App Nap을 끔
        info.update(NSAppSleepDisabled=True, NSHighResolutionCapable=True, CFBundleShortVersionString=app_version(),
                    CFBundleVersion=app_version(), LSApplicationCategoryType="public.app-category.utilities",
                    CFBundleDisplayName=NAME)
        with open(plist, "wb") as f:
            plistlib.dump(info, f)
        # 안의 실행 파일은 PyInstaller가 하나씩 임시 서명함. 번들 전체 서명은 codesign --deep 이 Qt 번들에서
        # 비정상 종료(SIGBUS)하는 경우가 있어, 실패해도 경고만 남김 (서명 봉인이 없어도 이 컴퓨터에서는 실행됨)
        r = subprocess.run(["codesign", "--force", "--sign", "-", app], capture_output=True, text=True)
        if r.returncode != 0:
            print("경고: 앱 번들 서명 실패 (실행에는 지장 없음):", r.stderr.strip()[-300:])
        return app
    return os.path.join(DIST, f"{NAME}.exe")


def binary(target):
    return os.path.join(target, "Contents", "MacOS", NAME) if MAC else target


def selftest(target, download=None):
    out = os.path.join(BUILD, "selftest.txt")
    if os.path.exists(out):
        os.remove(out)
    extra = ["--download", download] if download else []
    subprocess.run([binary(target), "--selftest", out, *extra], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                   timeout=600)
    text = open(out, encoding="utf-8").read() if os.path.exists(out) else "(결과 파일 없음)"
    print(text)
    if "SELFTEST OK" not in text:
        sys.exit("빌드한 앱의 자체 점검이 실패했습니다")
    print("앱 자체 점검 통과")


def package(target):
    """배포용 파일: macOS는 zip(.app 묶음), Windows는 exe 그대로. 자동 업데이트가 확인에 쓰는 해시 파일도 만듦"""
    if MAC:
        z = os.path.join(DIST, f"downtube-macos-{'arm64' if os.uname().machine == 'arm64' else 'x64'}.zip")
        if os.path.exists(z):
            os.remove(z)
        run(["ditto", "-c", "-k", "--keepParent", target, z])
    else:
        z = os.path.join(DIST, "downtube-windows-x64.exe")
        shutil.copyfile(target, z)
    h = hashlib.sha256()
    with open(z, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    with open(z + ".sha256", "w", encoding="utf-8", newline="\n") as f:
        f.write(f"{h.hexdigest()}  {os.path.basename(z)}\n")
    return z


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", help="빌드한 앱을 복사해 둘 폴더")
    ap.add_argument("--venv-only", action="store_true")
    ap.add_argument("--download-test", metavar="URL", help="빌드한 앱으로 이 영상을 실제로 받아 봄 (짧은 영상)")
    a = ap.parse_args()
    ensure_venv()
    if a.venv_only:
        print(vpy())
        return
    target = build()
    selftest(target, a.download_test)
    pkg = package(target)
    print("빌드 결과:", target)
    print("배포용:", pkg)
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        dest = os.path.join(a.out, os.path.basename(target))
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        (shutil.copytree if os.path.isdir(target) else shutil.copyfile)(target, dest)
        print("복사함:", dest)


if __name__ == "__main__":
    main()
