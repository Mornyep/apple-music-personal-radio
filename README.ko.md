<p align="center">
  <img src="docs/assets/cover-commute.png" alt="아침 출근길 라디오 커버" width="170">
  <img src="docs/assets/cover-lunch.png" alt="점심시간 라디오 커버" width="170">
  <img src="docs/assets/cover-night.png" alt="심야 라디오 커버" width="170">
</p>

<h1 align="center">Apple Music 개인 라디오</h1>

<p align="center">
  매일 정해진 시간이 되면 내 Apple Music에 오늘의 플레이리스트가 들어옵니다.<br>
  선곡은 Claude가 합니다. 들은 곡과 건너뛴 곡, 오늘 날씨와 일정을 보고 고릅니다.
</p>

<p align="center">
  <a href="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml"><img src="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/Mornyep/apple-music-personal-radio/releases"><img src="https://img.shields.io/github/v/release/Mornyep/apple-music-personal-radio?label=release" alt="release"></a>
  <img src="https://img.shields.io/badge/macOS-only-blue" alt="macOS only">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT"></a>
</p>

<p align="center">
  <a href="README.md">日本語</a> · <a href="README.zh-Hans.md">简体中文</a> · <a href="README.en.md">English</a> · <a href="README.zh-Hant.md">繁體中文</a> · 한국어
</p>

---

Apple Music 추천은 제가 오늘 시험을 보는지도, 밖에 비가 오는지도 모릅니다. 그게 아쉬워서 직접 만들었습니다.

위의 커버는 이 프로젝트가 실제로 그린 것입니다(프로그램 이름과 한 줄 소개는 예시입니다).

