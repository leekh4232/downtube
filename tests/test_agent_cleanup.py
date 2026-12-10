"""에이전트 정리: 프롬프트가 쉘을 거쳐도 깨지지 않는지, 실행 스크립트가 올바른지"""
import os
import re
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import agent_cleanup as A  # noqa: E402


def test_prompt_has_no_shell_specials():
    # claude.cmd·codex.cmd 같은 배치 파일 shim 과 PowerShell 5.1 을 거쳐도 인자가 깨지지 않아야 함
    assert not re.search(r'["&|<>%^!`$]', A.flat_prompt())


def test_flat_prompt_is_one_line_and_covers_the_task():
    p = A.flat_prompt()
    assert "\n" not in p
    for word in ("삭제", "01부터", "TRCK", "파일명"):
        assert word in p


def test_launch_rejects_bad_input(tmp_path):
    with pytest.raises(RuntimeError):
        A.launch("nope", str(tmp_path))
    with pytest.raises(RuntimeError):
        A.launch("claude", str(tmp_path / "없는 폴더"))


@pytest.mark.skipif(os.name != "nt", reason="PowerShell 스크립트는 Windows 에서만")
def test_windows_script_passes_prompt_intact(tmp_path, monkeypatch):
    """가짜 에이전트(인자를 파일에 적는 exe 대신 .cmd)를 PATH 에 두고, 만들어진 스크립트를 실제로 돌려 인자를 확인"""
    folder = tmp_path / "앨범 폴더 (1)"
    folder.mkdir()
    fake = tmp_path / "bin"
    fake.mkdir()
    out = tmp_path / "got.txt"
    # .cmd shim 은 줄바꿈이 든 인자를 자르는 쪽의 최악 사례
    (fake / "claude.cmd").write_text(f'@echo off\r\ncd > "{out}"\r\necho %* >> "{out}"\r\n', encoding="utf-8")
    monkeypatch.setenv("PATH", str(fake) + os.pathsep + os.environ["PATH"])
    captured = {}

    class FakePopen:
        def __init__(self, cmd, **kw):
            captured["cmd"] = cmd

    with monkeypatch.context() as m:
        m.setattr(subprocess, "Popen", FakePopen)
        A.launch("claude", str(folder))
    cmd = captured["cmd"]
    assert cmd[:2] == ["powershell", "-NoExit"]
    subprocess.run([c for c in cmd if c != "-NoExit"], check=True, timeout=60)
    # 배치 파일은 콘솔 코드페이지(한국어 윈도는 cp949)로 적으므로 ASCII 부분만 비교함
    got = out.read_bytes().decode("mbcs", errors="replace").splitlines()
    assert got[0].strip().endswith("(1)")  # 에이전트가 그 앨범 폴더에서 시작함
    assert "TRCK" in got[1] and "ffprobe" in got[1]  # 프롬프트가 중간에 잘리지 않고 끝까지 넘어감
