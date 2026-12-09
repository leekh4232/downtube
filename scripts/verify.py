"""받기가 끝난 뒤 결과물을 점검한다 (앱의 --result-json 파일, 또는 파일·폴더 경로)

사용법:
  python3 verify.py <결과.json>            앱이 남긴 결과 파일의 저장 목록을 점검
  python3 verify.py <파일|폴더> [...]      직접 고른 mp3·mp4 점검 (폴더는 안의 mp3·mp4 전부)

점검 항목
- 파일이 있고 비어 있지 않음, ffprobe 로 열리고 재생 시간이 1초 이상
- mp3: 320kbps, 곡명·가수·앨범·트랙 번호 태그, 이름 앞에 남은 말머리(No.N, #N)
- mp4: 영상·음성 스트림, 해상도, 챕터 수
- 한 폴더의 mp3 들이 같은 앨범이면 트랙 번호가 1..n 으로 빠짐·겹침 없이 이어지는지
- 파일 이름에 남은 이모지
마지막 줄 `VERIFY {json}` 에 문제 목록이 담김. 문제가 없으면 종료 코드 0
"""
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "app"))
try:
    import deps  # 앱이 받아 둔 ffmpeg·ffprobe 위치를 PATH 에 넣음
    deps.setup_path()
except Exception:
    pass

EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")
PREFIX = re.compile(r"^(?:No\.?\s*\d+|#\d+)\s", re.IGNORECASE)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
                        "-show_chapters", str(path)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=NO_WINDOW)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-200:] or "ffprobe 실패")
    return json.loads(r.stdout)


def mp3_tags(path):
    from mutagen.id3 import ID3, ID3NoHeaderError
    try:
        t = ID3(str(path))
    except ID3NoHeaderError:
        return {}
    get = lambda k: str(t[k]) if k in t else ""  # noqa: E731
    return {"title": get("TIT2"), "artist": get("TPE1"), "album": get("TALB"), "track": get("TRCK"),
            "cover": bool(t.getall("APIC"))}


def check(path, problems, rows, albums):
    p = Path(path)
    bad = lambda msg: problems.append({"file": str(p), "problem": msg})  # noqa: E731
    if not p.is_file():
        return bad("파일 없음")
    if p.stat().st_size == 0:
        return bad("빈 파일")
    if EMOJI.search(p.name):
        bad("이름에 이모지가 남음")
    try:
        info = probe(p)
    except Exception as e:
        return bad(f"열리지 않음: {e}")
    dur = float(info.get("format", {}).get("duration") or 0)
    if dur < 1:
        bad(f"재생 시간 {dur:.1f}초")
    streams = info.get("streams", [])
    row = {"file": p.name, "sec": round(dur), "mb": round(p.stat().st_size / 1048576, 1)}
    if p.suffix.lower() == ".mp3":
        a = next((s for s in streams if s.get("codec_type") == "audio"), {})
        kbps = int(a.get("bit_rate") or info["format"].get("bit_rate") or 0) // 1000
        row["kbps"] = kbps
        if a.get("codec_name") != "mp3":
            bad(f"코덱이 mp3 가 아님: {a.get('codec_name')}")
        if not 310 <= kbps <= 330:
            bad(f"음질 {kbps}kbps (320kbps 가 아님)")
        tags = mp3_tags(p)
        row.update(tags)
        for k, name in (("title", "곡명"), ("artist", "가수"), ("album", "앨범"), ("track", "트랙 번호")):
            if not tags.get(k):
                bad(f"{name} 태그 없음")
        if tags.get("title") and PREFIX.match(tags["title"]):
            bad(f"곡명 태그에 말머리가 남음: {tags['title']}")
        if tags.get("album") and tags.get("track"):
            albums[(str(p.parent), tags["album"])].append((tags["track"], p.name))
    else:
        v = next((s for s in streams if s.get("codec_type") == "video"), None)
        a = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if not v:
            bad("영상 스트림 없음")
        if not a:
            bad("음성 스트림 없음")
        if v:
            row["res"] = f"{v.get('width')}x{v.get('height')} {v.get('codec_name')}"
        row["chapters"] = len(info.get("chapters", []))
    rows.append(row)


def check_albums(albums, problems):
    for (folder, album), tracks in albums.items():
        if len(tracks) < 2:
            continue
        nums, totals = [], set()
        for trck, _ in tracks:
            n, _, tot = trck.partition("/")
            if n.isdigit():
                nums.append(int(n))
            if tot:
                totals.add(tot)
        want = list(range(1, len(tracks) + 1))
        if sorted(nums) != want:
            problems.append({"file": folder, "problem": f"앨범 「{album}」 트랙 번호가 1..{len(tracks)} 이 아님: {sorted(nums)}"})
        if totals and totals != {str(len(tracks))}:
            problems.append({"file": folder, "problem": f"앨범 「{album}」 전체 곡 수 태그 {sorted(totals)} ≠ {len(tracks)}"})


def main(args):
    files, runs = [], []
    for a in args:
        p = Path(a)
        if p.suffix.lower() == ".json":
            data = json.loads(p.read_text(encoding="utf-8"))
            runs = data.get("runs", [])
            files += data.get("saved", [])
        elif p.is_dir():
            files += sorted(str(f) for f in p.iterdir() if f.suffix.lower() in (".mp3", ".mp4"))
        else:
            files.append(str(p))
    problems, rows, albums = [], [], defaultdict(list)
    last = {}  # 같은 항목을 다시 받았으면 마지막 결과만 봄 (앞의 실패를 문제로 세지 않게)
    for r in runs:
        for it in r.get("items", []):
            last[it.get("url") or it.get("title")] = it
    for it in last.values():
        if it.get("state") != "done":
            problems.append({"file": it.get("title"), "problem": f"받지 못함({it.get('state')}): {it.get('error') or '-'}"})
    for f in files:
        check(f, problems, rows, albums)
    check_albums(albums, problems)
    for r in rows:
        extra = " · ".join(str(r[k]) for k in ("kbps", "res", "chapters", "artist", "title", "track") if r.get(k) not in (None, ""))
        print(f"{r['file']}  ({r['sec'] // 60}:{r['sec'] % 60:02d}, {r['mb']}MB)  {extra}")
    print(f"\n점검 {len(rows)}개 파일 · 문제 {len(problems)}건")
    for pr in problems:
        print(f"  ! {Path(str(pr['file'])).name}: {pr['problem']}")
    print("VERIFY " + json.dumps({"files": len(rows), "problems": problems}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    sys.exit(main(sys.argv[1:]))
