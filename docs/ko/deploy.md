# 선택 배포

[日本語](../ja/deploy.md) · [简体中文](../zh-Hans/deploy.md) · [English](../en/deploy.md) · [繁體中文](../zh-Hant/deploy.md) · 한국어

여기 있는 것은 모두 필수가 아닙니다. 라디오 자체는 Mac만 있으면 돌아갑니다.

| 디렉터리 | 용도 | 상태 |
|---|---|---|
| `deploy/remote-tunnel/` | 휴대폰이나 웹의 Claude에서 집 Mac의 라디오에 연결 | 사용 가능 |
| `deploy/cloud-cron/` | Cloudflare 타이머로 정해진 시각에 GitHub Actions를 깨움 | 실험 |
| `deploy/cloud-snapshot/` | 암호화한 데이터베이스 스냅샷을 내 비공개 저장소에 푸시해, 클라우드에서 초안을 만들 수 있게 함 | 실험 |

## 휴대폰에서 집 Mac에 연결하기

설정해 두면 휴대폰의 Claude에서 라디오에 "오늘 뭐 틀었어?"라고 묻거나, "이 곡은 이제 틀지 마"라고 말하거나, 즉석에서 플레이리스트를 만들어 달라고 할 수 있습니다. Mac은 켜 두어야 합니다.

개인 도메인이 없어도 됩니다. 경로는 다음과 같습니다.

```
Claude ──HTTPS──▶ 내 Worker(전달만 함)──▶ Cloudflare Tunnel ──▶ 집 Mac의 127.0.0.1:8765
```

로그인 인증은 모두 Mac에서 처리하고, Worker는 아무것도 저장하지 않습니다. 다만 **지나가는 내용은 Cloudflare가 볼 수 있습니다**. 청취 데이터도 여기에 포함됩니다. Apple Music 로그인 정보는 이 경로로 다니지 않습니다. 또 여기서 쓰는 Workers VPC는 아직 Cloudflare의 베타 기능이고, 앞으로 유료가 될지는 Cloudflare가 아직 밝히지 않았습니다.

### 설정

Cloudflare 계정과 로그인된 `wrangler`가 필요합니다. 아래 과정에서 내 계정에 세 가지를 새로 만듭니다.

1. 터널 만들기: `wrangler tunnel create <터널 이름>`
2. VPC 서비스 만들기:
   `wrangler vpc service create <서비스 이름> --type http --tunnel-id <터널 UUID> --ipv4 127.0.0.1 --http-port 8765`
3. `deploy/remote-tunnel/wrangler.jsonc`의 자리 표시자 두 개를 내 Worker 이름과 서비스 ID로 바꾸고 `wrangler.local.jsonc`로 따로 저장합니다(이 파일은 git에 들어가지 않습니다). 그다음 배포합니다.
   `wrangler deploy -c wrangler.local.jsonc`
4. Mac으로 돌아와서:
   - `config.toml`에 `[remote]` 섹션을 추가하고 `public_url = "https://<Worker 이름>.<계정>.workers.dev"`를 적습니다
   - 터널 토큰을 키체인에 저장합니다: `<토큰을 출력하는 명령> | apple-music-radio remote tunnel-token`(표준 입력으로 읽기 때문에 화면에 표시되지 않습니다)
   - 상주 작업 두 개를 설치합니다: `apple-music-radio agent install --name remote`, `apple-music-radio agent install --name tunnel`
5. Claude에서 이 주소를 커넥터로 추가하고, 안내에 따라 페어링 코드를 입력합니다. 페어링 코드는 `apple-music-radio remote pair`로 받습니다.

### 제거

```bash
apple-music-radio agent uninstall --name tunnel
apple-music-radio agent uninstall --name remote
apple-music-radio remote revoke
wrangler delete -c wrangler.local.jsonc
wrangler vpc service delete <서비스 ID>
wrangler tunnel delete <터널 이름>
```

마지막으로 `config.toml`에서 `[remote]`를 지웁니다.

## 클라우드 실행(실험)

목표는 Mac이 꺼져 있어도 프로그램이 나오게 하는 것입니다. 지금은 절반만 됐습니다. GitHub Actions가 Mac의 가장 최근 스냅샷을 가져와 실제 DJ에게 초안을 만들게 하고, 비교용으로 저장하는 데까지입니다. **아무것도 발행하지 않습니다.** 내 계정에 플레이리스트를 쓰는 것은 여전히 내 Mac뿐입니다.

아직 풀지 못한 문제가 두 가지 있습니다. 커버 이미지는 Mac의 음악 앱에서만 업로드할 수 있고, 음력 명절은 macOS로 계산하기 때문에 Linux에서는 쓸 수 없습니다.

### 비공개 저장소에서만

스냅샷은 암호화되어 있지만, 그래도 내 청취 기록입니다.

- 직접 **비공개** 저장소를 만들고 이 코드를 그쪽에 푸시하세요. GitHub의 fork는 쓰지 마세요. 공개 저장소의 fork는 무조건 공개됩니다.
- `push-bundle.sh`를 실행하기 전에 환경 변수 `RADIO_DATA_REMOTE`를 그 비공개 저장소 주소로 설정하세요. 설정하지 않으면 스크립트가 실행을 거부합니다.
- `deploy/cloud-cron/wrangler.jsonc`의 `GITHUB_REPO`도 같은 비공개 저장소를 가리키게 합니다. 시크릿 세 개(`RADIO_DB_KEY`, `APPLEMUSIC_USER_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`)는 그 저장소의 Secrets에 저장합니다.

각 파일이 하는 일은 [deploy/README.md](../../deploy/README.md)(영어)를 참고하세요.
