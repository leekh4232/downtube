# -*- coding: utf-8 -*-
"""
앱 자동 업데이트: GitHub 릴리스에서 새 버전을 찾아 받고, 프로그램이 끝난 뒤 실행 파일을 바꿔 다시 실행

- 가장 새 버전은 releases/latest 주소가 넘겨 주는 곳(…/releases/tag/vX.Y.Z)에서 읽음
  GitHub API를 쓰지 않으므로 로그인이 필요 없고, 같은 공유기를 쓰는 여러 컴퓨터가 요청 횟수 제한에 함께 걸리지 않음
- 받을 파일은 그 릴리스의 첨부 파일이고, 같이 올라간 <파일 이름>.sha256 으로 받은 파일을 확인함
  첨부 파일 이름은 .github/workflows/release.yml, app/build_app.py 가 만드는 이름과 같아야 함
- 실행 중인 자기 파일은 스스로 바꿀 수 없으므로, 바꾸는 일은 따로 띄운 보조 스크립트(macOS sh, Windows PowerShell)가 함
  보조 스크립트는 프로그램이 끝나기를 기다렸다가 바꾸고, 실패하면 원래 파일로 되돌린 뒤 이유를 파일에 적어 둠
  다시 실행된 프로그램이 그 파일을 읽어 알려 줌
- 화면(Qt)과 yt-dlp를 import 하지 않음
"""

import hashlib
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from collections import namedtuple

import deps

REPO = "leekh4232/downtube"
LATEST_URL = f"https://github.com/{REPO}/releases/latest"
DOWNLOAD_URL = f"https://github.com/{REPO}/releases/download"
ASSET_NAMES = {"darwin": "downtube-macos-arm64.zip", "win32": "downtube-windows-x64.exe"}
APP_BUNDLE = "유튜브 받기.app"  # zip 안의 앱 이름
MAC_BINARY = "Contents/MacOS/downtube"  # build_app.py 의 MAC_EXE
ERROR_FILE = os.path.join(deps.DATA, "update-error.txt")

# asset·url·sha256 은 이 컴퓨터에 맞는 첨부 파일이 릴리스에 없으면 빈 문자열
Release = namedtuple("Release", "version page asset url sha256")


class UpdateError(Exception):
    pass


class Cancelled(UpdateError):
    pass


# ----------------------------------------------------------
# 버전
# ----------------------------------------------------------

def parse_version(text):
    """'v1.2.3' 또는 '1.2.3' → (1, 2, 3). 그 밖의 모양은 None"""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", (text or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def is_newer(latest_version, current):
    a, b = parse_version(latest_version), parse_version(current)
    return a is not None and b is not None and a > b


# ----------------------------------------------------------
# 릴리스 읽기
# ----------------------------------------------------------

def _location(url):
    """주소가 넘겨 주는 곳(Location 헤더). 넘겨 주지 않거나 주소가 없으면(404) 빈 문자열"""
    import requests
    r = requests.head(url, allow_redirects=False, timeout=15, headers=deps.UA)
    if r.status_code >= 400 and r.status_code != 404:
        r.raise_for_status()
    return r.headers.get("location") or ""


def _text(url):
    """작은 글 파일의 내용. 파일이 없으면(404) None"""
    import requests
    r = requests.get(url, timeout=15, headers=deps.UA)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.text


def latest(location=_location):
    """가장 새 릴리스의 (버전, 태그, 페이지 주소). 릴리스가 없거나 태그가 vX.Y.Z 꼴이 아니면 None"""
    try:
        page = location(LATEST_URL)
    except Exception as e:
        raise UpdateError(f"GitHub에 연결하지 못했습니다. ({e})") from e
    tag = page.rstrip("/").rsplit("/", 1)[-1]
    version = parse_version(tag)
    if version is None or "/releases/tag/" not in page:
        return None  # 릴리스가 하나도 없으면 릴리스 목록 주소로 넘겨 줌
    return ".".join(map(str, version)), tag, page


def find_update(current, skipped="", platform=None, location=_location, text=_text):
    """current 보다 새 릴리스가 있으면 Release, 없으면 None. 네트워크 오류는 UpdateError

    skipped 는 「이 버전 건너뛰기」로 넘긴 버전. 시작할 때의 자동 확인에서만 넘기고, 직접 확인할 때는 비움
    """
    found = latest(location)
    if not found or not is_newer(found[0], current) or found[0] == skipped:
        return None
    version, tag, page = found
    name = ASSET_NAMES.get(platform or sys.platform, "")
    if not name:
        return Release(version, page, "", "", "")
    url = f"{DOWNLOAD_URL}/{tag}/{name}"
    try:
        body = text(url + ".sha256")
    except Exception as e:
        raise UpdateError(f"새 버전의 파일 정보를 읽지 못했습니다. ({e})") from e
    m = re.match(r"\s*([0-9a-fA-F]{64})\b", body or "")
    if not m:
        return Release(version, page, "", "", "")  # 빌드가 아직 올라오지 않았거나 이 운영체제용 파일이 없음
    return Release(version, page, name, url, m.group(1).lower())


