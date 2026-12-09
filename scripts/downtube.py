#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
YouTube Downloader (Sync Version)
- Single / Playlist 지원
- MP3 변환 + 태그 + 앨범 커버
- Ctrl+C 즉시 종료
- Progressbar (다운로드/변환/병합)
- URL 자동 정규화 + 인코딩
- JS Runtime 경고 제거
"""

import sys
import os
import re
import json
import time
import signal
import shutil
import argparse
import urllib.parse
import subprocess
import requests
import tempfile
from concurrent.futures import ThreadPoolExecutor
import threading
from tqdm import tqdm

from yt_dlp import YoutubeDL
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, APIC, TCON, TPE1, TIT2, USLT, TALB, TRCK, TDRC, TPE2, CHAP, CTOC, CTOCFlags, error
import unicodedata


# ==========================================================
# 전역 플래그
# ==========================================================

TERMINATE = False
TEMP_FILES = []
FFMPEG_PROCS = set()   # 실행 중인 ffmpeg (동시 처리라 여러 개일 수 있음, Ctrl+C 때 모두 끝냄)
JOBS = 1               # 동시 작업 수 (-j)
JOB_SLOTS = threading.BoundedSemaphore(1)
PATH_LOCK = threading.Lock()  # 같은 이름의 파일·폴더를 두 작업이 함께 잡지 않게 함
BARS = True            # 동시 처리 중에는 진행 막대가 뒤섞이므로 끔

# MP3는 어떤 경우에도 최고 음질로만 만든다 (CLI·GUI 공용)
# 320kbps CBR은 MP3 규격의 최고 비트레이트, compression_level 0은 LAME의 가장 정밀한 인코딩(-q 0)
MP3_ENCODE = ["-c:a", "libmp3lame", "-b:a", "320k", "-compression_level", "0"]


# ==========================================================
# 신호 핸들러
# ==========================================================

def sigint_handler(signum, frame):
    """
    Ctrl+C 감지 시 종료 플래그 설정
    사용자가 Ctrl+C를 누르면 현재 실행 중인 작업을 안전하게 중단합니다.
    """
    global TERMINATE
    TERMINATE = True
    print("\n[!] Ctrl+C 감지 → 현재 작업 중단 준비…")
    for proc in list(FFMPEG_PROCS):
        try:
            proc.terminate()  # kill() 대신 terminate() 사용으로 더 안전한 종료
        except Exception as e:
            print(f"[WARN] FFmpeg 프로세스 종료 중 오류: {e}")


signal.signal(signal.SIGINT, sigint_handler)


# ==========================================================
# 유틸리티 함수
# ==========================================================

def clean_for_euckr(text: str) -> str:
    """
    EUC-KR 인코딩에서 지원하지 않는 유니코드 문자를 제거하거나 대체합니다.
    한글, 영문, 숫자, 기본 특수문자만 유지하고 나머지는 제거합니다.
    """
    if not text or not isinstance(text, str):
        return ""

    # 1단계: 유니코드 정규화 (NFC: Canonical Decomposition, followed by Canonical Composition)
    text = unicodedata.normalize('NFC', text)

    cleaned_chars = []
    for char in text:
        try:
            # EUC-KR로 인코딩 테스트
            char.encode('euc-kr')
            cleaned_chars.append(char)
        except UnicodeEncodeError:
            # EUC-KR로 인코딩할 수 없는 문자는 제거하거나 대체
            if unicodedata.category(char)[0] == 'P':  # 구두점
                cleaned_chars.append('.')  # 특수 구두점은 점으로 대체
            elif unicodedata.category(char)[0] == 'S':  # 기호
                cleaned_chars.append(' ')  # 특수 기호는 공백으로 대체
            elif unicodedata.category(char)[0] == 'M':  # 결합 문자
                continue  # 결합 문자는 제거
            else:
                # 기타 문자는 유사한 ASCII 문자로 대체 시도
                try:
                    ascii_char = unicodedata.normalize('NFD', char).encode('ascii', 'ignore').decode('ascii')
                    if ascii_char:
                        cleaned_chars.append(ascii_char)
                except:
                    continue  # 대체 불가능하면 제거

    result = ''.join(cleaned_chars)

    # 연속된 공백을 단일 공백으로 변경하고 앞뒤 공백 제거
    result = ' '.join(result.split())

    # 최종 EUC-KR 인코딩 검증
    try:
        result.encode('euc-kr')
        return result
    except UnicodeEncodeError:
        # 여전히 인코딩 불가능한 경우 안전한 대체
        return result.encode('euc-kr', errors='ignore').decode('euc-kr')

_HEAD = re.compile(r"^\s*[\[【〔「『《〈［][^\]】〕」』》〉］]*[\]】〕」』》〉］]\s*")
_KEEP_SYM = set("-_&+'\"")


def clean_title(text: str) -> str:
    """
    MP3 플레이어가 못 읽는 글자와 말머리를 정리합니다 (파일 이름·태그 공용).
    - 꾸민 글자(𝐏𝐥𝐚𝐲𝐥𝐢𝐬𝐭, ｜ 같은 전각 문자)는 보통 글자로 바꿈 (NFKC)
    - 이모지·아이콘(🎄 ♥ ↟ 𓂃 등)은 지움
    - 맨 앞의 [ ] 【 】 「 」 『 』 《 》 〈 〉 말머리는 지움 (괄호 ( )는 '(여자)아이들' 같은 이름이 있어 그대로 둠)
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    # '𝐏𝐥𝐚𝐲𝐥𝐢𝐬𝐭｜어쿠스틱'처럼 단어 사이에 붙은 구분 막대는 떼어 아래에서 외톨이 부호로 지움 (단어가 붙어 버리지 않게)
    text = text.replace("|", " | ")
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat[0] == "S" and not ch.isascii():           # 이모지·기호 아이콘
            out.append(" ")
        elif cat in ("Cf", "Co", "Cs", "Cn", "Mn", "Me"):  # 이모지 결합 문자·보이지 않는 문자
            continue
        elif ch.isspace():
            out.append(" ")
        else:
            # 글자·숫자·문장부호는 그대로 둠 (髭·来·ー·・ 같은 cp949 밖의 한자·가나도 지우지 않음)
            out.append(ch)
    text = "".join(out)
    # '( official video)'처럼 괄호 안쪽의 빈칸을 붙임: 떨어진 '('가 아래에서 외톨이 부호로 지워져 짝이 깨지지 않게
    text = re.sub(r"([(\[{（［【])\s+", r"\1", text)
    text = re.sub(r"\s+([)\]}）］】])", r"\1", text)
    while _HEAD.match(text):
        text = _HEAD.sub("", text, count=1)
    # 아이콘을 지우고 남은 외톨이 문장부호(。 | · 등)는 지움, '가수 - 곡명'의 '-'는 남김
    words = [w for w in text.split()
             if any(c.isalnum() for c in w) or all(c in _KEEP_SYM for c in w)]
    return " ".join(words).strip(" -")


def sanitize(name: str) -> str:
    """
    파일 이름에서 운영체제에서 금지된 문자들을 제거합니다.
    Windows, macOS, Linux에서 공통적으로 금지된 문자들을 처리합니다.
    """
    if not name or not isinstance(name, str):
        return "untitled"  # 빈 문자열이나 None인 경우 기본값 반환

    # 아이콘·말머리 정리 → (Official Video)·[MV] 같은 꼬리 제거(태그와 같게, 다 지워지면 원래 이름)
    # → 금지 문자 제거 및 연속된 공백을 단일 공백으로 변경
    name = clean_title(name)
    name = _NOISE.sub("", name).strip() or name
    sanitized = re.sub(r'[\\/*?:"<>|]', '', name)
    sanitized = re.sub(r'\s+', ' ', sanitized).strip()

    # 파일명이 너무 길면 잘라내기. Windows는 전체 경로 260자 제한이 있어 더 짧게
    limit = 120 if os.name == "nt" else 200
    if len(sanitized) > limit:
        sanitized = sanitized[:limit].rstrip() + "…"

    # Windows는 이름 끝의 점·빈칸을 지우고, CON·NUL 같은 예약 이름을 쓸 수 없음
    sanitized = sanitized.rstrip(". ")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", sanitized):
        sanitized = f"_{sanitized}"

    return sanitized if sanitized else "untitled"


def normalize_and_encode_url(u: str) -> str:
    """
    URL 문자열에서 따옴표 제거 및 자동 인코딩을 수행합니다.
    사용자가 복사-붙여넣기 시 포함될 수 있는 불필요한 문자들을 정리하고
    URL을 안전하게 인코딩하여 반환합니다.
    """
    if not u or not isinstance(u, str):
        return ""

    quotes = ['"', "'", """, """, "'", "'"]
    u = u.strip()

    # 따옴표 제거 반복 (최대 10회로 무한루프 방지)
    for _ in range(10):
        changed = False
        for q in quotes:
            if u.startswith(q):
                u = u[1:].strip()
                changed = True
            if u.endswith(q):
                u = u[:-1].strip()
                changed = True
        if not changed:
            break

    try:
        # 쉘 자동 이스케이프로 인해 추가된 백슬래시 제거
        u = u.replace('\\', '')

        # URL 파싱 및 검증
        parsed = urllib.parse.urlparse(u)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError("유효하지 않은 URL 형식입니다.")

        # 경로 안전 인코딩
        safe_path = urllib.parse.quote(parsed.path, safe="/:%")

        # 쿼리 파라미터 인코딩
        query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        encoded_query = urllib.parse.urlencode(
            [(urllib.parse.quote(k, safe=""), urllib.parse.quote(v, safe=""))
             for k, v in query_pairs]
        )

        # 최종 URL 구성
        final_url = urllib.parse.urlunparse((
            parsed.scheme,
            parsed.netloc,
            safe_path,
            parsed.params,
            encoded_query,
            parsed.fragment
        ))

        return final_url

    except Exception as e:
        print(f"[WARN] URL 정규화 중 오류 발생, 원본 URL 사용: {e}")
        return u.strip()


