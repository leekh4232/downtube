#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
youtube-download 스킬의 작업 도구 (GUI 앱의 처리 엔진을 화면 없이 옮긴 것)

하위 명령
  ask   [URL ...] [--job 파일]   웹 팝업 창에서 URL·항목별 설정을 받아 작업 파일(json)로 저장
  fetch URL ...                  URL 정보(재생목록은 펼침, 유튜브 챕터 포함)를 작업 항목 json으로 출력
  run   작업파일.json            작업 파일대로 받기·변환·분할·병합·앨범 묶기 실행 (동시 처리)

- 항목마다 형식(mp4/mp3)·화질·코덱·저장 이름·챕터 방식을 따로 지정
- 챕터: 한 파일 안에 챕터 표시(mp4 챕터 / mp3 ID3 CHAP) 또는 챕터별 파일로 분할
- 저장 방식: 각각 저장, 하나로 병합(각 항목이 병합 파일의 챕터), 한 앨범으로 묶기(mp3)
- 파일명 정리·MP3 태그·최고 음질 설정은 downtube.py의 함수를 그대로 씀

필요: pip install yt_dlp mutagen requests tqdm, ffmpeg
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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction

from yt_dlp import YoutubeDL
from mutagen.id3 import ID3, CHAP, CTOC, CTOCFlags, TIT2, TALB, TRCK, TPE2

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import downtube as dt  # noqa: E402

ID3_MODE = "v23_utf16"

VIDEO_QUALITIES = ["최고", "2160p", "1440p", "1080p", "720p", "480p"]
VIDEO_CODECS = ["최고 화질 (AV1·VP9 포함)", "호환 우선 (H.264·AAC)"]
CHAPTER_MODES = ["사용 안 함", "한 파일에 챕터 표시", "챕터별 파일로 분할"]

YDL_BASE = {
    "quiet": True,
    "no_warnings": True,
    "noprogress": True,
    "noplaylist": True,
    "js_runtimes": {"node": {}},  # JS 런타임 없으면 우회 클라이언트로 빠져 403 발생
}


class Cancelled(Exception):
    pass


# 여러 항목을 동시에 처리할 때 같은 이름의 파일·폴더를 두 작업이 함께 잡지 않게 함
PATH_LOCK = threading.Lock()


class Ctx:
    """작업 전체가 함께 쓰는 상태: 중지 여부, 실행 중인 ffmpeg 목록"""

    def __init__(self, log=print):
        self.cancelled = False
        self.procs = set()
        self._log = log
        self.progress = lambda text: None
        self.merge_progress = lambda text: None

    def log(self, msg):
        self._log(msg)

    def cancel(self):
        """중지: 플래그를 세우고 실행 중인 ffmpeg를 바로 끝냄 (진행 줄을 기다리지 않음)"""
        self.cancelled = True
        for p in list(self.procs):
            try:
                p.terminate()
            except Exception:
                pass


class SubCtx:
    """항목 하나용: 진행률은 그 항목 행에 표시하고, 중지·ffmpeg 목록은 전체와 함께 씀"""

    def __init__(self, root, progress):
        self.root, self.progress = root, progress

    @property
    def cancelled(self):
        return self.root.cancelled

    @property
    def procs(self):
        return self.root.procs

    def log(self, msg):
        self.root.log(msg)


@dataclass
class Item:
    url: str
    title: str = ""
    uploader: str = ""
    duration: float = 0
    fmt: str = "mp4"
    quality: str = "최고"
    codec: int = 0
    cover: bool = True
    custom_title: str = ""
    chapter_mode: int = 0
    accurate_split: bool = False
    chapter_text: str = ""
    status: str = "대기"
    progress: str = ""

    def name(self):
        return self.custom_title.strip() or self.title or "untitled"


# ==========================================================
# 챕터
# ==========================================================

TIME_LINE = re.compile(r"^\s*((?:\d{1,2}:)?\d{1,3}:\d{2})\s*[-–—|]?\s*(.+?)\s*$")


def to_seconds(t):
    sec = 0
    for part in t.split(":"):
        sec = sec * 60 + int(part)
    return sec


