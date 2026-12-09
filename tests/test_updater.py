"""자동 업데이트: 버전 비교, 최신 릴리스 읽기, 첨부 파일 고르기, 건너뛴 버전, 받기와 확인, 보조 스크립트"""
import hashlib
import io
import os
import re
import subprocess
import sys
import zipfile

import pytest

import updater as U

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG_PAGE = "https://github.com/leekh4232/downtube/releases/tag/"
MAC, WIN = U.ASSET_NAMES["darwin"], U.ASSET_NAMES["win32"]
SHA = "a" * 64


def location(tag="v1.2.0"):
    return lambda url: TAG_PAGE + tag


def sidecar(found=True):
    """<첨부 파일>.sha256 의 내용 (shasum 출력 꼴)"""
    return lambda url: f"{SHA}  {url.rsplit('/', 1)[-1][:-len('.sha256')]}\n" if found else None


# ------------------------------------------------------------ 버전


@pytest.mark.parametrize("text, expected", [
    ("v0.1.0", (0, 1, 0)), ("1.20.3", (1, 20, 3)), (" v2.0.0 ", (2, 0, 0)),
    ("v1.2", None), ("v1.2.3-beta", None), ("nightly", None), ("releases", None), ("", None), (None, None),
])
def test_parse_version(text, expected):
    assert U.parse_version(text) == expected


@pytest.mark.parametrize("latest, current, newer", [
    ("1.1.0", "1.0.0", True), ("v0.10.0", "0.9.9", True), ("2.0.0", "1.99.99", True),
    ("1.0.0", "1.0.0", False), ("1.0.0", "1.1.0", False), ("이상한값", "1.0.0", False),
])
def test_is_newer_compares_numbers_not_text(latest, current, newer):
    assert U.is_newer(latest, current) is newer


# ------------------------------------------------------------ 최신 릴리스 읽기


def test_latest_reads_tag_from_redirect():
    assert U.latest(location("v1.2.0")) == ("1.2.0", "v1.2.0", TAG_PAGE + "v1.2.0")


@pytest.mark.parametrize("page", [
    "https://github.com/leekh4232/downtube/releases",  # 릴리스가 하나도 없을 때 넘겨 주는 곳
    TAG_PAGE + "nightly", TAG_PAGE + "v1.2.0-beta", "",
])
def test_latest_ignores_missing_release_and_odd_tags(page):
    assert U.latest(lambda url: page) is None


def test_latest_network_error_becomes_update_error():
    def offline(url):
        raise OSError("no network")

    with pytest.raises(U.UpdateError, match="연결하지 못했습니다"):
        U.latest(offline)


# ------------------------------------------------------------ 새 버전 찾기


def test_find_update_only_when_newer():
    r = U.find_update("1.1.0", platform="darwin", location=location("v1.2.0"), text=sidecar())
    assert r.version == "1.2.0" and r.page == TAG_PAGE + "v1.2.0"
    assert U.find_update("1.2.0", location=location("v1.2.0"), text=sidecar()) is None
    assert U.find_update("1.3.0", location=location("v1.2.0"), text=sidecar()) is None


def test_find_update_picks_asset_per_os():
    mac = U.find_update("1.0.0", platform="darwin", location=location(), text=sidecar())
    win = U.find_update("1.0.0", platform="win32", location=location(), text=sidecar())
    assert (mac.asset, mac.sha256) == (MAC, SHA) and (win.asset, win.sha256) == (WIN, SHA)
    assert mac.url == f"https://github.com/leekh4232/downtube/releases/download/v1.2.0/{MAC}"
    assert win.url.endswith(f"/v1.2.0/{WIN}")
    # 이 운영체제용 파일이 없으면 새 버전만 알리고 받을 파일은 비움
    assert U.find_update("1.0.0", platform="linux", location=location(), text=sidecar()).asset == ""
    assert U.find_update("1.0.0", platform="darwin", location=location(), text=sidecar(False)).asset == ""
    assert U.find_update("1.0.0", platform="darwin", location=location(), text=lambda url: "<html>").asset == ""


