# -*- coding: utf-8 -*-
"""
유튜브 받기: 유튜브 영상·재생목록을 mp3·mp4로 받는 데스크톱 앱 (macOS·Windows, PySide6)

창 하나에서 주소 추가 → 항목별 설정 → 저장 방식 → 받기·진행률 → 결과 확인까지 하고, 앱을 끌 때까지 계속 씀.
받기·변환·분할·병합·앨범 묶기·태그는 scripts/job.py·downtube.py 엔진을 그대로 씀.

  python tube_app.py [URL ...]          실행 (주소를 주면 바로 목록에 넣음)
  python tube_app.py --selftest [파일]   화면 없이 모듈·엔진·창 생성을 점검 (빌드 확인용)
  python tube_app.py --self-update [파일] 화면 없이 새 버전을 받아 바꾸고 다시 실행 (자동 업데이트 확인용)
  python tube_app.py --make-icon 파일    앱 아이콘 png 만들기 (빌드용)
  python tube_app.py job fetch|run|status …  창 없이 scripts/job.py 를 실행 (뒤의 인자는 그대로 넘김)
  python tube_app.py verify 결과.json|파일|폴더 …  창 없이 scripts/verify.py 를 실행
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from string import Template
from urllib.parse import parse_qs, urlencode, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
if not getattr(sys, "frozen", False):
    sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "scripts")))
    sys.path.insert(0, HERE)

import deps  # noqa: E402
import updater  # noqa: E402

APP_NAME = "유튜브 받기"
APP_VERSION = "1.3.0"  # 릴리스 태그(vX.Y.Z)와 같아야 함. 자동 업데이트가 이 값과 최신 릴리스를 비교함
HOMEPAGE = "https://downtube.hossam.kr"
SOURCE_URL = "https://github.com/leekh4232/downtube"
LOG_FILE = os.path.join(deps.DATA, "app.log")
# 첫 인자가 job·verify 이면 창을 띄우지 않고 scripts 의 그 도구를 실행함 (뒤의 인자는 그대로 넘김)
# 스킬이나 스크립트가 파이썬 없이 실행 파일 하나로 받기 엔진과 결과물 점검을 쓰게 하려는 것
TOOL = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in ("job", "verify") else None


def prepare_process():
    """창 앱으로 실행될 때의 준비: 로그 파일, Windows 콘솔 창 숨김, 도구 경로"""
    os.makedirs(deps.DATA, exist_ok=True)
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 5_000_000:
            os.replace(LOG_FILE, LOG_FILE + ".old")
    except OSError:
        pass
    if TOOL:
        # 도구의 출력은 부른 쪽이 읽음. 받는 곳이 없으면(Windows exe를 파일·파이프 없이 실행) 버림
        for name in ("stdout", "stderr"):
            stream = getattr(sys, name)
            if stream is None:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            else:
                try:
                    stream.reconfigure(encoding="utf-8", line_buffering=True)
                except (AttributeError, ValueError):
                    pass
    # 창 앱(특히 Windows exe)은 stdout이 없어 엔진의 print가 오류를 냄 → 로그 파일로 보냄
    elif sys.stdout is None or sys.stderr is None or getattr(sys, "frozen", False):
        f = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = f
    if os.name == "nt":
        # ffmpeg·ffprobe·node를 부를 때마다 검은 콘솔 창이 깜빡이지 않게 함
        orig = subprocess.Popen.__init__

        def init(self, *a, **k):
            if not k.get("creationflags"):
                k["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
            orig(self, *a, **k)

        subprocess.Popen.__init__ = init
    deps.setup_path()


if "--make-icon" not in sys.argv:
    prepare_process()
YTDLP_VERSION = deps.activate_ytdlp()  # 받아 둔 새 yt-dlp가 있으면 import 전에 경로를 앞에 둠

import agent_cleanup  # noqa: E402
import downtube as dt  # noqa: E402
import job  # noqa: E402


def run_tool(name, args):
    """창 없이 scripts 의 도구를 실행하고 종료 코드를 돌려줌"""
    if name == "verify":
        import verify
        if not args:
            print(verify.__doc__)
            return 2
        return verify.main(args)
    if getattr(sys, "frozen", False):
        # 실행 파일에는 웹 팝업 화면(assets)이 들어 있지 않음. 설정은 앱 창에서 받고 진행 창은 띄우지 않음
        if args[:1] == ["ask"]:
            print("ask 는 실행 파일에서 쓸 수 없습니다. 주소와 설정은 앱 창에서 받습니다.", file=sys.stderr)
            return 2
        if args[:1] == ["run"]:
            args = args + ["--progress", "none"]
    sys.argv = ["downtube job"] + args
    job.main()
    return 0


if TOOL:
    sys.exit(run_tool(TOOL, sys.argv[2:]))

from yt_dlp import YoutubeDL  # noqa: E402

from PySide6.QtCore import QObject, QPoint, QProcess, QRectF, QSettings, Qt, QTimer, QUrl, Signal  # noqa: E402
from PySide6.QtGui import (QAction, QBrush, QColor, QDesktopServices, QFont, QGuiApplication, QIcon,  # noqa: E402
                           QKeySequence, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap,
                           QPolygon, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox,  # noqa: E402
                               QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QRadioButton, QScrollArea, QSpinBox, QSplitter, QStackedWidget,
                               QStyle, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QTabWidget,
                               QVBoxLayout, QWidget)

# 항목 상태
LOADING, READY, BLOCKED, QUEUED, RUNNING, DONE, FAILED, STOPPED = (
    "loading", "ready", "blocked", "queued", "running", "done", "failed", "stopped")
RUNNABLE = (READY, FAILED, STOPPED, DONE)
EDITABLE = (READY, FAILED, STOPPED, DONE)

COOKIE_BROWSERS = [("사용 안 함 (권장)", "")] + (
    [("Safari", "safari")] if sys.platform == "darwin" else []) + [
    ("Chrome", "chrome"), ("Edge", "edge"), ("Firefox", "firefox"), ("Brave", "brave"), ("Whale", "whale")]

# ==========================================================
# 오류 문구
# ==========================================================

ERRORS = [
    (r"Sign in to confirm you.?re not a bot|not a bot", "유튜브가 로봇이 아닌지 확인을 요구합니다",
     "저장 탭의 '로그인 정보를 가져올 브라우저'에서 유튜브에 로그인한 브라우저를 고른 뒤 다시 받아 주세요"),
    (r"confirm your age|age.restricted|inappropriate for some users", "연령 제한 영상입니다",
     "저장 탭에서 유튜브에 로그인한 브라우저를 고르면 받을 수 있습니다"),
    (r"Private video", "비공개 영상입니다", ""),
    (r"members.only|Join this channel", "채널 회원 전용 영상입니다", "회원으로 로그인한 브라우저를 고르면 받을 수 있습니다"),
    (r"live event will begin|Premieres in|is_upcoming", "아직 시작하지 않은 라이브·최초 공개입니다", "시작한 뒤에 받아 주세요"),
    (r"Video unavailable|This video is (?:not available|unavailable)|has been removed|account associated", "볼 수 없는 영상입니다",
     "삭제됐거나 이 지역에서 막힌 영상입니다"),
    (r"HTTP Error 429|Too Many Requests", "요청이 너무 많아 유튜브가 잠시 막았습니다", "몇 분 뒤 다시 받거나 동시 작업 수를 줄여 주세요"),
    (r"HTTP Error 403|Forbidden", "유튜브가 받기를 거절했습니다 (403, 3번 다시 시도함)",
     "도구 메뉴에서 yt-dlp를 업데이트하고, node가 준비됐는지 확인해 주세요"),
    (r"Requested format is not available", "고른 화질·코덱의 영상이 없습니다", "화질을 '최고'로 바꿔 다시 받아 주세요"),
    (r"could not find .* cookies|cookies? database|Operation not permitted.*Cookies|failed to decrypt|"
     r"Could not copy .*cookie", "브라우저 로그인 정보를 읽지 못했습니다",
     "Safari는 시스템 설정 > 개인정보 보호 > 전체 디스크 접근 권한에 이 앱을 넣어야 합니다. "
     "Windows의 Chrome·Edge는 브라우저를 모두 닫고 다시 시도해 주세요"),
    (r"Errno 28|No space left|디스크 공간", "디스크 공간이 모자랍니다", "저장 폴더나 임시 폴더의 공간을 비워 주세요"),
    (r"Errno 13|Permission denied|Access is denied", "파일을 쓸 권한이 없습니다",
     "저장 폴더를 바꾸거나, 그 파일을 연 프로그램을 닫아 주세요"),
    (r"WinError 32|being used by another process", "다른 프로그램이 파일을 쓰고 있습니다",
     "Dropbox·백신 등이 잡고 있을 수 있습니다. 잠시 뒤 다시 받아 주세요"),
    (r"getaddrinfo|Name or service not known|Network is unreachable|timed out|Connection (reset|refused|aborted)|"
     r"Temporary failure in name resolution|RemoteDisconnected", "네트워크 연결이 끊겼습니다", "인터넷 연결을 확인하고 다시 받아 주세요"),
    (r"ffprobe|ffmpeg.*(not found|No such file)|\[WinError 2\]|No such file or directory: 'ffmpeg'",
     "ffmpeg를 찾지 못했습니다", "도구 메뉴에서 필수 도구를 설치해 주세요"),
    (r"Unsupported URL", "지원하지 않는 주소입니다", ""),
    (r"Incomplete YouTube ID|is not a valid URL", "주소가 잘못됐습니다", "주소를 다시 복사해 넣어 주세요"),
]


def friendly(err):
    """엔진 오류 → (짧은 설명, 도움말)"""
    msg = str(err)
    for pat, short, hint in ERRORS:
        if re.search(pat, msg, re.IGNORECASE | re.DOTALL):
            return short, hint
    line = re.sub(r"^(ERROR:\s*)?(\[[^\]]+\]\s*)?([\w-]{11}:\s*)?", "", msg.strip().splitlines()[-1] if msg.strip() else "")
    return (line[:160] or "알 수 없는 오류"), ""


# ==========================================================
# 주소
# ==========================================================

URL_RE = re.compile(r"(?:https?://)?(?:[\w-]+\.)*(?:youtube\.com|youtu\.be|youtube-nocookie\.com)/[^\s\"'<>]+"
                    r"|https?://[^\s\"'<>]+", re.IGNORECASE)


def extract_urls(text):
    out = []
    for m in URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(").,;]>")
        if not u.lower().startswith("http"):
            u = "https://" + u
        if u not in out:
            out.append(u)
    return out


def video_and_list(url):
    p = urlparse(url)
    q = parse_qs(p.query)
    v = (q.get("v") or [None])[0]
    if not v and p.netloc.lower().endswith("youtu.be"):
        v = p.path.strip("/").split("/")[0] or None
    if not v:
        m = re.match(r"/(?:shorts|live|embed)/([\w-]{11})", p.path)
        v = m.group(1) if m else None
    return v, (q.get("list") or [None])[0]


def url_key(url):
    v, lst = video_and_list(url)
    return f"v:{v}" if v else (f"l:{lst}" if lst else url.rstrip("/"))


def only_video(url):
    v, _ = video_and_list(url)
    return f"https://www.youtube.com/watch?{urlencode({'v': v})}"


def only_list(url):
    return f"https://www.youtube.com/playlist?{urlencode({'list': video_and_list(url)[1]})}"


def human_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f}{unit}" if unit in ("B", "KB") else f"{n:.1f}{unit}"
        n /= 1024


def fmt_dur(sec):
    return job.fmt_time(sec) if sec else "-"


# ==========================================================
# 테마
# ==========================================================

THEMES = {
    "light": dict(bg="#f3f4f6", surface="#ffffff", surface2="#f1f2f5", border="#e3e5e9", text="#16181b",
                  sub="#5f6672", faint="#9aa1ab", accent="#e5383b", accent_hover="#cc2d30", accent_soft="#fdecec",
                  ok="#15803d", ok_soft="#e8f6ed", warn="#b45309", warn_soft="#fdf4e3", err="#d42b2b",
                  err_soft="#fdeeee", info_soft="#eef3fd", info="#2f5fd0", track="#e6e8ec", sel="#fbe9e9",
                  hover="#f7f8fa"),
    "dark": dict(bg="#0e1012", surface="#16181b", surface2="#1e2125", border="#2a2e34", text="#e9ebee",
                 sub="#a0a6ae", faint="#6c727a", accent="#ef4444", accent_hover="#f25f5f", accent_soft="#3a1d1e",
                 ok="#4ade80", ok_soft="#12261a", warn="#fbbf24", warn_soft="#2b2412", err="#f87171",
                 err_soft="#2f1819", info_soft="#162036", info="#7aa2f7", track="#2a2e34", sel="#2a1c1d",
                 hover="#1b1e22"),
}

QSS = Template("""
* { font-size: 13px; }
QWidget { color: $text; }
QMainWindow, QWidget#root { background: $bg; }
QFrame#card { background: $surface; border: 1px solid $border; border-radius: 14px; }
QLabel { background: transparent; }
QLabel#h1 { font-size: 19px; font-weight: 700; }
QLabel#h2 { font-size: 15px; font-weight: 700; }
QLabel#sub { color: $sub; }
QLabel#section { color: $sub; font-size: 11px; font-weight: 700; }
QLabel#hint { color: $faint; font-size: 12px; }
QLabel#ok { color: $ok; } QLabel#err { color: $err; } QLabel#warn { color: $warn; }
QLabel#chip { background: $surface2; border: 1px solid $border; border-radius: 10px; padding: 3px 10px; color: $sub;
              font-size: 12px; font-weight: 600; }