def fmt_time(sec):
    sec = int(round(sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def parse_chapters(text, duration=None):
    """'MM:SS 제목' 줄 목록 → [(시작초, 끝초|None, 제목)]. 형식이 틀린 줄은 줄 번호와 함께 ValueError"""
    starts = []
    for no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = TIME_LINE.match(line)
        if not m:
            raise ValueError(f"{no}번째 줄을 읽을 수 없습니다: {line.strip()}")
        starts.append((to_seconds(m.group(1)), m.group(2)))
    for (a, _), (b, _) in zip(starts, starts[1:]):
        if b <= a:
            raise ValueError(f"시각이 앞 줄보다 빠르거나 같습니다: {fmt_time(b)}")
    if duration and starts and starts[-1][0] >= duration:
        raise ValueError(f"마지막 챕터 시각({fmt_time(starts[-1][0])})이 영상 길이({fmt_time(duration)})를 넘습니다")
    out = []
    for i, (s, title) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else (duration or None)
        out.append((s, end, title))
    return dt.strip_chapter_numbers(out)  # 제목 앞 연속 번호('1..', '02.')는 떼서 파일 번호와 겹치지 않게


def chapters_to_text(chapters):
    return "\n".join(f"{fmt_time(c.get('start_time', 0))} {c.get('title', '')}" for c in chapters or [])


# ==========================================================
# ffmpeg 도우미
# ==========================================================

def run_ffmpeg(args, total_sec, ctx, label):
    """ffmpeg 실행 + 진행률 보고. 취소되면 프로세스를 끝내고 Cancelled"""
    cmd = ["ffmpeg", "-y", "-hide_banner", "-nostats", "-loglevel", "error", "-progress", "pipe:1"] + args
    if ctx.cancelled:
        raise Cancelled()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    procs = getattr(ctx, "procs", None)
    if procs is not None:
        procs.add(proc)
    try:
        for line in proc.stdout:
            if ctx.cancelled:
                proc.terminate()
                raise Cancelled()
            if line.startswith("out_time_us=") and total_sec:
                try:
                    cur = int(line.split("=")[1]) / 1_000_000
                    ctx.progress(f"{label} {min(99, int(cur / total_sec * 100))}%")
                except ValueError:
                    pass
        err = proc.stderr.read()
        code = proc.wait()
        if ctx.cancelled:  # 중지로 ffmpeg가 끝난 경우는 실패가 아니라 중지
            raise Cancelled()
        if code != 0:
            raise RuntimeError(f"ffmpeg 실패: {err.strip()[-500:]}")
    finally:
        if proc.poll() is None:
            proc.kill()
        if procs is not None:
            procs.discard(proc)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def unique_path(path):
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(path):
        path = f"{base} ({n}){ext}"
        n += 1
    return path


def unique_dir(path):
    n, cand = 2, path
    while os.path.exists(cand):
        cand = f"{path} ({n})"
        n += 1
    os.makedirs(cand)
    return cand


def ffmeta_escape(s):
    return re.sub(r"([=;#\\\n])", r"\\\1", s)


def write_ffmetadata(chapters, path):
    lines = [";FFMETADATA1"]
    for s, e, title in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(s * 1000)}", f"END={int(e * 1000)}",
                  f"title={ffmeta_escape(title)}"]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def make_cover(info, workdir, key):
    """최고 해상도 썸네일을 정사각형으로 잘라 jpg로 (해상도는 줄이지 않음)"""
    thumb = dt.download_best_thumbnail(info, os.path.join(workdir, key))
    if not thumb:
        return None
    out = os.path.join(workdir, f"{key}_square.jpg")
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", thumb, "-vf", "crop='min(iw,ih)':'min(iw,ih)'",
                        "-q:v", "2", out], capture_output=True)
    return out if r.returncode == 0 and os.path.exists(out) else None


def tag_mp3(mp3, meta, custom_title, cover, chapters=None, album=None, track=None, album_artist=None):
    """downtube.apply_tags로 기본 태그를 쓴 뒤 앨범·트랙·챕터를 덧붙임"""
    # 커버는 작업용 임시 폴더에서 바로 읽음. 저장 폴더에 임시 jpg를 두면 Dropbox 등이 잡고 있어 못 지울 수 있음(WinError 32)
    dt.apply_tags(mp3, meta, ID3_MODE, custom_title=custom_title or None, allow_unicode=True, cover=cover)
    tags = ID3(mp3)
    if album:
        tags.add(TALB(encoding=1, text=[album]))
    if album_artist:
        # 곡마다 가수가 달라도 음악 앱이 한 앨범으로 묶어 보여 주게 함
        tags.add(TPE2(encoding=1, text=[album_artist]))
    if track:
        tags.add(TRCK(encoding=1, text=[track]))
    if chapters:
        ids = [f"chp{i}" for i in range(len(chapters))]
        tags.add(CTOC(element_id="toc", flags=CTOCFlags.TOP_LEVEL | CTOCFlags.ORDERED, child_element_ids=ids,
                      sub_frames=[TIT2(encoding=1, text=["Chapters"])]))
        for cid, (s, e, title) in zip(ids, chapters):
            tags.add(CHAP(element_id=cid, start_time=int(s * 1000), end_time=int(e * 1000),
                          sub_frames=[TIT2(encoding=1, text=[title])]))
    tags.save(mp3, v2_version=3)


# ==========================================================
# 다운로드·처리
# ==========================================================

def video_format(quality, codec):
    h = "" if quality == "최고" else f"[height<={quality[:-1]}]"
    best = f"bestvideo*{h}+bestaudio/best{h}"
    if codec == 1:
        return f"bestvideo[vcodec^=avc1]{h}+bestaudio[acodec^=mp4a]/best[vcodec^=avc1]{h}/{best}"
    return best


def fetch_info(url):
    with YoutubeDL({**YDL_BASE, "noplaylist": False, "extract_flat": "in_playlist"}) as ydl:
        info = ydl.extract_info(url, download=False)
    if info and info.get("entries") is not None:
        return [e.get("url") or f"https://www.youtube.com/watch?v={e['id']}" for e in info["entries"] if e]
    return info


