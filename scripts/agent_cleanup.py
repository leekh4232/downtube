"""
mp3 앨범을 받은 뒤, 컴퓨터에 설치된 AI 에이전트(Claude Code·Codex·Gemini)를 그 폴더에서 터미널로 열어
'너무 큰 반복 구간 파일 삭제 + 트랙 번호·파일명 번호 다시 정리' 작업을 시킨다.

- 에이전트는 사용자가 지켜보는 터미널에서 대화형으로 돈다. 삭제 같은 위험한 동작은 에이전트의 승인 절차를 그대로 거침
- 프롬프트는 한 줄로 펴서 넘김: npm 으로 깐 에이전트(claude.cmd·codex.cmd)는 줄바꿈이 든 인자를 잘라 먹기 때문.
  같은 이유로 프롬프트에는 큰따옴표·& | < > % ^ ! 같은 쉘 특수문자를 쓰지 않음 (tests/test_agent_cleanup.py 가 지킴)
"""
import os
import shutil
import subprocess
import sys
import tempfile

# 키 → (표시 이름, 실행 파일, 프롬프트를 넘기는 인자 앞부분)
AGENTS = {
    "claude": ("Claude Code", "claude", []),
    "codex": ("Codex", "codex", []),
    "gemini": ("Gemini CLI", "gemini", ["-i"]),  # -i: 프롬프트를 넣고 대화형으로 계속
}

PROMPT = """\
이 폴더는 유튜브 영상을 챕터별 mp3 로 나눠 받은 앨범입니다. 아래 순서대로 정리해 주세요. 이 폴더 안의 mp3 파일만 다루고 폴더 밖과 mp3 가 아닌 파일은 건드리지 마세요.

[1단계 현황 파악]
- 폴더의 mp3 를 파일명 순서대로 모두 나열하고 파일마다 용량, 재생 길이(ffprobe 나 mutagen 으로 확인), 트랙 번호(ID3 TRCK), 제목 태그를 표로 만드세요.

[2단계 반복 구간 파일 찾기]
- 이 영상은 어느 챕터 이후부터 영상이 처음부터 다시 반복되는 매우 긴 구간이 붙어 있는 경우가 있습니다. mp3 로 나누면 그 구간이 다른 곡보다 훨씬 용량이 큰 파일 하나로 나옵니다. 그 파일을 찾으세요.
- 판정 기준: 재생 길이나 용량이 나머지 파일 중앙값의 5배 이상이거나 재생 길이가 1시간 이상인 파일. 같은 곡명이 앞쪽 곡에서 다시 나오는 파일이 있으면 함께 근거로 삼으세요.
- 후보가 없으면 아무것도 삭제하지 말고 표만 보여 주고 3단계로 넘어가세요.
- 후보가 애매하면(기준에 걸쳤지만 앨범의 마지막 정상 곡일 수도 있는 경우) 삭제하지 말고 근거를 보여 주며 저에게 물어보세요.

[3단계 삭제]
- 기준에 분명히 걸린 파일만 삭제하세요. 삭제 전에 지울 파일의 이름, 용량, 재생 길이와 지우는 이유를 먼저 알리세요.

[4단계 번호 다시 매기기]
- 남은 파일을 지금의 파일명 순서 그대로 01부터 빠짐없이 순서대로 다시 번호를 매기세요. 파일명 형식은 '번호 - 곡명.mp3' 이고 번호는 두 자리(남은 곡이 100개 이상이면 세 자리)로 0을 채우세요. 곡명 글자는 바꾸지 마세요. 파일명 앞의 기존 번호만 새 번호로 바꿉니다.
- 파일명이 서로 겹쳐 덮어쓰지 않도록 임시 이름을 거쳐서 바꾸세요.
- 각 파일의 트랙 번호 태그(ID3 TRCK)도 새 번호와 같게 '번호/전체곡수' 형식으로 다시 쓰세요. 제목 앨범 가수 커버 같은 다른 태그는 그대로 두세요. 이미 번호가 모두 맞으면 바꾸지 마세요.

[5단계 확인과 보고]
- 최종 목록을 다시 읽어 파일명 번호가 01부터 끊김 없이 이어지는지, 트랙 번호 태그와 파일명 번호가 같은지 확인하세요.
- 마지막에 한국어로 짧게 보고하세요: 삭제한 파일(이름과 용량), 남은 곡 수, 번호를 바꾼 파일 수.
"""