QLabel#chip[tone="ok"] { color: $ok; } QLabel#chip[tone="err"] { color: $err; border-color: $err; }
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {
    background: $surface2; border: 1px solid $border; border-radius: 9px; padding: 7px 10px;
    selection-background-color: $accent; selection-color: white; }
QPlainTextEdit { padding: 6px 8px; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus { border: 1px solid $accent; }
QLineEdit:disabled, QPlainTextEdit:disabled, QComboBox:disabled, QSpinBox:disabled { color: $faint; }
QLineEdit#url { font-size: 14px; padding: 10px 14px; border-radius: 11px; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView { background: $surface; border: 1px solid $border; outline: 0; padding: 4px;
    selection-background-color: $accent_soft; selection-color: $text; }
QSpinBox::up-button, QSpinBox::down-button { width: 18px; border: none; }
QPushButton { background: $surface2; border: 1px solid $border; border-radius: 9px; padding: 7px 14px;
    font-weight: 600; }
QPushButton:hover { border-color: $faint; }
QPushButton:disabled { color: $faint; }
QPushButton[kind="primary"] { background: $accent; border: 1px solid $accent; color: white; padding: 9px 20px; }
QPushButton[kind="primary"]:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton[kind="primary"]:disabled { background: $track; border-color: $track; color: $faint; }
QPushButton[kind="ghost"] { background: transparent; border: none; color: $sub; padding: 6px 10px; }
QPushButton[kind="ghost"]:hover { color: $text; background: $surface2; }
QPushButton[kind="ghost"]:disabled { color: $faint; }
QPushButton[kind="danger"] { color: $err; }
QPushButton[kind="danger"]:hover { border-color: $err; }
QPushButton[kind="danger"]:disabled { color: $faint; }
QFrame#segbox { background: $surface2; border: 1px solid $border; border-radius: 10px; }
QPushButton[seg="true"] { background: transparent; border: 1px solid transparent; border-radius: 8px;
    padding: 5px 14px; color: $sub; }
QPushButton[seg="true"]:checked { background: $surface; color: $text; border: 1px solid $border; }
QPushButton[seg="true"]:disabled { color: $faint; }
QFrame#radiocard { background: $surface2; border: 1px solid $border; border-radius: 11px; }
QFrame#radiocard[on="true"] { background: $accent_soft; border: 1px solid $accent; }
QTableWidget { background: $surface; border: none; outline: 0; gridline-color: transparent;
    selection-background-color: $sel; selection-color: $text; alternate-background-color: $hover; }
QTableWidget::item { border-bottom: 1px solid $border; padding: 0 4px; }
QHeaderView::section { background: $surface; color: $sub; border: none; border-bottom: 1px solid $border;
    padding: 8px 6px; font-size: 12px; font-weight: 700; }
QTableCornerButton::section { background: $surface; border: none; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: transparent; color: $sub; padding: 9px 14px; border: none;
    border-bottom: 2px solid transparent; font-weight: 700; }
QTabBar::tab:selected { color: $text; border-bottom: 2px solid $accent; }
QTabBar::tab:hover { color: $text; }
QProgressBar { background: $track; border: none; border-radius: 5px; max-height: 10px; min-height: 10px;
    color: transparent; }
QProgressBar::chunk { background: $accent; border-radius: 5px; }
QProgressBar#thin { max-height: 4px; min-height: 4px; border-radius: 2px; }
QProgressBar#thin::chunk { border-radius: 2px; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: $border; border-radius: 4px; min-height: 30px; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: $border; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { width: 0; height: 0;
    background: none; }