def test_skipped_version_is_quiet_until_a_newer_one():
    assert U.find_update("1.0.0", skipped="1.2.0", location=location("v1.2.0"), text=sidecar()) is None
    assert U.find_update("1.0.0", skipped="1.2.0", location=location("v1.3.0"), text=sidecar()).version == "1.3.0"
    assert U.find_update("1.0.0", location=location("v1.2.0"), text=sidecar()).version == "1.2.0"  # 직접 확인


def test_find_update_sidecar_error_becomes_update_error():
    def broken(url):
        raise OSError("timeout")

    with pytest.raises(U.UpdateError, match="파일 정보"):
        U.find_update("1.0.0", platform="darwin", location=location(), text=broken)


def test_asset_names_match_the_build_script_and_workflow():
    build = open(os.path.join(ROOT, "app", "build_app.py"), encoding="utf-8").read()
    workflow = open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8").read()
    for name in U.ASSET_NAMES.values():
        stem, ext = os.path.splitext(name)
        assert stem.rsplit("-", 1)[0] in build and ext in build  # downtube-macos-<arch>.zip, downtube-windows-x64.exe
        assert f"downtube-*{ext}" in workflow
    assert "downtube-*.sha256" in workflow
    assert f'MAC_EXE = "{os.path.basename(U.MAC_BINARY)}"' in build  # 번들 안 실행 파일 이름


# ------------------------------------------------------------ 받기와 확인


class FakeResponse:
    def __init__(self, body, length=True):
        self.body = body
        self.headers = {"content-length": str(len(body))} if length else {}

    def iter_content(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i:i + size]