def download_source(item, workdir, ctx, key):
    """원본 받기. mp4는 최고 영상+음성을 mp4로 합침, mp3는 최고 음질 음성 원본 그대로"""

    def hook(d):
        if ctx.cancelled:
            raise Cancelled()
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                ctx.progress(f"다운로드 {int(d['downloaded_bytes'] / total * 100)}%")

    opts = {**YDL_BASE, "progress_hooks": [hook], "outtmpl": os.path.join(workdir, f"{key}.%(ext)s")}
    if item.fmt == "mp4":
        opts["format"] = video_format(item.quality, item.codec)
        opts["merge_output_format"] = "mp4"
        opts["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}]
    else:
        opts["format"] = "bestaudio/best"
    ctx.progress("다운로드 0%")
    # 유튜브가 가끔 403을 돌려줌 → 새 주소를 다시 받아 최대 3번 더 시도
    for attempt in range(4):
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(item.url, download=True)
            break
        except Exception as e:
            if ctx.cancelled:
                raise Cancelled()
            if attempt == 3 or "403" not in str(e):
                raise
            ctx.log(f"403 오류로 다시 시도합니다 ({attempt + 1}/3): {item.name()}")
            for _ in range(10 * (attempt + 1)):  # 기다리는 동안에도 중지를 바로 받음
                if ctx.cancelled:
                    raise Cancelled()
                time.sleep(0.5)
    path = info["requested_downloads"][0]["filepath"]
    item.title = item.title or info.get("title", "")
    duration = float(probe(path)["format"].get("duration") or info.get("duration") or 0)
    return path, info, duration


def process_single(item, outdir, ctx, album=None, index=0):
    """album(dt.Album)이 있으면 곡을 그 앨범 폴더에 이어지는 번호로 저장 (mp3만, 태그는 album.finish()가 마무리)"""
    workdir = tempfile.mkdtemp(prefix="downtube_")
    current = None  # 지금 쓰는 중인 결과 파일: 중지·실패하면 반쪽 파일이 남지 않게 지움
    try:
        src, info, duration = download_source(item, workdir, ctx, "src")
        name = dt.sanitize(item.name())
        chapters = parse_chapters(item.chapter_text, duration) if item.chapter_mode else []
        mode = item.chapter_mode if chapters else 0
        cover = make_cover(info, workdir, "cover") if item.fmt == "mp3" and item.cover else None
        results = []

        if mode == 2:  # 챕터별 파일로 분할
            with PATH_LOCK:
                folder = None if album else unique_dir(os.path.join(outdir, name))
            chapters, bare = dt.split_bare_chapters(chapters)  # 구분 기호 없는 '곡명 가수' → '가수 - 곡명'
            order = "artist_first" if bare or dt.chapter_artist_first([c[2] for c in chapters]) else "song_first"
            for i, (s, e, title) in enumerate(chapters, 1):
                label = f"분할 {i}/{len(chapters)}"
                out = album.next_path(title, index) if album else os.path.join(
                    folder, f"{i:0{max(2, len(str(len(chapters))))}d} - {dt.sanitize(title)}.{item.fmt}")
                current = out
                if item.fmt == "mp4" and item.accurate_split:
                    # 다시 인코딩해 지정한 시각 그대로 자름 (H.264·AAC, 화질 손실이 눈에 띄지 않는 CRF 18)
                    run_ffmpeg(["-ss", str(s), "-i", src, "-t", str(e - s), "-map", "0:v:0", "-map", "0:a:0?",
                               "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
                               "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", out], e - s, ctx, label)
                elif item.fmt == "mp4":
                    # 재인코딩 없이 자름: 시작점이 앞쪽 키프레임으로 최대 몇 초 당겨질 수 있음
                    run_ffmpeg(["-ss", str(s), "-i", src, "-t", str(e - s), "-map", "0", "-c", "copy",
                               "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", out], e - s, ctx, label)
                else:
                    run_ffmpeg(["-ss", str(s), "-to", str(e), "-i", src, "-vn", *dt.MP3_ENCODE, out], e - s, ctx, label)
                    meta = {**info, "title": title, "description": "", "_chapter": order}
                    if album:
                        tag_mp3(out, meta, None, cover)
                    else:
                        tag_mp3(out, meta, None, cover, album=item.name(), track=f"{i}/{len(chapters)}",
                                album_artist=dt.album_artist_of(info))
                results.append(out)
                current = None
            return results

        if album:
            out = album.next_path(item.name(), index)
        else:
            with PATH_LOCK:  # 이름을 정하자마자 빈 파일로 잡아 둠 (같은 이름의 다른 작업과 겹치지 않게)
                out = unique_path(os.path.join(outdir, f"{name}.{item.fmt}"))
                open(out, "a").close()
        current = out
        if item.fmt == "mp4":
            if mode == 1:
                meta = os.path.join(workdir, "chapters.txt")
                write_ffmetadata(chapters, meta)
                run_ffmpeg(["-i", src, "-i", meta, "-map", "0", "-map_metadata", "0", "-map_chapters", "1",
                            "-c", "copy", "-movflags", "+faststart", out], duration, ctx, "챕터 넣는 중")
            else:
                shutil.move(src, out)
        else:
            run_ffmpeg(["-i", src, "-vn", *dt.MP3_ENCODE, out], duration, ctx, "mp3 변환")
            tag_mp3(out, info, item.custom_title, cover, chapters=chapters if mode == 1 else None)
            if not album:
                with PATH_LOCK:
                    current = None
                    out = dt.keep_better_mp3(out)  # 같은 곡이 이미 있으면 음질이 더 좋은 파일만 남김
        current = None
        return [out]
    except BaseException:
        if current and os.path.exists(current):
            os.remove(current)
        raise
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def stream_sig(path):
    """이어 붙일 때 그대로 복사해도 되는지 비교하는 스트림 특성"""
    info = probe(path)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), {})
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), {})
    return (v.get("codec_name"), v.get("width"), v.get("height"), v.get("r_frame_rate"), v.get("pix_fmt"),
            a.get("codec_name"), a.get("sample_rate"), a.get("channels"))