QFrame#banner { border-radius: 12px; border: 1px solid $border; background: $surface; }
QFrame#banner[tone="ok"] { background: $ok_soft; border-color: $ok; }
QFrame#banner[tone="warn"] { background: $warn_soft; border-color: $warn; }
QFrame#banner[tone="err"] { background: $err_soft; border-color: $err; }
QFrame#banner[tone="info"] { background: $info_soft; border-color: $info; }
QListWidget { background: $surface2; border: 1px solid $border; border-radius: 9px; }
QMenu { background: $surface; border: 1px solid $border; border-radius: 10px; padding: 6px; }
QMenu::item { padding: 7px 18px; border-radius: 6px; }
QMenu::item:selected { background: $accent_soft; }
QMenu::item:disabled { color: $faint; }
QMenu::separator { height: 1px; background: $border; margin: 5px 8px; }
QToolTip { background: $surface; color: $text; border: 1px solid $border; padding: 6px; border-radius: 6px; }
QSplitter::handle { background: transparent; }
QCheckBox { spacing: 8px; }
""")


def apply_theme(app, mode):
    if mode == "system":
        dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    else:
        dark = mode == "dark"
    t = THEMES["dark" if dark else "light"]
    pal = QPalette()
    for role, key in ((QPalette.Window, "bg"), (QPalette.Base, "surface2"), (QPalette.AlternateBase, "hover"),
                      (QPalette.Text, "text"), (QPalette.WindowText, "text"), (QPalette.Button, "surface2"),
                      (QPalette.ButtonText, "text"), (QPalette.Highlight, "accent"), (QPalette.ToolTipBase, "surface"),
                      (QPalette.ToolTipText, "text"), (QPalette.PlaceholderText, "faint"), (QPalette.Mid, "border")):
        pal.setColor(role, QColor(t[key]))
    pal.setColor(QPalette.HighlightedText, QColor("white"))
    app.setPalette(pal)
    app.setStyleSheet(QSS.substitute(t))
    app.setProperty("theme", t)
    return t


def theme():
    return QApplication.instance().property("theme") or THEMES["light"]


def repolish(w):
    w.style().unpolish(w)
    w.style().polish(w)


def make_icon_pixmap(size=256):
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    s = size
    g = QLinearGradient(0, 0, s, s)
    g.setColorAt(0, QColor("#ff5f57"))
    g.setColorAt(1, QColor("#c81e2b"))
    path = QPainterPath()
    path.addRoundedRect(QRectF(s * 0.06, s * 0.06, s * 0.88, s * 0.88), s * 0.22, s * 0.22)
    p.fillPath(path, QBrush(g))
    pen = QPen(QColor("white"), s * 0.085, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    cx = s / 2
    p.drawLine(int(cx), int(s * 0.25), int(cx), int(s * 0.60))
    p.drawPolyline(QPolygon([QPoint(int(s * 0.34), int(s * 0.46)), QPoint(int(cx), int(s * 0.62)),
                             QPoint(int(s * 0.66), int(s * 0.46))]))
    p.drawLine(int(s * 0.30), int(s * 0.75), int(s * 0.70), int(s * 0.75))
    p.end()
    return pm


# ==========================================================
# 작은 위젯
# ==========================================================

def card():
    f = QFrame()
    f.setObjectName("card")
    return f


def label(text="", name=None, wrap=False):
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    return lb


def button(text, kind=None, tip=None):
    b = QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    if tip:
        b.setToolTip(tip)
    b.setCursor(Qt.PointingHandCursor)
    return b


class Segmented(QFrame):
    """좁은 칸에 쓰는 선택 단추 묶음"""
    changed = Signal(object)

    def __init__(self, options):
        super().__init__()
        self.setObjectName("segbox")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.values = []
        for text, value in options:
            b = QPushButton(text)
            b.setProperty("seg", "true")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.group.addButton(b, len(self.values))
            self.values.append(value)
            lay.addWidget(b)
        self.group.idClicked.connect(lambda i: self.changed.emit(self.values[i]))

    def value(self):
        i = self.group.checkedId()
        return self.values[i] if i >= 0 else None

    def set_value(self, v):
        for i, val in enumerate(self.values):
            if val == v:
                self.group.button(i).setChecked(True)
                return
        b = self.group.checkedButton()
        if b:  # 여러 항목의 값이 다르면 아무것도 고르지 않은 상태로
            self.group.setExclusive(False)
            b.setChecked(False)
            self.group.setExclusive(True)


class Banner(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("banner")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 10, 10)
        lay.setSpacing(10)
        self.icon = label("", "h2")
        self.icon.setFixedWidth(22)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = label("", "h2", wrap=True)
        self.title.setStyleSheet("font-size:14px;")
        self.text = label("", "sub", wrap=True)
        col.addWidget(self.title)
        col.addWidget(self.text)
        self.bar = QProgressBar()
        self.bar.setObjectName("thin")
        self.bar.setTextVisible(False)
        self.bar.hide()
        col.addWidget(self.bar)
        lay.addWidget(self.icon, 0, Qt.AlignTop)
        lay.addLayout(col, 1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(6)
        lay.addLayout(self.actions)
        close = button("✕", "ghost", "닫기")
        close.clicked.connect(self.hide)
        self.close_btn = close
        lay.addWidget(close, 0, Qt.AlignTop)
        self.hide()

    def show_msg(self, tone, title, text="", actions=(), closable=True):
        icons = {"ok": "✓", "warn": "!", "err": "!", "info": "i"}
        self.setProperty("tone", tone)
        repolish(self)
        self.icon.setText(icons.get(tone, ""))
        self.icon.setStyleSheet(f"color:{theme()[tone if tone != 'info' else 'info']}; font-size:16px; font-weight:800;")
        self.title.setText(title)
        self.text.setText(text)
        self.text.setVisible(bool(text))
        while self.actions.count():
            w = self.actions.takeAt(0).widget()
            if w:
                w.deleteLater()
        for text_, fn, kind in actions:
            b = button(text_, kind)
            b.clicked.connect(fn)
            self.actions.addWidget(b)
        self.close_btn.setVisible(closable)
        self.bar.hide()
        self.show()


class UrlEdit(QLineEdit):
    """여러 줄 주소를 붙여 넣어도 줄바꿈을 빈칸으로 바꿔 받음"""

    def keyPressEvent(self, e):
        if e.matches(QKeySequence.Paste):
            self.insert(re.sub(r"\s+", " ", QGuiApplication.clipboard().text()))
            return
        super().keyPressEvent(e)


# ==========================================================
# 목록 그리기
# ==========================================================

ROLE = Qt.UserRole + 1


class TitleDelegate(QStyledItemDelegate):
    def paint(self, p, opt, index):
        d = index.data(ROLE) or {}
        self.initStyleOption(opt, index)
        opt.text = ""
        QApplication.style().drawControl(QStyle.CE_ItemViewItem, opt, p, opt.widget)
        t = theme()
        r = opt.rect.adjusted(8, 7, -8, -7)
        p.save()
        f = QFont(opt.font)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(t["text"] if d.get("state") != BLOCKED else t["faint"]))
        fm = p.fontMetrics()
        p.drawText(r.x(), r.y() + fm.ascent(), fm.elidedText(d.get("title", ""), Qt.ElideRight, r.width()))
        f.setBold(False)
        f.setPointSizeF(max(8.0, opt.font.pointSizeF() - 1.5))
        p.setFont(f)
        fm2 = p.fontMetrics()
        y = r.bottom() - fm2.descent()
        x = r.x()
        sub = d.get("sub", "")
        note, tone = d.get("note", ""), d.get("tone", "sub")
        if sub:
            p.setPen(QColor(t["sub"]))
            s = fm2.elidedText(sub, Qt.ElideRight, r.width() if not note else int(r.width() * 0.5))
            p.drawText(x, y, s)
            x += fm2.horizontalAdvance(s) + 8
        if note:
            p.setPen(QColor(t.get(tone, t["sub"])))
            p.drawText(x, y, fm2.elidedText(("· " if sub else "") + note, Qt.ElideRight, r.right() - x))
        p.restore()


class ProgressDelegate(QStyledItemDelegate):
    def paint(self, p, opt, index):
        d = index.data(ROLE) or {}
        self.initStyleOption(opt, index)
        opt.text = ""
        QApplication.style().drawControl(QStyle.CE_ItemViewItem, opt, p, opt.widget)
        t = theme()
        r = opt.rect.adjusted(8, 0, -12, 0)
        state, pct, text = d.get("state"), d.get("pct", 0), d.get("label", "")
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont(opt.font)
        p.setFont(f)
        fm = p.fontMetrics()
        if state == RUNNING:
            p.setPen(QColor(t["sub"]))
            p.drawText(r.x(), r.center().y() - 4, fm.elidedText(text, Qt.ElideRight, r.width() - 44))
            p.setPen(QColor(t["text"]))
            p.drawText(QRectF(r.right() - 44, r.center().y() - 4 - fm.ascent(), 44, fm.height()),
                       Qt.AlignRight, f"{pct:.0f}%")
            bar = QRectF(r.x(), r.center().y() + 4, r.width(), 6)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["track"]))
            p.drawRoundedRect(bar, 3, 3)
            if pct > 0:
                p.setBrush(QColor(t["accent"]))
                p.drawRoundedRect(QRectF(bar.x(), bar.y(), max(6, bar.width() * min(pct, 100) / 100), 6), 3, 3)
        else:
            color = {DONE: "ok", FAILED: "err", BLOCKED: "err", STOPPED: "warn", QUEUED: "info"}.get(state, "sub")
            dot = {DONE: "●", FAILED: "●", BLOCKED: "●", STOPPED: "●", QUEUED: "○", LOADING: "◌", READY: "○"}.get(state, "")
            p.setPen(QColor(t[color]))
            p.drawText(r, Qt.AlignVCenter | Qt.AlignLeft, fm.elidedText(f"{dot} {text}", Qt.ElideRight, r.width()))
        p.restore()


# ==========================================================
# 오른쪽: 항목 설정
# ==========================================================

def form_row(grid, row, text, widget, hint=None):
    lb = label(text, "sub")
    grid.addWidget(lb, row, 0, Qt.AlignTop if isinstance(widget, QPlainTextEdit) else Qt.AlignVCenter)
    grid.addWidget(widget, row, 1)
    if hint:
        grid.addWidget(label(hint, "hint", wrap=True), row + 1, 1)
    return lb


class ItemPanel(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.sel = []
        self.binding = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)

        empty = QWidget()
        el = QVBoxLayout(empty)
        el.addStretch()
        e1 = label("항목을 고르면 여기서 설정합니다", "h2")
        e1.setAlignment(Qt.AlignCenter)
        e2 = label("형식·화질·저장 이름·챕터를 항목마다 바꿀 수 있습니다.\n여러 항목을 고르면 함께 바뀝니다.", "sub")
        e2.setAlignment(Qt.AlignCenter)
        el.addWidget(e1)
        el.addWidget(e2)
        el.addStretch()
        self.stack.addWidget(empty)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        scroll.setWidget(body)
        self.stack.addWidget(scroll)
        v = QVBoxLayout(body)
        v.setContentsMargins(4, 6, 8, 8)
        v.setSpacing(12)

        self.head = label("", "h2", wrap=True)
        self.headsub = label("", "hint", wrap=True)
        self.headsub.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.head)
        v.addWidget(self.headsub)
        self.lock_note = label("", "warn", wrap=True)
        v.addWidget(self.lock_note)

        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(10)
        g.setColumnStretch(1, 1)
        self.fmt = Segmented([("mp3 음원", "mp3"), ("mp4 영상", "mp4")])
        self.fmt.changed.connect(self.on_fmt)
        form_row(g, 0, "형식", self.fmt)
        self.name = QLineEdit()
        self.name.setClearButtonEnabled(True)
        self.name.textEdited.connect(lambda s: self.apply("custom_title", s))
        self.name_lb = form_row(g, 1, "저장 이름", self.name)
        self.quality = QComboBox()
        self.quality.addItems([q + (" (권장)" if q == "최고" else "") for q in job.VIDEO_QUALITIES])
        self.quality.activated.connect(lambda i: self.apply("quality", job.VIDEO_QUALITIES[i]))
        self.quality_lb = form_row(g, 2, "화질", self.quality)
        self.codec = QComboBox()
        self.codec.addItems([c + (" (권장)" if i == 0 else "") for i, c in enumerate(job.VIDEO_CODECS)])
        self.codec.activated.connect(lambda i: self.apply("codec", i))
        self.codec_lb = form_row(g, 3, "코덱", self.codec)
        self.cover = QCheckBox("썸네일을 앨범 커버로 넣기 (권장)")
        self.cover.clicked.connect(lambda c: self.apply("cover", bool(c)))
        self.cover_lb = form_row(g, 4, "커버", self.cover)
        self.chmode = QComboBox()
        self.chmode.addItems(job.CHAPTER_MODES)
        self.chmode.activated.connect(lambda i: self.apply("chapter_mode", i))
        form_row(g, 5, "챕터", self.chmode)
        self.accurate = QCheckBox("정확하게 자르기 (다시 인코딩, 느림)")
        self.accurate.setToolTip("끄면 재인코딩 없이 빨리 자르지만 시작점이 몇 초 당겨질 수 있습니다")
        self.accurate.clicked.connect(lambda c: self.apply("accurate_split", bool(c)))
        self.accurate_lb = form_row(g, 6, "", self.accurate)
        v.addLayout(g)

        chead = QHBoxLayout()
        chead.addWidget(label("챕터 목록", "section"))
        chead.addStretch()
        self.reset = button("유튜브 챕터로 되돌리기", "ghost")
        self.reset.clicked.connect(self.on_reset)
        chead.addWidget(self.reset)
        v.addLayout(chead)
        self.chtext = QPlainTextEdit()
        self.chtext.setPlaceholderText("00:00 가수 - 곡명\n03:45 가수 - 곡명\n…  (한 줄에 하나, 'MM:SS 제목' 또는 'H:MM:SS 제목')")
        self.chtext.setMinimumHeight(170)
        f = QFont("Menlo" if sys.platform == "darwin" else "Consolas")
        f.setStyleHint(QFont.Monospace)
        self.chtext.setFont(f)
        self.chtext.textChanged.connect(self.on_chtext)
        v.addWidget(self.chtext)
        self.chmsg = label("", "hint", wrap=True)
        v.addWidget(self.chmsg)
        v.addWidget(label("저장될 이름 미리보기", "section"))
        self.preview = label("", "sub", wrap=True)
        self.preview.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.preview)
        v.addStretch()

    # ---------------------------------------------
    def bind(self, items):
        self.sel = items
        if not items:
            self.stack.setCurrentIndex(0)
            return
        self.stack.setCurrentIndex(1)
        self.binding = True
        it = items[0]
        many = len(items) > 1
        editable = all(x["state"] in EDITABLE for x in items)
        if many:
            self.head.setText(f"{len(items)}개 항목")
            self.headsub.setText("여기서 바꾼 설정이 고른 항목 모두에 들어갑니다")
        else:
            self.head.setText(it.get("title") or it["url"])
            self.headsub.setText(f"{it.get('uploader') or ''}  ·  {fmt_dur(it.get('duration'))}  ·  {it['url']}")
        locks = {LOADING: "정보를 가져오는 중이라 아직 바꿀 수 없습니다", BLOCKED: "받을 수 없는 항목입니다",
                 QUEUED: "받는 중인 항목은 바꿀 수 없습니다", RUNNING: "받는 중인 항목은 바꿀 수 없습니다"}
        lock = next((locks[x["state"]] for x in items if x["state"] in locks), "")
        self.lock_note.setText(lock)
        self.lock_note.setVisible(bool(lock))
        same = lambda k: len({str(x.get(k)) for x in items}) == 1  # noqa: E731
        self.fmt.set_value(it["fmt"] if same("fmt") else None)
        self.name.setText(it.get("custom_title", "") if not many else "")
        self.name.setPlaceholderText("비우면 영상 제목" if not many else "여러 항목은 각각 정함")
        self.name.setEnabled(editable and not many)
        self.quality.setCurrentIndex(job.VIDEO_QUALITIES.index(it["quality"]) if it["quality"] in job.VIDEO_QUALITIES else 0)
        self.codec.setCurrentIndex(int(it.get("codec") or 0))
        self.cover.setChecked(bool(it.get("cover", True)))
        rec = job.default_chapter_mode(it["fmt"], it.get("yt_chapters"))
        for i, m in enumerate(job.CHAPTER_MODES):
            self.chmode.setItemText(i, m + (" (권장)" if i == rec and not many else ""))
        self.chmode.setCurrentIndex(int(it.get("chapter_mode") or 0))
        self.accurate.setChecked(bool(it.get("accurate_split")))
        self.chtext.setPlainText(it.get("chapter_text", "") if not many else "")
        self.chtext.setEnabled(editable and not many)
        self.chtext.setPlaceholderText("여러 항목을 고르면 챕터 목록은 고칠 수 없습니다" if many else
                                       "00:00 가수 - 곡명\n03:45 가수 - 곡명\n…  (한 줄에 하나)")
        self.reset.setEnabled(editable and not many and bool(it.get("yt_chapters")))
        for w in (self.fmt, self.quality, self.codec, self.cover, self.chmode, self.accurate):
            w.setEnabled(editable)
        self.binding = False
        self.refresh_visibility()
        self.refresh_chapters()

    def refresh_visibility(self):
        fmts = {x["fmt"] for x in self.sel}
        mp4, mp3 = "mp4" in fmts, "mp3" in fmts
        for w in (self.quality, self.quality_lb, self.codec, self.codec_lb):
            w.setVisible(mp4)
        self.cover.setVisible(mp3)
        self.cover_lb.setVisible(mp3)
        split = any(x.get("chapter_mode") == 2 for x in self.sel)
        self.accurate.setVisible(mp4 and split)
        self.accurate_lb.setVisible(mp4 and split)

    def apply(self, key, value):
        if self.binding:
            return
        for it in self.sel:
            if it["state"] in EDITABLE:
                it[key] = value
                self.win.refresh_row(it)
        self.refresh_visibility()
        if key in ("chapter_mode", "custom_title", "fmt"):
            self.refresh_chapters()

    def on_fmt(self, fmt):
        if self.binding:
            return
        for it in self.sel:
            if it["state"] not in EDITABLE or it["fmt"] == fmt:
                continue
            # 챕터 방식을 손대지 않았으면 새 형식의 권장값으로 바꿈
            if it.get("chapter_mode") == job.default_chapter_mode(it["fmt"], it.get("yt_chapters")):
                it["chapter_mode"] = job.default_chapter_mode(fmt, it.get("yt_chapters"))
            it["fmt"] = fmt
            self.win.refresh_row(it)
        self.bind(self.sel)
        self.win.save_panel.refresh()

    def on_reset(self):
        if len(self.sel) == 1:
            self.chtext.setPlainText(self.sel[0].get("yt_chapters", ""))

    def on_chtext(self):
        if self.binding or len(self.sel) != 1 or self.sel[0]["state"] not in EDITABLE:
            return
        it = self.sel[0]
        it["chapter_text"] = self.chtext.toPlainText()
        self.win.refresh_row(it)
        self.refresh_chapters()

    def refresh_chapters(self):
        """챕터 목록 점검과 저장될 파일 이름 미리보기"""
        if len(self.sel) != 1:
            self.chmsg.setText("")
            self.preview.setText("")
            return
        it = self.sel[0]
        text = it.get("chapter_text", "")
        name = dt.sanitize(it.get("custom_title") or it.get("title") or "untitled")
        ext = it["fmt"]
        if not text.strip():
            self.chmsg.setObjectName("hint")
            self.chmsg.setText("챕터가 없습니다. 위 칸에 'MM:SS 제목' 줄을 넣으면 챕터로 씁니다.")
            repolish(self.chmsg)
            self.preview.setText(f"{name}.{ext}")
            return
        try:
            chapters = job.parse_chapters(text, it.get("duration") or None)
        except ValueError as e:
            self.chmsg.setObjectName("err")
            self.chmsg.setText(f"챕터 목록 오류: {e}")
            repolish(self.chmsg)
            self.preview.setText("")
            return
        mode = it.get("chapter_mode") or 0
        if mode == 2:
            chapters, bare = dt.split_bare_chapters(chapters)
            names = [f"{i:0{max(2, len(str(len(chapters))))}d} - {dt.sanitize(t)}.{ext}" for i, (_, _, t) in enumerate(chapters, 1)]
            seps = sum(1 for _, _, t in chapters if re.search(r"\s[-–—|]\s", t))
            tip = "" if seps * 2 >= len(chapters) or ext != "mp3" else (
                "\n제목에 '가수 - 곡명' 구분이 없어 태그의 곡명에 가수 이름이 들어갈 수 있습니다. "
                "위 목록을 '시각 가수 - 곡명' 꼴로 고치면 정확해집니다.")
            self.chmsg.setObjectName("ok" if not tip else "warn")
            self.chmsg.setText(f"챕터 {len(chapters)}개 → 파일 {len(chapters)}개로 나눕니다 (폴더: {name}){tip}")
            shown = names[:12] + ([f"… 외 {len(names) - 12}개"] if len(names) > 12 else [])
            self.preview.setText("\n".join(shown))
        else:
            self.chmsg.setObjectName("ok" if mode == 1 else "hint")
            self.chmsg.setText(f"챕터 {len(chapters)}개" + (" → 한 파일 안에 챕터로 표시합니다" if mode == 1 else
                                                         " (챕터 방식이 '사용 안 함'이라 쓰지 않습니다)"))
            self.preview.setText(f"{name}.{ext}")
        repolish(self.chmsg)


# ==========================================================
# 오른쪽: 저장 설정
# ==========================================================

class RadioCard(QFrame):
    def __init__(self, title, desc):
        super().__init__()
        self.setObjectName("radiocard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(2)
        self.radio = QRadioButton(title)
        self.radio.setStyleSheet("font-weight:700;")
        lay.addWidget(self.radio)
        d = label(desc, "hint", wrap=True)
        d.setContentsMargins(26, 0, 0, 0)
        lay.addWidget(d)
        self.radio.toggled.connect(self._mark)
        self.setCursor(Qt.PointingHandCursor)

    def _mark(self, on):
        self.setProperty("on", "true" if on else "false")
        repolish(self)

    def mousePressEvent(self, e):
        if self.radio.isEnabled():
            self.radio.setChecked(True)


class SavePanel(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        conf = job.load_conf()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        v = QVBoxLayout(body)
        v.setContentsMargins(4, 6, 8, 8)
        v.setSpacing(10)

        v.addWidget(label("저장 방식", "section"))
        self.cards = {
            "each": RadioCard("각각 저장 (권장)", "항목마다 파일을 따로 만듭니다. 챕터별 분할 항목은 폴더 하나에 번호순으로 둡니다."),
            "merge": RadioCard("하나로 병합", "모든 항목을 한 파일로 잇고, 각 항목(또는 그 챕터)을 챕터로 넣습니다. 형식이 모두 같아야 합니다."),
            "album": RadioCard("한 앨범으로 묶기 (mp3)", "모든 곡을 한 폴더에 01번부터 번호를 매기고 앨범·트랙 태그를 맞춥니다."),
        }
        self.save_group = QButtonGroup(self)
        for k, c in self.cards.items():
            self.save_group.addButton(c.radio)
            c.radio.toggled.connect(lambda on, k=k: on and self.on_save(k))
            v.addWidget(c)

        self.merge_box = QWidget()
        mg = QGridLayout(self.merge_box)
        mg.setContentsMargins(0, 4, 0, 0)
        self.merge_name = QLineEdit()
        self.merge_name.setPlaceholderText("비우면 첫 항목 제목 외 N개")
        form_row(mg, 0, "병합 파일 이름", self.merge_name)
        v.addWidget(self.merge_box)

        self.album_box = QWidget()
        ag = QGridLayout(self.album_box)
        ag.setContentsMargins(0, 4, 0, 0)
        ag.setHorizontalSpacing(12)
        ag.setVerticalSpacing(8)
        ag.setColumnStretch(1, 1)
        self.target = Segmented([("새 앨범 (권장)", "new"), ("기존 앨범에 추가", "existing")])
        self.target.changed.connect(lambda _: self.refresh())
        form_row(ag, 0, "앨범 대상", self.target)
        self.album_name = QLineEdit()
        self.album_name.setPlaceholderText("비우면 첫 항목 제목 외 N개")
        form_row(ag, 1, "앨범 이름", self.album_name)
        self.exist_row = QWidget()
        er = QHBoxLayout(self.exist_row)
        er.setContentsMargins(0, 0, 0, 0)
        self.album_dir = QLineEdit()
        self.album_dir.setReadOnly(True)
        self.album_dir.setPlaceholderText("기존 앨범 폴더를 고르세요")
        pick = button("찾아보기")
        pick.clicked.connect(self.pick_album)
        er.addWidget(self.album_dir, 1)
        er.addWidget(pick)
        self.exist_lb = form_row(ag, 2, "앨범 폴더", self.exist_row)
        self.pos = QComboBox()
        self.pos_lb = form_row(ag, 3, "넣을 위치", self.pos)
        self.album_info = label("", "hint", wrap=True)
        ag.addWidget(self.album_info, 4, 1)
        v.addWidget(self.album_box)

        v.addSpacing(4)
        v.addWidget(label("저장 폴더", "section"))
        orow = QHBoxLayout()
        self.outdir = QLineEdit(conf.get("outdir") or os.path.join(os.path.expanduser("~"), "Downloads"))
        self.outdir.setReadOnly(True)
        pick2 = button("바꾸기")
        pick2.clicked.connect(self.pick_out)
        orow.addWidget(self.outdir, 1)
        orow.addWidget(pick2)
        v.addLayout(orow)
        self.space = label("", "hint")
        v.addWidget(self.space)

        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(8)
        g.setColumnStretch(1, 1)
        self.jobs = QSpinBox()
        self.jobs.setRange(1, 8)
        self.jobs.setValue(int(conf.get("jobs") or 3))
        self.jobs.setSuffix("개 동시에")
        form_row(g, 0, "동시 작업", self.jobs, "권장 3개. 유튜브가 막으면(429) 줄여 주세요")
        self.cookies = QComboBox()
        for text, _ in COOKIE_BROWSERS:
            self.cookies.addItem(text)
        self.cookies.setCurrentIndex(0)  # 로그인 정보는 늘 「사용 안 함」으로 시작 (기억하지 않음)
        self.cookies.activated.connect(self.on_cookies)
        form_row(g, 2, "로그인 정보", self.cookies,
                 "로봇 확인·연령 제한·회원 전용 영상은 유튜브에 로그인한 브라우저를 고르면 받을 수 있습니다")
        self.cookie_msg = label("", "hint", wrap=True)
        g.addWidget(self.cookie_msg, 4, 1)
        v.addLayout(g)
        v.addStretch()

        save = conf.get("save", "each")
        self.cards.get(save, self.cards["each"]).radio.setChecked(True)
        self.target.set_value("new")
        for w in (self.jobs,):
            w.valueChanged.connect(lambda _: job.save_conf(jobs=self.jobs.value()))
        self.refresh()
        self.refresh_space()

    def save_mode(self):
        return next(k for k, c in self.cards.items() if c.radio.isChecked())

    def on_save(self, k):
        job.save_conf(save=k)
        self.refresh()

    def refresh(self):
        save = self.save_mode()
        self.merge_box.setVisible(save == "merge")
        self.album_box.setVisible(save == "album")
        existing = self.target.value() == "existing"
        for w in (self.exist_row, self.exist_lb, self.pos, self.pos_lb, self.album_info):
            w.setVisible(existing)
        n = len(self.win.items) if hasattr(self.win, "items") else 0
        ph = "비우면 첫 항목 제목" + (f" 외 {n - 1}개" if n > 1 else "")
        self.merge_name.setPlaceholderText(ph)
        self.album_name.setPlaceholderText("비우면 기존 앨범 이름" if existing else ph)
        if hasattr(self.win, "refresh_start"):
            self.win.refresh_start()

    def pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "저장 폴더", self.outdir.text())
        if d:
            self.outdir.setText(d)
            job.save_conf(outdir=d)
            self.refresh_space()

    def refresh_space(self):
        try:
            free = shutil.disk_usage(self.outdir.text()).free
            self.space.setText(f"남은 공간 {human_size(free)}")
        except OSError:
            self.space.setText("폴더를 찾을 수 없습니다. 받을 때 새로 만듭니다")

    def pick_album(self):
        d = QFileDialog.getExistingDirectory(self, "기존 앨범 폴더", self.album_dir.text() or self.outdir.text())
        if not d:
            return
        try:
            info = dt.Album.scan(d)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"폴더를 읽지 못했습니다.\n{e}")
            return
        self.album_dir.setText(d)
        self.pos.clear()
        self.pos.addItem("맨 앞", 0)
        for i, t in enumerate(info["tracks"], 1):
            self.pos.addItem(f"'{os.path.splitext(t)[0]}' 뒤", i)
        self.pos.addItem("맨 뒤 (권장)", None)
        self.pos.setCurrentIndex(self.pos.count() - 1)
        self.album_info.setText(f"곡 {len(info['tracks'])}개 · 앨범 이름 '{info['name']}'"
                                + ("" if info["tracks"] else " · mp3가 없는 폴더입니다"))

    def on_cookies(self, i):
        key = COOKIE_BROWSERS[i][1]
        self.apply_cookies()
        if not key:
            self.cookie_msg.setText("")
            return
        self.cookie_msg.setObjectName("hint")
        self.cookie_msg.setText("브라우저 로그인 정보를 읽어 보는 중…")
        repolish(self.cookie_msg)
        self.win.run_bg(lambda: self._test_cookies(key))

    def _test_cookies(self, key):
        try:
            from yt_dlp.cookies import extract_cookies_from_browser
            jar = extract_cookies_from_browser(key)
            n = sum(1 for c in jar if "youtube" in c.domain)
            ok = n > 0
            msg = f"유튜브 로그인 정보 {n}개를 읽었습니다" if ok else "읽었지만 유튜브 로그인 정보가 없습니다. 그 브라우저에서 유튜브에 로그인해 주세요"
        except Exception as e:
            ok, msg = False, "읽지 못했습니다: " + " ".join(friendly(e))
        self.win.bridge.cookie_result.emit(ok, msg)

    def show_cookie_result(self, ok, msg):
        self.cookie_msg.setObjectName("ok" if ok else "err")
        self.cookie_msg.setText(msg)
        repolish(self.cookie_msg)

    def apply_cookies(self):
        key = COOKIE_BROWSERS[self.cookies.currentIndex()][1]
        if key:
            job.YDL_BASE["cookiesfrombrowser"] = (key,)
        else:
            job.YDL_BASE.pop("cookiesfrombrowser", None)

    def settings(self):
        save = self.save_mode()
        existing = save == "album" and self.target.value() == "existing"
        return {"outdir": self.outdir.text(), "save": save, "merge_name": self.merge_name.text().strip(),
                "album_name": self.album_name.text().strip(), "jobs": self.jobs.value(),
                "album_target": "existing" if existing else "new", "album_dir": self.album_dir.text(),
                "album_pos": self.pos.currentData() if existing else None}

    def set_locked(self, locked):
        for c in self.cards.values():
            c.radio.setEnabled(not locked)
        for w in (self.merge_box, self.album_box, self.jobs, self.cookies):
            w.setEnabled(not locked)


# ==========================================================
# 환경설정
# ==========================================================

class PrefsDialog(QDialog):
    """환경설정: mp3 앨범을 받은 뒤 AI 에이전트로 정리하는 옵션 (바꾸는 즉시 저장)"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("환경설정")
        self.setMinimumWidth(620)
        conf = job.load_conf()
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 18)
        v.setSpacing(10)
        v.addWidget(label("받은 앨범 자동 정리", "section"))
        v.addWidget(label("챕터별 mp3 에 뒤쪽의 반복 구간이 매우 큰 파일 하나로 섞여 나오는 영상이 있습니다. "
                          "받기가 끝나면 컴퓨터에 설치된 AI 에이전트를 그 앨범 폴더에서 터미널로 열어 "
                          "그 파일을 찾아 지우고, 파일명과 트랙 번호를 01부터 다시 매기게 합니다.", "hint", wrap=True))
        self.auto = QCheckBox("mp3 앨범을 받은 뒤 에이전트로 자동 정리하기")
        self.auto.setChecked(bool(conf.get("agent_auto")))
        v.addWidget(self.auto)
        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.setColumnStretch(1, 1)
        self.agent = QComboBox()
        have = agent_cleanup.installed()
        for key, (name, exe, _) in agent_cleanup.AGENTS.items():
            self.agent.addItem(name if key in have else f"{name} (설치 안 됨)", key)
        want = conf.get("agent") if conf.get("agent") in agent_cleanup.AGENTS else (have[0] if have else "claude")
        self.agent.setCurrentIndex(self.agent.findData(want))
        form_row(g, 0, "사용할 에이전트", self.agent,
                 "설치된 것: " + (", ".join(agent_cleanup.AGENTS[k][0] for k in have) or "없음 (claude·codex·gemini 명령을 찾지 못했습니다)"))
        v.addLayout(g)
        v.addWidget(label("에이전트는 지켜볼 수 있는 새 터미널 창에서 실행됩니다. 파일을 지우기 전에 에이전트가 승인을 물으면 직접 확인해 주세요. "
                          "자동 정리를 꺼 두어도 받기가 끝난 뒤 결과 안내의 '에이전트로 정리' 단추로 한 번씩 실행할 수 있습니다.", "hint", wrap=True))
        row = QHBoxLayout()
        self.show_btn = button("에이전트에게 보내는 프롬프트 보기", "ghost")
        self.show_btn.setCheckable(True)
        self.show_btn.toggled.connect(lambda on: self.prompt.setVisible(on))
        row.addWidget(self.show_btn)
        row.addStretch()
        v.addLayout(row)
        self.prompt = QPlainTextEdit(agent_cleanup.PROMPT)
        self.prompt.setReadOnly(True)
        self.prompt.setMinimumHeight(260)
        self.prompt.hide()
        v.addWidget(self.prompt)
        close = button("닫기", "primary")
        close.clicked.connect(self.accept)
        v.addWidget(close, 0, Qt.AlignRight)
        self.auto.toggled.connect(self.save)
        self.agent.activated.connect(self.save)

    def save(self, *_):
        job.save_conf(agent_auto=self.auto.isChecked(), agent=self.agent.currentData())