> 저는 매일 쓰고 있지만, 돌려 본 환경은 Mac 한 대와 계정 하나뿐입니다. 설치하기 전에 [제한](#제한)부터 읽어 주세요.

## 하루 편성

| 시각 | 프로그램 | 이런 회차가 나옵니다 |
|---|---|---|
| 07:00 | 출근 | 막 일어나서도 듣기 편한 곡으로 시작해 조금씩 잠을 깨우는 20곡 |
| 11:30 | 점심 | 평소와 다른 곡을 섞은 15곡 |
| 21:30 | 심야 | 잠들 때까지의 시간에 맞춰 점점 조용해지는 25곡 |
| 공휴일·계절이 바뀌는 날·기념일 | 특집 방송 | 그날에 맞춘 20곡 |

프로그램마다 플레이리스트가 하나씩 있습니다. 시간이 되면 내용이 오늘 회차로 바뀌고, 제목과 한 줄 소개, 커버도 새로 바뀝니다. 시각도 곡 수도 말투도 설정 파일에서 바꿀 수 있습니다. "운동" 프로그램을 추가하거나 점심 프로그램을 없애는 것도 몇 줄이면 됩니다.

## 할 수 있는 것

**고르기**

- 재생 횟수, 건너뛰기, 즐겨찾기, 최근 들은 곡으로 후보를 만들고, Claude가 그중에서 골라 순서를 정합니다
- 그날의 날씨, 공휴일과 절기, 캘린더 일정도 참고합니다
- "지금"을 등록할 수 있습니다. 챙겨 보는 애니, 갈 예정인 콘서트, 오늘 있는 시험 같은 것입니다. 기간 동안에는 회차마다 몇 곡씩 들어가고, 기한이 지나면 자동으로 끝납니다

**지키기**

- DJ(Claude)에게는 읽기 전용 도구만 줍니다. DJ가 내놓는 것은 초안입니다
- 초안은 코드가 검사합니다. 곡 수, 내 지역에서 재생되는지, 중복, "이제 틀지 마"라고 한 곡이 없는지 봅니다
- 상한도 정할 수 있습니다. 최근 3일 안에 튼 곡의 비율, 처음 듣는 곡의 비율, "지금" 관련 곡 수
- 검사를 통과한 초안만 별도의 코드가 플레이리스트에 쓰고, 쓴 뒤 다시 읽어 와 순서를 확인합니다
- 두 번 연속 통과하지 못하면 규칙만으로 짠 대타 회차를 내보내고 알림을 보냅니다

**기억하기**

- 들었는지 건너뛰었는지가 다음 회차에 반영됩니다
- Claude와 대화하다가 "이 곡 좋다", "이 아티스트는 이제 됐어"라고 하면 그것도 남습니다
- 라디오가 보관함에 넣은 곡은 일주일 동안 듣지 않고 별표도 하지 않으면 자동으로 정리합니다

**그 밖에**

- 회차마다 날씨와 날짜를 보고 그리는 커버
- 주간·월간 돌아보기
- Claude에게 "요즘 뭐 들어?"라고 묻거나, 즉석에서 플레이리스트를 만들어 달라고 하기
- 휴대폰의 Claude에서 집에 있는 Mac의 라디오에 연결하기([선택 설정](docs/ko/deploy.md))

## 작동 방식

```mermaid
flowchart LR
    A["음악 앱<br>Apple Music 웹"] -->|재생·건너뛰기| B[("내 Mac의<br>데이터베이스")]
    W["날씨·절기와 공휴일·캘린더"] --> C
    B --> C["브리핑"]
    C --> D["DJ(Claude)<br>읽기 전용"]
    D -->|초안| E{"코드가 검사"}
    E -->|다시| D
    E -->|통과| F["플레이리스트에 쓰기<br>다시 읽어 확인"]
    F --> A
```

전부 내 Mac에서 돌아갑니다. 정해진 시간에 실행하는 일은 launchd가 맡습니다.

Apple Music과 주고받는 부분은 Eric Pheterson의 [applemusic-mcp](https://github.com/epheterson/applemusic-mcp)에 맡겼고, 이 저장소는 그 위에 라디오를 얹은 포크입니다. 원래 설명은 [docs/upstream-README.md](docs/upstream-README.md)에 있습니다.

## 시작하기

필요한 것: macOS, Python 3.11 이상, [uv](https://docs.astral.sh/uv/), Apple Music 구독, 로그인해 둔 [Claude Code](https://claude.com/claude-code). Claude Code 대신 OpenAI의 Codex CLI를 쓸 수도 있지만, 아직 시험 중이고 실제 Codex로 돌려 본 적은 없습니다.

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync
```

가장 쉬운 방법은 브라우저에서 설정하는 것입니다. 아래 명령을 실행하면 페이지가 열리니 화면대로 따라가면 됩니다. 설정을 고르고 버튼을 누르기만 하면 됩니다.

```bash
.venv/bin/apple-music-radio setup
```

같은 일을 직접 명령으로 하려면 이렇게 합니다.

1. Safari에서 music.apple.com에 로그인한 다음 실행합니다.

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. 상태를 확인합니다. 처음 실행하면 설정 파일 `~/Library/Application Support/apple-music-radio/config.toml`이 생깁니다. 파일을 열어 날씨 지역과 프로그램 시각을 내 생활에 맞게 바꿉니다.

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. 재생 기록을 불러옵니다.

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. 시험 삼아 한 회차를 만들어 봅니다. 이 단계에서는 계정에 아무것도 쓰지 않습니다.

   ```bash
   .venv/bin/apple-music-radio edition commute
   .venv/bin/apple-music-radio editions
   ```

5. 마음에 들면 정식 운영으로 전환합니다.

   ```bash
   .venv/bin/apple-music-radio setup-playlists
   .venv/bin/apple-music-radio mode live
   .venv/bin/apple-music-radio agent install --name tick
   .venv/bin/apple-music-radio agent install --name dj
   ```

처음 예약 실행될 때 macOS가 음악 앱 제어와 캘린더 읽기를 허용할지 묻습니다. 허용해 주세요.

그만 쓸 때는 `agent uninstall --name dj`, `agent uninstall --name tick`, `mode trial` 순서로 실행합니다.

## 설정

`config.toml`은 이런 모양입니다. DJ가 한국어로 쓰게 하려면 맨 위에 `language`를 추가합니다.

```toml
language = "ko"          # DJ가 쓰는 제목·한 줄 소개·선곡 이유의 언어

[weather]
enabled = true
name = "도쿄"
latitude = 35.68
longitude = 139.76

[themes.commute]
program = "아침 출근길 라디오"
refresh = "07:00"
tracks = 20
scene = "집을 나서서 출근하는 길. 아직 졸리니까 천천히."
voice = "산뜻하고 가볍게, 말수는 적게."
```

미리 만들어 둔 예시는 [`presets/`](presets/)에 있습니다.

## 취향 예측을 함께 키우기

"이 곡을 좋아할지"를 맞히는 부분은 아직 잘 되지 않습니다. 제 데이터로는 어떤 방법도 단순한 재생 횟수를 이기지 못했고, 처음 듣는 곡에서는 찍는 것과 구별이 되지 않습니다.

그래서 이 부분은 갈아 끼울 수 있게 만들었습니다.

- 함수 하나를 쓰면 그게 취향 메서드 하나입니다
- `apple-music-radio taste eval`로 내 재생 기록에서 얼마나 잘 맞히는지 잴 수 있습니다
- 결과 보고서에는 숫자만 들어갑니다. 곡 이름도 아티스트 이름도 없으니 그대로 붙여 넣어도 됩니다

J-POP을 주로 듣는 분, 클래식을 듣는 분, 힙합을 듣는 분처럼 저와 듣는 음악이 다를수록 그 결과가 큰 도움이 됩니다. 작성 방법은 [취향 메서드](docs/ko/taste.md)에, 제출 방법은 [기여 안내](docs/ko/CONTRIBUTING.md)에 있습니다.

## 제한

- **제대로 동작하는 곳은 Mac뿐입니다.** 재생·건너뛰기 횟수 읽기, 커버, 캘린더, 알림이 모두 macOS에 기대고 있습니다. Windows는 시험 중입니다. 웹 버전 Apple Music만으로 돌리는 바탕(로그인 정보 붙여 넣기, 작업 스케줄러를 통한 예약 실행, 설정 페이지)까지 넣었습니다. 건너뛰기 기록을 얻을 수 없어서 선곡에 쓸 재료가 Mac보다 적습니다. Windows에서 한 회를 끝까지 만들어 본 사람은 아직 없습니다. 써 보셨다면 Issue로 알려 주세요.
- **Claude 사용량을 씁니다.** 한 회차에 한두 번 실행됩니다.
- **Apple Music 웹 버전의 비공개 API를 사용합니다.** 개발자 계정은 필요 없지만, 언제든 쓸 수 없게 될 수 있고 Apple 서비스 약관에 어긋날 수도 있습니다. 사용 여부는 직접 판단해 주세요. 로그인이 만료되면 알림이 옵니다.
- **계정을 실제로 변경합니다.** 정식 운영으로 전환하면 라디오 전용 플레이리스트를 다시 쓰고, 곡을 보관함에 추가하고, 듣지 않은 곡을 정리합니다. 설치 직후에는 시험 모드라서 아무것도 쓰지 않습니다.
- **중국어 간체 외의 언어는 절반만 되어 있습니다.** `language = "ko"`로 바뀌는 것은 DJ가 쓰는 글뿐입니다. 대타 회차, 알림, 커버의 요일과 날씨는 그대로 중국어 간체입니다. 다른 언어는 아직 실제 DJ로 시험해 본 적도 없습니다. 공휴일과 절기는 일본과 중국 기준입니다.
- **PyPI에는 없습니다.** PyPI의 `applemusic-mcp`는 상위 프로젝트의 패키지이고 라디오는 들어 있지 않습니다.
- 클라우드 실행(`deploy/`의 cloud 디렉터리 두 개)은 실험 단계이고, 초안을 만드는 데까지만 됩니다.

## 데이터 처리

데이터는 모두 내 Mac에 있습니다. SQLite 데이터베이스와 설정 파일이 하나씩 있고, 로그인 정보는 키체인에 저장됩니다. 제가 운영하는 서버도, 사용 통계 수집도 없습니다.

기본 설정에서 밖으로 나가는 것은 세 가지뿐입니다. Apple Music으로 보내는 요청, DJ에게 넘기는 브리핑(취향 요약과 후보 곡), 날씨를 조회할 때 쓰는 위도와 경도입니다. 캘린더는 제목과 시간만 읽고, 끌 수도 있습니다. 휴대폰에서 연결하는 터널을 설치했다면 그 터널을 지나는 내용은 Cloudflare도 볼 수 있습니다.

## 문서

- [취향 메서드](docs/ko/taste.md): 작성 방법, 측정 방법, 보고서 읽는 법
- [새로운 음악 찾기](docs/ko/discovery.md): 보관함 밖의 곡이 어디서 오는지, 남았는지, Last.fm을 켜는 방법
- [기여 안내](docs/ko/CONTRIBUTING.md)
- [선택 배포](docs/ko/deploy.md): 휴대폰에서 집 Mac에 연결하기, 클라우드 실행(실험)
- 전체 명령: `apple-music-radio --help`
- 개발: `uv sync --all-extras --dev` 후 `make test`

## 라이선스

MIT([LICENSE](LICENSE)). 사용하거나 참고한 프로젝트는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 정리해 두었습니다.

이 프로젝트는 Apple, Anthropic과 관련이 없습니다. Apple Music은 Apple Inc.의 상표입니다.