def check_ffmpeg():
    """
    시스템에 FFmpeg가 설치되어 있는지 확인합니다.
    FFmpeg는 오디오/비디오 변환에 필수적인 도구입니다.
    """
    try:
        result = subprocess.run(
            ["ffmpeg", "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,  # 10초 타임아웃 설정
            check=False
        )
        if result.returncode == 0:
            return True
        else:
            print("[ERROR] FFmpeg 실행 중 오류가 발생했습니다.")
            return False
    except subprocess.TimeoutExpired:
        print("[ERROR] FFmpeg 확인 중 타임아웃이 발생했습니다.")
        return False
    except FileNotFoundError:
        print("[ERROR] FFmpeg가 설치되어 있지 않거나 PATH에 없습니다.")
        print("[INFO] FFmpeg 설치 방법: https://ffmpeg.org/download.html")
        return False
    except Exception as e:
        print(f"[ERROR] FFmpeg 확인 중 예상치 못한 오류: {e}")
        return False


def cleanup_temp_files():
    """
    임시 파일 삭제
    """
    for f in TEMP_FILES:
        try:
            if os.path.exists(f):
                os.remove(f)
                print(f"[CLEANUP] 임시 파일 삭제: {f}")
        except Exception as e:
            print(f"[WARN] 임시 파일 삭제 실패: {f} | {e}")
    TEMP_FILES.clear()  # 정리 후 리스트 비우기


# ==========================================================
# 장르 매핑
# ==========================================================

GENRE_MAP = {
    "Music": "Pop",
    "Entertainment": "Soundtrack",
    "Gaming": "Game",
    "People & Blogs": "Podcast",
    "News & Politics": "News",
    "Education": "Classical",
    "Howto & Style": "Misc",
    "Science & Technology": "Tech",
    "Film & Animation": "Anime OST",
    "Sports": "Sports",
    "Comedy": "Comedy",
}


def map_genre(cat):
    """카테고리 → 장르 매핑"""
    return GENRE_MAP.get(cat, "Misc")


# ==========================================================
# 썸네일 처리
# ==========================================================

def download_best_thumbnail(info, base):
    """
    YouTube 영상의 썸네일 중 최고 해상도를 다운로드합니다.
    다운로드된 썸네일은 나중에 MP3 파일의 앨범 커버로 사용됩니다.
    """
    if not info or "thumbnails" not in info:
        print("[DEBUG] 썸네일 정보가 없습니다.")
        return None

    thumbs = info["thumbnails"]
    if not thumbs or not isinstance(thumbs, list):
        print("[DEBUG] 유효한 썸네일 목록이 없습니다.")
        return None

    try:
        # 해상도가 가장 높은 썸네일 선택
        best = max(thumbs, key=lambda x: x.get("height", 0))
        url = best.get("url")

        if not url:
            print("[DEBUG] 썸네일 URL이 없습니다.")
            return None

        # 파일 확장자 추출 및 검증
        ext = url.split(".")[-1].split("?")[0].lower()
        if ext not in ["jpg", "jpeg", "png", "webp"]:
            ext = "jpg"  # 기본값으로 jpg 사용

        path = f"{base}_thumb.{ext}"

        # 썸네일 다운로드
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        }

        response = requests.get(url, timeout=30, headers=headers)
        response.raise_for_status()  # HTTP 오류 시 예외 발생

        with open(path, "wb") as f:
            f.write(response.content)

        TEMP_FILES.append(path)
        print(f"[DEBUG] 썸네일 다운로드 완료: {path}")
        return path

    except requests.RequestException as e:
        print(f"[WARN] 썸네일 다운로드 실패 (네트워크 오류): {e}")
        return None
    except IOError as e:
        print(f"[WARN] 썸네일 파일 저장 실패: {e}")
        return None
    except Exception as e:
        print(f"[WARN] 썸네일 처리 중 예상치 못한 오류: {e}")
        return None