# ----------------------------------------------------------
# 받기
# ----------------------------------------------------------

def _open(url):
    import requests
    r = requests.get(url, stream=True, timeout=60, headers=deps.UA)
    r.raise_for_status()
    return r


def zip_names(path):
    """zip 안의 파일 이름. macOS의 ditto는 UTF-8 표시 없이 UTF-8 이름을 쓰므로 한글이 깨지지 않게 다시 읽음"""
    names = []
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            name = info.filename
            if not info.flag_bits & 0x800:
                try:
                    name = name.encode("cp437").decode("utf-8")
                except UnicodeError:
                    pass
            names.append(unicodedata.normalize("NFC", name))
    return names


def verify(path, release):
    """받은 파일의 해시와 형식을 확인. 맞지 않으면 UpdateError"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != release.sha256:
        raise UpdateError("받은 파일이 릴리스에 올라간 파일과 다릅니다 (해시 불일치)")
    if release.asset.endswith(".zip"):
        if not zipfile.is_zipfile(path) or f"{APP_BUNDLE}/{MAC_BINARY}" not in zip_names(path):
            raise UpdateError("받은 파일이 앱을 담은 zip이 아닙니다")
    elif release.asset.endswith(".exe"):
        with open(path, "rb") as f:
            if f.read(2) != b"MZ":
                raise UpdateError("받은 파일이 Windows 실행 파일이 아닙니다")


def download(release, folder, progress=None, cancelled=None, opener=_open):
    """release 의 첨부 파일을 folder 에 받고 확인까지 마친 경로를 돌려줌

    progress(받은 바이트, 전체 바이트)로 진행 상황을 알리고, cancelled() 가 참이면 멈춤
    """
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, release.asset)
    try:
        r = opener(release.url)
        total = int(r.headers.get("content-length") or 0)
        done = 0
        with open(path, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                if cancelled and cancelled():
                    raise Cancelled("받기를 취소했습니다")
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        verify(path, release)
    except UpdateError:
        _remove(path)
        raise
    except Exception as e:
        _remove(path)
        raise UpdateError(f"업데이트 파일을 받지 못했습니다. ({e})") from e
    return path


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def work_dir():
    """받은 파일과 보조 스크립트를 둘 임시 폴더"""
    return tempfile.mkdtemp(prefix="downtube-update-")


# ----------------------------------------------------------
# 바꿔 끼우기
# ----------------------------------------------------------

def install_target(executable=None, frozen=None, platform=None):
    """바꿔 끼울 대상(macOS는 .app 폴더, Windows는 exe). 스스로 바꿀 수 없는 실행 방식이면 None

    소스로 실행 중이거나, macOS에서 앱이 읽기 전용 임시 위치(App Translocation)에서 돌고 있으면 바꾸지 않음
    """
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    platform = platform or sys.platform
    if not frozen:
        return None
    exe = os.path.abspath(executable or sys.executable)
    if platform == "win32":
        target = exe
    elif platform == "darwin":
        target = exe
        while target != os.path.dirname(target) and not target.endswith(".app"):
            target = os.path.dirname(target)
        if not target.endswith(".app") or "AppTranslocation" in target.split(os.sep):
            return None
    else:
        return None
    return target if os.access(os.path.dirname(target), os.W_OK) else None


def take_error():
    """지난 업데이트가 실패해 보조 스크립트가 남긴 이유. 읽고 나면 지움. 없으면 빈 문자열"""
    try:
        with open(ERROR_FILE, encoding="utf-8-sig") as f:
            text = f.read().strip()
    except OSError:
        return ""
    _remove(ERROR_FILE)
    return text


def _sh(value):
    return "'" + str(value).replace("'", "'\\''") + "'"


def _ps(value):
    return "'" + str(value).replace("'", "''") + "'"


def mac_script(app, archive, pid, work, error, relaunch=True):
    """macOS용 보조 스크립트(sh). 앱이 끝나기를 기다렸다가 zip을 풀어 .app을 바꾸고 다시 엶"""
    return f"""#!/bin/sh
