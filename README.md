# 유튜브 받기

유튜브 영상과 재생목록을 mp3 음원이나 mp4 영상으로 받는 데스크톱 프로그램입니다. macOS와 Windows에서 쓸 수 있고 새 버전이 나오면 스스로 업데이트합니다.

- 소개와 설치 안내: <https://downtube.hossam.kr>
- 내려받기: [최신 릴리스](https://github.com/leekh4232/downtube/releases/latest)

![유튜브 받기의 주 화면](docs/assets/main-light.webp)

## 사용 범위

본인이 올린 영상이거나 내려받기가 허용된 영상에만 사용해 주세요.

- 다른 사람의 영상을 허락 없이 받아 쓰면 저작권법과 YouTube 서비스 약관에 어긋날 수 있습니다. 무엇을 받는지에 대한 책임은 사용하시는 분에게 있습니다.
- 개인이 만든 오픈소스 프로그램이며 YouTube나 Google과 제휴·후원 관계가 없습니다. YouTube는 Google LLC의 상표입니다.
- 광고와 회원 가입이 없고 사용 기록을 모으지 않습니다.

## 기능

받는 일부터 파일 이름과 태그 정리까지 창 하나에서 끝냅니다.

- mp3는 항상 320kbps로 만들고 곡명·가수·앨범·연도·커버 태그를 채웁니다.
- mp4는 최고 화질이 기본이며 2160p부터 480p까지 고를 수 있습니다. H.264·AAC로 받을 수도 있습니다.
- 재생목록 주소를 넣으면 안에 든 영상을 모두 목록에 올립니다.
- 유튜브 챕터가 있으면 챕터별 파일로 나눕니다. 챕터 시간과 제목은 직접 고칠 수 있습니다.
- 저장 방식은 각각 저장, 하나로 병합, 한 앨범으로 묶기(mp3) 가운데 고릅니다.
- 여러 항목을 동시에 받습니다(기본 3개).
- 파일 이름의 이모지와 말머리를 지우고 저장될 이름을 미리 보여 줍니다.
- 받은 mp3 앨범을 컴퓨터에 설치된 AI 에이전트로 정리할 수 있습니다. 아래 「앨범 자동 정리」를 보세요.

## 앨범 자동 정리

챕터별 mp3로 받으면 영상 뒤쪽에 처음부터 다시 반복되는 아주 긴 구간이 붙어 있는 경우가 있습니다. 그 구간은 용량이 유난히 큰 파일 하나로 나옵니다. 프로그램은 받기가 끝난 뒤 설치된 AI 에이전트를 그 앨범 폴더에서 열어 이 파일을 지우고 번호를 다시 매기게 합니다.

「도구」 메뉴의 「환경설정…」에서 켭니다.

- 「mp3 앨범을 받은 뒤 에이전트로 자동 정리하기」를 체크하고 사용할 에이전트(Claude Code, Codex, Gemini CLI)를 고릅니다. 설치된 에이전트는 자동으로 표시됩니다.
- 대상은 「한 앨범으로 묶기」로 받은 폴더와, 챕터별로 나눈 mp3가 폴더 하나에 든 경우입니다. 폴더가 여러 개로 갈라지면 자동으로 열지 않습니다.
- 에이전트는 새 터미널 창에서 그 폴더를 현재 폴더로 열립니다. 삭제 전에 에이전트가 승인을 물으면 직접 확인합니다. 승인을 건너뛰는 옵션은 쓰지 않습니다.
- 자동 정리를 꺼 두어도 받기가 끝난 뒤 결과 안내의 「에이전트로 정리」 단추로 한 번씩 실행할 수 있습니다.

에이전트가 하는 일은 다음과 같습니다. 환경설정의 「에이전트에게 보내는 프롬프트 보기」에서 전체 내용을 볼 수 있습니다.

1. 파일마다 용량, 재생 길이, 트랙 번호를 표로 만듭니다.
2. 재생 길이나 용량이 나머지 파일 중앙값의 5배 이상이거나 재생 길이가 1시간 이상인 파일을 반복 구간으로 판정해 삭제합니다. 애매하면 지우지 않고 물어봅니다.
3. 남은 파일을 01부터 빠짐없이 다시 번호를 매기고(100곡 이상이면 세 자리) 트랙 번호 태그도 같게 고칩니다.
4. 삭제한 파일과 남은 곡 수를 보고합니다.

## 설치

설치 프로그램 없이 파일 하나를 받아 씁니다. 유료 서명 인증서를 쓰지 않으므로 처음 한 번은 운영체제의 경고를 넘겨야 합니다.

### macOS

Apple Silicon(M1 이후), macOS 14.4 이상에서 동작합니다. Intel Mac은 지원하지 않습니다.

1. `downtube-macos-arm64.zip`을 받아 압축을 풉니다.
2. `유튜브 받기.app`을 응용 프로그램 폴더로 옮깁니다. 내려받은 자리에서 그대로 열면 자동 업데이트가 앱을 바꾸지 못합니다.
3. 앱을 열면 「‘유튜브 받기.app’을(를) 열지 않음」 경고가 뜹니다. 「완료」를 눌러 닫습니다.
4. 시스템 설정의 「개인정보 보호 및 보안」에서 「그래도 열기」를 누르고 암호를 입력합니다.

터미널이 익숙하시면 3번과 4번 대신 아래 명령을 실행해도 됩니다.

```bash
xattr -dr com.apple.quarantine "/Applications/유튜브 받기.app"
```

### Windows

64비트 Windows 10 이상에서 동작합니다.

1. `downtube-windows-x64.exe`를 받습니다. 이 파일이 곧 프로그램입니다.
2. 계속 둘 폴더로 옮깁니다. 자동 업데이트가 이 파일을 새 버전으로 바꾸므로 파일을 고칠 수 있는 폴더에 둡니다.
3. 실행하면 「Windows의 PC 보호」 창이 뜹니다. 「추가 정보」를 누른 다음 「실행」을 누릅니다.

### 필수 도구

프로그램은 처음 실행할 때 ffmpeg와 node가 컴퓨터에 있는지 확인합니다.

- 없으면 창 위쪽 안내의 「자동 설치」를 누릅니다.
- 공식 배포판을 앱 데이터 폴더(`~/.config/youtube-download/bin`)에만 받으므로 다른 프로그램에는 영향이 없습니다.

## 자동 업데이트

새 버전이 나오면 프로그램이 알려 주고 「지금 업데이트」를 누르면 스스로 새 버전으로 바뀝니다.

- 프로그램을 열 때 이 저장소의 최신 릴리스를 확인합니다. 인터넷이 안 되거나 확인에 실패해도 프로그램은 그대로 쓸 수 있습니다.
- 새 파일을 받은 뒤 릴리스의 `.sha256` 값과 맞는지 검사하고 프로그램을 닫은 다음 바꿔서 다시 엽니다.
- 바꾸다 실패하면 이전 버전으로 되돌리고 다음에 열 때 이유를 알려 줍니다.
- 「이 버전 건너뛰기」를 누르면 그 버전은 다시 알리지 않습니다. 「도구」 메뉴의 「앱 업데이트 확인」으로 직접 확인할 수 있습니다.
- yt-dlp는 「도구」 메뉴의 「yt-dlp 최신판 받기」로 따로 새로 받습니다.

## 명령줄

프로그램 실행 파일과 `scripts/`의 스크립트는 명령줄에서도 쓸 수 있습니다.

### 실행 파일

실행 파일은 macOS에서 `유튜브 받기.app/Contents/MacOS/downtube`, Windows에서 내려받은 `exe` 파일입니다.

| 인자 | 하는 일 |
|---|---|
| `URL ...` | 주소를 목록에 넣은 채로 창을 엽니다 |
| `--result-json 파일` | 창을 닫을 때 받은 결과를 json 파일로 남깁니다 |
| `--selftest [파일] [--download URL]` | 화면 없이 엔진·도구·창 생성을 점검합니다 |
| `--self-update [파일]` | 화면 없이 새 버전을 받아 바꾸고 다시 실행합니다 |

### 도구

첫 인자로 `job`이나 `verify`를 주면 창을 띄우지 않고 `scripts/`의 그 도구를 실행합니다. 뒤의 인자는 스크립트와 같습니다. 파이썬이 없는 컴퓨터에서도 실행 파일 하나로 받기와 결과물 점검을 맡길 수 있습니다.

```bash
# 주소 정보를 작업 항목 json으로 받습니다 (재생목록은 펼칩니다)
downtube job fetch URL ... [--fmt mp3|mp4] > items.json

# 작업 파일대로 받고, 진행 상태를 글자 막대로 봅니다
downtube job run 작업.json
downtube job status 작업.json

# 받은 결과물을 점검합니다
downtube verify 결과.json
downtube verify 폴더
```

- 실행 파일에서는 `job ask`를 쓸 수 없고 `job run`이 진행 창을 띄우지 않습니다. 두 기능의 화면(`assets/`)이 실행 파일에 들어 있지 않기 때문입니다.
- Windows 실행 파일은 창 프로그램이라 콘솔에 바로 출력하지 않습니다. 출력은 파일이나 파이프로 받습니다.

### 스크립트

- `scripts/job.py`: 작업 파일을 받아 실행하는 엔진입니다. 하위 명령은 `ask`, `fetch`, `run`, `status`입니다.
- `scripts/downtube.py`: 터미널에서 직접 쓰는 명령형 도구입니다. `python3 scripts/downtube.py -h`로 옵션을 볼 수 있습니다.
- `scripts/verify.py`: 받은 결과물을 점검합니다.
- `scripts/agent_cleanup.py`: 앨범 정리용 프롬프트와 에이전트 실행 코드입니다. 앱이 불러 쓰며 단독 실행용은 아닙니다.

스크립트를 쓰려면 Python 3과 `yt-dlp`, `mutagen`, `requests`, `tqdm` 패키지, 그리고 `ffmpeg`와 `node`가 필요합니다.

## 개발

소스는 `app/`(화면과 자동 업데이트), `scripts/`(받기 엔진), `tests/`, `docs/`(소개 페이지)로 나뉩니다.

### 소스에서 실행

```bash
pip install PySide6 "yt-dlp[default]" mutagen requests tqdm send2trash pillow
python app/tube_app.py
```

### 테스트

```bash
pip install pytest
python -m pytest -q
```

### 빌드

```bash
python app/build_app.py
```

- 빌드용 가상환경을 `app/.build/venv`에 만들고 결과를 `app/dist/`에 둡니다.
- macOS에서는 `유튜브 받기.app`과 `downtube-macos-arm64.zip`, Windows에서는 `유튜브 받기.exe`와 `downtube-windows-x64.exe`가 나옵니다.
- 배포 파일마다 `.sha256` 파일을 함께 만듭니다.
- 빌드가 끝나면 결과물로 자체 점검(`--selftest`)을 돌립니다.
- 경로에 대괄호(`[ ]`)가 있는 폴더에서 빌드하면 만든 앱이 실행되지 않습니다. 대괄호가 없는 경로로 복사해서 빌드합니다.

### 릴리스

1. `app/tube_app.py`의 `APP_VERSION`을 올립니다.
2. 같은 번호의 태그(예: `v1.3.0`)를 push 합니다.

- GitHub Actions(`.github/workflows/release.yml`)가 macOS와 Windows에서 테스트하고 빌드해 릴리스에 올립니다.
- 태그와 `APP_VERSION`이 다르면 빌드가 멈춥니다.
- 배포 파일 이름(`downtube-macos-arm64.zip`, `downtube-windows-x64.exe`)은 바꾸지 않습니다. 이미 설치된 프로그램이 이 이름으로 새 버전을 찾습니다.

### 업데이트 확인

Actions의 `update-e2e` 워크플로를 수동으로 실행하면 버전을 낮춰 빌드한 프로그램이 최신 릴리스로 바뀌어 다시 실행되는지 두 운영체제에서 확인합니다.

## 데이터 위치

- 설정(앨범 자동 정리 옵션 포함)과 로그, 자동으로 받은 도구: `~/.config/youtube-download`
- 받은 영상과 음원: 프로그램의 「저장」 탭에서 고른 폴더

## 외부 도구와 라이선스

이 프로그램은 아래 오픈소스 덕분에 동작합니다.

### 배포 파일에 들어 있는 것

| 이름 | 쓰임 | 라이선스 |
|---|---|---|
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | 영상 정보 조회와 내려받기 | Unlicense |
| [yt-dlp-ejs](https://github.com/yt-dlp/ejs) | yt-dlp의 스크립트 처리 | Unlicense, MIT, ISC |
| [mutagen](https://github.com/quodlibet/mutagen) | mp3 태그 기록 | GPL-2.0-or-later |
| [Qt for Python (PySide6)](https://doc.qt.io/qtforpython-6/) | 화면 | LGPL-3.0-only 또는 GPL |
| [requests](https://github.com/psf/requests) | 네트워크 요청 | Apache-2.0 |
| [urllib3](https://github.com/urllib3/urllib3), [charset-normalizer](https://github.com/jawah/charset_normalizer), [Brotli](https://github.com/google/brotli) | 네트워크 요청 | MIT |
| [certifi](https://github.com/certifi/python-certifi) | 인증서 목록 | MPL-2.0 |
| [idna](https://github.com/kjd/idna), [websockets](https://github.com/python-websockets/websockets), [Send2Trash](https://github.com/arsenetar/send2trash) | 주소 처리, 통신, 휴지통으로 보내기 | BSD-3-Clause |
| [tqdm](https://github.com/tqdm/tqdm) | 진행률 계산 | MPL-2.0, MIT |
| [pycryptodomex](https://github.com/Legrandin/pycryptodome) | 암호 처리 | BSD-2-Clause, Public Domain |
| [Pillow](https://github.com/python-pillow/Pillow) | 커버 그림 처리 | MIT-CMU |
| [Python](https://www.python.org) | 실행 환경 | PSF-2.0 |
| [PyInstaller](https://pyinstaller.org) | 실행 파일로 묶기 | GPL-2.0-or-later(묶인 프로그램에는 예외 적용) |

### 프로그램이 따로 받는 것

아래 도구는 배포 파일에 넣지 않습니다. 사용자가 「자동 설치」나 「yt-dlp 최신판 받기」를 누르면 각 배포처에서 사용자의 컴퓨터로 직접 받습니다.

| 이름 | 받는 곳 | 라이선스 |
|---|---|---|
| [FFmpeg](https://ffmpeg.org) | Windows는 [gyan.dev](https://www.gyan.dev/ffmpeg/builds/), macOS는 [ffmpeg.martin-riedl.de](https://ffmpeg.martin-riedl.de/) | 빌드에 따라 GPL 또는 LGPL |
| [Node.js](https://nodejs.org) | nodejs.org | MIT |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | GitHub 릴리스 | Unlicense |

### 배포 파일의 라이선스

릴리스의 배포 파일(`zip`, `exe`)은 GPL-3.0-or-later 조건으로 배포합니다.

- 배포 파일에 GPL 구성 요소(mutagen)가 함께 묶이기 때문입니다.
- 배포 파일에 대응하는 소스는 이 저장소의 같은 태그에 있습니다.
- 빌드 스크립트(`app/build_app.py`)도 함께 공개되어 있어 누구나 같은 배포 파일을 다시 만들 수 있습니다.

## 라이선스

이 저장소의 소스 코드는 [MIT 라이선스](LICENSE)입니다. 배포 파일에는 위의 「배포 파일의 라이선스」가 적용됩니다.