def flat_prompt():
    """프롬프트를 한 줄로 폄 (모듈 설명 참고)"""
    return " ".join(line.strip() for line in PROMPT.splitlines() if line.strip())


def exe_path(key):
    return shutil.which(AGENTS[key][1])


def installed():
    """PC에 설치돼 있는 에이전트 키 목록 (AGENTS 순서)"""
    return [k for k in AGENTS if exe_path(k)]


def _ps_quote(text):
    return "'" + text.replace("'", "''") + "'"


def _sh_quote(text):
    return "'" + text.replace("'", "'\\''") + "'"


def launch(key, folder):
    """folder 를 현재 폴더로 새 터미널 창을 열어 에이전트에 프롬프트를 넘김. 열지 못하면 RuntimeError"""
    if key not in AGENTS:
        raise RuntimeError(f"알 수 없는 에이전트입니다: {key}")
    if not os.path.isdir(folder):
        raise RuntimeError(f"폴더를 찾을 수 없습니다: {folder}")
    name, exe, pre = AGENTS[key]
    path = exe_path(key)
    if not path:
        raise RuntimeError(f"{name} 가 설치돼 있지 않습니다 ({exe} 명령을 찾지 못했습니다)")
    work = tempfile.mkdtemp(prefix="downtube_agent_")
    prompt_file = os.path.join(work, "prompt.txt")
    with open(prompt_file, "w", encoding="utf-8") as f:
        f.write(flat_prompt())
    if os.name == "nt":
        script = os.path.join(work, "run.ps1")
        lines = [f"$Host.UI.RawUI.WindowTitle = {_ps_quote('downtube 앨범 정리 - ' + name)}",
                 f"Set-Location -LiteralPath {_ps_quote(folder)}",
                 f"$p = Get-Content -Raw -Encoding UTF8 -LiteralPath {_ps_quote(prompt_file)}",
                 f"& {_ps_quote(path)} {' '.join(pre + ['$p'])}"]
        with open(script, "w", encoding="utf-8-sig") as f:  # BOM: PowerShell 5.1 이 한글 경로를 올바로 읽게
            f.write("\n".join(lines) + "\n")
        # 앱이 Popen 에 CREATE_NO_WINDOW 를 기본으로 거는 것을 이 창만 새 콘솔로 덮어씀
        subprocess.Popen(["powershell", "-NoExit", "-ExecutionPolicy", "Bypass", "-File", script],
                         cwd=folder, creationflags=0x00000010)  # CREATE_NEW_CONSOLE
        return
    script = os.path.join(work, "run.command")
    args = " ".join(_sh_quote(a) for a in pre)
    with open(script, "w", encoding="utf-8") as f:
        f.write("#!/bin/bash\n"
                f"cd {_sh_quote(folder)} || exit 1\n"
                f"{_sh_quote(path)} {args} \"$(cat {_sh_quote(prompt_file)})\"\n"
                "exec \"${SHELL:-/bin/bash}\" -l\n")
    os.chmod(script, 0o755)
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-a", "Terminal", script])
        return
    for term in (["x-terminal-emulator", "-e"], ["gnome-terminal", "--"], ["konsole", "-e"], ["xterm", "-e"]):
        if shutil.which(term[0]):
            subprocess.Popen(term + [script])
            return
    raise RuntimeError("열 수 있는 터미널 프로그램을 찾지 못했습니다")