APP={_sh(app)}
ZIP={_sh(archive)}
WORK={_sh(work)}
ERR={_sh(error)}
PID={int(pid)}
NEW="$WORK/new/{APP_BUNDLE}"
OLD="$APP.old"

finish() {{
    {'open "$APP"' if relaunch else ':'}
    exit "$1"
}}
fail() {{
    mkdir -p "$(dirname "$ERR")"
    printf '%s\\n' "$1" > "$ERR"
    finish 1
}}

i=0
while kill -0 "$PID" 2>/dev/null; do
    i=$((i + 1))
    [ "$i" -gt 120 ] && fail "프로그램이 끝나지 않아 업데이트하지 못했습니다."
    sleep 0.5
done

rm -rf "$WORK/new"
/usr/bin/ditto -x -k "$ZIP" "$WORK/new" || fail "받은 파일의 압축을 풀지 못했습니다."
[ -x "$NEW/{MAC_BINARY}" ] || fail "받은 파일 안에 실행할 수 있는 앱이 없습니다."
/usr/bin/xattr -dr com.apple.quarantine "$NEW" 2>/dev/null

rm -rf "$OLD"
mv "$APP" "$OLD" || fail "지금 앱을 옮기지 못했습니다. 앱이 있는 폴더에 쓸 권한이 있는지 확인해 주세요."
if ! mv "$NEW" "$APP"; then
    rm -rf "$APP"
    mv "$OLD" "$APP"
    fail "새 앱을 제자리에 놓지 못해 원래 앱으로 되돌렸습니다."
fi
rm -rf "$OLD" "$WORK/new" "$ZIP"
finish 0
"""


def windows_script(exe, new, pid, error, relaunch=True):
    """Windows용 보조 스크립트(PowerShell). 프로그램이 끝나기를 기다렸다가 exe를 바꾸고 다시 실행함"""
    return f"""$exe = {_ps(exe)}
$new = {_ps(new)}
$err = {_ps(error)}
$old = "$exe.old"
try {{
    for ($i = 0; $i -lt 120 -and (Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue); $i++) {{
        Start-Sleep -Milliseconds 500
    }}
    # 한 파일로 묶은 실행 파일은 뒷정리가 끝날 때까지 잠겨 있으므로 풀릴 때까지 다시 해 봄
    Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue
    $moved = $false
    for ($i = 0; $i -lt 60 -and -not $moved; $i++) {{
        try {{
            Move-Item -LiteralPath $exe -Destination $old -Force -ErrorAction Stop
            $moved = $true
        }} catch {{
            Start-Sleep -Milliseconds 500
        }}
    }}
    if (-not $moved) {{ throw '프로그램이 끝나지 않아 실행 파일을 바꾸지 못했습니다.' }}
    try {{
        Move-Item -LiteralPath $new -Destination $exe -ErrorAction Stop
    }} catch {{
        Move-Item -LiteralPath $old -Destination $exe -Force
        throw '새 실행 파일을 제자리에 놓지 못해 원래 파일로 되돌렸습니다.'
    }}
    Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue
}} catch {{
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $err) | Out-Null
    Set-Content -LiteralPath $err -Value $_.Exception.Message -Encoding UTF8
}}
{'Start-Process -FilePath $exe' if relaunch else ''}
"""


def start_install(target, downloaded, pid=None, platform=None, relaunch=True):
    """보조 스크립트를 만들어 따로 띄움. 부른 쪽은 곧바로 프로그램을 끝내야 함"""
    platform = platform or sys.platform
    pid = os.getpid() if pid is None else pid
    work = os.path.dirname(downloaded)
    env = dict(os.environ)
    # PyInstaller로 묶은 프로그램이 넘겨주는 실행 환경을 새 프로그램이 물려받지 않게 함
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    if platform == "win32":
        script = os.path.join(work, "update.ps1")
        with open(script, "w", encoding="utf-8-sig") as f:  # PowerShell 5는 BOM이 있어야 한글 경로를 바로 읽음
            f.write(windows_script(target, downloaded, pid, ERROR_FILE, relaunch))
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        return subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
                                env=env, creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    script = os.path.join(work, "update.sh")
    with open(script, "w", encoding="utf-8") as f:
        f.write(mac_script(target, downloaded, pid, work, ERROR_FILE, relaunch))
    log = open(os.path.join(work, "update.log"), "wb")
    return subprocess.Popen(["/bin/sh", script], env=env, start_new_session=True, close_fds=True,
                            stdin=subprocess.DEVNULL, stdout=log, stderr=log)