# ==========================================================
# 엔진 연결
# ==========================================================

class Bridge(QObject):
    info = Signal(int, object)
    fail = Signal(int, str)
    expand = Signal(int, str, object)
    log = Signal(str)
    engine_log = Signal(str)
    run_done = Signal(object)
    cookie_result = Signal(bool, str)
    task = Signal(str, str, int)        # 종류, 문구, 진행률(-1: 모름)
    task_done = Signal(str, bool, str)  # 종류, 성공, 문구
    deps = Signal(object)
    latest = Signal(str)
    update_found = Signal(object, bool, str)  # 새 릴리스(없으면 None), 직접 확인 여부, 오류
    update_progress = Signal(int, int)        # 받은 바이트, 전체 바이트
    update_ready = Signal(str, str)           # 받은 파일 경로(실패·취소면 빈 문자열), 오류


class GuiProgress(job.Progress):
    def __init__(self, items, save, title, emit):
        super().__init__(items, save, title)
        self._emit = emit

    def log(self, msg):
        super().log(msg)
        self._emit(msg)


class Awake:
    """받는 동안 컴퓨터가 잠자기로 들어가 작업이 끊기지 않게 함"""

    def __init__(self):
        self.proc = None

    def start(self):
        if sys.platform == "darwin" and shutil.which("caffeinate"):
            self.proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        elif os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc = None
        elif os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


def build_item(info, fmt, url):
    chapters = job.chapters_to_text(info.get("chapters"))
    it = {"url": info.get("webpage_url") or url, "title": info.get("title") or url,
          "uploader": re.sub(r"\s*-\s*Topic$", "", info.get("uploader") or info.get("channel") or ""),
          "duration": info.get("duration") or 0, "fmt": fmt, "quality": "최고", "codec": 0, "cover": True,
          "custom_title": "", "chapter_mode": job.default_chapter_mode(fmt, chapters), "accurate_split": False,
          "chapter_text": chapters, "yt_chapters": chapters, "live": info.get("live_status") or ""}
    return it


# ==========================================================
# 메인 창
# ==========================================================