def process_merge(items, outdir, merged_name, ctx, on_item, album_name=None, jobs=1):
    """모든 항목을 받아 하나로 이어 붙임. 각 항목(또는 항목 안의 챕터)이 병합 파일의 챕터가 됨"""
    fmt = items[0].fmt
    workdir = tempfile.mkdtemp(prefix="downtube_merge_")
    out = None
    try:
        def fetch(i):
            on_item(i, "다운로드 중")
            sub = SubCtx(ctx, lambda text: on_item(i, None, text))
            got = download_source(items[i], workdir, sub, f"part{i:03d}")
            on_item(i, "받음", "")
            return (*got, items[i])

        # 여러 항목을 동시에 받음. 하나라도 실패하면 나머지를 멈추고 실패를 알림
        with ThreadPoolExecutor(max_workers=jobs) as ex:
            futs = [ex.submit(fetch, i) for i in range(len(items))]
            try:
                parts = [f.result() for f in futs]  # (path, info, duration, item), 항목 순서 그대로
            except BaseException:
                ctx.cancel()
                raise
        ctx.progress = ctx.merge_progress

        chapters, offset = [], 0.0
        for path, info, dur, item in parts:
            # 병합에서는 챕터 방식과 관계없이 챕터 목록이 있으면 그대로 씀
            inner = parse_chapters(item.chapter_text, dur) if item.chapter_text.strip() else []
            if inner:
                chapters += [(offset + s, offset + e, t) for s, e, t in inner]
            else:
                chapters.append((offset, offset + dur, item.name()))
            offset += dur
        total = offset
        meta = os.path.join(workdir, "chapters.txt")
        write_ffmetadata(chapters, meta)
        out = unique_path(os.path.join(outdir, f"{dt.sanitize(merged_name)}.{fmt}"))
        n = len(parts)
        inputs = sum((["-i", p[0]] for p in parts), [])

        if fmt == "mp3":
            # 원본 음성을 한 번만 인코딩 (mp3를 다시 mp3로 만들지 않음)
            flt = "".join(f"[{i}:a]aresample=48000:resampler=soxr:precision=28,aformat=channel_layouts=stereo[a{i}];" for i in range(n))
            flt += "".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[a]"
            run_ffmpeg(inputs + ["-filter_complex", flt, "-map", "[a]", *dt.MP3_ENCODE, out],
                       total, ctx, "병합")
            first = parts[0]
            cover = make_cover(first[1], workdir, "cover") if items[0].cover else None
            meta_info = {"title": merged_name, "uploader": first[1].get("uploader", ""),
                         "categories": first[1].get("categories", ["Misc"])}
            tag_mp3(out, meta_info, merged_name, cover, chapters=chapters, album=album_name or merged_name)
            return [out]

        sigs = [stream_sig(p[0]) for p in parts]
        if len(set(sigs)) == 1:
            ctx.log("형식이 모두 같아 재인코딩 없이 이어 붙입니다")
            lst = os.path.join(workdir, "list.txt")
            with open(lst, "w", encoding="utf-8") as f:
                f.writelines("file '{}'\n".format(p[0].replace("'", "'\\''")) for p in parts)
            run_ffmpeg(["-f", "concat", "-safe", "0", "-i", lst, "-i", meta, "-map", "0", "-map_chapters", "1",
                        "-c", "copy", "-metadata", f"album={album_name or merged_name}",
                        "-movflags", "+faststart", out], total, ctx, "병합")
            return [out]

        # 해상도·코덱이 달라 그대로 못 붙임 → 가장 큰 해상도 기준 H.264+AAC로 맞춰 인코딩
        ctx.log("영상 형식이 서로 달라 H.264·AAC로 다시 인코딩해 병합합니다 (시간이 걸립니다)")
        biggest = max(sigs, key=lambda s: (s[2] or 0) * (s[1] or 0))
        w, h = (biggest[1] // 2) * 2, (biggest[2] // 2) * 2
        fps = min(60, max(round(Fraction(s[3])) if s[3] and s[3] != "0/0" else 30 for s in sigs))
        flt = ""
        for i in range(n):
            flt += (f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
                    f"setsar=1,fps={fps},format=yuv420p[v{i}];"
                    f"[{i}:a]aresample=48000:resampler=soxr:precision=28,aformat=channel_layouts=stereo[a{i}];")
        flt += "".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
        run_ffmpeg(inputs + ["-i", meta, "-filter_complex", flt, "-map", "[v]", "-map", "[a]", "-map_chapters", str(n),
                             "-c:v", "libx264", "-crf", "18", "-preset", "medium",
                             # 음성은 무손실(ALAC)로 담아 원본 음질에서 더 잃지 않게 함
                             "-c:a", "alac",
                             "-metadata", f"album={album_name or merged_name}",
                             "-movflags", "+faststart", out], total, ctx, "재인코딩 병합")
        return [out]
    except BaseException:
        if out and os.path.exists(out):  # 중지·실패로 반쪽만 만들어진 병합 파일은 지움
            os.remove(out)
        raise
    finally:
        shutil.rmtree(workdir, ignore_errors=True)




# ==========================================================
# 작업 파일 (팝업·Orca 대화 → run)
# ==========================================================

CONF_DIR = os.path.join(os.path.expanduser("~"), ".config", "youtube-download")
CONF = os.path.join(CONF_DIR, "settings.json")
ITEM_KEYS = ("url", "title", "uploader", "duration", "fmt", "quality", "codec", "cover", "custom_title",
             "chapter_mode", "accurate_split", "chapter_text")


def load_conf():
    try:
        with open(CONF, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_conf(**kw):
    conf = {**load_conf(), **kw}
    os.makedirs(CONF_DIR, exist_ok=True)
    with open(CONF, "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False, indent=2)


def default_chapter_mode(fmt, chapters):
    """챕터가 있으면 mp3는 챕터별 파일로 분할(2), mp4는 한 파일에 챕터 표시(1)"""
    return (2 if fmt == "mp3" else 1) if chapters else 0


def fetch_items(urls, fmt="mp3", log=print):
    """URL 목록 → 작업 항목 dict 목록 (재생목록은 안의 영상으로 펼침)"""
    out, queue = [], [dt.normalize_and_encode_url(u) for u in urls if u.strip()]
    while queue:
        url = queue.pop(0)
        try:
            info = fetch_info(url)
        except Exception as e:
            log(f"정보를 가져오지 못했습니다: {url} | {e}")
            continue
        if isinstance(info, list):
            log(f"재생목록에서 {len(info)}개 항목을 찾았습니다")
            queue = info + queue
            continue
        chapters = chapters_to_text(info.get("chapters"))
        out.append({"url": info.get("webpage_url") or url, "title": info.get("title", ""),
                    "uploader": info.get("uploader", ""), "duration": info.get("duration") or 0,
                    "fmt": fmt, "quality": "최고", "codec": 0, "cover": True, "custom_title": "",
                    "chapter_mode": default_chapter_mode(fmt, chapters), "accurate_split": False,
                    "chapter_text": chapters})
    return out


def validate(job):
    """작업 파일 점검. 문제가 있으면 한국어 오류 목록을 돌려줌"""
    errs, items = [], job.get("items") or []
    save = job.get("save", "each")
    if not items:
        errs.append("받을 항목이 없습니다.")
    if not job.get("outdir"):
        errs.append("저장 폴더를 정해 주세요.")
    for it in items:
        if it.get("chapter_text", "").strip() and (it.get("chapter_mode") or save == "merge"):
            try:
                parse_chapters(it["chapter_text"], it.get("duration") or None)
            except ValueError as e:
                errs.append(f"{it.get('custom_title') or it.get('title')}: {e}")
    if save == "merge":
        if len({it.get("fmt") for it in items}) > 1:
            errs.append("하나로 병합하려면 모든 항목의 형식(mp4/mp3)이 같아야 합니다.")
        if len(items) < 2:
            errs.append("하나로 병합하려면 항목이 두 개 이상이어야 합니다.")
    if save == "album" and any(it.get("fmt") != "mp3" for it in items):
        errs.append("한 앨범으로 묶으려면 모든 항목의 형식이 mp3여야 합니다.")
    if save == "album" and job.get("album_target") == "existing":
        d = os.path.expanduser(job.get("album_dir") or "")
        if not d or not os.path.isdir(d):
            errs.append("추가할 기존 앨범 폴더를 찾을 수 없습니다.")
    return errs


class Progress:
    """
    진행 상황 모음: 항목별 상태·진행률과 전체 진행률. 진행 창(/status)과 상태 파일(status 명령, Orca)에 씀
    항목 진행률은 다운로드 0~50%, 변환·분할 50~100%로 나눔 (병합은 다운로드 0~100%, 병합 단계는 따로)
    """

    def __init__(self, items, save, title, path=None):
        self.lock = threading.Lock()
        self.path, self.save, self._last_write = path, save, 0
        self.state = {"title": title, "save": save, "done": False, "result": None, "merge_pct": 0, "merge_label": "",
                      "started": time.time(), "log": [],
                      "items": [{"name": it.name(), "status": "대기", "pct": 0, "label": ""} for it in items]}

    def log(self, msg):
        with self.lock:
            self.state["log"] = (self.state["log"] + [msg])[-40:]
        self.write()

    def item(self, i, status=None, text=""):
        with self.lock:
            it = self.state["items"][i]
            if status:
                if status.startswith("완료") or status in ("받음",):
                    it.update(status="완료" if status != "받음" else "받음", pct=100, label=status)
                elif status in ("실패", "중지됨"):
                    it.update(status=status, label=status)
                else:
                    it.update(status="진행", label=status)
            if text:
                it["label"], it["status"] = text, "진행"
                m = re.search(r"(\d+)%", text)
                p = int(m.group(1)) if m else 0
                sp = re.match(r"분할 (\d+)/(\d+)", text)
                if self.save == "merge":
                    it["pct"] = p
                elif text.startswith("다운로드"):
                    it["pct"] = p * 0.5
                elif sp:
                    k, n = int(sp.group(1)), int(sp.group(2))
                    it["pct"] = 50 + 50 * ((k - 1) + p / 100) / n
                else:
                    it["pct"] = 50 + p / 2
        self.write()

    def merge(self, text):
        with self.lock:
            m = re.search(r"(\d+)%", text)
            self.state["merge_pct"] = int(m.group(1)) if m else self.state["merge_pct"]
            self.state["merge_label"] = text
        self.write()

    def snapshot(self):
        with self.lock:
            st = json.loads(json.dumps(self.state))
        items = st["items"]
        avg = sum(100 if it["status"] in ("완료", "받음", "실패") else it["pct"] for it in items) / max(1, len(items))
        st["overall"] = round(avg * 0.5 + st["merge_pct"] * 0.5 if self.save == "merge" else avg, 1)
        if st["done"]:
            st["overall"] = 100 if not (st["result"] or {}).get("cancelled") else st["overall"]
        st["counts"] = {k: sum(1 for it in items if it["status"] == k) for k in ("대기", "진행", "받음", "완료", "실패", "중지됨")}
        st["elapsed"] = round(time.time() - st["started"])
        return st

    def finish(self, result):
        with self.lock:
            self.state["done"], self.state["result"] = True, result
            if result.get("cancelled"):
                for it in self.state["items"]:
                    if it["status"] in ("대기", "진행"):
                        it["status"] = "중지됨"
        self.write(force=True)

    def write(self, force=False):
        """상태 파일은 0.5초에 한 번만 씀 (진행 줄이 아주 잦으므로)"""
        if not self.path or (not force and time.time() - self._last_write < 0.5):
            return
        self._last_write = time.time()
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.snapshot(), f, ensure_ascii=False)
        os.replace(tmp, self.path)


def bar_text(pct, width=20):
    n = int(round(pct / 100 * width))
    return "█" * n + "░" * (width - n) + f" {pct:5.1f}%"


def print_status(path):
    """상태 파일을 글자 막대로 출력 (Orca·터미널 보고용)"""
    with open(path, encoding="utf-8") as f:
        st = json.load(f)
    c = st["counts"]
    head = "끝남" if st["done"] else "진행 중"
    print(f"{st['title']} · {head} · {st['elapsed'] // 60}분 {st['elapsed'] % 60}초")
    print(f"전체 {bar_text(st['overall'])}  (완료 {c['완료'] + c['받음']} / 진행 {c['진행']} / 대기 {c['대기']}"
          f" / 실패 {c['실패']} / 중지 {c['중지됨']}, 모두 {len(st['items'])}개)")
    if st["save"] == "merge" and st["merge_label"]:
        print(f"병합 {bar_text(st['merge_pct'])}  {st['merge_label']}")
    for i, it in enumerate(st["items"], 1):
        if it["status"] == "진행":
            print(f"  [{i}] {bar_text(it['pct'], 10)}  {it['label']} · {it['name'][:50]}")


def run_job(job, progress=None):
    """작업 파일 실행. 동시 작업 수만큼 함께 처리하고 결과 dict를 돌려줌"""
    items = [Item(**{k: it[k] for k in ITEM_KEYS if k in it}) for it in job["items"]]
    outdir = os.path.expanduser(job["outdir"])
    os.makedirs(outdir, exist_ok=True)
    save, jobs = job.get("save", "each"), max(1, int(job.get("jobs", 3)))
    first = items[0].name()
    merged_name = (job.get("merge_name") or "").strip() or (
        first if len(items) == 1 else f"{first} 외 {len(items) - 1}개")
    album_name = (job.get("album_name") or "").strip()
    lock = threading.Lock()
    result = {"saved": [], "failed": [], "cancelled": False}

    progress = progress or Progress(items, save, album_name or merged_name)

    def say(msg):
        with lock:
            print(msg, flush=True)
        progress.log(msg)

    ctx = Ctx(say)
    progress.ctx = ctx  # 진행 창의 중지 버튼이 씀

    def stop(*_):
        say("[중지] 진행 중인 작업을 멈춥니다…")
        ctx.cancel()

    if threading.current_thread() is threading.main_thread():  # 신호 처리는 메인 스레드에서만 걸 수 있음
        import signal
        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)

    last = {}

    def on_item(i, status=None, text=""):
        progress.item(i, status, text)
        name = items[i].name()
        if status:
            say(f"[{i + 1}/{len(items)}] {status}: {name}")
        if text:  # 진행률은 20% 단위로만 알림
            m = re.search(r"(\d+)%", text)
            step = int(m.group(1)) // 20 if m else None
            label = text.rsplit(" ", 1)[0]  # '분할 4/5 27%' → '분할 4/5'
            if step is not None and last.get((i, label)) != step:
                last[(i, label)] = step
                say(f"[{i + 1}/{len(items)}] {text}: {name}")

    if save == "merge":
        def merge_progress(text):
            progress.merge(text)
            if text.endswith(("0%", "5%")):
                say(f"[병합] {text}")
        ctx.merge_progress = merge_progress
        try:
            outs = process_merge(items, outdir, merged_name, ctx, on_item, album_name or merged_name, jobs)
            result["saved"] += outs
        except Cancelled:
            result["cancelled"] = True
        except Exception as e:
            result["failed"].append({"name": merged_name, "error": str(e)})
        return result

    album = None
    if save == "album" and job.get("album_target") == "existing":
        pos = job.get("album_pos")
        album = dt.Album(album_name, folder=os.path.expanduser(job["album_dir"]),
                         insert_at=None if pos is None else int(pos))
    elif save == "album":
        album = dt.Album(album_name or merged_name, outdir)

    def one(i):
        if ctx.cancelled:
            return
        on_item(i, "시작")
        sub = SubCtx(ctx, lambda text: on_item(i, None, text))
        try:
            outs = process_single(items[i], outdir, sub, album, i)
            on_item(i, f"완료({len(outs)}개 파일)" if len(outs) > 1 else "완료")
            if not album:
                result["saved"] += outs
        except Cancelled:
            result["cancelled"] = True
        except Exception as e:
            if ctx.cancelled:
                result["cancelled"] = True
            else:
                on_item(i, "실패")
                result["failed"].append({"name": items[i].name(), "error": str(e)})
                if album:
                    album.discard(i)

    with ThreadPoolExecutor(max_workers=jobs) as ex:
        list(ex.map(one, range(len(items))))
    if album:
        files = album.finish(ID3_MODE)
        result["saved"] += files
        result["album"] = album.folder
    result["cancelled"] = result["cancelled"] or ctx.cancelled
    return result


# ==========================================================
# 웹 팝업 (ask)
# ==========================================================

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "form.html")
MAC_APPS = ("Google Chrome", "Microsoft Edge", "Brave Browser")  # --app 으로 팝업 창을 띄울 수 있는 브라우저
MAC_BROWSERS = ("Google Chrome", "Safari", "Microsoft Edge", "Brave Browser")
WIN_EXES = (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe")
POPUP_SIZE = "1280,1000"


def open_popup(url):
    """주소 표시줄·탭이 없는 팝업 창(Chrome·Edge·Brave 앱 모드)으로 열고, 없으면 기본 브라우저로 엶"""
    if sys.platform == "darwin":
        for app in MAC_APPS:
            if os.path.isdir(f"/Applications/{app}.app"):
                subprocess.Popen(["open", "-na", app, "--args", f"--app={url}", f"--window-size={POPUP_SIZE}"])
                return
    elif os.name == "nt":
        roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        for rel in WIN_EXES:
            for root in filter(None, roots):
                exe = os.path.join(root, rel)
                if os.path.exists(exe):
                    subprocess.Popen([exe, f"--app={url}", f"--window-size={POPUP_SIZE}"])
                    return
    import webbrowser
    webbrowser.open(url)


# 탭 닫기만으로는 창이 남는 경우가 있어, 탭이 하나뿐인 창은 창째로 한 번 더 닫음 (disk-cleanup과 같은 방식)
CLOSE_SCRIPT = """tell application "{app}"
  try
    close (every tab of every window whose URL starts with "{url}")
  end try
  delay 0.5
  set ids to {{}}
  repeat with w in windows
    try
      if (count of tabs of w) is 1 and (URL of tab 1 of w) starts with "{url}" then set end of ids to id of w
    end try
  end repeat
  repeat with i in ids
    close (every window whose id is i)
  end repeat
end tell"""


def close_popup(url):
    """페이지가 스스로 닫지 못했을 때(시간 초과 등) 이 주소의 창만 닫음 (macOS)"""
    if sys.platform != "darwin":
        return
    for app in MAC_BROWSERS:
        if subprocess.run(["pgrep", "-xq", app]).returncode != 0:
            continue
        try:
            subprocess.run(["osascript", "-e", CLOSE_SCRIPT.format(app=app, url=url)], capture_output=True, timeout=15)
        except subprocess.TimeoutExpired:
            pass


def pick_folder(start):
    """운영체제의 폴더 선택 창. 고르지 않으면 None"""
    try:
        if sys.platform == "darwin":
            r = subprocess.run(["osascript", "-e", f'POSIX path of (choose folder with prompt "저장 폴더" '
                                f'default location (POSIX file "{start}"))'], capture_output=True, text=True)
            return r.stdout.strip() or None
        if os.name == "nt":
            ps = ("Add-Type -AssemblyName System.Windows.Forms;$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
                  f"$d.SelectedPath='{start}';if($d.ShowDialog() -eq 'OK'){{$d.SelectedPath}}")
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
            return r.stdout.strip() or None
    except Exception:
        pass
    return None


def ask(urls, job_path, timeout=1800):
    """팝업에서 설정을 받아 job_path에 저장. 마지막 줄에 TUBE_JOB {json} 출력"""
    import secrets
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    conf = load_conf()
    token = secrets.token_hex(8)
    init = {"urls": urls, "token": token, "outdir": conf.get("outdir") or os.path.join(os.path.expanduser("~"), "Downloads"),
            "jobs": conf.get("jobs", 3), "fmt": conf.get("fmt", "mp3")}
    state = {"done": False}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, obj, code=200):
            b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            html = open(PAGE, encoding="utf-8").read().replace(
                "__INIT__", json.dumps(init, ensure_ascii=False).replace("</", "<\\/"))
            b = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if body.get("token") != token:
                return self.reply({"error": "잘못된 요청"}, 403)
            if self.path == "/fetch":
                logs = []
                items = fetch_items(body.get("urls", []), body.get("fmt", "mp3"), logs.append)
                return self.reply({"items": items, "logs": logs})
            if self.path == "/albuminfo":  # 기존 앨범 폴더의 곡 목록과 앨범 이름
                d = os.path.expanduser(body.get("dir") or "")
                if not os.path.isdir(d):
                    return self.reply({"error": "폴더를 찾을 수 없습니다."})
                return self.reply(dt.Album.scan(d))
            if self.path == "/pickdir":
                return self.reply({"dir": pick_folder(body.get("start") or init["outdir"])})
            if self.path == "/submit":
                job = body.get("job") or {}
                errs = validate(job)
                if errs:
                    return self.reply({"errors": errs})
                job["action"] = "run"
                finish(job)
                return self.reply({"ok": True})
            if self.path == "/cancel":
                finish({"action": "quit"})
                return self.reply({"ok": True})
            self.reply({"error": "없는 주소"}, 404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    url = f"http://127.0.0.1:{srv.server_port}/"

    def finish(job):
        if state["done"]:
            return
        state["done"] = True
        if job.get("action") == "run":
            save_conf(outdir=job.get("outdir"), jobs=job.get("jobs", 3), fmt=job["items"][0].get("fmt", "mp3"))
        with open(job_path, "w", encoding="utf-8") as f:
            json.dump(job, f, ensure_ascii=False, indent=2)
        threading.Thread(target=lambda: (time.sleep(1.5), srv.shutdown()), daemon=True).start()

    timer = threading.Timer(timeout, lambda: finish({"action": "quit", "auto": True}))
    timer.daemon = True
    timer.start()
    open_popup(url)
    print(f"[팝업] 설정 창을 열었습니다: {url}", flush=True)
    srv.serve_forever()
    close_popup(url)
    with open(job_path, encoding="utf-8") as f:
        job = json.load(f)
    summary = {"action": job.get("action"), "job": job_path, "auto": job.get("auto", False)}
    if job.get("action") == "run":
        summary.update(save=job.get("save"), items=len(job["items"]), outdir=job.get("outdir"))
        if job.get("save") == "album":
            summary.update(album_target=job.get("album_target", "new"), album_dir=job.get("album_dir"),
                           album_pos=job.get("album_pos"))
    print("TUBE_JOB " + json.dumps(summary, ensure_ascii=False), flush=True)


PROGRESS_PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "progress.html")


