"""The page ``apple-music-radio setup`` serves: one file, no outside resources."""
# ruff: noqa: E501  (HTML and five languages of sentences)

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Apple Music Personal Radio</title>
<style>
:root {
  --bg: #f6f5f2; --card: #ffffff; --ink: #1d1d1f; --soft: #6e6e73; --line: #e3e1dc;
  --accent: #d6336c; --accent-ink: #ffffff; --ok: #2f9e44; --warn: #e67700; --bad: #c92a2a;
  --log: #f1efea; --radius: 14px;
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #151516; --card: #1f1f21; --ink: #f2f2f4; --soft: #a1a1a6; --line: #333336;
          --accent: #f06595; --accent-ink: #1a1a1a; --log: #19191a; }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body { margin: 0; background: var(--bg); color: var(--ink);
  font: 16px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", "Hiragino Sans", "PingFang SC",
        "Noto Sans CJK SC", "Malgun Gothic", sans-serif; }
main { max-width: 720px; margin: 0 auto; padding: 32px 20px 80px; }
header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
h1 { font-size: 26px; line-height: 1.25; margin: 0 0 6px; letter-spacing: -0.01em; }
.lead { color: var(--soft); margin: 0 0 24px; }
select, input[type=text], input[type=time], input[type=password] {
  font: inherit; color: inherit; background: var(--card); border: 1px solid var(--line);
  border-radius: 9px; padding: 8px 10px; min-height: 40px; max-width: 100%; }
input[type=text] { width: 100%; }
button { font: inherit; font-weight: 600; border: 0; border-radius: 999px; padding: 10px 20px;
  min-height: 44px; background: var(--accent); color: var(--accent-ink); cursor: pointer; }
button.plain { background: transparent; color: var(--ink); border: 1px solid var(--line); }
button.link { background: none; color: var(--soft); padding: 6px 0; min-height: 0;
  font-weight: 400; text-decoration: underline; border-radius: 4px; }
button:disabled { opacity: .45; cursor: default; }
button:focus-visible, select:focus-visible, input:focus-visible {
  outline: 3px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px; }
section { background: var(--card); border: 1px solid var(--line); border-radius: var(--radius);
  padding: 20px; margin: 0 0 14px; }
section > h2 { display: flex; align-items: center; gap: 10px; font-size: 18px; margin: 0 0 4px; }
.num { flex: none; width: 28px; height: 28px; border-radius: 50%; display: grid;
  place-items: center; font-size: 14px; font-weight: 700; background: var(--line); }