def make_square_cover(src, base):
    """
    썸네일을 정사각형으로 자르고 크기를 조정합니다.
    MP3 플레이어에서 더 예쁘게 표시되도록 1:1 비율로 만듭니다.
    """
    if not src or not os.path.exists(src):
        print("[DEBUG] 원본 썸네일 파일이 없습니다.")
        return None

    out = f"{base}_cover.jpg"
    TEMP_FILES.append(out)

    try:
        # FFmpeg를 사용해 썸네일을 정사각형으로 자르기
        result = subprocess.run([
            "ffmpeg", "-y",  # 기존 파일 덮어쓰기
            "-i", src,
            "-vf", "crop='min(iw,ih)':'min(iw,ih)',scale=300:300",  # 정사각형으로 자르고 300x300으로 리사이즈
            "-q:v", "2",  # 고품질 JPEG로 저장
            out
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,  # 30초 타임아웃
        check=False
        )

        if result.returncode == 0 and os.path.exists(out):
            print(f"[DEBUG] 앨범 커버 생성 완료: {out}")
            return out
        else:
            print(f"[WARN] 앨범 커버 생성 실패 (FFmpeg 오류): {result.stderr.decode('utf-8', errors='ignore')}")
            return None

    except subprocess.TimeoutExpired:
        print("[WARN] 앨범 커버 생성 중 타임아웃 발생")
        return None
    except Exception as e:
        print(f"[WARN] 앨범 커버 생성 중 오류: {e}")
        return None


# ==========================================================
# ID3 태그 처리
# ==========================================================

# 제목 속 군더더기: [MV], (Official Video), [가사/Lyrics] 처럼 곡 정보가 아닌 괄호
_NOISE = re.compile(r"\s*[\[(【［（][^\])】］）]*(?:\bM/?V\b|official|video|lyric|가사|audio|visuali[sz]er|\b4K\b|\bHD\b)[^\])】］）]*[\])】］）]",
                    re.IGNORECASE)
_SEP = re.compile(r"\s+[-–—_|]\s+")
_QUOTES = "'\"‘’“”˝`"
# 가수 쪽 표시: 'DAY6(데이식스)', 'aespa (에스파)' 처럼 이름 뒤 괄호 속 다른 글자의 이름
#   'Fa La La (feat. Boyz II Men)', 'This Christmas (Tatoun Mashup)' 처럼 곡명에 붙는 괄호는 제외
_ARTIST_MARK = re.compile(r"^[^()]+\((?!\s*(?:feat|ft)\b)(?![^)]*\b(?:mashup|remix|mix|ver|version|edit|live|cover)\b)"
                          r"\s*[가-힣A-Za-z0-9 .&]+\s*\)\s*$", re.IGNORECASE)
# 곡명 쪽 표시: 따옴표로 묶음, 커버·버전·라이브·피처링 같은 말
_HANGUL = re.compile(r"[가-힣]")


def _artist_mark(s):
    """'DAY6(데이식스)'처럼 괄호 밖과 안이 서로 다른 글자(한글↔영문)로 쓴 이름이면 가수 쪽으로 봄.
    'My Only Wish (This Year)'처럼 안팎이 같은 글자면 곡명의 일부일 수 있어 단서로 쓰지 않음"""
    if not _ARTIST_MARK.match(s):
        return False
    outside, inside = s.rsplit("(", 1)
    return bool(_HANGUL.search(outside)) != bool(_HANGUL.search(inside))


_SONG_MARK = re.compile(r"^[" + _QUOTES + r"]|\bcover\b|\bver\.|\blive\b|\bclip\b|\bremix\b|\bmedley\b|\bmashup\b"
                        r"|\(\s*(?:feat|ft)\b|원곡", re.IGNORECASE)


def chapter_artist_first(titles):
    """
    챕터 제목 목록을 함께 보고 '가수 - 곡명' 순서인지 판단합니다 (아니면 '곡명 - 가수').
    한 영상의 챕터는 같은 순서로 쓰므로 하나씩 보지 않고 모아서 점수를 냄:
    같은 이름이 여러 번 나오는 쪽, '이름(한글 이름)' 꼴인 쪽은 가수, 따옴표·cover·ver. 가 붙은 쪽은 곡명.
    점수가 같으면 영상 제목과 같은 '가수 - 곡명' 으로 봄
    """
    pairs = []
    for t in titles:
        parts = _SEP.split(_NOISE.sub("", t).strip(), maxsplit=1)
        if len(parts) == 2 and all(x.strip() for x in parts):
            pairs.append((parts[0].strip(), parts[1].strip()))
    if not pairs:
        return True
    score = 0  # 양수면 왼쪽이 가수
    for side, sign in ((0, 1), (1, -1)):
        names = [p[side].lower() for p in pairs]
        score += sign * sum(names.count(n) - 1 for n in set(names))
        score += sign * sum(2 for p in pairs if _artist_mark(p[side]))
        score -= sign * sum(2 for p in pairs if _SONG_MARK.search(p[side]))
    return score >= 0


_PAREN_SPLIT = re.compile(r"^(.+?\))\s+(\S.*)$")                    # '粉雪(Konayuki) Remioromen'
_CJK_TAIL = re.compile(r"^(.*[A-Za-z0-9].*?)\s+([぀-ヿ一-鿿가-힣][぀-ヿ一-鿿가-힣 ]*)$")
_CAPS_TAIL = re.compile(r"^(.*[a-z].*?)\s+([A-Z][A-Z0-9.&'!]*(?:\s+[A-Z][A-Z0-9.&'!]*)*)$")  # 'Good-bye days YUI'
_NOT_ARTIST = {"OST", "MV", "LIVE", "VER", "VER.", "ACOUSTIC", "INST", "INST.", "TV", "SIZE"}
_FEAT_TAIL = re.compile(r"\s*(\((?:feat|ft)\.?[^)]*\))\s*$", re.IGNORECASE)


def split_bare_chapters(chapters):
    """
    챕터 제목에 '-' 같은 구분 기호가 없을 때 '곡명 가수'를 나눠 '가수 - 곡명'으로 바꿉니다.
    단서: 곡명 뒤 괄호 다음의 말, 영문 곡명 뒤의 한자·가나·한글 이름, 끝의 대문자 이름으로 챕터 절반 이상이
    나뉠 때만 바꾸고(곡명만 있는 챕터 목록을 잘못 자르지 않게), 그다음 여러 챕터 끝에 되풀이되는 이름으로 나머지를 나눔.
    바꿨으면 True를 함께 돌려줌.
    chapters: [(시작, 끝, 제목)] → (chapters, 바꿨는지)
    """
    titles = [t for _, _, t in chapters]
    if len(titles) < 2 or any(_SEP.search(_NOISE.sub("", t)) for t in titles):
        return chapters, False
    pairs = [None] * len(titles)
    for i, t in enumerate(titles):
        m = _PAREN_SPLIT.match(t.strip())
        if m:
            pairs[i] = (m.group(1), m.group(2))
    # 앞에서 찾은 가수, 그리고 두 챕터 이상의 끝에 같은 말(1~4단어)이 오면 그것도 가수로 봄
    known = {p[1].lower() for p in pairs if p}
    for t in titles:
        w = t.split()
        for k in range(1, min(4, len(w) - 1) + 1):
            tail = " ".join(w[-k:])
            if sum(1 for x in titles if x.lower().endswith(" " + tail.lower())) >= 2:
                known.add(tail.lower())
    for i, t in enumerate(titles):
        if pairs[i]:
            continue
        m = _CJK_TAIL.match(t.strip()) or _CAPS_TAIL.match(t.strip())
        if m and m.group(2).upper() not in _NOT_ARTIST:
            pairs[i] = (m.group(1), m.group(2))
    # 되풀이되는 끝말('White Christmas'·'Last Christmas')은 곡명일 수도 있어, 위 단서만으로 절반을 넘겨야 적용함
    if sum(1 for p in pairs if p) * 2 < len(titles):
        return chapters, False
    for i, t in enumerate(titles):
        hit = max((a for a in known if t.lower().endswith(" " + a)), key=len, default=None)
        if hit and (not pairs[i] or len(hit) > len(pairs[i][1])):
            pairs[i] = (t[: -len(hit)].strip(), t[-len(hit):])
    out = []
    for (s, e, t), p in zip(chapters, pairs):
        if p:
            song, artist = p[0].strip(), p[1].strip()
            f = _FEAT_TAIL.search(artist)  # 'Aoyama Thelma (feat. Soulja)' → 피처링은 곡명 쪽으로
            if f:
                artist, song = artist[: f.start()].strip(), f"{song} {f.group(1)}"
            t = f"{artist} - {song}"
        out.append((s, e, t))
    return out, True


# 설명란의 '44:27 - 46:36 곡명'을 유튜브가 챕터로 만들면 끝 시각 '46:36'이 제목 앞에 남음
_CH_TIME = re.compile(r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}\s*[-–—~|]?\s*(?=\S)")
_CH_NO = re.compile(r"^\s*(?:No\.?\s*|#)?(\d{1,3})(?:\s*[.):_\-]+\s*|\s+)(?=\S)", re.IGNORECASE)  # '1..', '02.', 'No.3', '#4'
_CH_YEAR = re.compile(r"\s*[(\[]\s*(?:19|20)\d{2}\s*[)\]]\s*$")  # 끝의 발표 연도 '(1994)'


def strip_chapter_numbers(chapters):
    """
    챕터 제목 앞에 '1..', '02.' 같은 번호가 이미 붙어 있으면 뗍니다 (파일 이름의 '01 - '와 겹치지 않게).
    모든 제목의 번호가 1씩 늘어나는 연속 번호일 때만 떼므로 '1999 - Prince' 같은 곡명은 그대로 둡니다.
    제목 맨 앞에 남은 시각('46:36 Winter Wonderland')도 뗌.
    chapters: [(시작, 끝, 제목)]
    """
    def drop_time(s, e, t):
        m = _CH_TIME.match(t)
        if not m:
            return t
        sec = 0
        for x in re.findall(r"\d+", m.group(0)):
            sec = sec * 60 + int(x)
        # 그 챕터의 시작·끝 시각과 맞을 때만 뗌 ('10:35 - Tiësto' 같은 곡명은 그대로)
        return t[m.end():] if any(v is not None and abs(sec - v) <= 5 for v in (s, e)) else t

    chapters = [(s, e, drop_time(s, e, t)) for s, e, t in chapters]
    # 모든 제목 끝에 발표 연도('(1994)')가 붙은 목록이면 연도를 뗌 (곡명·가수 구분을 가리지 않게)
    if len(chapters) >= 2 and all(_CH_YEAR.search(t) for _, _, t in chapters):
        chapters = [(s, e, _CH_YEAR.sub("", t)) for s, e, t in chapters]
    nums = [_CH_NO.match(t) for _, _, t in chapters]
    if len(chapters) < 2 or not all(nums):
        return chapters
    vals = [int(m.group(1)) for m in nums]
    if any(b != a + 1 for a, b in zip(vals, vals[1:])):
        return chapters
    return [(s, e, t[m.end():].strip()) for (s, e, t), m in zip(chapters, nums)]


def music_meta(meta, chapter=False):
    """
    유튜브 정보에서 MP3 태그용 곡 정보를 뽑습니다.
    1) 공식 음원 영상이면 유튜브가 주는 곡명·가수·앨범·발매 연도를 그대로 씀
    2) 없으면 제목을 나눠 씀: 영상 제목은 '가수 - 곡명'. 챕터 제목은 chapter_artist_first()가 정한 순서
       chapter: False(영상), True 또는 "song_first"(곡명 - 가수), "artist_first"(가수 - 곡명)
    """
    raw = meta.get("title") or ""
    out = {"title": raw, "artist": None, "album": None, "album_artist": None, "year": None, "track_no": None}
    if not chapter:
        artists = meta.get("artists") or ([meta["artist"]] if meta.get("artist") else [])
        if meta.get("track"):
            out["title"] = meta["track"]
        if artists:
            out["artist"] = ", ".join(artists)
        out["album"] = meta.get("album")
        out["album_artist"] = meta.get("album_artist") or (", ".join(meta["album_artists"]) if meta.get("album_artists") else None)
        year = meta.get("release_year") or (meta.get("release_date") or "")[:4]
        out["year"] = str(year) if year else None
        out["track_no"] = meta.get("track_number")
    if not out["artist"]:
        text = _NOISE.sub("", raw).strip()
        parts = _SEP.split(text, maxsplit=1)
        if len(parts) == 2 and all(x.strip() for x in parts):
            song_first = chapter and chapter != "artist_first"
            song, artist = (parts[0], parts[1]) if song_first else (parts[1], parts[0])
            song = song.strip()
            if len(song) > 1 and song[0] in _QUOTES and song[-1] in _QUOTES:  # 'Ah-Choo' → Ah-Choo
                song = song[1:-1].strip()
            out["title"], out["artist"] = song, artist.strip()
        else:
            out["title"] = text or raw
    return out


def apply_tags(mp3, meta, id3_mode, custom_title=None, allow_unicode=False, cover=None):
    """
    MP3 파일에 ID3 태그를 적용합니다.
    한글 깨짐 방지를 위해 UTF-16 또는 UTF-8 인코딩을 명시적으로 설정합니다.
    기존 태그를 완전히 교체하여 인코딩 충돌을 방지합니다.
    """
    if not mp3 or not os.path.exists(mp3):
        print(f"[ERROR] MP3 파일이 존재하지 않습니다: {mp3}")
        return False

    # ID3 버전 및 인코딩 설정
    if id3_mode == "v23_utf16":
        encoding = 1  # UTF-16 (한글 호환성이 더 좋음)
        v2ver = 3
        use_euckr = False
        print("[DEBUG] ID3v2.3 UTF-16 모드로 태그 적용")
    elif id3_mode == "v23_euckr":
        encoding = 0  # ISO-8859-1 (EUC-KR 텍스트를 바이너리로 저장)
        v2ver = 3
        use_euckr = True
        print("[DEBUG] ID3v2.3 EUC-KR 모드로 태그 적용 (호환성 강화)")
    else:
        encoding = 3  # UTF-8
        v2ver = 4
        use_euckr = False
        print("[DEBUG] ID3v2.4 UTF-8 모드로 태그 적용")

    # 메타데이터 추출 및 검증
    music = music_meta(meta, chapter=meta.get("_chapter", False))
    title = clean_title(custom_title if custom_title else music["title"]) or "Unknown Title"
    uploader = clean_title(music["artist"] or "") or re.sub(r"\s*-\s*Topic$", "", meta.get("uploader") or "") or "Unknown Artist"
    extras = [(TALB, clean_title(music["album"] or "")), (TPE2, clean_title(music["album_artist"] or "")), (TDRC, music["year"]),
              (TRCK, str(music["track_no"]) if music["track_no"] else None)]
    desc = "" if custom_title else meta.get("description", "")
    categories = meta.get("categories", ["Misc"])
    category = categories[0] if isinstance(categories, list) and categories else "Misc"
    genre = "Misc" if custom_title else map_genre(category)

    # 유니코드 문자 정리 (기본값: 정리함, EUC-KR 모드이거나 사용자가 허용하지 않은 경우)
    if not allow_unicode or use_euckr:
        title = clean_for_euckr(title)
        uploader = clean_for_euckr(uploader)
        genre = clean_for_euckr(genre)
        desc = clean_for_euckr(desc)
        extras = [(cls, clean_for_euckr(v) if v else v) for cls, v in extras]
        clean_reason = "EUC-KR" if use_euckr else "기본 정책"
        print(f"[DEBUG] 유니코드 문자 정리 완료 ({clean_reason}) - 제목: {title}")
    else:
        print("[DEBUG] 유니코드 문자 유지 (사용자 옵션)")

    # 문자열 길이 제한 (ID3 태그 표준 준수)
    title = title[:100] if len(title) > 100 else title
    uploader = uploader[:100] if len(uploader) > 100 else uploader
    genre = genre[:30] if len(genre) > 30 else genre

    try:
        print(f"[DEBUG] 태그 적용 시작: {title} - {uploader}")

        # 기존 ID3 태그 제거 (인코딩 충돌 방지)
        try:
            existing = ID3(mp3)
            existing.delete()
            print("[DEBUG] 기존 ID3 태그 삭제 완료")
        except error:
            print("[DEBUG] 기존 ID3 태그가 없음")
        except Exception as e:
            print(f"[DEBUG] 기존 태그 삭제 중 오류 (무시): {e}")

        # 새로운 ID3 객체 생성
        id3 = ID3()

        # 텍스트 프레임 추가 (인코딩 방식에 따라 처리)
        if use_euckr:
            # EUC-KR 모드: 바이너리 데이터로 저장
            try:
                title_bytes = title.encode('euc-kr')
                uploader_bytes = uploader.encode('euc-kr')
                genre_bytes = genre.encode('euc-kr')

                id3.add(TIT2(encoding=encoding, text=[title_bytes]))  # 제목
                id3.add(TPE1(encoding=encoding, text=[uploader_bytes]))  # 아티스트
                id3.add(TCON(encoding=encoding, text=[genre_bytes]))  # 장르
                for cls, v in extras:  # 앨범·앨범 가수·연도·트랙 번호
                    if v:
                        id3.add(cls(encoding=encoding, text=[v.encode('euc-kr')]))

                print(f"[DEBUG] EUC-KR 바이너리 태그 생성 완료")
            except UnicodeEncodeError as e:
                print(f"[WARN] EUC-KR 인코딩 실패, UTF-16 대체 사용: {e}")
                # EUC-KR 실패 시 UTF-16으로 대체
                encoding = 1
                id3.add(TIT2(encoding=encoding, text=[title]))
                id3.add(TPE1(encoding=encoding, text=[uploader]))
                id3.add(TCON(encoding=encoding, text=[genre]))
                for cls, v in extras:
                    if v:
                        id3.add(cls(encoding=encoding, text=[v]))
        else:
            # UTF-16 또는 UTF-8 모드: 일반 텍스트
            id3.add(TIT2(encoding=encoding, text=[title]))  # 제목
            id3.add(TPE1(encoding=encoding, text=[uploader]))  # 아티스트
            id3.add(TCON(encoding=encoding, text=[genre]))  # 장르
            for cls, v in extras:  # 앨범·앨범 가수·연도·트랙 번호
                if v:
                    id3.add(cls(encoding=encoding, text=[v]))

        # 가사/설명 추가 (있는 경우에만)
        if desc and len(desc.strip()) > 0:
            # 설명이 너무 길면 잘라내기
            desc_truncated = desc[:1000] + "..." if len(desc) > 1000 else desc

            if use_euckr:
                try:
                    desc_bytes = desc_truncated.encode('euc-kr')
                    id3.add(USLT(encoding=encoding, lang="kor", desc="Description", text=desc_bytes))
                except UnicodeEncodeError:
                    # EUC-KR 실패 시 설명은 생략
                    print("[WARN] 설명 EUC-KR 인코딩 실패, 설명 생략")
            else:
                id3.add(USLT(encoding=encoding, lang="kor", desc="Description", text=desc_truncated))

            print("[DEBUG] 설명 태그 추가 완료")

        # 앨범 커버 이미지 추가
        # cover: 커버 경로를 직접 받음 (없으면 mp3 옆의 _cover.jpg)
        cover_path = cover or os.path.splitext(mp3)[0] + "_cover.jpg"
        if os.path.exists(cover_path):
            try:
                with open(cover_path, "rb") as img:
                    cover_data = img.read()
                    if len(cover_data) > 0:  # 파일이 비어있지 않은지 확인
                        id3.add(
                            APIC(
                                encoding=encoding,
                                mime="image/jpeg",
                                type=3,  # Cover (front)
                                desc="Album Cover",
                                data=cover_data
                            )
                        )
                        print("[DEBUG] 앨범 커버 추가 완료")
                    else:
                        print("[WARN] 앨범 커버 파일이 비어있습니다.")
            except IOError as e:
                print(f"[WARN] 앨범 커버 읽기 실패: {e}")

        # ID3 태그를 파일에 저장
        id3.save(mp3, v2_version=v2ver)
        print(f"[DEBUG] ID3 태그 저장 완료 (v2.{v2ver})")

        # 저장 후 검증
        try:
            verify_id3 = ID3(mp3)
            saved_title = str(verify_id3.get('TIT2', ['']))
            if title in saved_title:
                print("[DEBUG] 태그 저장 검증 성공")
                return True
            else:
                print("[WARN] 태그 저장 검증 실패 - 제목이 일치하지 않음")
                return False
        except Exception as e:
            print(f"[WARN] 태그 검증 중 오류: {e}")
            return True  # 저장은 성공했을 가능성이 있으므로 True 반환

    except IOError as e:
        print(f"[ERROR] 파일 I/O 오류로 ID3 태그 적용 실패: {e}")
        return False
    except Exception as e:
        print(f"[ERROR] ID3 태그 적용 중 예상치 못한 오류: {e}")
        return False


# ==========================================================
# FFmpeg 프로그레스바
# ==========================================================

def _unique(path):
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(path):
        path = f"{base} ({n}){ext}"
        n += 1
    return path


def _song_key(path):
    """같은 곡 비교용: (파일 이름에서 ' (2)' 뗀 것, (곡명, 가수))"""
    stem = re.sub(r" \(\d+\)$", "", os.path.splitext(os.path.basename(path))[0]).casefold()
    try:
        t = ID3(path)
        title, artist = str(t.get("TIT2", "")).strip().casefold(), str(t.get("TPE1", "")).strip().casefold()
    except Exception:
        title = artist = ""
    return stem, ((title, artist) if title and artist else None)


def _quality(path):
    """음질 비교 기준: 비트레이트 → 샘플레이트"""
    try:
        info = MP3(path).info
        return (info.bitrate, info.sample_rate)
    except Exception:
        return (0, 0)


def _to_trash(path):
    """지우지 않고 휴지통으로 옮김 (Windows 휴지통 포함. 휴지통을 못 찾으면 삭제)"""
    try:
        from send2trash import send2trash
        send2trash(path)
        return
    except Exception:
        pass
    trash = os.path.expanduser("~/.Trash")
    if os.path.isdir(trash):
        shutil.move(path, _unique(os.path.join(trash, os.path.basename(path))))
    else:
        os.remove(path)


def keep_better_mp3(new):
    """
    같은 폴더에 같은 곡 MP3가 이미 있으면 음질이 더 좋은 파일 하나만 남깁니다.
    같은 곡: 파일 이름이 같거나(' (2)' 같은 번호는 무시) 태그의 곡명·가수가 같음
    음질이 같으면 기존 파일을 남기고, 밀려난 파일은 휴지통으로 옮깁니다. 남은 파일 경로를 돌려줍니다.
    """
    folder = os.path.dirname(os.path.abspath(new))
    stem, tag = _song_key(new)
    same = []
    for name in os.listdir(folder):
        old = os.path.join(folder, name)
        if not name.lower().endswith(".mp3") or os.path.abspath(old) == os.path.abspath(new):
            continue
        o_stem, o_tag = _song_key(old)
        if o_stem == stem or (tag and o_tag == tag):
            same.append(old)
    if not same:
        return new
    best_old = max(same, key=_quality)
    if _quality(new) > _quality(best_old):
        target = best_old if _song_key(best_old)[0] == stem else new
        for old in same:
            _to_trash(old)
            print(f"[INFO] 같은 곡의 더 낮은 음질 파일을 휴지통으로 옮김: {os.path.basename(old)}")
        if target != new:
            os.rename(new, target)
        return target
    _to_trash(new)
    print(f"[INFO] 같은 곡이 이미 같거나 더 좋은 음질로 있어 기존 파일을 남김: {os.path.basename(best_old)}")
    return best_old


def album_artist_of(info):
    """챕터 분할 앨범의 앨범 가수: 유튜브 음원 정보의 가수 → 채널 이름 (모음집 제목은 '가수 - 곡명' 형식이 아니라 해석하지 않음)"""
    artists = info.get("artists") or ([info["artist"]] if info.get("artist") else [])
    return ", ".join(artists) or re.sub(r"\s*-\s*Topic$", "", info.get("uploader") or "") or None


def read_id3(mp3):
    """태그가 없는 mp3도 빈 ID3로 다룸"""
    try:
        return ID3(mp3)
    except error:
        return ID3()


class Album:
    """
    여러 URL(재생목록 포함)을 한 앨범으로 묶음 (mp3만).
    새 앨범: 앨범 이름의 폴더를 새로 만들고 '01 - 제목.mp3'부터 번호를 매김
    기존 앨범(folder): 그 폴더의 mp3 사이(insert_at번째 곡 뒤, None이면 맨 뒤)에 새 곡을 끼워 넣음
    finish()에서 실패한 곡을 빼고 기존 곡까지 번호를 다시 매긴 뒤 앨범·트랙 번호(n/전체)·앨범 가수를 씁니다.
    새 곡의 변환·분할·태그는 모두 임시 폴더(stage)에서 하고, finish()에서 완성된 파일만 앨범 폴더로 옮김
    (앨범 폴더가 Dropbox 같은 동기화 폴더면 쓰는 중인 파일을 동기화 프로그램이 잡아 오류가 나기 때문)
    """

    def __init__(self, name, outdir=".", folder=None, insert_at=None):
        self.existing = []
        if folder:
            self.folder = folder
            info = Album.scan(folder)
            self.existing = [os.path.join(folder, f) for f in info["tracks"]]
            self.name = name or info["name"]
            n = len(self.existing)
            self.insert_at = n if insert_at is None or insert_at < 0 else min(int(insert_at), n)
        else:
            self.name = name
            base = os.path.join(outdir, sanitize(name) or "album")
            self.folder, n = base, 2
            while os.path.exists(self.folder):
                self.folder = f"{base} ({n})"
                n += 1
            self.insert_at = 0  # 폴더는 finish()에서 만듦 (모두 실패하면 빈 폴더를 남기지 않게)
        self.stage = tempfile.mkdtemp(prefix="downtube_album_")
        self.parts = {}  # 항목 순서 → 그 항목의 곡 경로들 (동시에 처리해도 순서가 섞이지 않게)
        self.files = []
        self._lock = threading.Lock()

    @staticmethod
    def scan(folder):
        """기존 앨범 폴더의 곡 목록(파일 이름순)과 앨범 이름(첫 곡의 앨범 태그, 없으면 폴더 이름)"""
        tracks = sorted(f for f in os.listdir(folder) if f.lower().endswith(".mp3") and not f.startswith("."))
        name = ""
        for f in tracks:
            name = str(read_id3(os.path.join(folder, f)).get("TALB", "")).strip()
            if name:
                break
        return {"name": name or os.path.basename(os.path.normpath(folder)), "tracks": tracks}

    def next_path(self, title, index=0):
        """index: 몇 번째 URL(항목)인지. 처리 중에는 임시 이름 '_new 항목.곡 - 제목'으로 두고 finish()에서 번호를 매김"""
        with self._lock:
            lst = self.parts.setdefault(index, [])
            path = os.path.join(self.stage, f"_new {index:03d}.{len(lst) + 1:03d} - {sanitize(title) or 'track'}.mp3")
            lst.append(path)
            return path

    def discard(self, index):
        """실패한 항목이 실패 전에 만든 곡을 지우고 앨범에서 뺌 (반쪽 항목이 앨범에 섞이지 않게)"""
        with self._lock:
            for f in self.parts.pop(index, []):
                if os.path.exists(f):
                    os.remove(f)

    def finish(self, id3_mode):
        new = [f for i in sorted(self.parts) for f in self.parts[i] if os.path.exists(f)]
        old = [f for f in self.existing if os.path.exists(f)]
        k = min(self.insert_at, len(old))
        files = old[:k] + new + old[k:]
        artists = {str(read_id3(f).get("TPE1", "")).strip() for f in files}
        artists.discard("")
        album_artist = artists.pop() if len(artists) == 1 else "Various Artists"
        width = max(2, len(str(len(files))))  # 100곡이 넘으면 001 처럼 맞춰 이름순 정렬이 어긋나지 않게
        targets = []
        for i, f in enumerate(files, 1):
            title = re.sub(r"^(_new [\d.]+|\d{1,3})\s*-\s*", "", os.path.basename(f))  # '1999 - …' 같은 곡명은 번호로 보지 않음
            targets.append(os.path.join(self.folder, f"{i:0{width}d} - {title}"))
        if new:
            os.makedirs(self.folder, exist_ok=True)
        # 이름이 바뀌는 기존 곡은 다른 곡 이름과 겹치지 않게 임시 이름을 거쳐 바꿈
        moving = {}
        for f, t in zip(files, targets):
            if f in old and f != t:
                tmp = os.path.join(self.folder, f".renumber_{len(moving):05d}.mp3")
                os.rename(f, tmp)
                moving[f] = tmp
        done = []
        for i, (f, t) in enumerate(zip(files, targets), 1):
            if f in old:
                if f in moving:
                    os.rename(moving[f], t)
                add_id3_extras(t, id3_mode, album=self.name, track=f"{i}/{len(files)}", album_artist=album_artist)
            else:  # 새 곡: 임시 폴더에서 태그까지 마친 뒤 앨범 폴더로 옮김
                add_id3_extras(f, id3_mode, album=self.name, track=f"{i}/{len(files)}", album_artist=album_artist)
                shutil.move(f, t)
            done.append(t)
        shutil.rmtree(self.stage, ignore_errors=True)
        self.files = done
        return done


def add_id3_extras(mp3, id3_mode, album=None, track=None, chapters=None, album_artist=None):
    """apply_tags 뒤에 앨범·앨범 가수·트랙 번호·챕터(ID3 CHAP)를 덧붙입니다. chapters: [(시작초, 끝초, 제목)]"""
    enc, v2ver = (3, 4) if id3_mode == "v24_utf8" else (1, 3)
    tags = read_id3(mp3)
    album, album_artist = clean_title(album or ""), clean_title(album_artist or "")
    if album:
        tags.add(TALB(encoding=enc, text=[album]))
    if album_artist:
        # 곡마다 가수가 달라도 음악 앱이 한 앨범으로 묶어 보여 주게 함
        tags.add(TPE2(encoding=enc, text=[album_artist]))
    if track:
        tags.add(TRCK(encoding=enc, text=[track]))
    if chapters:
        ids = [f"chp{i}" for i in range(len(chapters))]
        tags.add(CTOC(element_id="toc", flags=CTOCFlags.TOP_LEVEL | CTOCFlags.ORDERED, child_element_ids=ids,
                      sub_frames=[TIT2(encoding=enc, text=["Chapters"])]))
        for cid, (s, e, title) in zip(ids, chapters):
            tags.add(CHAP(element_id=cid, start_time=int(s * 1000), end_time=int(e * 1000),
                          sub_frames=[TIT2(encoding=enc, text=[title])]))
    tags.save(mp3, v2_version=v2ver)


def convert_to_mp3(src, dst, duration, start=None, end=None):
    """
    FFmpeg를 사용하여 오디오 파일을 고품질 MP3로 변환합니다.
    실시간 프로그레스바를 표시하여 사용자에게 진행상황을 알려줍니다.
    320kbps의 고품질로 변환하며, Ctrl+C 중단을 지원합니다.
    실패하거나 중단되면 만들다 만 dst는 지웁니다.
    """

    if not src or not os.path.exists(src):
        print(f"[ERROR] 원본 파일이 존재하지 않습니다: {src}")
        return False

    if duration <= 0:
        print("[WARN] 영상 길이가 유효하지 않음, 기본값 사용")
        duration = 60  # 기본값으로 1분 설정

    # 챕터 분할: 원본 음성에서 바로 잘라 한 번만 인코딩 (mp3를 다시 mp3로 만들지 않음)
    seek = (["-ss", str(start)] if start is not None else []) + (["-to", str(end)] if end is not None else [])

    # FFmpeg 명령어 구성 (고품질 MP3 변환)
    cmd = [
        "ffmpeg", "-y",  # 기존 파일 덮어쓰기
        *seek,
        "-i", src,       # 입력 파일
        "-vn",           # 비디오 스트림 제외
        "-ac", "2",      # 항상 스테레오(2채널)로 변환
        *MP3_ENCODE,     # 최고 음질 MP3 (320kbps, LAME -q 0)
        "-progress", "pipe:1",    # 프로그레스 정보를 stdout으로 출력
        dst
    ]

    proc = None
    ok = False
    try:
        if TERMINATE:
            return False
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
            bufsize=1
        )
        FFMPEG_PROCS.add(proc)

        pbar = tqdm(total=100, desc="변환 중", ncols=80, unit="%", disable=not BARS)

        # FFmpeg의 프로그레스 출력을 파싱하여 진행률 계산
        for line in proc.stdout:
            if TERMINATE:
                print("\n[INFO] 사용자 요청으로 변환 중단")
                proc.terminate()
                break

            line = line.strip()
            # FFmpeg가 출력하는 현재 처리 시간 파싱
            if line.startswith("out_time_ms"):
                try:
                    out_ms = int(line.split("=")[1])
                    cur = out_ms / 1_000_000  # 마이크로초를 초로 변환
                    progress = min(100, (cur / duration) * 100)
                    pbar.n = int(progress)
                    pbar.refresh()
                except (ValueError, IndexError, ZeroDivisionError):
                    continue  # 파싱 오류 시 무시하고 계속

        # 프로세스 종료 대기
        return_code = proc.wait()
        pbar.n = 100
        pbar.close()

        if return_code == 0 and not TERMINATE:
            print(f"[DEBUG] MP3 변환 완료: {dst}")
            ok = True
            return True
        else:
            print(f"[ERROR] FFmpeg 변환 실패 (exit code: {return_code})")
            return False

    except Exception as e:
        print(f"[ERROR] MP3 변환 중 오류 발생: {e}")
        if 'pbar' in locals():
            pbar.close()
        return False
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            FFMPEG_PROCS.discard(proc)
        if not ok and os.path.exists(dst):
            os.remove(dst)  # 반쪽짜리 결과 파일은 남기지 않음