class MainWindow(QMainWindow):
    def __init__(self, urls=()):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(make_icon_pixmap(256)))
        self.setAcceptDrops(True)
        self.result_path = None
        self.runs = []
        self.items = []
        self.next_id = 1
        self.run = None
        self.update_job = None  # 앱 업데이트: 확인 중이면 "check", 받는 중이면 (릴리스, 바꿀 대상, 임시 폴더, 취소 신호)
        self.dep_state = {}
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.bridge = Bridge()
        self.awake = Awake()
        self.settings = QSettings("hossam", "youtube-download")

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(12)

        # 머리줄
        top = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(make_icon_pixmap(64).scaled(34, 34, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        top.addWidget(icon)
        tcol = QVBoxLayout()
        tcol.setSpacing(0)
        tcol.addWidget(label(APP_NAME, "h1"))
        tcol.addWidget(label("유튜브 영상·재생목록을 mp3 320kbps 음원이나 mp4 영상으로 받습니다", "sub"))
        top.addLayout(tcol)
        top.addStretch()
        self.dep_chip = label("도구 점검 중…", "chip")
        self.dep_chip.setCursor(Qt.PointingHandCursor)
        self.dep_chip.mousePressEvent = lambda e: self.check_deps()
        top.addWidget(self.dep_chip)
        self.ytdlp_chip = label(f"yt-dlp {YTDLP_VERSION or '?'}", "chip")
        top.addWidget(self.ytdlp_chip)
        menu_btn = button("도구", "ghost")
        menu_btn.setMenu(self.build_menu())
        top.addWidget(menu_btn)
        lay.addLayout(top)

        self.update_banner = Banner()
        lay.addWidget(self.update_banner)
        self.dep_banner = Banner()
        lay.addWidget(self.dep_banner)
        self.result_banner = Banner()
        lay.addWidget(self.result_banner)

        # 주소 입력
        ucard = card()
        ul = QHBoxLayout(ucard)
        ul.setContentsMargins(14, 12, 14, 12)
        ul.setSpacing(10)
        self.url = UrlEdit()
        self.url.setObjectName("url")
        self.url.setPlaceholderText("유튜브 주소를 붙여 넣으세요. 여러 개를 한 번에 넣거나 이 창으로 끌어다 놓아도 됩니다")
        self.url.returnPressed.connect(self.add_from_field)
        ul.addWidget(self.url, 1)
        self.new_fmt = Segmented([("mp3", "mp3"), ("mp4", "mp4")])
        self.new_fmt.setToolTip("새로 넣는 주소의 기본 형식")
        self.new_fmt.set_value(job.load_conf().get("fmt", "mp3"))
        self.new_fmt.changed.connect(lambda v: job.save_conf(fmt=v))
        ul.addWidget(self.new_fmt)
        add = button("목록에 추가", "primary")
        add.clicked.connect(self.add_from_field)
        ul.addWidget(add)
        lay.addWidget(ucard)

        # 가운데: 목록 + 설정
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(12)
        lcard = card()
        ll = QVBoxLayout(lcard)
        ll.setContentsMargins(6, 8, 6, 6)
        ll.setSpacing(4)
        bar = QHBoxLayout()
        bar.setContentsMargins(10, 0, 4, 0)
        self.count_lb = label("", "sub")
        bar.addWidget(self.count_lb)
        bar.addStretch()
        self.btn_all = button("모두 체크", "ghost")
        self.btn_all.clicked.connect(self.toggle_all)
        self.btn_clear = button("완료 항목 비우기", "ghost")
        self.btn_clear.clicked.connect(self.clear_done)
        self.btn_del = button("고른 항목 빼기", "ghost")
        self.btn_del.clicked.connect(self.remove_selected)
        for b in (self.btn_all, self.btn_clear, self.btn_del):
            bar.addWidget(b)
        ll.addLayout(bar)
        self.list_stack = QStackedWidget()
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.addStretch()
        big = label("⇣", "h1")
        big.setStyleSheet(f"font-size:44px; color:{theme()['faint']};")
        big.setAlignment(Qt.AlignCenter)
        el.addWidget(big)
        e1 = label("받을 영상이 아직 없습니다", "h2")
        e1.setAlignment(Qt.AlignCenter)
        e2 = label("위 칸에 주소를 붙여 넣거나, 브라우저 주소를 이 창으로 끌어다 놓으세요.\n"
                   "재생목록 주소를 넣으면 안의 영상이 모두 들어옵니다.", "sub")
        e2.setAlignment(Qt.AlignCenter)
        el.addWidget(e1)
        el.addWidget(e2)
        el.addStretch()
        self.list_stack.addWidget(empty)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["", "제목", "길이", "형식", "챕터", "상태"])
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(54)
        self.table.setWordWrap(False)
        self.table.setFocusPolicy(Qt.StrongFocus)
        h = self.table.horizontalHeader()
        h.setHighlightSections(False)
        h.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        h.setSectionResizeMode(0, QHeaderView.Fixed)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        for c, w in ((0, 36), (2, 70), (3, 58), (4, 104), (5, 220)):
            self.table.setColumnWidth(c, w)
        for c in (2, 3, 4):
            h.setSectionResizeMode(c, QHeaderView.Fixed)
        h.setSectionResizeMode(5, QHeaderView.Interactive)
        self.table.setItemDelegateForColumn(1, TitleDelegate(self.table))
        self.table.setItemDelegateForColumn(5, ProgressDelegate(self.table))
        self.table.itemSelectionChanged.connect(self.on_select)
        self.table.itemChanged.connect(self.on_check)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.row_menu)
        self.list_stack.addWidget(self.table)
        ll.addWidget(self.list_stack, 1)
        split.addWidget(lcard)

        rcard = card()
        rl = QVBoxLayout(rcard)
        rl.setContentsMargins(12, 6, 8, 10)
        self.tabs = QTabWidget()
        self.item_panel = ItemPanel(self)
        self.save_panel = SavePanel(self)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        lw = QWidget()
        lwl = QVBoxLayout(lw)
        lwl.setContentsMargins(0, 6, 0, 0)
        lwl.addWidget(self.log_view, 1)
        lrow = QHBoxLayout()
        lrow.addStretch()
        b1 = button("지우기", "ghost")
        b1.clicked.connect(self.log_view.clear)
        b2 = button("로그 파일 열기", "ghost")
        b2.clicked.connect(lambda: open_path(LOG_FILE))
        lrow.addWidget(b1)
        lrow.addWidget(b2)
        lwl.addLayout(lrow)
        self.tabs.addTab(self.item_panel, "항목 설정")
        self.tabs.addTab(self.save_panel, "저장")
        self.tabs.addTab(lw, "기록")
        rl.addWidget(self.tabs)
        split.addWidget(rcard)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([760, 440])
        lay.addWidget(split, 1)

        # 아래: 진행·시작
        bcard = card()
        bl = QHBoxLayout(bcard)
        bl.setContentsMargins(16, 12, 14, 12)
        bl.setSpacing(14)
        pcol = QVBoxLayout()
        pcol.setSpacing(6)
        self.status_lb = label("목록에 주소를 넣으면 받을 수 있습니다", "sub")
        self.overall = QProgressBar()
        self.overall.setRange(0, 1000)
        self.overall.setValue(0)
        self.overall.setTextVisible(False)
        pcol.addWidget(self.status_lb)
        pcol.addWidget(self.overall)
        bl.addLayout(pcol, 1)
        self.btn_open = button("저장 폴더 열기", "ghost")
        self.btn_open.clicked.connect(self.open_out)
        self.btn_stop = button("중지", "danger")
        self.btn_stop.clicked.connect(self.stop_run)
        self.btn_stop.hide()
        self.btn_start = button("받기 시작", "primary")
        self.btn_start.setMinimumWidth(150)
        self.btn_start.clicked.connect(self.start_run)
        bl.addWidget(self.btn_open)
        bl.addWidget(self.btn_stop)
        bl.addWidget(self.btn_start)
        lay.addWidget(bcard)

        # 신호
        b = self.bridge
        b.info.connect(self.on_info)
        b.fail.connect(self.on_fail)
        b.expand.connect(self.on_expand)
        b.log.connect(self.log)
        b.engine_log.connect(lambda m: self.log(m, echo=False))
        b.run_done.connect(self.on_run_done)
        b.cookie_result.connect(self.save_panel.show_cookie_result)
        b.task.connect(self.on_task)
        b.task_done.connect(self.on_task_done)
        b.deps.connect(self.on_deps)
        b.latest.connect(self.on_latest)
        b.update_found.connect(self.on_update_found)
        b.update_progress.connect(self.on_update_progress)
        b.update_ready.connect(self.on_update_ready)
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.poll)

        QShortcut(QKeySequence.Delete, self.table, activated=self.remove_selected)
        QShortcut(QKeySequence(Qt.Key_Backspace), self.table, activated=self.remove_selected)
        QShortcut(QKeySequence.Paste, self.table, activated=lambda: self.add_urls(QGuiApplication.clipboard().text()))
        QShortcut(QKeySequence("Ctrl+L"), self, activated=lambda: self.url.setFocus())

        geo = self.settings.value("geometry")
        if geo:
            self.restoreGeometry(geo)
        else:
            self.resize(1340, 860)
        self.setMinimumSize(1080, 700)
        self.save_panel.apply_cookies()
        self.refresh_counts()
        self.log(f"{APP_NAME} {APP_VERSION} · yt-dlp {YTDLP_VERSION} · 로그 {LOG_FILE}")
        self.check_deps()
        self.run_bg(self._check_latest)
        failed = updater.take_error()
        if failed:  # 지난 업데이트가 실패해 원래 버전으로 다시 열린 경우
            self.log(f"업데이트 실패: {failed}")
            self.update_banner.show_msg("err", f"업데이트하지 못해 원래 버전({APP_VERSION})으로 다시 열었습니다", failed)
        else:
            self.check_update(manual=False)
        if urls:
            QTimer.singleShot(300, lambda: self.add_urls(" ".join(urls)))

    # ---------------------------------------------
    # 메뉴
    # ---------------------------------------------
    def build_menu(self):
        m = QMenu(self)
        m.addAction("필수 도구 다시 점검", self.check_deps)
        m.addAction("ffmpeg 다시 받기", lambda: self.install(["ffmpeg"]))
        m.addAction("node 다시 받기", lambda: self.install(["node"]))
        m.addAction("yt-dlp 최신판 받기", self.update_ytdlp)
        m.addSeparator()
        tm = m.addMenu("화면 테마")
        for text, key in (("시스템 설정 따름", "system"), ("밝게", "light"), ("어둡게", "dark")):
            a = QAction(text, tm)
            a.triggered.connect(lambda _=False, k=key: self.set_theme(k))
            tm.addAction(a)
        m.addSeparator()
        m.addAction("환경설정…", lambda: PrefsDialog(self).exec())
        m.addAction("로그 파일 열기", lambda: open_path(LOG_FILE))
        m.addAction("앱 데이터 폴더 열기", lambda: open_path(deps.DATA))
        m.addAction("앱 업데이트 확인", lambda: self.check_update(manual=True))
        m.addAction("이 앱 정보", self.about)
        return m

    def set_theme(self, key):
        self.settings.setValue("theme", key)
        apply_theme(QApplication.instance(), key)
        self.table.viewport().update()

    def about(self):
        st = self.dep_state
        lines = [f"{APP_NAME} {APP_VERSION}", f"yt-dlp {YTDLP_VERSION} (앱에 묶인 것 {deps.bundled_version()})"]
        lines += [f"{k}: {v or '없음'}" for k, v in st.items()]
        lines += [f"앱 데이터: {deps.DATA}", "", f"소개·사용법: {HOMEPAGE}", f"소스와 오픈소스 라이선스: {SOURCE_URL}",
                  "YouTube와 제휴하지 않은 비공식 프로그램입니다. 본인이 올린 영상이거나 내려받기가 허용된 영상에만 써 주세요."]
        QMessageBox.information(self, APP_NAME, "\n".join(lines))

    # ---------------------------------------------
    # 기록·백그라운드
    # ---------------------------------------------
    def log(self, msg, echo=True):
        self.log_view.appendPlainText(f"{time.strftime('%H:%M:%S')}  {msg}")
        if echo:  # 엔진 메시지는 엔진이 이미 로그 파일에 씀
            try:
                print(msg, flush=True)
            except Exception:
                pass

    def run_bg(self, fn):
        def wrap():
            try:
                fn()
            except Exception as e:
                self.bridge.log.emit(f"[오류] {e}")
                print(traceback.format_exc(), flush=True)
        threading.Thread(target=wrap, daemon=True).start()

    # ---------------------------------------------
    # 필수 도구
    # ---------------------------------------------
    def check_deps(self):
        self.dep_chip.setText("도구 점검 중…")
        self.run_bg(lambda: self.bridge.deps.emit(deps.status()))

    def on_deps(self, st):
        self.dep_state = st
        missing = [k for k, v in st.items() if not v]
        self.dep_chip.setText("필수 도구 준비됨" if not missing else f"없음: {', '.join(missing)}")
        self.dep_chip.setProperty("tone", "ok" if not missing else "err")
        self.dep_chip.setToolTip("\n".join(f"{k}: {v or '없음'}" for k, v in st.items()))
        repolish(self.dep_chip)
        if missing:
            need = ", ".join(missing)
            why = ("ffmpeg·ffprobe는 변환·분할에, node는 유튜브 접속에 필요합니다. "
                   f"'자동 설치'를 누르면 공식 배포판을 앱 데이터 폴더({deps.BIN})에 받습니다.")
            self.dep_banner.show_msg("warn", f"받기에 필요한 도구가 없습니다: {need}", why,
                                     [("자동 설치", lambda: self.install(missing), "primary")], closable=True)
        elif self.dep_banner.property("tone") == "warn" and self.dep_banner.isVisible():
            self.dep_banner.hide()
        self.refresh_start()

    def install(self, names):
        if getattr(self, "installing", False):
            return
        self.installing = True
        self.dep_banner.show_msg("info", "필수 도구를 받는 중입니다", "잠시만 기다려 주세요", closable=False)
        self.dep_banner.bar.show()
        self.dep_banner.bar.setRange(0, 0)

        def work():
            try:
                cb = lambda t: self.bridge.task.emit("deps", t, int(m.group(1)) if (m := re.search(r"(\d+)%", t)) else -1)  # noqa: E731
                if {"ffmpeg", "ffprobe"} & set(names):
                    deps.install_ffmpeg(cb)
                if "node" in names:
                    deps.install_node(cb)
                self.bridge.task_done.emit("deps", True, "필수 도구를 모두 받았습니다")
            except Exception as e:
                print(traceback.format_exc(), flush=True)
                self.bridge.task_done.emit("deps", False, " ".join(friendly(e)))
        self.run_bg(work)

    def on_task(self, kind, text, pct):
        self.dep_banner.text.setText(text)
        self.dep_banner.text.show()
        if pct >= 0:
            self.dep_banner.bar.setRange(0, 100)
            self.dep_banner.bar.setValue(pct)
        else:
            self.dep_banner.bar.setRange(0, 0)

    def on_task_done(self, kind, ok, text):
        if kind == "deps":
            self.installing = False
            self.dep_banner.show_msg("ok" if ok else "err", text,
                                     "" if ok else "도구 메뉴에서 다시 시도하거나, 직접 설치한 뒤 '필수 도구 다시 점검'을 눌러 주세요")
            self.log(text)
            self.check_deps()
        elif kind == "ytdlp":
            self.updating = False
            if not ok:
                self.dep_banner.show_msg("err", "yt-dlp를 받지 못했습니다", text)
                return
            self.dep_banner.show_msg("ok", f"yt-dlp {text}를 받았습니다", "앱을 다시 시작하면 새 버전을 씁니다",
                                     [("지금 다시 시작", self.restart, "primary")])
            self.log(f"yt-dlp {text} 받음 (다시 시작하면 적용)")

    def update_ytdlp(self):
        if getattr(self, "updating", False):
            return
        self.updating = True
        self.dep_banner.show_msg("info", "yt-dlp 최신판을 받는 중입니다", "", closable=False)
        self.dep_banner.bar.show()

        def work():
            try:
                v = deps.update_ytdlp(lambda t: self.bridge.task.emit(
                    "ytdlp", t, int(m.group(1)) if (m := re.search(r"(\d+)%", t)) else -1))
                self.bridge.task_done.emit("ytdlp", True, v)
            except Exception as e:
                self.bridge.task_done.emit("ytdlp", False, " ".join(friendly(e)))
        self.run_bg(work)

    def _check_latest(self):
        import requests
        r = requests.head("https://github.com/yt-dlp/yt-dlp/releases/latest", allow_redirects=False, timeout=15)
        tag = (r.headers.get("location") or "").rstrip("/").rsplit("/", 1)[-1]
        if tag and deps._vtuple(tag) > deps._vtuple(YTDLP_VERSION):
            self.bridge.latest.emit(tag)

    def on_latest(self, tag):
        self.ytdlp_chip.setText(f"yt-dlp {YTDLP_VERSION} · 새 버전 {tag}")
        self.ytdlp_chip.setToolTip("도구 메뉴의 'yt-dlp 최신판 받기'로 업데이트할 수 있습니다")
        self.ytdlp_chip.setCursor(Qt.PointingHandCursor)
        self.ytdlp_chip.mousePressEvent = lambda e: self.update_ytdlp()

    # ---------------------------------------------
    # 앱 업데이트
    # ---------------------------------------------
    def check_update(self, manual=True):
        """새 버전이 나왔는지 백그라운드에서 확인함

        시작할 때의 확인(manual=False)은 새 버전이 있을 때만 알리고, 없거나 확인하지 못하면 조용히 넘어감
        """
        if self.update_job:
            return
        self.update_job = "check"
        skipped = "" if manual else str(self.settings.value("update_skipped", "") or "")

        def work():
            try:
                self.bridge.update_found.emit(updater.find_update(APP_VERSION, skipped), manual, "")
            except Exception as e:
                self.bridge.update_found.emit(None, manual, str(e))
        self.run_bg(work)

    def on_update_found(self, rel, manual, err):
        self.update_job = None
        if rel is None:
            if err:
                self.log(f"업데이트 확인 실패: {err}")
            if manual and err:
                self.update_banner.show_msg("err", "새 버전을 확인하지 못했습니다", err)
            elif manual:
                self.update_banner.show_msg("ok", f"지금 쓰는 {APP_VERSION}이 가장 새 버전입니다")
            return
        if not rel.asset and not manual:
            return  # 이 컴퓨터용 파일이 아직 릴리스에 없음. 올라온 뒤에 알림
        self.log(f"새 버전 {rel.version}이 나왔습니다 (지금 {APP_VERSION})")
        self.show_update(rel)

    def show_update(self, rel):
        target = updater.install_target()
        title = f"새 버전 {rel.version}이 나왔습니다 (지금 {APP_VERSION})"
        page = lambda: QDesktopServices.openUrl(QUrl(rel.page))  # noqa: E731
        skip = ("이 버전 건너뛰기", lambda: self.skip_update(rel), "ghost")
        if target and rel.asset:
            self.update_banner.show_msg(
                "info", title, "'지금 업데이트'를 누르면 새 버전을 받은 뒤, 프로그램을 닫고 바꿔서 다시 엽니다.",
                [skip, ("바뀐 점 보기", page, None), ("지금 업데이트", lambda: self.start_update(rel, target), "primary")])
            return
        if not getattr(sys, "frozen", False):
            why = "소스로 실행 중이어서 자동으로 바꾸지 않습니다. 저장소를 pull 하거나 릴리스 페이지에서 받아 주세요."
        elif not rel.asset:
            why = "이 컴퓨터에 맞는 파일이 릴리스에 없습니다. 릴리스 페이지에서 확인해 주세요."
        else:
            why = ("프로그램이 있는 위치에 쓸 수 없어 자동으로 바꾸지 못합니다. 릴리스 페이지에서 직접 받아 주세요. "
                   "(macOS는 앱을 응용 프로그램 폴더로 옮긴 뒤 다시 열면 자동으로 바꿀 수 있습니다.)")
        self.update_banner.show_msg("info", title, why, [skip, ("릴리스 페이지 열기", page, "primary")])

    def skip_update(self, rel):
        self.settings.setValue("update_skipped", rel.version)
        self.update_banner.hide()
        self.log(f"{rel.version} 버전은 시작할 때 다시 알리지 않습니다 (도구 메뉴의 '앱 업데이트 확인'으로는 볼 수 있습니다)")

    def start_update(self, rel, target):
        if self.update_job:
            return
        if self.run:
            QMessageBox.information(self, APP_NAME, "받는 중에는 업데이트할 수 없습니다. 끝난 뒤 다시 눌러 주세요.")
            return
        folder = updater.work_dir()
        cancel = threading.Event()
        self.update_job = (rel, target, folder, cancel)
        self.update_banner.show_msg("info", f"새 버전 {rel.version}을 받는 중입니다", "받을 준비를 하는 중…",
                                    [("취소", cancel.set, None)], closable=False)
        self.update_banner.bar.show()
        self.update_banner.bar.setRange(0, 0)

        def work():
            try:
                path = updater.download(rel, folder, self.bridge.update_progress.emit, cancel.is_set)
                self.bridge.update_ready.emit(path, "")
            except updater.Cancelled:
                self.bridge.update_ready.emit("", "")
            except Exception as e:
                self.bridge.update_ready.emit("", str(e))
        self.run_bg(work)

    def on_update_progress(self, done, total):
        if total:
            self.update_banner.bar.setRange(0, 100)
            self.update_banner.bar.setValue(done * 100 // total)
        self.update_banner.text.setText(f"{done / 1e6:.0f}MB" + (f" / {total / 1e6:.0f}MB" if total else ""))

    def on_update_ready(self, path, err):
        rel, target, folder, _ = self.update_job
        self.update_job = None
        if path and not self.run:
            try:
                updater.start_install(target, path)
            except OSError as e:
                err = f"업데이트를 시작하지 못했습니다. ({e})"
            else:
                # 보조 스크립트가 이 프로그램이 끝나기를 기다렸다가 바꾸고 다시 엶
                self.log(f"새 버전 {rel.version}으로 바꾸려고 프로그램을 닫습니다")
                self.close()
                return
        shutil.rmtree(folder, ignore_errors=True)
        if err:
            self.log(f"업데이트 실패: {err}")
            self.update_banner.show_msg("err", "새 버전을 받지 못했습니다", err,
                                        [("릴리스 페이지 열기", lambda: QDesktopServices.openUrl(QUrl(rel.page)), None),
                                         ("다시 시도", lambda: self.start_update(rel, target), "primary")])
        else:  # 취소했거나, 받는 사이에 영상 받기를 시작함
            self.show_update(rel)

    def restart(self):
        if self.run:
            QMessageBox.information(self, APP_NAME, "받는 중에는 다시 시작할 수 없습니다. 끝난 뒤 다시 눌러 주세요.")
            return
        args = sys.argv[1:] if getattr(sys, "frozen", False) else [os.path.abspath(__file__)]
        QProcess.startDetached(sys.executable, args)
        self.close()

    # ---------------------------------------------
    # 목록
    # ---------------------------------------------
    def find(self, iid):
        return next((it for it in self.items if it["id"] == iid), None)

    def row_of(self, it):
        return self.items.index(it)

    def add_from_field(self):
        text = self.url.text()
        if self.add_urls(text):
            self.url.clear()

    def add_urls(self, text):
        urls = extract_urls(text)
        if not urls:
            if text.strip():
                QMessageBox.information(self, APP_NAME, "주소를 찾지 못했습니다.\n'https://www.youtube.com/…' 형식의 주소를 넣어 주세요.")
            return False
        fmt = self.new_fmt.value() or "mp3"
        keys = {url_key(it["url"]) for it in self.items}
        added = 0
        for u in urls:
            v, lst = video_and_list(u)
            if v and lst:
                if lst.startswith(("RD", "UL", "LL", "WL")):
                    u = only_video(u)  # 자동 믹스·좋아요 목록은 끝이 없거나 개인 목록이라 영상만
                    self.log(f"자동 믹스·개인 재생목록은 빼고 영상만 넣습니다: {u}")
                else:
                    box = QMessageBox(self)
                    box.setWindowTitle(APP_NAME)
                    box.setText("재생목록 안의 영상 주소입니다.")
                    box.setInformativeText(u)
                    b1 = box.addButton("이 영상만", QMessageBox.AcceptRole)
                    b2 = box.addButton("재생목록 전체", QMessageBox.AcceptRole)
                    box.addButton("취소", QMessageBox.RejectRole)
                    box.exec()
                    if box.clickedButton() == b1:
                        u = only_video(u)
                    elif box.clickedButton() == b2:
                        u = only_list(u)
                    else:
                        continue
            if url_key(u) in keys:
                self.log(f"이미 목록에 있어 건너뜁니다: {u}")
                continue
            keys.add(url_key(u))
            it = self.new_row({"url": u, "title": u, "fmt": fmt, "state": LOADING, "label": "정보 가져오는 중…"})
            self.fetch(it["id"], u, fmt)
            added += 1
        if added:
            self.result_banner.hide()
        return True

    def new_row(self, data, at=None):
        it = {"id": self.next_id, "uploader": "", "duration": 0, "quality": "최고", "codec": 0, "cover": True,
              "custom_title": "", "chapter_mode": 0, "accurate_split": False, "chapter_text": "", "yt_chapters": "",
              "checked": True, "pct": 0, "label": "", "note": "", "tone": "sub", **data}
        self.next_id += 1
        row = len(self.items) if at is None else at
        self.items.insert(row, it)
        self.table.blockSignals(True)
        self.table.insertRow(row)
        for c in range(6):
            cell = QTableWidgetItem()
            if c == 0:
                cell.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            if c in (2, 3, 4):
                cell.setTextAlignment(Qt.AlignVCenter | Qt.AlignLeft)
            self.table.setItem(row, c, cell)
        self.table.blockSignals(False)
        self.refresh_row(it)
        self.refresh_counts()
        return it

    def refresh_row(self, it):
        if it not in self.items:
            return
        r = self.row_of(it)
        n = len([x for x in (it.get("chapter_text") or "").splitlines() if x.strip()])
        mode = ["안 씀", "표시", "분할"][int(it.get("chapter_mode") or 0)]
        notes = []
        tone = "sub"
        if it["state"] == BLOCKED:
            notes.append(it.get("note") or "")
            tone = "err"
        elif it.get("error") and it["state"] == FAILED:
            notes.append(it["error"])
            tone = "err"
        else:
            if it.get("custom_title"):
                notes.append(f"저장 이름: {it['custom_title']}")
            if (it.get("duration") or 0) > 3 * 3600 and not n:
                notes.append(f"{(it['duration'] or 0) // 3600:.0f}시간 넘는 영상 · 챕터 없음")
                tone = "warn"
            if it.get("live") == "post_live":
                notes.append("방금 끝난 라이브라 받기가 느릴 수 있음")
                tone = "warn"
        self.table.blockSignals(True)
        c0 = self.table.item(r, 0)
        c0.setCheckState(Qt.Checked if it["checked"] and it["state"] != BLOCKED else Qt.Unchecked)
        self.table.item(r, 1).setData(ROLE, {"title": it.get("custom_title") or it.get("title") or it["url"],
                                             "sub": it.get("uploader") or "", "note": " · ".join(x for x in notes if x),
                                             "tone": tone, "state": it["state"]})
        self.table.item(r, 1).setToolTip(f"{it.get('title')}\n{it['url']}" + (f"\n\n{it.get('hint')}" if it.get("hint") else ""))
        self.table.item(r, 2).setText(fmt_dur(it.get("duration")))
        self.table.item(r, 3).setText(it["fmt"] if it["state"] != LOADING else "")
        self.table.item(r, 4).setText("" if it["state"] in (LOADING, BLOCKED) else (f"{n}개 · {mode}" if n else "없음"))
        label_ = it.get("label") or {READY: "대기", LOADING: "정보 가져오는 중…"}.get(it["state"], "")
        self.table.item(r, 5).setData(ROLE, {"state": it["state"], "pct": it.get("pct", 0), "label": label_})
        if it.get("hint"):
            self.table.item(r, 5).setToolTip(it["hint"])
        self.table.blockSignals(False)
        self.table.viewport().update()

    def refresh_counts(self):
        n = len(self.items)
        self.list_stack.setCurrentIndex(1 if n else 0)
        sel = len(self.selected())
        loading = sum(1 for it in self.items if it["state"] == LOADING)
        parts = [f"모두 {n}개"]
        if sel:
            parts.append(f"고름 {sel}개")
        if loading:
            parts.append(f"정보 가져오는 중 {loading}개")
        self.count_lb.setText(" · ".join(parts))
        self.btn_clear.setEnabled(any(it["state"] == DONE for it in self.items))
        self.btn_del.setEnabled(bool(sel))
        self.btn_all.setEnabled(bool(n))
        self.save_panel.refresh()
        self.refresh_start()

    def targets(self):
        return [it for it in self.items if it["checked"] and it["state"] in RUNNABLE]

    def refresh_start(self):
        if not hasattr(self, "btn_start"):
            return
        if self.run:
            return
        t = self.targets()
        missing = [k for k, v in self.dep_state.items() if not v and k != "node"]
        self.btn_start.setEnabled(bool(t) and not missing)
        self.btn_start.setText(f"받기 시작 ({len(t)})" if t else "받기 시작")
        if not self.items:
            self.status_lb.setText("목록에 주소를 넣으면 받을 수 있습니다")
        elif missing:
            self.status_lb.setText("필수 도구(ffmpeg)가 없어 받을 수 없습니다. 위 안내에서 자동 설치를 눌러 주세요")
        elif not t:
            self.status_lb.setText("받을 항목을 체크해 주세요")
        else:
            total = sum(it.get("duration") or 0 for it in t)
            self.status_lb.setText(f"{len(t)}개 항목 · 전체 길이 {fmt_dur(total)} · 저장: {self.save_panel.outdir.text()}")

    def selected(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.items[r] for r in rows if r < len(self.items)]

    def on_select(self):
        self.item_panel.bind(self.selected())
        if self.selected() and self.tabs.currentIndex() == 2:
            self.tabs.setCurrentIndex(0)
        self.refresh_counts()

    def on_check(self, cell):
        if cell.column() != 0:
            return
        it = self.items[cell.row()]
        it["checked"] = cell.checkState() == Qt.Checked
        if it["state"] == BLOCKED and it["checked"]:
            it["checked"] = False
            self.refresh_row(it)
        self.refresh_start()

    def toggle_all(self):
        on = not all(it["checked"] for it in self.items if it["state"] in RUNNABLE)
        for it in self.items:
            if it["state"] in RUNNABLE or it["state"] == LOADING:
                it["checked"] = on
                self.refresh_row(it)
        self.btn_all.setText("모두 체크 해제" if on else "모두 체크")
        self.refresh_start()

    def remove_items(self, items):
        busy = [it for it in items if it["state"] in (QUEUED, RUNNING)]
        for it in items:
            if it in busy:
                continue
            r = self.row_of(it)
            self.items.pop(r)
            self.table.removeRow(r)
        if busy:
            self.log(f"받는 중인 {len(busy)}개는 뺄 수 없어 남겨 둡니다")
        self.on_select()

    def remove_selected(self):
        if self.selected():
            self.remove_items(self.selected())

    def clear_done(self):
        self.remove_items([it for it in self.items if it["state"] == DONE])

    def row_menu(self, pos):
        sel = self.selected()
        if not sel:
            return
        m = QMenu(self)
        one = sel[0]
        m.addAction("브라우저에서 열기", lambda: QDesktopServices.openUrl(QUrl(one["url"])))
        m.addAction("주소 복사", lambda: QGuiApplication.clipboard().setText("\n".join(x["url"] for x in sel)))
        if one.get("saved"):
            m.addAction("저장한 위치 열기", lambda: reveal(one["saved"][0]))
        m.addSeparator()
        retry = [x for x in sel if x["state"] in (BLOCKED, FAILED)]
        a = m.addAction("정보 다시 가져오기", lambda: [self.refetch(x) for x in retry])
        a.setEnabled(bool(retry) and not self.run)
        m.addAction("목록에서 빼기", self.remove_selected)
        m.exec(self.table.viewport().mapToGlobal(pos))

    # ---------------------------------------------
    # 정보 가져오기
    # ---------------------------------------------
    def refetch(self, it):
        if it.get("info_ok"):
            it.update(state=READY, label="", error="", hint="", pct=0, checked=True)
            self.refresh_row(it)
            self.refresh_counts()
            return
        it.update(state=LOADING, label="정보 가져오는 중…", note="", error="", hint="")
        self.refresh_row(it)
        self.fetch(it["id"], it["url"], it["fmt"])

    def fetch(self, iid, url, fmt):
        def work():
            try:
                with YoutubeDL({**job.YDL_BASE, "noplaylist": False, "extract_flat": "in_playlist"}) as y:
                    info = y.extract_info(url, download=False)
                if info and info.get("entries") is not None:
                    entries = [e for e in info["entries"] if e]
                    urls = [e.get("url") or f"https://www.youtube.com/watch?v={e['id']}" for e in entries]
                    self.bridge.expand.emit(iid, info.get("title") or "", urls)
                    return
                if info and info.get("extractor_key", "").lower().startswith("youtube") and not info.get("formats"):
                    with YoutubeDL({**job.YDL_BASE}) as y:
                        info = y.extract_info(url, download=False)
                self.bridge.info.emit(iid, build_item(info, fmt, url))
            except Exception as e:
                self.bridge.fail.emit(iid, str(e))
        self.pool.submit(work)

    def on_expand(self, iid, title, urls):
        it = self.find(iid)
        if not it:
            return
        fmt = it["fmt"]
        r = self.row_of(it)
        self.remove_items([it])
        keys = {url_key(x["url"]) for x in self.items}
        n = 0
        for u in urls:
            if url_key(u) in keys:
                continue
            keys.add(url_key(u))
            new = self.new_row({"url": u, "title": u, "fmt": fmt, "state": LOADING, "label": "정보 가져오는 중…",
                                "playlist": title}, at=r + n)
            self.fetch(new["id"], u, fmt)
            n += 1
        self.log(f"재생목록 '{title}'에서 {len(urls)}개 영상을 찾았습니다" + (f" (중복 {len(urls) - n}개 뺌)" if n < len(urls) else ""))
        if title and self.save_panel.save_mode() == "album" and not self.save_panel.album_name.text():
            self.save_panel.album_name.setText(dt.clean_title(title))

    def on_info(self, iid, data):
        it = self.find(iid)
        if not it:
            return
        dup = next((x for x in self.items if x is not it and url_key(x["url"]) == url_key(data["url"])
                    and x["state"] != LOADING), None)
        if dup:
            self.log(f"이미 목록에 있는 영상이라 뺍니다: {data['title']}")
            self.remove_items([it])
            return
        data["fmt"] = it["fmt"]
        live = data.get("live")
        it.update(data)
        it["info_ok"] = True
        if live in ("is_live", "is_upcoming"):
            it.update(state=BLOCKED, checked=False, note="진행 중이거나 예정된 라이브는 받을 수 없습니다",
                      label="받을 수 없음 · 라이브")
            it["info_ok"] = False
        else:
            it.update(state=READY, label="")
        self.refresh_row(it)
        self.refresh_counts()
        if it in self.selected():
            self.item_panel.bind(self.selected())

    def on_fail(self, iid, err):
        it = self.find(iid)
        if not it:
            return
        short, hint = friendly(err)
        it.update(state=BLOCKED, checked=False, note=short, hint=hint, label=f"받을 수 없음 · {short}")
        self.refresh_row(it)
        self.refresh_counts()
        self.log(f"[정보 실패] {it['url']} → {short}" + (f" ({hint})" if hint else ""))
        print(err, flush=True)
        if "로봇" in short or "403" in short:
            self.suggest_fix(short, hint)

    def suggest_fix(self, short, hint):
        acts = [("yt-dlp 최신판 받기", self.update_ytdlp, None),
                ("로그인 정보 설정", lambda: self.tabs.setCurrentWidget(self.save_panel), "primary")]
        self.dep_banner.show_msg("warn", short, hint, acts)

    # ---------------------------------------------
    # 받기
    # ---------------------------------------------
    def start_run(self):
        if self.run:
            return
        targets = self.targets()
        if not targets:
            return
        loading = [it for it in self.items if it["checked"] and it["state"] == LOADING]
        if loading and QMessageBox.question(
                self, APP_NAME, f"정보를 가져오는 중인 {len(loading)}개는 빼고 시작할까요?") != QMessageBox.Yes:
            return
        if not self.dep_state.get("node") and QMessageBox.question(
                self, APP_NAME, "node가 없으면 유튜브가 받기를 막을 수 있습니다(403).\n"
                                "그래도 시작할까요? (위 안내의 '자동 설치'로 받을 수 있습니다)") != QMessageBox.Yes:
            return
        s = self.save_panel.settings()
        jobdict = {**s, "items": [{k: it[k] for k in job.ITEM_KEYS} for it in targets]}
        errs = job.validate(jobdict)
        if errs:
            QMessageBox.warning(self, APP_NAME, "받기 전에 고칠 것이 있습니다.\n\n• " + "\n• ".join(errs))
            return
        outdir = os.path.expanduser(s["outdir"])
        try:
            os.makedirs(outdir, exist_ok=True)
            probe = tempfile.NamedTemporaryFile(dir=outdir, prefix=".tube_write_test_", delete=True)
            probe.close()
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"저장 폴더에 쓸 수 없습니다.\n{outdir}\n\n{friendly(e)[0]}")
            return
        if not self.check_space(targets, outdir):
            return
        self.save_panel.apply_cookies()

        progress = GuiProgress([job.Item(**{k: it[k] for k in job.ITEM_KEYS}) for it in targets], s["save"],
                               s["album_name"] or s["merge_name"] or targets[0]["title"],
                               lambda m: self.bridge.engine_log.emit(m))
        for it in targets:
            it.update(state=QUEUED, pct=0, label="차례 기다리는 중", error="", hint="", saved=[])
            self.refresh_row(it)
        self.run = {"items": targets, "progress": progress, "save": s["save"], "outdir": outdir,
                    "started": time.time(), "stopping": False}
        self.btn_start.setEnabled(False)
        self.btn_start.setText("받는 중…")
        self.btn_stop.show()
        self.btn_stop.setEnabled(True)
        self.save_panel.set_locked(True)
        self.result_banner.hide()
        self.item_panel.bind(self.selected())
        self.log(f"받기 시작: {len(targets)}개 · 저장 방식 {s['save']} · {outdir}")

        def work():
            self.awake.start()
            try:
                result = job.run_job(jobdict, progress)
            except Exception as e:
                print(traceback.format_exc(), flush=True)
                result = {"saved": [], "failed": [{"name": "전체 작업", "error": str(e)}], "cancelled": False, "crash": True}
            finally:
                self.awake.stop()
            progress.finish(result)
            self.bridge.run_done.emit(result)
        threading.Thread(target=work, daemon=True).start()
        self.timer.start()

    def check_space(self, targets, outdir):
        rates = {"최고": 1.5e6, "2160p": 2.5e6, "1440p": 1.2e6, "1080p": 0.6e6, "720p": 0.3e6, "480p": 0.15e6}
        need = 0
        for it in targets:
            d = it.get("duration") or 0
            need += d * (40_000 + 20_000) if it["fmt"] == "mp3" else d * rates.get(it["quality"], 1.5e6)
        need = int(need * 1.2)
        for path, what in ((outdir, "저장 폴더"), (tempfile.gettempdir(), "임시 폴더")):
            try:
                free = shutil.disk_usage(path).free
            except OSError:
                continue
            if need > free:
                ans = QMessageBox.question(
                    self, APP_NAME, f"{what}의 남은 공간({human_size(free)})이 예상 필요 공간(약 {human_size(need)})보다 적습니다.\n"
                                    "중간에 공간이 모자라 실패할 수 있습니다. 그래도 시작할까요?")
                return ans == QMessageBox.Yes
        return True

    def poll(self):
        if not self.run:
            return
        snap = self.run["progress"].snapshot()
        for it, st in zip(self.run["items"], snap["items"]):
            if st["status"] == "진행":
                it.update(state=RUNNING, pct=st["pct"], label=st["label"] or "준비 중")
            elif st["status"] in ("완료", "받음"):
                it.update(state=RUNNING if st["status"] == "받음" else DONE, pct=100,
                          label="받음 · 병합 기다리는 중" if st["status"] == "받음" else
                          st["label"].replace("완료(", "완료 · ").rstrip(")"))
            elif st["status"] == "실패":
                it.update(state=FAILED, label="실패")
            self.refresh_row(it)
        c = snap["counts"]
        el = snap["elapsed"]
        merge = f" · 병합 {snap['merge_pct']}%" if self.run["save"] == "merge" and snap["merge_label"] else ""
        stop = " · 중지하는 중…" if self.run["stopping"] else ""
        self.status_lb.setText(f"{snap['overall']:.0f}%  ·  완료 {c['완료'] + c['받음']} · 진행 {c['진행']} · 대기 {c['대기']}"
                               f" · 실패 {c['실패']}  ·  {el // 60}분 {el % 60:02d}초{merge}{stop}")
        self.overall.setValue(int(snap["overall"] * 10))

    def stop_run(self):
        if not self.run or self.run["stopping"]:
            return
        if QMessageBox.question(self, APP_NAME, "진행 중인 받기를 멈출까요?\n쓰다 만 파일은 지우고, 다 받은 파일은 남깁니다.") != QMessageBox.Yes:
            return
        self.run["stopping"] = True
        self.btn_stop.setEnabled(False)
        ctx = getattr(self.run["progress"], "ctx", None)
        if ctx:
            ctx.cancel()
        self.log("[중지] 멈추는 중입니다…")

    def on_run_done(self, result):
        run, self.run = self.run, None
        self.timer.stop()
        if not run:
            return
        snap = run["progress"].snapshot()
        failed = list(result.get("failed") or [])
        cancelled = result.get("cancelled")
        merge_failed = run["save"] == "merge" and failed
        for it, st in zip(run["items"], snap["items"]):
            status = st["status"]
            if merge_failed or status == "실패":
                err = next((f for f in failed if f["name"] == job.Item(**{k: it[k] for k in job.ITEM_KEYS}).name()), None)
                if err:
                    failed.remove(err)
                short, hint = friendly((err or (failed[0] if failed else {})).get("error", "실패"))
                it.update(state=FAILED, label=f"실패 · {short}", error=short, hint=hint, checked=True)
            elif status in ("완료", "받음"):
                it.update(state=DONE, pct=100, checked=False,
                          label=st["label"].replace("완료(", "완료 · ").rstrip(")") if status == "완료" else "완료")
            else:
                it.update(state=STOPPED if cancelled else READY, label="중지됨" if cancelled else "", pct=0)
            self.refresh_row(it)
        saved = result.get("saved") or []
        folder = result.get("album")
        if saved and not folder:  # 저장한 파일들이 함께 든 가장 가까운 폴더
            common = os.path.commonpath(saved) if len(saved) > 1 else os.path.dirname(saved[0])
            folder = common if os.path.isdir(common) else os.path.dirname(common)
        self.last_folder = folder or run["outdir"]
        for it in run["items"]:
            if it["state"] == DONE:
                it["saved"] = [p for p in saved if os.path.exists(p)]
        n_fail = sum(1 for it in run["items"] if it["state"] == FAILED)
        el = int(time.time() - run["started"])
        took = f"{el // 60}분 {el % 60:02d}초"
        acts = [("폴더 열기", lambda: open_path(self.last_folder), "primary")]
        clean_dir = None if cancelled else self.cleanup_folder(run, result, saved)
        if clean_dir:
            acts.append(("에이전트로 정리", lambda: self.run_cleanup(clean_dir), None))
        if cancelled:
            self.result_banner.show_msg("warn", f"중지했습니다 · 파일 {len(saved)}개 저장", f"걸린 시간 {took} · {self.last_folder}", acts)
        elif n_fail:
            fails = [it for it in run["items"] if it["state"] == FAILED]
            detail = "\n".join(f"• {(it.get('custom_title') or it['title'])[:60]} — {it['error']}" for it in fails[:5])
            hint = next((it["hint"] for it in fails if it.get("hint")), "")
            self.result_banner.show_msg("err", f"파일 {len(saved)}개 저장 · 실패 {n_fail}개",
                                        detail + (f"\n{hint}" if hint else "") + "\n실패한 항목은 체크된 채로 남겨 두었습니다. '받기 시작'을 누르면 다시 받습니다.",
                                        acts)
            if any("로봇" in (it.get("error") or "") or "403" in (it.get("error") or "") for it in fails):
                self.suggest_fix(fails[0]["error"], fails[0].get("hint", ""))
        else:
            self.result_banner.show_msg("ok", f"다 받았습니다 · 파일 {len(saved)}개", f"걸린 시간 {took} · {self.last_folder}", acts)
        self.log(f"끝: 저장 {len(saved)}개 · 실패 {n_fail}개" + (" · 중지됨" if cancelled else "") + f" · {took}")
        if clean_dir and job.load_conf().get("agent_auto"):
            self.run_cleanup(clean_dir)
        self.runs.append({
            "save": run["save"], "outdir": run["outdir"], "folder": self.last_folder, "album": result.get("album"),
            "cancelled": bool(cancelled), "seconds": el, "saved": [p for p in saved if os.path.exists(p)],
            "items": [{"title": it.get("custom_title") or it["title"], "url": it.get("url"), "fmt": it.get("fmt"),
                       "chapter_mode": it.get("chapter_mode"), "chapters": len(it.get("chapters") or []),
                       "state": it["state"], "error": it.get("error") or ""} for it in run["items"]],
        })
        self.write_result()
        self.overall.setValue(1000 if not cancelled and not n_fail else self.overall.value())
        self.btn_stop.hide()
        self.save_panel.set_locked(False)
        self.save_panel.refresh_space()
        self.refresh_counts()
        self.item_panel.bind(self.selected())
        QApplication.alert(self)

    def open_out(self):
        open_path(getattr(self, "last_folder", None) or self.save_panel.outdir.text())

    def cleanup_folder(self, run, result, saved):
        """에이전트로 정리할 mp3 앨범 폴더. 앨범으로 묶었거나, 챕터별로 나눈 mp3가 한 폴더에 든 경우만(여러 폴더면 없음)"""
        folder = result.get("album")
        if not folder:
            split = any(it.get("fmt") == "mp3" and it.get("chapter_mode") == 2 for it in run["items"])
            dirs = {os.path.dirname(p) for p in saved if p.lower().endswith(".mp3")}
            same_as_out = lambda d: os.path.normcase(os.path.normpath(d)) == os.path.normcase(os.path.normpath(run["outdir"]))  # noqa: E731
            folder = dirs.pop() if split and len(dirs) == 1 and not same_as_out(next(iter(dirs))) else None
        if folder and os.path.isdir(folder) and sum(f.lower().endswith(".mp3") for f in os.listdir(folder)) >= 2:
            return folder
        return None

    def run_cleanup(self, folder):
        key = job.load_conf().get("agent") or (agent_cleanup.installed() or ["claude"])[0]
        try:
            agent_cleanup.launch(key, folder)
        except (RuntimeError, OSError) as e:
            self.log(f"[에이전트 정리] 열지 못했습니다: {e}")
            self.result_banner.show_msg("warn", "에이전트를 열지 못했습니다", f"{e}\n도구 메뉴의 환경설정에서 설치된 에이전트를 고를 수 있습니다.")
            return
        name = agent_cleanup.AGENTS[key][0]
        self.log(f"[에이전트 정리] {name} 를 터미널에서 열었습니다: {folder}")

    # ---------------------------------------------
    # 끌어다 놓기·종료
    # ---------------------------------------------
    def dragEnterEvent(self, e):
        if e.mimeData().hasText() or e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        md = e.mimeData()
        text = md.text() if md.hasText() else " ".join(u.toString() for u in md.urls())
        self.add_urls(text)

    def write_result(self, closed=False):
        """--result-json 으로 받은 파일에 이번 실행의 받기 결과를 남긴다 (스킬이 앱 종료 뒤 결과물을 점검할 때 씀)"""
        if not self.result_path:
            return
        data = {"app": APP_VERSION, "closed": closed, "runs": self.runs,
                "saved": [p for r in self.runs for p in r["saved"]]}
        try:
            tmp = self.result_path + ".part"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.result_path)
        except OSError as e:
            self.log(f"결과 파일을 쓰지 못했습니다: {e}")

    def closeEvent(self, e):
        if self.run:
            if QMessageBox.question(self, APP_NAME, "아직 받는 중입니다. 멈추고 끝낼까요?\n쓰다 만 파일은 지웁니다.") != QMessageBox.Yes:
                e.ignore()
                return
            self.run["stopping"] = True
            ctx = getattr(self.run["progress"], "ctx", None)
            if ctx:
                ctx.cancel()
            end = time.time() + 15
            while self.run and time.time() < end:  # 엔진이 임시 파일을 정리할 시간을 줌
                QApplication.processEvents()
                time.sleep(0.05)
        self.settings.setValue("geometry", self.saveGeometry())
        self.write_result(closed=True)
        self.pool.shutdown(wait=False, cancel_futures=True)
        e.accept()


