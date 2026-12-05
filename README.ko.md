# Apple Music 개인 라디오

[English](README.md) · [简体中文](README.zh-Hans.md) · [繁體中文](README.zh-Hant.md) · [日本語](README.ja.md) · 한국어

매일 정해진 시간이 되면 그 회차의 플레이리스트를 만들어 내 Apple Music 계정에 넣어 줍니다. 출근길에 한 번, 점심시간에 한 번, 자기 전에 한 번. 명절이나 공휴일에는 한 번 더.

선곡은 Claude가 합니다. 최근에 들은 곡과 건너뛴 곡, 오늘 날씨, 캘린더 일정을 먼저 살펴본 다음 곡을 고르고, 순서를 정하고, 제목을 붙이고, 오프닝 멘트를 한두 문장 씁니다. 휴대폰에서 음악 앱을 열면 플레이리스트는 이미 바뀌어 있습니다.

이걸 만든 이유는 Apple Music 기본 추천이 제가 오늘 시험을 보는지도, 밖에 비가 오는지도 모르기 때문입니다. 한 달 넘게 직접 써 보고 이제 공개합니다. 제 Mac 한 대, 계정 하나에서만 돌려 봤으니 설치하기 전에 [제한](#제한)부터 읽어 주세요.

이 프로젝트는 Eric Pheterson의 [applemusic-mcp](https://github.com/epheterson/applemusic-mcp)를 바탕으로 만들었습니다. Apple Music과 통신하는 부분은 그쪽이 맡고, 여기서는 라디오 기능을 더했습니다. 업스트림 설명서는 [docs/upstream-README.md](docs/upstream-README.md)에 남겨 두었습니다.

## 작동 방식

**프로그램마다 전용 플레이리스트가 하나 있고, 매일 한 회차씩 바뀝니다.** 기본 프로그램은 출근(07:00), 점심(11:30), 심야(21:30), 그리고 명절이나 공휴일, 계절이 바뀌는 날, 기념일에만 새 회차가 나오는 특집 방송입니다. 시간, 곡 수, 말투는 모두 설정 파일 하나에 적혀 있어서, "운동" 프로그램을 추가하거나 점심 프로그램을 없애는 것도 몇 줄만 고치면 됩니다.

**DJ는 보기만 하고 고치지는 못합니다.** Claude가 받는 도구는 전부 읽기 전용입니다. Claude가 내놓는 것은 초안이고, 프로그램이 이를 검사합니다. 곡 수가 맞는지, 모든 곡이 내 지역에서 재생되는지, 중복은 없는지, 듣기 싫다고 한 곡이 섞여 있지 않은지. 검사를 통과한 초안만 별도의 코드가 플레이리스트에 쓰고, 쓴 뒤에는 다시 읽어 와 순서를 한 번 더 확인합니다.

**꼭 지켜야 할 규칙을 몇 가지 정해 둘 수 있습니다.** 최근 3일 안에 튼 곡은 최대 얼마까지, 들어 본 적 없는 신곡은 최대 얼마까지, "지금"과 관련된 곡은 최대 몇 곡까지. 초안이 기준을 넘으면 돌려보내 다시 만들게 합니다. 두 번 모두 실패하면 프로그램이 규칙에 따라 한 회차를 직접 채워 대타로 내보내고 알림을 보냅니다.

**반응을 기억합니다.** 재생 횟수와 건너뛰기 횟수, 채팅에서 말한 "이 곡 좋다", "이 가수는 이제 그만 틀어" 같은 말이 다음 회차에 반영됩니다.

**"지금".** 이번 주에 챙겨 보는 애니, 곧 갈 콘서트, 오늘 있는 시험. 이런 걸 알려 주면 그 기간의 회차마다 관련된 곡을 몇 곡씩 넣고, 기간이 끝나면 알아서 멈춥니다.

그 밖에도 몇 가지가 있습니다. 회차마다 날씨와 날짜에 맞춰 그리는 커버 이미지, 주간·월간 돌아보기가 있습니다. 라디오가 보관함에 넣은 곡 중 일주일 동안 다시 듣지도 않고 별표도 하지 않은 곡은 알아서 정리합니다. Claude에게 "나 요즘 뭐 듣고 있어?"라고 바로 묻거나, 즉석에서 플레이리스트를 만들어 달라고 할 수도 있습니다.

## 제한

- **Mac에서만 동작합니다.** 재생 횟수 읽기, 커버 업로드, 캘린더 읽기, 예약 실행 모두 macOS에 기대고 있습니다.
- **Apple Music 구독과 [Claude Code](https://claude.com/claude-code)가 필요합니다.** DJ는 본인의 Claude 사용량을 쓰며, 한 회차에 한두 번 실행됩니다.
- **Apple Music 웹 버전의 비공개 API를 사용합니다.** 개발자 계정은 필요 없지만, 언제든 쓸 수 없게 될 수 있고 Apple 서비스 약관에 어긋날 수도 있습니다. 사용 여부는 직접 판단해 주세요. 로그인이 만료되면 알림을 보내므로, 모르는 사이에 업데이트가 멈추는 일은 없습니다.
- **계정을 실제로 변경합니다.** 정식 운영으로 전환하면 라디오 전용 플레이리스트를 다시 쓰고, 곡을 보관함에 추가하며, 라디오가 가져왔지만 다시 듣지 않은 곡은 보관함에서 정리합니다. 처음 설치한 상태는 시험 모드라서 아무것도 쓰지 않습니다.
- **중국어 외의 언어는 절반만 지원합니다.** 설정에 `language = "ja"`라고 쓰면 DJ가 제목과 오프닝 멘트를 일본어로 쓰지만, 대타 회차, 시스템 알림, 커버에 들어가는 요일과 날씨는 그대로 중국어입니다. 절기와 명절·공휴일은 일본과 중국 기준으로 계산합니다.
- PyPI에는 올리지 않았습니다. PyPI의 `applemusic-mcp`는 상위 프로젝트의 패키지이고 라디오는 들어 있지 않습니다.
- 클라우드 실행(`deploy/` 안의 cloud 디렉터리 두 개)은 아직 실험 단계입니다. 지금은 초안만 만들 수 있고 발행은 할 수 없습니다.

## 설치

Python 3.11 이상과 [uv](https://docs.astral.sh/uv/)가 필요합니다.

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync
```

1. Safari에서 music.apple.com에 로그인한 다음 실행합니다.

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. 상태를 확인합니다. 처음 실행하면 설정 파일 `~/Library/Application Support/apple-music-radio/config.toml`이 생깁니다. 파일을 열어 날씨 지역을 내가 사는 도시로, 프로그램 시간을 내 생활 패턴에 맞게 바꿔 주세요.

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. 청취 기록을 불러옵니다.

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. 한 회차를 시험 삼아 만들어 봅니다. 이 단계에서는 계정이 바뀌지 않습니다.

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

처음 예약 실행될 때 macOS가 음악 앱 제어와 캘린더 읽기를 허용할지 묻습니다. 허용을 누르면 됩니다.

그만 쓰고 싶으면 `agent uninstall --name dj`, `agent uninstall --name tick`을 실행한 뒤 `mode trial`로 되돌리면 됩니다.

## 내 데이터

모두 내 Mac 안에 있습니다. SQLite 데이터베이스 하나와 설정 파일 하나이고, 로그인 정보는 시스템 키체인에 저장됩니다. 제가 운영하는 서버는 없고, 통계도 수집하지 않습니다.

기본 설정에서 밖으로 나가는 것은 세 가지뿐입니다. Apple Music으로 보내는 요청, DJ가 작업할 때 Claude에게 넘기는 브리핑(취향 요약과 후보 곡 목록이 들어 있습니다), 날씨를 조회할 때 쓰는 위도와 경도입니다. 캘린더는 제목과 시간만 읽고, 이 기능은 끌 수 있습니다. 휴대폰에서 집으로 연결하는 터널을 따로 설치했다면, 그 터널을 지나는 내용은 Cloudflare도 볼 수 있습니다.

## 취향 예측을 함께 다듬기

"이 곡을 좋아할까?"를 판단하는 부분은 아직 제대로 해내지 못했습니다. 특히 들어 본 적 없는 신곡은 지금 있는 어떤 방법도 찍는 것과 별반 다르지 않습니다.

그래서 이 부분은 마음대로 갈아 끼울 수 있게 만들었습니다. 함수 하나를 쓰면 그게 곧 채점 방법 하나가 되고, 명령 한 줄로 내 청취 기록에서 얼마나 잘 맞히는지 잴 수 있습니다. 결과 보고서에는 숫자만 있고 곡 이름은 없으니 안심하고 공개해도 됩니다.

저와 듣는 음악이 많이 다르다면 그 결과가 이 프로젝트에 특히 도움이 됩니다. 작성, 측정, 제출 방법은 [취향 메서드](docs/ko/taste.md)와 [기여 안내](docs/ko/CONTRIBUTING.md)를 참고하세요.

## 더 보기

- [선택 배포](docs/ko/deploy.md): 휴대폰에서 집 Mac에 연결하기, 클라우드 실행(실험)
- 전체 명령: `apple-music-radio --help`
- 개발: `uv sync --all-extras --dev` 후 `make test`

## 라이선스

MIT 라이선스입니다. [LICENSE](LICENSE)를 참고하세요. 사용하거나 참고한 프로젝트는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 정리해 두었습니다.

이 프로젝트는 Apple, Anthropic과 관련이 없습니다. Apple Music은 Apple Inc.의 상표입니다.