# ==========================================================
# 다운로드 훅 → 프로그레스바
# ==========================================================

class ProgressHook:
    """
    yt-dlp 다운로드 진행상황을 실시간으로 표시하는 콜백 클래스입니다.
    다운로드 속도, 파일 크기, 진행률을 사용자 친화적인 형태로 보여줍니다.
    """

    def __init__(self):
        self.pbar = None

    def __call__(self, d):
        """
        yt-dlp가 다운로드 진행상황을 알릴 때마다 호출되는 메서드
        """
        if TERMINATE:
            raise RuntimeError("사용자 중단")  # 다운로드를 바로 멈춤

        try:
            if d["status"] == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                if total and total > 0:
                    if self.pbar is None:
                        self.pbar = tqdm(
                            total=total,
                            unit="B",
                            unit_scale=True,
                            desc="다운로드 중",
                            ncols=80,
                            disable=not BARS,
                        )
                    downloaded = d.get("downloaded_bytes", 0)
                    if downloaded <= total:  # 유효한 범위 내에서만 업데이트
                        self.pbar.n = downloaded
                        self.pbar.refresh()

            elif d["status"] == "finished":
                if self.pbar:
                    self.pbar.n = self.pbar.total
                    self.pbar.close()
                    self.pbar = None
                print("[DEBUG] 다운로드 완료")

            elif d["status"] == "error":
                if self.pbar:
                    self.pbar.close()
                    self.pbar = None
                print(f"[ERROR] 다운로드 오류: {d.get('error', 'Unknown error')}")

        except Exception as e:
            print(f"[WARN] 프로그레스바 업데이트 중 오류: {e}")
            if self.pbar:
                self.pbar.close()
                self.pbar = None


