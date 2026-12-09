# -*- coding: utf-8 -*-
"""자동 업데이트를 실제로 돌려 보는 확인 (update-e2e 워크플로가 실행함, pytest 대상이 아님)

낮은 버전으로 빌드해 둔 app/dist 의 앱에 --self-update 를 주고,
실행 파일이 최신 릴리스의 것으로 바뀌어 다시 실행되는지 봄.
같은 자리의 「유튜브 받기」가 이미 떠 있으면 「다시 실행」을 가려낼 수 없으므로 닫고 돌림.
"""
import hashlib
import os
import plistlib
import subprocess
import sys
import time
import unicodedata
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
import updater  # noqa: E402

MAC = sys.platform == "darwin"
DIST = os.path.join(ROOT, "app", "dist")
TARGET = os.path.join(DIST, updater.APP_BUNDLE if MAC else "유튜브 받기.exe")
BINARY = os.path.join(TARGET, updater.MAC_BINARY) if MAC else TARGET
WAIT = 180  # 보조 스크립트가 바꿔 끼우고 다시 실행할 때까지 기다리는 시간(초)


def release_sha256(version):
    """릴리스에 올라간 Windows 실행 파일의 해시"""
    url = f"{updater.DOWNLOAD_URL}/v{version}/{updater.ASSET_NAMES['win32']}.sha256"
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read().decode().split()[0]


def swapped(version, sha256):
    """대상이 새 버전의 것으로 바뀌었는가"""
    try:
        if MAC:
            with open(os.path.join(TARGET, "Contents", "Info.plist"), "rb") as f:
                return plistlib.load(f)["CFBundleShortVersionString"] == version
        with open(TARGET, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest() == sha256
    except OSError:  # 바꿔 끼우는 순간에는 파일이 없거나 잠겨 있음
        return False


def running():
    """대상 실행 파일로 뜬 프로세스가 있는가"""
    if MAC:
        cmd = ["ps", "-axo", "command="]
    else:
        cmd = ["powershell", "-NoProfile", "-Command", "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
               "Get-CimInstance Win32_Process | ForEach-Object { $_.ExecutablePath }"]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout

    def plain(text):  # 한글 자모 분리 여부와 드라이브 글자의 대소문자 차이를 없앰
        return unicodedata.normalize("NFC", text).lower()
    return plain(BINARY) in plain(out)


def main():
    out = os.path.join(DIST, "update-result.txt")
    code = subprocess.run([BINARY, "--self-update", out], timeout=900).returncode
    with open(out, encoding="utf-8") as f:
        result = f.read().strip()
    print(result, flush=True)
    if code or not result.startswith("UPDATE STARTED"):
        return 1
    version = result.split()[-1]
    sha256 = None if MAC else release_sha256(version)
    deadline = time.time() + WAIT
    while time.time() < deadline and not (swapped(version, sha256) and running()):
        time.sleep(2)
    checks = {
        f"실행 파일이 {version} 의 것으로 바뀜": swapped(version, sha256),
        "바뀐 앱이 다시 실행됨": running(),
        "오류 기록 없음": not os.path.exists(updater.ERROR_FILE),
    }
    for name, ok in checks.items():
        print("통과" if ok else "실패", name, flush=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