section[data-state=done] .num { background: var(--ok); color: #fff; }
section[data-state=failed] .num { background: var(--bad); color: #fff; }
section[data-state=running] .num { background: var(--accent); color: var(--accent-ink);
  animation: pulse 1.2s ease-in-out infinite; }
@keyframes pulse { 50% { opacity: .5; } }
@media (prefers-reduced-motion: reduce) { section[data-state=running] .num { animation: none; } }
.hint { color: var(--soft); margin: 0 0 14px; font-size: 15px; }
.status { font-size: 14px; color: var(--soft); margin-left: auto; font-weight: 400; }
.row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 0 0 12px; }
.row > label { flex: 0 0 150px; color: var(--soft); font-size: 15px; }
.row > .field { flex: 1 1 220px; min-width: 0; display: flex; gap: 8px; flex-wrap: wrap;
  align-items: center; }
.checks { list-style: none; padding: 0; margin: 0; }
.checks li { display: flex; gap: 10px; padding: 6px 0; align-items: baseline; }
.dot { flex: none; width: 10px; height: 10px; border-radius: 50%; background: var(--soft);
  transform: translateY(-1px); }
.dot.ok { background: var(--ok); } .dot.warn { background: var(--warn); }
.dot.bad { background: var(--bad); } .dot.win { background: var(--warn); }
.places { list-style: none; margin: 8px 0 0; padding: 0; }
.places button { width: 100%; text-align: left; border-radius: 9px; font-weight: 400;
  margin-bottom: 6px; }
pre { background: var(--log); border-radius: 9px; padding: 12px; margin: 14px 0 0;
  font: 12.5px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  max-height: 220px; overflow: auto; white-space: pre-wrap; word-break: break-word; }
pre:empty { display: none; }
.note { font-size: 14px; color: var(--soft); margin: 12px 0 0; }
.msg { font-size: 14px; margin: 10px 0 0; min-height: 1em; }
.msg.bad { color: var(--bad); } .msg.ok { color: var(--ok); }
.confirm { display: flex; gap: 10px; align-items: flex-start; margin: 0 0 14px; }
.confirm input { width: 20px; height: 20px; margin-top: 3px; flex: none; }
footer { color: var(--soft); font-size: 13px; margin-top: 24px; word-break: break-all; }
</style>
</head>
<body>
<main>
  <header>
    <div>
      <h1 data-t="title"></h1>
      <p class="lead" data-t="lead"></p>
    </div>
    <select id="ui-lang" aria-label="Language">
      <option value="ja">日本語</option>
      <option value="zh-Hans">简体中文</option>
      <option value="en">English</option>
      <option value="zh-Hant">繁體中文</option>
      <option value="ko">한국어</option>
    </select>
  </header>

  <section id="s-check">
    <h2><span class="num">1</span><span data-t="check_title"></span></h2>
    <p class="hint" data-t="check_hint"></p>
    <ul class="checks" id="checks"></ul>
  </section>

  <section id="s-settings">
    <h2><span class="num">2</span><span data-t="settings_title"></span>
      <span class="status" id="settings-status"></span></h2>
    <p class="hint" data-t="settings_hint"></p>
    <div class="row"><label for="f-language" data-t="f_language"></label>
      <div class="field"><select id="f-language">
        <option value="ja">日本語</option>
        <option value="zh-Hans">简体中文</option>
        <option value="en">English</option>
        <option value="zh-Hant">繁體中文</option>
        <option value="ko">한국어</option>
      </select></div></div>
    <div class="row"><label for="f-backend" data-t="f_backend"></label>
      <div class="field"><select id="f-backend">
        <option value="claude">Claude Code</option>
        <option value="codex" data-t="opt_codex"></option>
      </select></div></div>
    <div class="row"><label for="f-place" data-t="f_place"></label>
      <div class="field">
        <input type="text" id="f-place" autocomplete="off" style="flex:1 1 160px">
        <button class="plain" id="b-find" data-t="find"></button>
      </div></div>
    <ul class="places" id="places"></ul>
    <p class="note" id="place-chosen"></p>
    <div id="themes"></div>
    <div class="row" style="margin-top:16px"><button id="b-save" data-t="save"></button></div>
    <p class="msg" id="settings-msg" role="status"></p>
  </section>

  <section id="s-login" data-step="login">
    <h2><span class="num">3</span><span data-t="login_title"></span>
      <span class="status"></span></h2>
    <p class="hint" id="login-hint" data-t="login_hint"></p>
    <button data-run="login" id="b-login" data-t="login_go"></button>
    <pre></pre>
    <details id="paste" style="margin-top:14px">
      <summary data-t="paste_title" style="cursor:pointer"></summary>
      <p class="hint" data-t="paste_hint" style="margin-top:10px"></p>
      <div class="row">
        <input type="password" id="f-token" autocomplete="off" spellcheck="false"
               aria-label="media-user-token" style="flex:1 1 220px">
        <button class="plain" id="b-token" data-t="paste_go"></button>
      </div>
      <p class="msg" id="token-msg" role="status"></p>
    </details>
  </section>

  <section id="s-import" data-step="import">
    <h2><span class="num">4</span><span data-t="import_title"></span>
      <span class="status"></span></h2>
    <p class="hint" data-t="import_hint"></p>
    <button data-run="import" data-t="import_go"></button>
    <pre></pre>
  </section>

  <section id="s-trial" data-step="trial">
    <h2><span class="num">5</span><span data-t="trial_title"></span>
      <span class="status"></span></h2>
    <p class="hint" data-t="trial_hint"></p>
    <button data-run="trial" data-t="trial_go"></button>
    <pre></pre>
  </section>

  <section id="s-live" data-step="live">
    <h2><span class="num">6</span><span data-t="live_title"></span>
      <span class="status"></span></h2>
    <p class="hint" data-t="live_hint"></p>
    <label class="confirm"><input type="checkbox" id="live-ok">
      <span data-t="live_confirm"></span></label>
    <button data-run="live" id="b-live" data-t="live_go" disabled></button>
    <pre></pre>
    <p class="note"><button class="link" data-run="stop" data-t="stop_go"></button></p>
    <pre id="stop-log"></pre>
  </section>

  <footer><span data-t="footer"></span> <span id="config-path"></span></footer>
</main>

<script>
const T = {
  en: {
    c_os_win: "Windows (experimental). The radio works from Apple Music on the web only here: no play and skip counts from the Music app, no drawn covers, no calendar, no notifications. Nobody has run a full edition on Windows yet.", login_hint_other: "There is no Safari here, so you paste the sign-in yourself.", paste_title: "Paste the token instead", paste_hint: "Sign in at music.apple.com in your browser. Open the developer tools (F12), go to Application (Chrome, Edge) or Storage (Firefox), then Cookies, then https://music.apple.com, and copy the value of media-user-token. It stays on this computer, in the system's credential store.", paste_go: "Save sign-in", paste_bad: "That does not look like a media-user-token. Nothing was saved.",
    th_commute: "Morning", th_lunch: "Midday", th_night: "Night", th_special: "Special days",
    title: "Set up your radio",
    lead: "Six steps. Nothing is written to your Apple Music account until the last one.",
    check_title: "This computer",
    check_hint: "What the radio needs to run.",
    c_os_ok: "macOS", c_os_warn: "Not macOS. The radio is only tested on macOS; play counts, covers and the daily schedule will not work here.",
    c_python_ok: "Python", c_python_bad: "Python 3.11 or newer is needed. Found",
    c_claude_ok: "Claude Code found", c_claude_info: "Claude Code not found",
    c_codex_ok: "Codex CLI found", c_codex_info: "Codex CLI not found",
    c_dj_bad: "The DJ needs Claude Code or the Codex CLI, installed and signed in. Install one, then reload this page.",
    settings_title: "Your settings",
    settings_hint: "You can change all of this later in the settings file.",
    f_language: "The DJ writes in", f_backend: "The DJ runs on",
    opt_codex: "Codex CLI (experimental)",
    f_place: "City, for the weather", find: "Find",
    place_none: "No place found with that name.",
    place_now: "Weather for", time_of: "starts at", special_note: "only on special days",
    save: "Save settings", saved: "Saved.", not_saved: "Could not save:",
    status_saved: "saved", status_new: "not saved yet",
    login_title: "Sign in to Apple Music",
    login_hint: "First sign in at music.apple.com in Safari. Then press the button: the radio reads that sign-in and keeps it in your keychain.",
    login_go: "Read my sign-in",
    import_title: "Bring in your listening history",
    import_hint: "Reads play counts from the Music app and your history from Apple Music. macOS will ask whether this may control Music: allow it. Takes a few minutes.",
    import_go: "Import",
    trial_title: "Make a trial edition",
    trial_hint: "The DJ makes one edition and keeps it on this computer. Nothing changes in your account. Uses a little of your Claude or Codex allowance; takes one to three minutes.",
    trial_go: "Make one",
    live_title: "Go live",
    live_hint: "From now on the radio runs on schedule by itself.",
    live_confirm: "I understand: the radio will rewrite its own playlists in my account, add songs to my library, and tidy away the ones it added that I never played.",
    live_go: "Start the radio", stop_go: "Stop the radio and go back to trial mode",
    st_running: "running…", st_done: "done", st_failed: "did not finish", busy: "Another step is still running.",
    footer: "Settings file:"
  },
  "zh-Hans": {
    c_os_win: "Windows（试验中）。在这里电台只靠网页版 Apple Music 工作：没有「音乐」App 里的播放和跳过次数，没有画出来的封面，不读日历，没有通知。还没有人在 Windows 上完整跑过一期。", login_hint_other: "这里没有 Safari，所以要你自己把登录信息粘贴进来。", paste_title: "改为自己粘贴令牌", paste_hint: "在浏览器里打开 music.apple.com 并登录。打开开发者工具（F12），进 Application（Chrome、Edge）或 Storage（Firefox），再点 Cookies，选 https://music.apple.com，把 media-user-token 的值复制过来。它只留在这台电脑上，存在系统的凭据管理里。", paste_go: "保存登录", paste_bad: "这看起来不像 media-user-token，没有保存。",
    th_commute: "早上", th_lunch: "中午", th_night: "晚上", th_special: "特别的日子",
    title: "设置你的电台",
    lead: "一共六步。到最后一步之前，不会往你的 Apple Music 账号里写任何东西。",
    check_title: "这台电脑",
    check_hint: "电台运行需要的东西。",
    c_os_ok: "macOS", c_os_warn: "不是 macOS。电台只在 macOS 上测试过；播放次数、封面和每天定时运行在这里用不了。",
    c_python_ok: "Python", c_python_bad: "需要 Python 3.11 或更新的版本。现在是",
    c_claude_ok: "找到了 Claude Code", c_claude_info: "没有找到 Claude Code",
    c_codex_ok: "找到了 Codex CLI", c_codex_info: "没有找到 Codex CLI",
    c_dj_bad: "DJ 需要 Claude Code 或 Codex CLI，装好并登录。装上其中一个，再刷新这个页面。",
    settings_title: "你的设置",
    settings_hint: "这些以后都能在设置文件里改。",
    f_language: "DJ 用什么语言写", f_backend: "DJ 由谁来跑",
    opt_codex: "Codex CLI（试验中）",
    f_place: "城市（查天气用）", find: "查找",
    place_none: "没有找到这个名字的地方。",
    place_now: "天气地点：", time_of: "开始时间", special_note: "只在特别的日子播",
    save: "保存设置", saved: "已保存。", not_saved: "没能保存：",
    status_saved: "已保存", status_new: "还没保存",
    login_title: "登录 Apple Music",
    login_hint: "先在 Safari 里打开 music.apple.com 并登录，然后按下面的按钮。电台会读取这次登录，存在你的钥匙串里。",
    login_go: "读取我的登录",
    import_title: "导入听歌记录",
    import_hint: "从「音乐」App 读播放次数，从 Apple Music 读历史记录。macOS 会问是否允许控制「音乐」，请点允许。需要几分钟。",
    import_go: "导入",
    trial_title: "试做一期",
    trial_hint: "DJ 做一期，只存在这台电脑上，账号里什么都不会变。会用掉一点 Claude 或 Codex 的额度，大约一到三分钟。",
    trial_go: "做一期",
    live_title: "正式开播",
    live_hint: "从这以后，电台会按时间自己运行。",
    live_confirm: "我明白：电台会改写它自己在我账号里的歌单，把歌加进我的资料库，并清理它加进来而我一直没听的歌。",
    live_go: "开播", stop_go: "停播，回到试运行模式",
    st_running: "进行中…", st_done: "完成", st_failed: "没有完成", busy: "还有一步正在进行。",
    footer: "设置文件："
  },
  "zh-Hant": {
    c_os_win: "Windows（試驗中）。在這裡電台只靠網頁版 Apple Music 運作：沒有「音樂」App 裡的播放和跳過次數，沒有畫出來的封面，不讀行事曆，沒有通知。還沒有人在 Windows 上完整跑過一期。", login_hint_other: "這裡沒有 Safari，所以要你自己把登入資訊貼進來。", paste_title: "改為自己貼上權杖", paste_hint: "在瀏覽器裡打開 music.apple.com 並登入。打開開發者工具（F12），進 Application（Chrome、Edge）或 Storage（Firefox），再點 Cookies，選 https://music.apple.com，把 media-user-token 的值複製過來。它只留在這台電腦上，存在系統的認證管理裡。", paste_go: "儲存登入", paste_bad: "這看起來不像 media-user-token，沒有儲存。",
    th_commute: "早上", th_lunch: "中午", th_night: "晚上", th_special: "特別的日子",
    title: "設定你的電台",
    lead: "一共六步。到最後一步之前，不會往你的 Apple Music 帳號裡寫任何東西。",
    check_title: "這台電腦",
    check_hint: "電台執行需要的東西。",
    c_os_ok: "macOS", c_os_warn: "不是 macOS。電台只在 macOS 上測試過；播放次數、封面和每天定時執行在這裡用不了。",
    c_python_ok: "Python", c_python_bad: "需要 Python 3.11 或更新的版本。現在是",
    c_claude_ok: "找到了 Claude Code", c_claude_info: "沒有找到 Claude Code",
    c_codex_ok: "找到了 Codex CLI", c_codex_info: "沒有找到 Codex CLI",
    c_dj_bad: "DJ 需要 Claude Code 或 Codex CLI，裝好並登入。裝上其中一個，再重新整理這個頁面。",
    settings_title: "你的設定",
    settings_hint: "這些以後都能在設定檔裡改。",
    f_language: "DJ 用什麼語言寫", f_backend: "DJ 由誰來跑",
    opt_codex: "Codex CLI（試驗中）",
    f_place: "城市（查天氣用）", find: "尋找",
    place_none: "沒有找到這個名字的地方。",
    place_now: "天氣地點：", time_of: "開始時間", special_note: "只在特別的日子播",
    save: "儲存設定", saved: "已儲存。", not_saved: "沒能儲存：",
    status_saved: "已儲存", status_new: "還沒儲存",
    login_title: "登入 Apple Music",
    login_hint: "先在 Safari 裡打開 music.apple.com 並登入，然後按下面的按鈕。電台會讀取這次登入，存在你的鑰匙圈裡。",
    login_go: "讀取我的登入",
    import_title: "匯入聽歌記錄",
    import_hint: "從「音樂」App 讀播放次數，從 Apple Music 讀歷史記錄。macOS 會問是否允許控制「音樂」，請按允許。需要幾分鐘。",
    import_go: "匯入",
    trial_title: "試做一期",
    trial_hint: "DJ 做一期，只存在這台電腦上，帳號裡什麼都不會變。會用掉一點 Claude 或 Codex 的額度，大約一到三分鐘。",
    trial_go: "做一期",
    live_title: "正式開播",
    live_hint: "從這以後，電台會按時間自己執行。",
    live_confirm: "我明白：電台會改寫它自己在我帳號裡的播放列表，把歌加進我的資料庫，並清理它加進來而我一直沒聽的歌。",
    live_go: "開播", stop_go: "停播，回到試運行模式",
    st_running: "進行中…", st_done: "完成", st_failed: "沒有完成", busy: "還有一步正在進行。",
    footer: "設定檔："
  },
  ja: {
    c_os_win: "Windows（試験中）。ここでは Web 版の Apple Music だけで動きます。「ミュージック」App の再生回数とスキップ回数、描いたカバー、カレンダー、通知はありません。Windows で 1 回分を最後まで作った人はまだいません。", login_hint_other: "ここには Safari がないので、ログイン情報を自分で貼り付けます。", paste_title: "トークンを自分で貼り付ける", paste_hint: "ブラウザで music.apple.com にログインします。開発者ツール（F12）を開き、Application（Chrome、Edge）か Storage（Firefox）→ Cookies → https://music.apple.com と進んで、media-user-token の値をコピーしてください。このコンピュータの資格情報の保管場所にだけ残ります。", paste_go: "ログインを保存", paste_bad: "media-user-token には見えません。保存していません。",
    th_commute: "朝", th_lunch: "昼", th_night: "夜", th_special: "特別な日",
    title: "ラジオをセットアップ",
    lead: "全部で 6 ステップ。最後のステップまで、Apple Music のアカウントには何も書き込みません。",
    check_title: "このコンピュータ",
    check_hint: "ラジオを動かすのに必要なもの。",
    c_os_ok: "macOS", c_os_warn: "macOS ではありません。動作を確かめたのは macOS だけで、再生回数・カバー・毎日の定時実行はここでは使えません。",
    c_python_ok: "Python", c_python_bad: "Python 3.11 以上が必要です。今は",
    c_claude_ok: "Claude Code が見つかりました", c_claude_info: "Claude Code は見つかりません",
    c_codex_ok: "Codex CLI が見つかりました", c_codex_info: "Codex CLI は見つかりません",
    c_dj_bad: "DJ には Claude Code か Codex CLI が必要です。どちらかを入れてログインしてから、このページを読み込み直してください。",
    settings_title: "設定",
    settings_hint: "あとから設定ファイルでいつでも変えられます。",
    f_language: "DJ が書く言語", f_backend: "DJ を動かすもの",
    opt_codex: "Codex CLI（試験中）",
    f_place: "都市（天気用）", find: "探す",
    place_none: "その名前の場所は見つかりませんでした。",
    place_now: "天気の地点：", time_of: "開始時刻", special_note: "特別な日だけ",
    save: "設定を保存", saved: "保存しました。", not_saved: "保存できませんでした：",
    status_saved: "保存済み", status_new: "未保存",
    login_title: "Apple Music にログイン",
    login_hint: "先に Safari で music.apple.com にログインしてください。そのあとボタンを押すと、ラジオがそのログインを読み取ってキーチェーンに保存します。",
    login_go: "ログインを読み取る",
    import_title: "再生履歴を取り込む",
    import_hint: "「ミュージック」App から再生回数を、Apple Music から履歴を読みます。macOS が「ミュージック」の操作を許可するか聞いてくるので、許可してください。数分かかります。",
    import_go: "取り込む",
    trial_title: "試しに 1 回作る",
    trial_hint: "DJ が 1 回分を作って、このコンピュータにだけ保存します。アカウントは何も変わりません。Claude か Codex の利用枠を少し使い、1〜3 分かかります。",
    trial_go: "作ってみる",
    live_title: "本番にする",
    live_hint: "ここから先は、ラジオが時間どおりに自分で動きます。",
    live_confirm: "わかりました：ラジオは自分用のプレイリストを書き換え、曲をライブラリに追加し、追加したまま聴かなかった曲を片付けます。",
    live_go: "ラジオを始める", stop_go: "ラジオを止めて試運転モードに戻す",
    st_running: "実行中…", st_done: "完了", st_failed: "完了できませんでした", busy: "ほかのステップがまだ実行中です。",
    footer: "設定ファイル："
  },
  ko: {
    c_os_win: "Windows(시험 중). 여기서는 웹 버전 Apple Music만으로 동작합니다. 음악 앱의 재생·건너뛰기 횟수, 그려 주는 커버, 캘린더, 알림은 없습니다. Windows에서 한 회를 끝까지 만들어 본 사람은 아직 없습니다.", login_hint_other: "여기에는 Safari가 없어서 로그인 정보를 직접 붙여 넣어야 합니다.", paste_title: "토큰을 직접 붙여 넣기", paste_hint: "브라우저에서 music.apple.com에 로그인하세요. 개발자 도구(F12)를 열고 Application(Chrome, Edge) 또는 Storage(Firefox) → Cookies → https://music.apple.com 으로 가서 media-user-token 값을 복사하세요. 이 컴퓨터의 자격 증명 저장소에만 보관됩니다.", paste_go: "로그인 저장", paste_bad: "media-user-token처럼 보이지 않습니다. 저장하지 않았습니다.",
    th_commute: "아침", th_lunch: "점심", th_night: "밤", th_special: "특별한 날",
    title: "라디오 설정하기",
    lead: "모두 여섯 단계입니다. 마지막 단계 전까지는 Apple Music 계정에 아무것도 쓰지 않습니다.",
    check_title: "이 컴퓨터",
    check_hint: "라디오를 돌리는 데 필요한 것들.",
    c_os_ok: "macOS", c_os_warn: "macOS가 아닙니다. 라디오는 macOS에서만 확인했고, 재생 횟수·커버·매일 정시 실행은 여기서 동작하지 않습니다.",
    c_python_ok: "Python", c_python_bad: "Python 3.11 이상이 필요합니다. 지금은",
    c_claude_ok: "Claude Code를 찾았습니다", c_claude_info: "Claude Code를 찾지 못했습니다",
    c_codex_ok: "Codex CLI를 찾았습니다", c_codex_info: "Codex CLI를 찾지 못했습니다",
    c_dj_bad: "DJ에는 Claude Code나 Codex CLI가 필요합니다. 둘 중 하나를 설치하고 로그인한 뒤 이 페이지를 새로 고치세요.",
    settings_title: "설정",
    settings_hint: "나중에 설정 파일에서 언제든 바꿀 수 있습니다.",
    f_language: "DJ가 쓰는 언어", f_backend: "DJ를 돌리는 도구",
    opt_codex: "Codex CLI (시험 중)",
    f_place: "도시 (날씨용)", find: "찾기",
    place_none: "그 이름의 장소를 찾지 못했습니다.",
    place_now: "날씨 지점:", time_of: "시작 시각", special_note: "특별한 날에만",
    save: "설정 저장", saved: "저장했습니다.", not_saved: "저장하지 못했습니다:",
    status_saved: "저장됨", status_new: "아직 저장 안 됨",
    login_title: "Apple Music 로그인",
    login_hint: "먼저 Safari에서 music.apple.com에 로그인하세요. 그다음 버튼을 누르면 라디오가 그 로그인을 읽어 키체인에 보관합니다.",
    login_go: "로그인 읽어 오기",
    import_title: "재생 기록 가져오기",
    import_hint: "음악 앱에서 재생 횟수를, Apple Music에서 기록을 읽습니다. macOS가 음악 앱 제어를 허용할지 물으면 허용하세요. 몇 분 걸립니다.",
    import_go: "가져오기",
    trial_title: "시험 삼아 한 회 만들기",
    trial_hint: "DJ가 한 회를 만들어 이 컴퓨터에만 저장합니다. 계정은 아무것도 바뀌지 않습니다. Claude나 Codex 사용량을 조금 쓰고, 1~3분 걸립니다.",
    trial_go: "만들어 보기",
    live_title: "정식으로 시작",
    live_hint: "이제부터 라디오가 정해진 시간에 알아서 돌아갑니다.",
    live_confirm: "이해했습니다: 라디오는 자기 플레이리스트를 고쳐 쓰고, 곡을 보관함에 추가하고, 추가해 놓고 듣지 않은 곡을 정리합니다.",
    live_go: "라디오 시작", stop_go: "라디오를 멈추고 시험 모드로 돌아가기",
    st_running: "실행 중…", st_done: "완료", st_failed: "끝내지 못했습니다", busy: "다른 단계가 아직 실행 중입니다.",
    footer: "설정 파일:"
  }
};

// Show names offered when the DJ's language changes; a name you typed yourself is kept.
const NAMES = {
  commute: { "zh-Hans": "通勤电台", "zh-Hant": "通勤電台", ja: "朝の通勤ラジオ", en: "Morning Commute Radio", ko: "출근길 라디오" },
  lunch: { "zh-Hans": "午休电台", "zh-Hant": "午休電台", ja: "昼休みラジオ", en: "Lunch Break Radio", ko: "점심 라디오" },
  night: { "zh-Hans": "深夜电台", "zh-Hant": "深夜電台", ja: "深夜ラジオ", en: "Late Night Radio", ko: "심야 라디오" },
  special: { "zh-Hans": "特别放送", "zh-Hant": "特別放送", ja: "特別番組", en: "Special Edition", ko: "특별 방송" }
};

function offerNames(language) {
  document.querySelectorAll("#themes .row").forEach((row) => {
    const names = NAMES[row.dataset.key];
    const box = row.querySelector("input[type=text]");
    if (names && names[language] && Object.values(names).includes(box.value.trim())) {
      box.value = names[language];
    }
  });
}

const token = new URLSearchParams(location.search).get("t") || "";
const $ = (id) => document.getElementById(id);
let lang = "en", formFilled = false, place = null, lastState = null;

function pickLanguage() {
  const kept = localStorage.getItem("radio-setup-lang");
  if (kept && T[kept]) return kept;
  const b = (navigator.language || "en").toLowerCase();
  if (b.startsWith("ja")) return "ja";
  if (b.startsWith("ko")) return "ko";
  if (b.startsWith("zh")) return /tw|hk|mo|hant/.test(b) ? "zh-Hant" : "zh-Hans";
  return "en";
}
const t = (key) => (T[lang] && T[lang][key]) || T.en[key] || key;

function applyLanguage() {
  document.documentElement.lang = lang;
  document.title = t("title");
  document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = t(el.dataset.t); });
  $("ui-lang").value = lang;
  document.querySelectorAll("#themes label[data-key]").forEach((label) => {
    if (T.en["th_" + label.dataset.key]) label.textContent = t("th_" + label.dataset.key);
  });
  if (lastState) render(lastState);
}