# ==========================================================
# 단일 동영상 처리
# ==========================================================

def _process_video(url, mode, save_thumb, limit, id3_mode, custom_title=None, allow_unicode=False, chapters="auto",
                  dedupe=True, album=None, index=0):
    """
    하나의 YouTube URL을 처리하는 메인 함수입니다.
    다운로드 → 썸네일 처리 → 변환 → ID3 태그 적용까지의 전 과정을 수행합니다.

    Args:
        url: YouTube URL
        mode: 'mp3' 또는 'mp4'
        save_thumb: 썸네일 저장 여부
        limit: 다운로드 속도 제한 (KB/s)
        id3_mode: ID3 태그 인코딩 모드
        custom_title: 사용자 지정 제목
        allow_unicode: 유니코드 특수문자 허용 여부
        album: Album 객체면 곡을 그 앨범 폴더에 이어지는 번호로 저장 (태그는 album.finish()에서 마무리)
        dedupe: 같은 곡 MP3가 이미 있으면 음질이 더 좋은 파일만 남김 (mp3 한 파일 저장일 때)
        chapters: 유튜브 챕터 처리 (mp3만) - off / embed(한 파일에 챕터 표시) / split(챕터별 파일로 분할)

    Returns:
        성공 시 최종 파일 경로, 실패 시 None
    """
    if TERMINATE:
        return None

    if not url or not isinstance(url, str):
        print("[ERROR] 유효하지 않은 URL입니다.")
        return None

    hook = ProgressHook()
    # 영상마다 자기 임시 폴더에 받음: 동시에 받는 다른 영상(같은 제목 포함)과 파일이 섞이지 않음
    tmpdir = tempfile.mkdtemp(prefix="downtube_")

    # yt-dlp 옵션 설정
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [hook],
        "ratelimit": f"{limit}K" if limit else None,
        # "best"를 앞에 두면 영상+음성이 합쳐진 저화질(대개 360p) 단일 파일이 먼저 골라짐
        # → 최고 화질 영상과 최고 음질 음성을 따로 받아 mp4로 합친다 (재인코딩 없음)
        "format": "bestaudio/best" if mode == "mp3" else "bestvideo*+bestaudio/best",
        "merge_output_format": "mp4",
        # 합칠 필요 없는 단일 파일(webm 등)로 받아진 경우에도 mp4로 옮겨 담음
        "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}] if mode == "mp4" else [],
        "outtmpl": os.path.join(tmpdir, "src.%(ext)s"),
        "ignoreerrors": False,  # 오류 발생 시 중단
        "js_runtimes": {"node": {}},  # JS 런타임 없으면 우회 클라이언트로 빠져 403 발생
        "http_headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
            "Referer": "https://www.youtube.com/"
        }
    }

    try:
        print(f"[INFO] 영상 처리 시작: {url}")

        # 1) 다운로드 및 메타데이터 추출
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            if not info:
                print("[ERROR] 영상 정보를 가져올 수 없습니다.")
                return None
            print(f"[DEBUG] 영상 제목: {info.get('title', 'Unknown')}")
        except Exception as e:
            print(f"[ERROR] 영상 다운로드 실패: {url} | {e}")
            return None

        if TERMINATE:
            return None

        # 2) 다운로드된 파일 경로 확인
        downloads = info.get("requested_downloads") or []
        filepath = downloads[0].get("filepath") if downloads else None
        if not filepath or not os.path.exists(filepath):
            found = [os.path.join(tmpdir, f) for f in os.listdir(tmpdir) if f.startswith("src.")]
            if not found:
                print(f"[ERROR] 다운로드된 파일을 찾을 수 없습니다: {url}")
                return None
            filepath = found[0]

        base = os.path.join(tmpdir, "src")  # 썸네일·커버는 임시 폴더에 만들고 끝나면 함께 지움
        # 저장 이름: 사용자 지정 제목(단일 영상) 또는 영상 제목, 아이콘·말머리는 정리
        use_custom = custom_title and ("list=" not in url) and not album
        name = sanitize(custom_title if use_custom else info.get("title", "untitled"))
        cover = base + "_cover.jpg"

        # 3) 썸네일 처리 (요청된 경우에만)
        if save_thumb:
            thumb = download_best_thumbnail(info, base)
            if thumb:
                make_square_cover(thumb, base)
            else:
                print("[WARN] 썸네일 다운로드 실패")

        def tag(out, meta, title=None):
            """apply_tags는 mp3와 같은 이름의 _cover.jpg를 찾으므로 잠시 옆에 두었다가 지움"""
            slot = os.path.splitext(out)[0] + "_cover.jpg"
            if os.path.exists(cover):
                shutil.copy(cover, slot)
            try:
                return apply_tags(out, meta, id3_mode, custom_title=title, allow_unicode=allow_unicode)
            finally:
                if os.path.exists(slot):
                    os.remove(slot)

        # 4) 챕터
        chs = [(c["start_time"], c["end_time"], c.get("title") or f"Chapter {i}")
               for i, c in enumerate(info.get("chapters") or [], 1)]
        chs = strip_chapter_numbers(chs)
        if mode == "mp3" and chapters in ("embed", "split") and not chs:
            print("[INFO] 이 영상에는 유튜브 챕터가 없어 챕터 옵션을 적용하지 않습니다.")
        if chapters == "auto":  # 기본값: 챕터가 있는 mp3는 챕터별 파일로 분할
            chapters = "split" if mode == "mp3" else "off"

        # 5-1) 챕터별 분할
        if mode == "mp3" and chapters == "split" and chs:
            album_name = custom_title or info.get("title", "untitled")
            if album:
                folder = album.folder
            else:
                with PATH_LOCK:
                    folder, n = name, 2
                    while os.path.exists(folder):
                        folder = f"{name} ({n})"
                        n += 1
                    os.makedirs(folder)
            print(f"[INFO] 챕터 {len(chs)}개로 분할합니다 → {folder}/")
            chs, bare = split_bare_chapters(chs)  # 구분 기호 없는 '곡명 가수' → '가수 - 곡명'
            order = "artist_first" if bare or chapter_artist_first([c[2] for c in chs]) else "song_first"
            for i, (s, e, title) in enumerate(chs, 1):
                if TERMINATE:
                    return None
                out = album.next_path(title, index) if album else os.path.join(
                    folder, f"{i:0{max(2, len(str(len(chs))))}d} - {sanitize(title)}.mp3")
                print(f"[INFO] 분할 {i}/{len(chs)}: {title}")
                if not convert_to_mp3(filepath, out, e - s, start=s, end=e):
                    print("[ERROR] 챕터 분할 실패")
                    return None
                tag(out, {**info, "title": title, "description": "", "_chapter": order})
                if not album:  # 앨범으로 묶을 때는 album.finish()가 한꺼번에 씀
                    add_id3_extras(out, id3_mode, album=album_name, track=f"{i}/{len(chs)}",
                                   album_artist=album_artist_of(info))
            return folder

        # 5-2) mp3 한 파일
        if mode == "mp3":
            if album:
                mp3_path = album.next_path(custom_title or info.get("title", "untitled"), index)
            else:
                with PATH_LOCK:  # 같은 이름이 있어도 덮어쓰지 않고 따로 만든 뒤 음질 비교
                    mp3_path = _unique(name + ".mp3")
                    open(mp3_path, "a").close()
            print(f"[INFO] MP3 변환 시작 → {os.path.basename(mp3_path)}")
            if not convert_to_mp3(filepath, mp3_path, info.get("duration") or 60):
                print("[ERROR] MP3 변환 실패")
                return None
            if tag(mp3_path, info, custom_title if use_custom else None):
                print("[DEBUG] ID3 태그 적용 완료")
            else:
                print("[WARN] ID3 태그 적용 실패했지만 파일은 생성됨")
            if chapters == "embed" and chs:
                add_id3_extras(mp3_path, id3_mode, chapters=chs)
                print(f"[INFO] 챕터 {len(chs)}개를 MP3 안에 표시했습니다")
            if dedupe and not album:
                with PATH_LOCK:
                    mp3_path = keep_better_mp3(mp3_path)
            return mp3_path

        # 5-3) mp4: 변환 없이 저장 폴더로 옮김
        with PATH_LOCK:
            final_path = _unique(name + os.path.splitext(filepath)[1])
            shutil.move(filepath, final_path)
        print(f"[INFO] MP4 파일 다운로드 완료: {os.path.basename(final_path)}")
        return final_path
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def process_video(*args, **kwargs):
    """동시 작업 수(-j)만큼만 동시에 돌도록 자리를 얻은 뒤 _process_video를 실행"""
    with JOB_SLOTS:
        if TERMINATE:
            return None
        return _process_video(*args, **kwargs)


