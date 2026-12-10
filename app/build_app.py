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
- 빌드 뒤 결과물로 --selftest 를 돌려 엔진·Qt·yt-dlp가 제대로 묶였는지 확인하고, 도구 진입점(job·verify)도 실행해 봄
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
# macOS 앱 번들 안의 실행 파일 이름. 한글 이름이면 macOS가 번들의 서명 봉인을 유효하지 않다고 보아,
# 내려받은 앱을 열 때 「손상되었기 때문에 열 수 없습니다」가 뜸. 번들 안에는 한글 이름의 파일을 두지 않음
MAC_EXE = "downtube"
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
    cmd = [vpy(), "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--name", MAC_EXE if MAC else NAME,
           "--icon", icon,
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
        if os.path.isdir(app):
            shutil.rmtree(app)
        os.rename(os.path.join(DIST, f"{MAC_EXE}.app"), app)
        plist = os.path.join(app, "Contents", "Info.plist")
        with open(plist, "rb") as f:
            info = plistlib.load(f)
        # 창을 가려도 받기가 느려지지 않게 App Nap을 끔
        info.update(NSAppSleepDisabled=True, NSHighResolutionCapable=True, CFBundleShortVersionString=app_version(),
                    CFBundleVersion=app_version(), LSApplicationCategoryType="public.app-category.utilities",
                    CFBundleName=NAME, CFBundleDisplayName=NAME)
        with open(plist, "wb") as f:
            plistlib.dump(info, f)
        sign_bundle(app)
        return app
    return os.path.join(DIST, f"{NAME}.exe")


def sign_bundle(app):
    """앱 번들을 안쪽부터 임시 서명(ad-hoc)하고 봉인이 유효한지 확인함

    PyInstaller가 하는 번들 전체 서명(codesign --deep)은 Qt 번들에서 비정상 종료(SIGBUS)하는 경우가 있고,
    그 뒤에 Info.plist 를 고치므로 여기서 다시 서명함. 봉인이 유효해야 내려받은 사용자가
    「시스템 설정 → 개인정보 보호 및 보안 → 그래도 열기」로 열 수 있음 (유효하지 않으면 「손상되었기 때문에」가 뜸)
    """
    magic = {b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe"}
    machos, frameworks = [], []
    for root, dirs, files in os.walk(app, topdown=False):  # 깊은 곳부터
        for name in files:
            path = os.path.join(root, name)
            if name.endswith(".cstemp"):  # 서명 도중 비정상 종료하면 남는 임시 파일
                os.remove(path)
            elif not os.path.islink(path):
                with open(path, "rb") as f:
                    if f.read(4) in magic:
                        machos.append(path)
        frameworks += [os.path.join(root, d) for d in dirs
                       if d.endswith(".framework") and not os.path.islink(os.path.join(root, d))]
    for path in machos + frameworks + [app]:
        for attempt in range(3):
            r = subprocess.run(["codesign", "--force", "--sign", "-", path], capture_output=True, text=True)
            if r.returncode == 0:
                break
            if os.path.exists(path + ".cstemp"):
                os.remove(path + ".cstemp")
        else:
            sys.exit(f"서명 실패: {path}\n{r.stderr.strip()[-300:]}")
    r = subprocess.run(["codesign", "--verify", "--deep", "--strict", app], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"앱 번들의 서명 봉인이 유효하지 않습니다: {r.stderr.strip()[-300:]}")
    print(f"앱 번들 서명 확인 (실행 파일 {len(machos)}개, 프레임워크 {len(frameworks)}개)")


def binary(target):
    return os.path.join(target, "Contents", "MacOS", MAC_EXE) if MAC else target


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


def toolcheck(target):
    """실행 파일의 도구 진입점(job·verify)이 창 없이 출력과 종료 코드를 돌려주는지 확인함 (스킬이 이렇게 부름)"""
    result = os.path.join(BUILD, "toolcheck.json")
    with open(result, "w", encoding="utf-8") as f:
        f.write('{"saved": [], "runs": []}')
    checks = [(["verify", result], 0, 'VERIFY {"files": 0, "problems": []}'),
              (["job", "status", os.path.join(BUILD, "없는 작업.json")], 1, "아직 진행 상태 파일이 없습니다")]
    for args, code, expect in checks:
        r = subprocess.run([binary(target), *args], capture_output=True, timeout=120)
        out = r.stdout.decode("utf-8", "replace")
        if r.returncode != code or expect not in out:
            sys.exit(f"도구 진입점 점검 실패: {' '.join(args[:2])} (종료 코드 {r.returncode})\n{out}\n"
                     f"{r.stderr.decode('utf-8', 'replace')}")
    print("도구 진입점 점검 통과 (job·verify)")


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
    toolcheck(target)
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