def open_path(path):
    if path and os.path.exists(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def reveal(path):
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    elif os.name == "nt":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    else:
        open_path(os.path.dirname(path))


# ==========================================================
# 시작
# ==========================================================

def excepthook(kind, value, tb):
    text = "".join(traceback.format_exception(kind, value, tb))
    print(text, flush=True)
    try:
        QMessageBox.critical(None, APP_NAME, f"예상하지 못한 오류가 났습니다.\n{value}\n\n자세한 내용: {LOG_FILE}")
    except Exception:
        pass


def selftest(out=None, download=None):
    """빌드한 앱이 제대로 묶였는지 확인: 엔진 함수·도구 점검·창 생성"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    # 사용자의 실제 설정 파일(~/.config/youtube-download/settings.json)을 건드리지 않게 임시 폴더로 돌림
    job.CONF_DIR = tempfile.mkdtemp(prefix="tube_conf_")
    job.CONF = os.path.join(job.CONF_DIR, "settings.json")
    lines = []
    ok = True
    try:
        app = QApplication(sys.argv[:1])
        apply_theme(app, "light")
        w = MainWindow()
        w.show()
        app.processEvents()
        ch = job.parse_chapters("00:00 No.1 All I Want for Christmas Is You Mariah Carey (1994)\n"
                                "03:50 No.2 Last Christmas Wham! (1984)", 500)
        lines.append(f"chapters: {[c[2] for c in ch]}")
        lines.append(f"sanitize: {dt.sanitize('[MV] 아이유(IU) _ 좋은 날 (Official Video)')}")
        lines.append(f"urls: {extract_urls('https://youtu.be/abcdefghijk?list=PL1 www.youtube.com/watch?v=abcdefghijk')}")
        lines.append(f"friendly: {friendly('ERROR: [youtube] x: Sign in to confirm you’re not a bot')[0]}")
        lines.append(f"ytdlp: {YTDLP_VERSION}")
        lines.append(f"version: {APP_VERSION} · 업데이트 대상: {updater.install_target()} · "
                     f"파일: {updater.ASSET_NAMES.get(sys.platform)}")
        import mutagen  # noqa: F401  (빌드에 묶였는지 확인)
        import yt_dlp_ejs  # noqa: F401
        lines.append(f"deps: {deps.status()}")
        if download:  # 실제로 짧은 영상을 받아 엔진·yt-dlp·ffmpeg가 앱 안에서 도는지 확인
            out_dir = tempfile.mkdtemp(prefix="tube_selftest_")
            items = [{**build_item(YoutubeDL({**job.YDL_BASE}).extract_info(download, download=False), "mp3", download)}]
            res = job.run_job({"items": [{k: it[k] for k in job.ITEM_KEYS} for it in items], "outdir": out_dir,
                               "save": "each", "jobs": 1})
            lines.append(f"download: saved={[os.path.relpath(x, out_dir) for x in res['saved']]} failed={res['failed']}")
            ok = ok and bool(res["saved"]) and not res["failed"]
            shutil.rmtree(out_dir, ignore_errors=True)
        w.close()
    except Exception:
        ok = False
        lines.append(traceback.format_exc())
    lines.append("SELFTEST OK" if ok else "SELFTEST FAIL")
    text = "\n".join(lines)
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
    try:
        sys.__stdout__.write(text + "\n")
    except Exception:
        pass
    return 0 if ok else 1


def self_update(out=None):
    """화면 없이 새 버전을 확인해 받고, 바꿔 끼울 보조 스크립트를 띄운 뒤 끝냄 (자동 업데이트 동작 확인용)

    결과 한 줄을 out 파일에 남김: UPDATE NONE(이미 최신) · UPDATE STARTED(바꾸기 시작) · UPDATE MANUAL(자동으로 못 바꿈) · UPDATE FAIL
    """
    try:
        rel = updater.find_update(APP_VERSION)
        target = updater.install_target()
        if rel is None:
            text, code = f"UPDATE NONE {APP_VERSION}", 0
        elif not (rel.asset and target):
            text, code = f"UPDATE MANUAL {APP_VERSION} -> {rel.version} (파일: {rel.asset or '없음'}, 대상: {target})", 1
        else:
            updater.start_install(target, updater.download(rel, updater.work_dir()))
            text, code = f"UPDATE STARTED {APP_VERSION} -> {rel.version}", 0
    except Exception as e:
        text, code = f"UPDATE FAIL {e}", 1
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    print(text, flush=True)
    return code


def main():
    argv = sys.argv[1:]
    if "--self-update" in argv:
        i = argv.index("--self-update")
        return self_update(argv[i + 1] if len(argv) > i + 1 and not argv[i + 1].startswith("-") else None)
    if "--make-icon" in argv:
        QApplication(sys.argv[:1])
        make_icon_pixmap(1024).save(argv[argv.index("--make-icon") + 1])
        return 0
    if "--selftest" in argv:
        i = argv.index("--selftest")
        out = argv[i + 1] if len(argv) > i + 1 and not argv[i + 1].startswith("-") else None
        dl = argv[argv.index("--download") + 1] if "--download" in argv else None
        return selftest(out, dl)
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("hossam")
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(make_icon_pixmap(256)))
    settings = QSettings("hossam", "youtube-download")
    mode = settings.value("theme", "system")
    apply_theme(app, mode)
    QGuiApplication.styleHints().colorSchemeChanged.connect(
        lambda _: settings.value("theme", "system") == "system" and apply_theme(app, "system"))
    sys.excepthook = excepthook
    result_path = None
    if "--result-json" in argv:
        i = argv.index("--result-json")
        result_path = os.path.abspath(argv[i + 1])
        del argv[i:i + 2]
    w = MainWindow([a for a in argv if not a.startswith("-")])
    w.result_path = result_path
    w.write_result()
    w.show()
    w.raise_()
    w.activateWindow()  # 터미널에서 실행 파일로 띄워도 창이 앞으로 나오게
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