def app_zip(member=f"{U.APP_BUNDLE}/{U.MAC_BINARY}"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(member, "#!/bin/sh\n")
    return buf.getvalue()


def release_for(name, body, sha256=None):
    return U.Release("1.2.0", TAG_PAGE + "v1.2.0", name, "https://example.invalid/" + name,
                     sha256 or hashlib.sha256(body).hexdigest())


def test_download_reports_progress_and_verifies(tmp_path):
    body = app_zip()
    seen = []
    path = U.download(release_for(MAC, body), str(tmp_path), lambda done, total: seen.append((done, total)),
                      opener=lambda url: FakeResponse(body))
    assert open(path, "rb").read() == body and seen[-1] == (len(body), len(body))


@pytest.mark.parametrize("name, body, sha256, message", [
    (WIN, b"MZ" + b"0" * 10, "b" * 64, "해시"),
    (WIN, b"<html>error</html>", None, "실행 파일"),
    (MAC, b"PK not a zip", None, "zip"),
    (MAC, app_zip("readme.txt"), None, "zip"),
])
def test_download_rejects_wrong_hash_or_format(tmp_path, name, body, sha256, message):
    with pytest.raises(U.UpdateError, match=message):
        U.download(release_for(name, body, sha256), str(tmp_path), opener=lambda url: FakeResponse(body))
    assert not (tmp_path / name).exists()  # 잘못 받은 파일은 남기지 않음


def test_download_cancel_and_network_error(tmp_path):
    body = b"MZ" + b"0" * (1 << 17)
    release = release_for(WIN, body)
    with pytest.raises(U.Cancelled):
        U.download(release, str(tmp_path), cancelled=lambda: True, opener=lambda url: FakeResponse(body))

    def offline(url):
        raise OSError("no network")

    with pytest.raises(U.UpdateError, match="받지 못했습니다"):
        U.download(release, str(tmp_path), opener=offline)
    assert not (tmp_path / WIN).exists()


# ------------------------------------------------------------ 바꿔 끼울 대상


def test_install_target(tmp_path):
    exe = tmp_path / "Applications" / "유튜브 받기.app" / "Contents" / "MacOS" / "downtube"
    exe.parent.mkdir(parents=True)
    assert U.install_target(str(exe), frozen=False, platform="darwin") is None  # 소스 실행
    assert U.install_target(str(exe), frozen=True, platform="darwin") == str(tmp_path / "Applications" / "유튜브 받기.app")
    assert U.install_target(str(tmp_path / "유튜브 받기.exe"), frozen=True, platform="win32") == str(tmp_path / "유튜브 받기.exe")
    moved = tmp_path / "AppTranslocation" / "X" / "d" / "유튜브 받기.app" / "Contents" / "MacOS" / "downtube"
    moved.parent.mkdir(parents=True)
    assert U.install_target(str(moved), frozen=True, platform="darwin") is None
    assert U.install_target(str(tmp_path / "bin" / "tube"), frozen=True, platform="darwin") is None  # .app 밖
    assert U.install_target("/usr/bin/tube", frozen=True, platform="linux") is None


def test_install_target_needs_write_permission(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "access", lambda path, mode: False)
    assert U.install_target(str(tmp_path / "유튜브 받기.exe"), frozen=True, platform="win32") is None


def test_take_error_reads_once():
    assert U.take_error() == ""
    os.makedirs(os.path.dirname(U.ERROR_FILE))
    with open(U.ERROR_FILE, "w", encoding="utf-8") as f:
        f.write("\ufeff교체 실패\n")  # PowerShell은 BOM을 붙여 씀
    assert U.take_error() == "교체 실패" and U.take_error() == ""


# ------------------------------------------------------------ 보조 스크립트


def test_windows_script_waits_replaces_restores_and_relaunches():
    s = U.windows_script(r"C:\Users\O'Neil\앱\유튜브 받기.exe", r"C:\Temp\new.exe", 4321, r"C:\cfg\update-error.txt")
    assert "$exe = 'C:\\Users\\O''Neil\\앱\\유튜브 받기.exe'" in s  # 작은따옴표는 두 번 써서 넘김
    assert "Get-Process -Id 4321" in s
    order = [s.index(x) for x in ("Get-Process -Id", "Move-Item -LiteralPath $exe -Destination $old",
                                  "Move-Item -LiteralPath $new -Destination $exe",
                                  "Move-Item -LiteralPath $old -Destination $exe", "Set-Content -LiteralPath $err",
                                  "Start-Process -FilePath $exe")]
    assert order == sorted(order)
    assert "Start-Process" not in U.windows_script("a.exe", "b.exe", 1, "e", relaunch=False)


def test_start_install_writes_powershell_script_with_bom(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    for name in ("CREATE_NO_WINDOW", "CREATE_NEW_PROCESS_GROUP"):
        monkeypatch.setattr(subprocess, name, 0, raising=False)
    new = tmp_path / WIN
    U.start_install(r"C:\앱\유튜브 받기.exe", str(new), pid=7, platform="win32")
    script = tmp_path / "update.ps1"
    assert script.read_bytes().startswith(b"\xef\xbb\xbf") and "C:\\앱\\유튜브 받기.exe" in script.read_text("utf-8")
    args, kw = calls[0]
    assert args[0] == "powershell" and args[-1] == str(script)
    assert kw["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def ended_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


# ---- Windows: 실제 PowerShell로 exe를 바꿔 봄

win_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows의 PowerShell로 실제 교체를 해 봄")


def fake_exe(folder, text):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "유튜브 받기.exe"
    path.write_text(text, encoding="utf-8")
    return path


@win_only
def test_windows_script_replaces_exe(tmp_path):
    # 경로에 공백·따옴표·한글이 있어도 됨
    installed = fake_exe(tmp_path / "내 앱's 폴더", "old")
    new = fake_exe(tmp_path / "work", "new")
    p = U.start_install(str(installed), str(new), pid=ended_pid(), relaunch=False)
    assert p.wait(timeout=120) == 0
    assert installed.read_text(encoding="utf-8") == "new"
    assert not new.exists() and not os.path.exists(f"{installed}.old")
    assert U.take_error() == ""


@win_only
def test_windows_script_waits_for_the_app_to_exit(tmp_path):
    installed = fake_exe(tmp_path / "apps", "old")
    new = fake_exe(tmp_path / "work", "new")
    running = sleeper()
    try:
        p = U.start_install(str(installed), str(new), pid=running.pid, relaunch=False)
        with pytest.raises(subprocess.TimeoutExpired):
            p.wait(timeout=5)
        assert installed.read_text(encoding="utf-8") == "old"  # 아직 손대지 않음
    finally:
        running.kill()
        running.wait()
    assert p.wait(timeout=120) == 0
    assert installed.read_text(encoding="utf-8") == "new"


@win_only
def test_windows_script_keeps_old_exe_and_reports_when_new_one_is_missing(tmp_path):
    installed = fake_exe(tmp_path / "apps", "old")
    (tmp_path / "work").mkdir()
    p = U.start_install(str(installed), str(tmp_path / "work" / "없는 파일.exe"), pid=ended_pid(), relaunch=False)
    p.wait(timeout=120)
    assert installed.read_text(encoding="utf-8") == "old"
    assert not os.path.exists(f"{installed}.old")
    assert "되돌렸습니다" in U.take_error()


# ---- macOS: 실제 ditto·sh로 .app을 바꿔 봄

mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS의 ditto로 실제 교체를 해 봄")


def fake_app(folder, text):
    """version.txt 로 어느 쪽인지 알아볼 수 있는 가짜 앱"""
    app = folder / U.APP_BUNDLE
    binary = app / U.MAC_BINARY
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    (app / "version.txt").write_text(text)
    return app


def zipped(app, out):
    subprocess.run(["/usr/bin/ditto", "-c", "-k", "--keepParent", str(app), str(out)], check=True)
    return out


@mac_only
def test_ditto_zip_with_korean_names_passes_verify(tmp_path):
    archive = zipped(fake_app(tmp_path / "build", "new"), tmp_path / MAC)
    assert f"{U.APP_BUNDLE}/{U.MAC_BINARY}" in U.zip_names(str(archive))
    U.verify(str(archive), release_for(MAC, archive.read_bytes()))


@mac_only
def test_mac_script_replaces_app(tmp_path):
    installed = fake_app(tmp_path / "내 앱's 폴더", "old")
    work = tmp_path / "work"
    work.mkdir()
    archive = zipped(fake_app(tmp_path / "build", "new"), work / MAC)
    p = U.start_install(str(installed), str(archive), pid=ended_pid(), relaunch=False)
    assert p.wait(timeout=60) == 0, (work / "update.log").read_text()
    assert (installed / "version.txt").read_text() == "new"
    assert os.access(installed / U.MAC_BINARY, os.X_OK)
    assert not os.path.exists(f"{installed}.old") and not archive.exists()
    assert U.take_error() == ""


@mac_only
def test_mac_script_waits_for_the_app_to_exit(tmp_path):
    installed = fake_app(tmp_path / "apps", "old")
    work = tmp_path / "work"
    work.mkdir()
    archive = zipped(fake_app(tmp_path / "build", "new"), work / MAC)
    running = sleeper()
    try:
        p = U.start_install(str(installed), str(archive), pid=running.pid, relaunch=False)
        with pytest.raises(subprocess.TimeoutExpired):
            p.wait(timeout=2)
        assert (installed / "version.txt").read_text() == "old"  # 아직 손대지 않음
    finally:
        running.kill()
        running.wait()
    assert p.wait(timeout=60) == 0
    assert (installed / "version.txt").read_text() == "new"


@mac_only
def test_mac_script_keeps_old_app_when_archive_is_bad(tmp_path):
    installed = fake_app(tmp_path / "apps", "old")
    work = tmp_path / "work"
    work.mkdir()
    (work / "bad.zip").write_bytes(b"not a zip")
    p = U.start_install(str(installed), str(work / "bad.zip"), pid=ended_pid(), relaunch=False)
    assert p.wait(timeout=60) == 1
    assert (installed / "version.txt").read_text() == "old"
    assert "압축" in U.take_error()


@mac_only
def test_mac_script_restores_old_app_when_new_one_cannot_be_placed(tmp_path):
    installed = fake_app(tmp_path / "apps", "old")
    work = tmp_path / "work"
    work.mkdir()
    archive = zipped(fake_app(tmp_path / "build", "new"), work / MAC)
    script = U.mac_script(str(installed), str(archive), ended_pid(), str(work), U.ERROR_FILE, relaunch=False)
    # 새 앱을 놓는 단계만 실패하게 만듦
    broken, n = re.subn(r'if ! mv "\$NEW" "\$APP"; then', 'if ! false; then', script)
    assert n == 1
    path = work / "update.sh"
    path.write_text(broken, encoding="utf-8")
    assert subprocess.run(["/bin/sh", str(path)], capture_output=True).returncode == 1
    assert (installed / "version.txt").read_text() == "old"
    assert not os.path.exists(f"{installed}.old")
    assert "되돌렸습니다" in U.take_error()