def serve_progress(progress, linger=60):
    """
    진행 창을 팝업으로 띄움. /status 로 상태를 주고 /stop 으로 중지를 받음.
    돌려주는 함수를 작업이 끝난 뒤 부르면, 창이 결과를 보여 주고 닫힐 때까지(최대 linger초) 기다린 뒤 서버를 닫음
    """
    import secrets
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    token = secrets.token_hex(8)
    seen_done = threading.Event()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, body, ctype):
            b = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path.startswith("/status"):
                st = progress.snapshot()
                return self.send(json.dumps(st, ensure_ascii=False), "application/json; charset=utf-8")
            html = open(PROGRESS_PAGE, encoding="utf-8").read().replace("__TOKEN__", token)
            self.send(html, "text/html; charset=utf-8")

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if body.get("token") != token:
                self.send_response(403)
                self.end_headers()
                return
            if self.path == "/stop" and getattr(progress, "ctx", None):
                progress.ctx.cancel()
            if self.path == "/closed":  # 창이 결과를 보여 주고 닫힘
                seen_done.set()
            self.send("{}", "application/json")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    url = f"http://127.0.0.1:{srv.server_port}/"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    open_popup(url)
    print(f"[진행 창] {url}", flush=True)

    def finish():
        seen_done.wait(linger)
        srv.shutdown()
        close_popup(url)

    return finish