async function api(path, body) {
  const options = { headers: { "X-Setup-Token": token } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const reply = await fetch(path, options);
  return reply.json();
}

function renderChecks(checks) {
  const list = $("checks");
  list.replaceChildren();
  for (const c of checks) {
    if (c.id === "dj" && c.ok) continue;
    const key = "c_" + c.id + "_" + c.level;
    if (!T.en[key]) continue;
    const li = document.createElement("li");
    const dot = document.createElement("span");
    dot.className = "dot " + c.level;
    const text = document.createElement("span");
    text.textContent = t(key) + (c.id === "python" && c.detail ? " " + c.detail : "");
    li.append(dot, text);
    list.append(li);
  }
}

function fillForm(s) {
  const known = [...$("f-language").options].some((o) => o.value === s.language);
  if (!known) $("f-language").add(new Option(s.language, s.language));
  $("f-language").value = s.exists ? s.language : lang;
  $("f-backend").value = s.dj_backend;
  $("f-place").value = s.weather.name || "";
  place = null;
  $("place-chosen").textContent = "";
  const box = $("themes");
  box.replaceChildren();
  for (const th of s.themes) {
    const row = document.createElement("div");
    row.className = "row";
    row.dataset.key = th.key;
    const name = document.createElement("input");
    name.type = "text"; name.value = th.program; name.maxLength = 40;
    name.style.flex = "1 1 160px"; name.setAttribute("aria-label", th.key);
    const label = document.createElement("label");
    label.dataset.key = th.key;
    label.textContent = T.en["th_" + th.key] ? t("th_" + th.key) : th.key;
    const field = document.createElement("div");
    field.className = "field";
    const time = document.createElement("input");
    time.type = "time"; time.value = th.refresh;
    time.setAttribute("aria-label", t("time_of") + " " + th.key);
    field.append(name, time);
    if (th.occasions_only) {
      const note = document.createElement("span");
      note.className = "note"; note.style.margin = "0"; note.dataset.t = "special_note";
      note.textContent = t("special_note");
      field.append(note);
    }
    row.append(label, field);
    box.append(row);
  }
  if (!s.exists) offerNames($("f-language").value);
}

function readForm() {
  const form = {
    language: $("f-language").value,
    dj_backend: $("f-backend").value,
    weather: { name: $("f-place").value.trim() },
    themes: [...document.querySelectorAll("#themes .row")].map((row) => ({
      key: row.dataset.key,
      program: row.querySelector("input[type=text]").value,
      refresh: row.querySelector("input[type=time]").value
    }))
  };
  if (place) {
    form.weather = { enabled: true, name: place.name, latitude: place.latitude,
                     longitude: place.longitude };
  }
  return form;
}

function render(state) {
  lastState = state;
  renderChecks(state.checks);
  $("config-path").textContent = state.config_path;
  if (!formFilled) { fillForm(state.settings); formFilled = true; }
  $("settings-status").textContent = t(state.settings.exists ? "status_saved" : "status_new");
  $("s-settings").dataset.state = state.settings.exists ? "done" : "";
  const codex = state.checks.find((c) => c.id === "codex");
  const claude = state.checks.find((c) => c.id === "claude");
  $("f-backend").querySelector("[value=codex]").disabled = !(codex && codex.ok);
  $("f-backend").querySelector("[value=claude]").disabled = !(claude && claude.ok) && codex && codex.ok;
  document.querySelectorAll("section[data-step]").forEach((section) => {
    const step = state.steps[section.dataset.step];
    section.dataset.state = step ? step.state : "";
    section.querySelector(".status").textContent = step ? t("st_" + step.state) : "";
    const pre = section.querySelector("pre");
    const text = step ? step.log.join("\n") : "";
    if (pre.textContent !== text) { pre.textContent = text; pre.scrollTop = pre.scrollHeight; }
  });
  const stop = state.steps.stop;
  const stopText = stop ? stop.log.join("\n") : "";
  if ($("stop-log").textContent !== stopText) $("stop-log").textContent = stopText;
  const mac = state.platform === "mac";
  $("b-login").hidden = !mac;
  $("login-hint").textContent = t(mac ? "login_hint" : "login_hint_other");
  if (!mac && !$("paste").dataset.opened) { $("paste").open = true; $("paste").dataset.opened = "1"; }
  document.querySelectorAll("[data-run]").forEach((button) => {
    const blocked = !!state.running || (button.id === "b-live" && !$("live-ok").checked);
    button.disabled = blocked;
  });
}

async function refresh() {
  try { render(await api("/api/state")); } catch (e) { /* the server was stopped */ }
}

$("ui-lang").addEventListener("change", (e) => {
  lang = e.target.value;
  localStorage.setItem("radio-setup-lang", lang);
  applyLanguage();
});

$("f-language").addEventListener("change", (e) => offerNames(e.target.value));

$("live-ok").addEventListener("change", () => { if (lastState) render(lastState); });

$("b-find").addEventListener("click", async () => {
  const q = $("f-place").value.trim();
  const list = $("places");
  list.replaceChildren();
  if (q.length < 2) return;
  const found = await api("/api/geocode?q=" + encodeURIComponent(q) + "&lang=" + encodeURIComponent(lang));
  if (!found.places || !found.places.length) {
    $("place-chosen").textContent = t("place_none");
    return;
  }
  $("place-chosen").textContent = "";
  for (const p of found.places) {
    const li = document.createElement("li");
    const b = document.createElement("button");
    b.className = "plain";
    b.textContent = p.name + (p.region ? " · " + p.region : "");
    b.addEventListener("click", () => {
      place = p;
      $("f-place").value = p.name;
      list.replaceChildren();
      $("place-chosen").textContent = t("place_now") + " " + p.name + (p.region ? " · " + p.region : "");
    });
    li.append(b);
    list.append(li);
  }
});

$("b-token").addEventListener("click", async () => {
  const msg = $("token-msg");
  msg.className = "msg"; msg.textContent = "";
  const out = await api("/api/token", { token: $("f-token").value });
  $("f-token").value = "";
  if (out.ok) { msg.className = "msg ok"; msg.textContent = t("saved"); }
  else { msg.className = "msg bad"; msg.textContent = t("paste_bad"); }
  refresh();
});

$("f-place").addEventListener("keydown", (e) => { if (e.key === "Enter") $("b-find").click(); });

$("b-save").addEventListener("click", async () => {
  const msg = $("settings-msg");
  msg.className = "msg"; msg.textContent = "";
  const out = await api("/api/settings", readForm());
  if (out.ok) {
    msg.className = "msg ok"; msg.textContent = t("saved");
    fillForm(out.settings);
    $("f-language").value = out.settings.language;
  } else {
    msg.className = "msg bad"; msg.textContent = t("not_saved") + " " + (out.error || "");
  }
  refresh();
});

document.querySelectorAll("[data-run]").forEach((button) => {
  button.addEventListener("click", async () => {
    const step = button.dataset.run;
    const out = await api("/api/run", { step, confirm: step === "live" && $("live-ok").checked });
    if (!out.ok && out.error === "busy") alert(t("busy"));
    refresh();
  });
});

lang = pickLanguage();
applyLanguage();
refresh();
setInterval(refresh, 1200);
</script>
</body>
</html>
"""