# ==========================================================
# 플레이리스트 병합
# ==========================================================

def merge_mp3(files, outname):
    """
    여러 MP3 → 하나의 MP3로 병합 (심볼릭 링크 사용으로 특수문자 경로 문제 해결)
    """
    print(f"[DEBUG] 병합 함수 호출됨: {len(files)}개 파일 → {outname}")

    if not files:
        print("[ERROR] 병합할 파일이 없습니다.")
        return False

    # 파일 존재 여부 확인
    valid_files = []
    for f in files:
        if os.path.exists(f):
            valid_files.append(f)
            print(f"[DEBUG] 병합 대상 확인: {f} (크기: {os.path.getsize(f)} bytes)")
        else:
            print(f"[WARN] 파일을 찾을 수 없음: {f}")

    if not valid_files:
        print("[ERROR] 유효한 병합 대상 파일이 없습니다.")
        return False

    if len(valid_files) == 1:
        print("[INFO] 파일이 하나뿐이므로 병합 대신 이름 변경")
        try:
            if os.path.exists(outname):
                os.remove(outname)
            os.rename(valid_files[0], outname)
            print(f"[DEBUG] 파일명 변경 완료: {outname}")
            return True
        except OSError as e:
            print(f"[ERROR] 파일 이름 변경 실패: {e}")
            return False

    # 임시 디렉토리 생성 (심볼릭 링크용)
    temp_dir = "temp_merge"
    list_file = "concat_list.txt"
    symlink_files = []

    try:
        # 임시 디렉토리 생성
        if os.path.exists(temp_dir):
            import shutil
            shutil.rmtree(temp_dir)
        os.makedirs(temp_dir)
        print(f"[DEBUG] 임시 디렉토리 생성: {temp_dir}")

        # 각 파일에 대해 간단한 이름의 심볼릭 링크 생성
        with open(list_file, "w", encoding="utf-8") as f:
            for i, original_file in enumerate(valid_files):
                # 간단한 파일명으로 심볼릭 링크 생성
                link_name = f"{temp_dir}/file_{i:03d}.mp3"
                abs_original = os.path.abspath(original_file)

                # 심볼릭 링크 생성
                os.symlink(abs_original, link_name)
                symlink_files.append(link_name)

                # concat 파일에 추가
                f.write(f"file '{link_name}'\n")
                print(f"[DEBUG] 심볼릭 링크 생성: {link_name} → {abs_original}")

        # concat 파일 내용 확인
        with open(list_file, "r", encoding="utf-8") as f:
            content = f.read()
            print(f"[DEBUG] concat 파일 내용:\n{content}")

        # FFmpeg 명령어 구성
        cmd = [
            "ffmpeg", "-y", "-v", "info",
            "-f", "concat", "-safe", "0",
            "-i", list_file,
            # 이미 320kbps MP3라 다시 인코딩하면 음질만 깎임 → 음성 그대로 이어 붙임 (커버 이미지 스트림 제외)
            "-map", "0:a", "-c:a", "copy",
            outname
        ]

        print(f"[DEBUG] FFmpeg 명령어: {' '.join(cmd)}")

        # FFmpeg 실행
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True
        )

        # 간단한 프로그레스 표시
        pbar = tqdm(total=100, desc="병합 중", ncols=80)

        # 백그라운드에서 진행률 업데이트
        import threading
        def update_progress():
            for i in range(100):
                if proc.poll() is not None:
                    pbar.n = 100
                    pbar.refresh()
                    break
                if TERMINATE:
                    break
                time.sleep(0.1)
                pbar.update(1)

        progress_thread = threading.Thread(target=update_progress)
        progress_thread.start()

        # 프로세스 완료 대기
        stdout, stderr = proc.communicate()
        return_code = proc.returncode

        progress_thread.join()
        pbar.close()

        print(f"[DEBUG] FFmpeg 종료 코드: {return_code}")
        if stderr:
            print(f"[DEBUG] FFmpeg stderr: {stderr}")

        if return_code == 0 and os.path.exists(outname):
            file_size = os.path.getsize(outname)
            print(f"[DEBUG] 병합 성공: {outname} (크기: {file_size} bytes)")
            return True
        else:
            print(f"[ERROR] 병합 실패 (exit code: {return_code})")
            if stderr:
                print(f"[ERROR] FFmpeg 오류: {stderr}")
            return False

    except Exception as e:
        print(f"[ERROR] 병합 중 예외 발생: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        # 정리: 심볼릭 링크와 임시 디렉토리 삭제
        try:
            if os.path.exists(list_file):
                os.remove(list_file)
                print(f"[DEBUG] concat 파일 삭제: {list_file}")
        except Exception as e:
            print(f"[WARN] concat 파일 삭제 실패: {e}")

        try:
            if os.path.exists(temp_dir):
                import shutil
                shutil.rmtree(temp_dir)
                print(f"[DEBUG] 임시 디렉토리 삭제: {temp_dir}")
        except Exception as e:
            print(f"[WARN] 임시 디렉토리 삭제 실패: {e}")


# ==========================================================
# 메인 로직
# ==========================================================

def download(url, mode, save_thumb, limit, id3_mode, merge_flag, custom_title, allow_unicode=False, chapters="auto",
             album_name=None):
    """
    메인 다운로드 / playlist 처리
    """
    if not check_ffmpeg():
        return

    # 메타데이터 추출용 yt-dlp 옵션 (format 지정 안함, 재생목록은 목록만 빠르게 읽음)
    meta_opts = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "extract_flat": "in_playlist",
        "js_runtimes": {"node": {}},
    }

    with YoutubeDL(meta_opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if not info:
            print(f"[ERROR] URL 정보를 가져올 수 없습니다: {url}")
            return

    is_list = "entries" in info

    if not is_list:
        print("[INFO] 단일 영상 처리 시작")
        out = process_video(url, mode, save_thumb, limit, id3_mode, custom_title, allow_unicode, chapters)
        if out:
            print(f"[OK] 완료 → {out}")
        return

    # Playlist 처리
    title = sanitize(info.get("title", "playlist"))
    entries = info.get("entries", [])

    print(f"[INFO] Playlist 감지: {title}")
    print(f"[INFO] 항목 수: {len(entries)}")

    merging = mode == "mp3" and merge_flag != "off" and chapters != "split"
    # 하나로 병합할 재생목록은 기본값(auto)이어도 곡을 나누지 않음
    ch = "off" if merging and chapters == "auto" else chapters

    def one(n, e):
        video_url = e.get("webpage_url") or e.get("url")
        if not video_url and e.get("id"):
            video_url = f"https://www.youtube.com/watch?v={e['id']}"
        if not video_url:
            print(f"[WARN] 유효한 URL을 찾을 수 없음: {e.get('title', 'Unknown')}")
            return None
        print(f"[INFO] 처리 중 ({n}/{len(entries)}): {e.get('title', 'Unknown')}")
        out = process_video(video_url, mode, save_thumb, limit, id3_mode, None, allow_unicode, ch,
                            dedupe=not merging)
        if not out:
            print(f"[WARN] 파일 처리 실패: {e.get('title', 'Unknown')}")
        return out

    # 동시 작업 수(-j)만큼 함께 처리하고, 결과는 재생목록 순서대로 모음 (병합 순서 유지)
    with ThreadPoolExecutor(max_workers=JOBS) as ex:
        results = list(ex.map(lambda a: one(*a), [(n, e) for n, e in enumerate(entries, 1) if e]))
    output_files = [o for o in results if o]

    if TERMINATE:
        print("[WARN] 중단됨.")
        return

    if mode != "mp3":
        print("[INFO] MP3 모드가 아니므로 병합을 건너뜁니다.")
        return

    if chapters == "split":
        print("[INFO] 챕터 분할 모드이므로 병합하지 않습니다.")
        return

    if merge_flag == "off":
        print("[INFO] 병합 옵션: off → 개별 파일 저장")
        return

    do_merge = (merge_flag == "on") or (merge_flag == "auto")
    print(f"[DEBUG] 병합 수행 여부: {do_merge}, 병합 플래그: {merge_flag}, 파일 수: {len(output_files)}")

    if do_merge and output_files:
        merged_title = custom_title if custom_title else title
        merged_file = f"{sanitize(merged_title)}.mp3"

        print(f"[INFO] ==> 병합 시작: {len(output_files)}개 파일을 {merged_file}로 병합합니다")
        print(f"[DEBUG] 현재 작업 디렉토리: {os.getcwd()}")
        print(f"[DEBUG] 병합할 파일 목록:")
        for i, f in enumerate(output_files, 1):
            exists = os.path.exists(f)
            size = os.path.getsize(f) if exists else 0
            print(f"[DEBUG] {i}. {f} (존재: {exists}, 크기: {size} bytes)")

        merge_result = merge_mp3(output_files, merged_file)
        print(f"[DEBUG] 병합 결과: {merge_result}")

        if merge_result:
            # 병합된 파일 확인
            if os.path.exists(merged_file):
                merged_size = os.path.getsize(merged_file)
                print(f"[INFO] 병합된 파일 확인: {merged_file} (크기: {merged_size} bytes)")

                # 병합 성공 시에만 태그 적용 및 원본 파일 삭제
                fake_meta = {"title": merged_title, "uploader": "Playlist", "categories": ["Misc"]}
                apply_tags(merged_file, fake_meta, id3_mode, custom_title=merged_title, allow_unicode=allow_unicode)
                add_id3_extras(merged_file, id3_mode, album=album_name or merged_title)

                # 원본 파일들 삭제
                for f in output_files:
                    try:
                        os.remove(f)
                        print(f"[DEBUG] 원본 파일 삭제: {f}")
                    except Exception as e:
                        print(f"[WARN] 원본 파일 삭제 실패: {f} | {e}")

                print(f"[OK] ✅ 병합 완료 → {merged_file}")
            else:
                print(f"[ERROR] 병합 함수는 성공했다고 했지만 파일이 없음: {merged_file}")
        else:
            print("[ERROR] ❌ 병합 실패 - 개별 파일들을 유지합니다.")
            for f in output_files:
                print(f"[INFO] 개별 파일: {f}")
    elif output_files:
        print(f"[INFO] 병합하지 않음 (do_merge: {do_merge}) - {len(output_files)}개의 개별 파일 생성됨")
        for f in output_files:
            print(f"[INFO] 파일: {f}")
    else:
        print("[WARN] 생성된 파일이 없습니다.")
        print(f"[DEBUG] do_merge: {do_merge}, output_files 길이: {len(output_files)}")


def download_album(urls, save_thumb, limit, id3_mode, album_name, allow_unicode=False, chapters="auto"):
    """
    여러 URL(재생목록이면 안의 영상 전부)을 받아 한 앨범으로 묶습니다 (mp3만).
    챕터 분할(-c split) 영상은 챕터 하나하나가 앨범의 트랙이 되어 번호가 이어집니다.
    """
    if not check_ffmpeg():
        return
    meta_opts = {"quiet": True, "no_warnings": True, "ignoreerrors": True, "extract_flat": "in_playlist",
                 "js_runtimes": {"node": {}}}
    videos, first_title = [], None
    with YoutubeDL(meta_opts) as ydl:
        for url in urls:
            info = ydl.extract_info(url, download=False)
            if not info:
                print(f"[WARN] URL 정보를 가져올 수 없어 건너뜀: {url}")
                continue
            first_title = first_title or info.get("title")
            if "entries" in info:
                videos += [e.get("url") or f"https://www.youtube.com/watch?v={e['id']}" for e in info["entries"] if e]
            else:
                videos.append(info.get("webpage_url") or url)
    if not videos:
        print("[ERROR] 받을 영상이 없습니다.")
        return

    album = Album(album_name or first_title or "album")
    print(f"[INFO] 영상 {len(videos)}개를 한 앨범으로 묶습니다 → {album.folder}/")
    def one(i, v):
        print(f"[INFO] 앨범 곡 처리 중 ({i + 1}/{len(videos)}): {v}")
        if not process_video(v, "mp3", save_thumb, limit, id3_mode, None, allow_unicode, chapters,
                             dedupe=False, album=album, index=i):
            print(f"[WARN] 처리 실패, 앨범에서 뺌: {v}")

    # 동시에 처리해도 곡 번호는 URL 순서대로 매겨짐 (album.finish)
    with ThreadPoolExecutor(max_workers=JOBS) as ex:
        list(ex.map(lambda a: one(*a), enumerate(videos)))
    files = album.finish(id3_mode)
    print(f"[OK] 앨범 완료 → {album.folder}/ ({len(files)}곡)")


# ==========================================================
# Argument Parser
# ==========================================================

def build_parser():
    """
    argparse 정의
    """
    parser = argparse.ArgumentParser(
        description="YouTube 다운로드 + 변환 + 태그 + Playlist 병합",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )

    parser.add_argument("url", nargs="+", help="다운로드할 URL (여러 개 가능)")
    parser.add_argument("-m", "--mode", default="mp3", choices=["mp3", "mp4"])
    parser.add_argument("-T", "--thumb", default="thumbnail", choices=["thumbnail", "nothumb"])
    parser.add_argument("-l", "--limit", type=int, default=None, help="Speed limit (KB/s)")
    parser.add_argument("-i", "--id3", default="v23_utf16", choices=["v23_utf16", "v24_utf8", "v23_euckr"],
                        help="ID3 태그 인코딩 (v23_euckr: 한국 플레이어 호환성 강화)")
    parser.add_argument("-M", "--merge", default="auto", choices=["auto", "on", "off"])
    parser.add_argument("-u", "--unicode", action="store_true",
                        help="유니코드 특수문자 허용 (기본값: 제거함, 호환성을 위해)")
    parser.add_argument("-t", "--title", default=None, help="사용자 정의 제목")
    parser.add_argument("-c", "--chapters", default="auto", choices=["auto", "off", "embed", "split"],
                        help="유튜브 챕터 처리 (mp3만): auto=챕터가 있으면 분할(재생목록 병합 때는 나누지 않음), "
                             "off=나누지 않음, embed=한 파일에 챕터 표시, split=챕터별 파일로 분할")
    parser.add_argument("-A", "--album", action="store_true",
                        help="모든 URL(재생목록 포함)을 한 앨범으로 묶음 (mp3만). 앨범 이름은 -a, 없으면 -t, 없으면 첫 URL 제목")
    parser.add_argument("-j", "--jobs", type=int, default=3,
                        help="동시에 받고 변환할 영상 수 (1이면 하나씩, 진행 막대는 1일 때만 표시)")
    parser.add_argument("-a", "--album-name", default=None,
                        help="앨범 이름 직접 지정 (-A 앨범 묶기, 재생목록 병합 파일의 앨범 태그)")

    return parser


def print_config(args):
    """실행 파라미터 출력"""
    print("\n========== 실행 파라미터 요약 ==========")
    print(f"URL            : {args.url}")
    print(f"Mode           : {args.mode}")
    print(f"Thumbnail      : {args.thumb}")
    print(f"Speed Limit    : {args.limit}")
    print(f"ID3 Encoding   : {args.id3}")
    print(f"Merge Mode     : {args.merge}")
    print(f"Custom Title   : {args.title}")
    print(f"Allow Unicode  : {args.unicode}")
    print(f"Chapters       : {args.chapters}")
    print(f"Jobs           : {args.jobs}")
    print(f"Album          : {args.album}  (이름: {args.album_name})")
    print("========================================\n")


# ==========================================================
# Main
# ==========================================================

if __name__ == "__main__":
    parser = build_parser()
    args = parser.parse_args()

    # URL 정규화 + 자동 인코딩
    args.url = [normalize_and_encode_url(u) for u in args.url]

    JOBS = max(1, args.jobs)
    JOB_SLOTS = threading.BoundedSemaphore(JOBS)
    BARS = JOBS == 1
    print_config(args)

    if args.album:
        if args.mode != "mp3":
            parser.error("앨범으로 묶기(-A)는 mp3에서만 쓸 수 있습니다.")
        download_album(args.url, save_thumb=(args.thumb == "thumbnail"), limit=args.limit, id3_mode=args.id3,
                       album_name=args.album_name or args.title, allow_unicode=args.unicode, chapters=args.chapters)
    else:
        def run(u):
            if not TERMINATE:
                download(url=u, mode=args.mode, save_thumb=(args.thumb == "thumbnail"), limit=args.limit,
                         id3_mode=args.id3, merge_flag=args.merge, custom_title=args.title,
                         allow_unicode=args.unicode, chapters=args.chapters, album_name=args.album_name)

        # URL 여러 개도 함께 처리 (실제 다운로드·변환 개수는 -j로 제한됨)
        with ThreadPoolExecutor(max_workers=max(1, len(args.url))) as ex:
            list(ex.map(run, args.url))

    cleanup_temp_files()