# ==========================================================
# 진입점
# ==========================================================

def main():
    import argparse
    ap = argparse.ArgumentParser(description="youtube-download 스킬 작업 도구")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ask", help="웹 팝업으로 설정 받기")
    a.add_argument("urls", nargs="*")
    a.add_argument("--job", default=os.path.join(tempfile.gettempdir(), "youtube-download-job.json"))
    f = sub.add_parser("fetch", help="URL 정보를 작업 항목 json으로 출력")
    f.add_argument("urls", nargs="+")
    f.add_argument("--fmt", default="mp3", choices=["mp3", "mp4"])
    r = sub.add_parser("run", help="작업 파일 실행")
    r.add_argument("job")
    r.add_argument("--progress", default="popup", choices=["popup", "none"],
                   help="popup=진행 창(프로그레스바)을 띄움 (터미널), none=띄우지 않음 (Orca)")
    r.add_argument("--status", default=None, help="진행 상태 파일 (기본: 작업 파일 이름.status.json)")
    st = sub.add_parser("status", help="진행 상태를 글자 막대로 출력")
    st.add_argument("file", help="작업 파일 또는 상태 파일")
    args = ap.parse_args()

    if args.cmd == "ask":
        ask(args.urls, args.job)
    elif args.cmd == "status":
        path = args.file if args.file.endswith(".status.json") else os.path.splitext(args.file)[0] + ".status.json"
        if not os.path.exists(path):
            print("아직 진행 상태 파일이 없습니다:", path)
            sys.exit(1)
        print_status(path)
    elif args.cmd == "fetch":
        items = fetch_items(args.urls, args.fmt, lambda m: print(m, file=sys.stderr))
        print(json.dumps(items, ensure_ascii=False, indent=2))
    else:
        with open(args.job, encoding="utf-8") as fh:
            job = json.load(fh)
        errs = validate(job)
        if errs:
            print("TUBE_RESULT " + json.dumps({"errors": errs}, ensure_ascii=False))
            sys.exit(1)
        if not shutil.which("ffmpeg"):
            print("TUBE_RESULT " + json.dumps({"errors": ["ffmpeg가 설치되어 있지 않습니다."]}, ensure_ascii=False))
            sys.exit(1)
        items = [Item(**{k: it[k] for k in ITEM_KEYS if k in it}) for it in job["items"]]
        save = job.get("save", "each")
        exist = save == "album" and job.get("album_target") == "existing" and job.get("album_dir")
        title = (job.get("album_name") or job.get("merge_name") or "").strip() or (
            os.path.basename(os.path.normpath(os.path.expanduser(exist))) if exist else None) or (
            items[0].name() if len(items) == 1 else f"{items[0].name()} 외 {len(items) - 1}개")
        status_path = args.status or os.path.splitext(args.job)[0] + ".status.json"
        progress = Progress(items, save, title, status_path)
        progress.write(force=True)
        finish = serve_progress(progress) if args.progress == "popup" else None
        res = run_job(job, progress)
        progress.finish(res)
        print("TUBE_RESULT " + json.dumps(res, ensure_ascii=False), flush=True)
        if finish:
            finish()


if __name__ == "__main__":
    main()
