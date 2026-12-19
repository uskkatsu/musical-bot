# ミュージカル・ニュース自動ダイジェストBot

毎朝8時（JST）に、日本の主要ミュージカルに関するニュースを自動収集し、注目記事を要約して X と Bluesky に投稿します。サーバー不要（GitHub Actions の無料枠で動作）、Python 標準ライブラリのみ。

## 動作

| 段階 | 内容 |
|---|---|
| 収集 | `config.toml` の各サイトのトップページから RSS/Atom を自動検出して取得。robots.txt で禁止されたサイトは取らない。同一サイトへは2秒間隔 |
| 抽出 | 直近30時間の記事から、作品名（watchlist）・カンパニー/劇場名・「ミュージカル」等で関連記事を判定。訃報など `exclude` 語を含む見出しは除外 |
| 重複除去 | URL正規化＋見出しの類似度（75%超）で、同じニュースの他媒体記事を1本に |
| 順位付け | 作品名一致+3、カンパニー+2、上演決定+3／キャスト・中止+2／開幕・チケット+1、新しさ最大+1 |
| 要約 | `ANTHROPIC_API_KEY` があれば Claude が各記事を38字以内に言い換え。なければ見出しを短縮 |
| 投稿 | X：URLなしのダイジェスト（280重み以内）。Bluesky：各行に記事リンク付き |
| 記録 | `state/seen.json`（既出記事、60日保持）、`archive/日付.json`（日次の採用記事と投稿文） |

## 費用（2026年12月時点）

| 項目 | 費用 | 備考 |
|---|---|---|
| GitHub Actions | 0円 | 公開リポジトリは無料、非公開でも月2,000分の無料枠内（1回1分未満） |
| X API | 約$0.47/月 | 従量課金。1投稿$0.015×31日。**URL付きは1投稿$0.20**（月$6.2）になるため既定はURLなし |
| Bluesky | 0円 | |
| Claude API（任意） | 月数十円程度 | Haiku で1日1回・数百トークン |

X の料金は変更されうるため、開始前に [X API 料金ページ](https://docs.x.com/x-api/getting-started/pricing) を確認してください。`monthly_cap` で月の投稿数に上限をかけています。

## セットアップ

1. GitHub で新規リポジトリを作り、このフォルダの中身を push
2. **X**：[Developer Console](https://console.x.com) でアプリ作成 → 権限を Read and Write → API Key/Secret と Access Token/Secret を発行 → クレジットを購入（支出上限を設定）
3. **Bluesky**：Bot用アカウントを作り、設定 → プライバシーとセキュリティ → アプリパスワード を発行（本パスワードは使わない）
4. リポジトリの Settings → Secrets and variables → Actions → **Secrets** に登録
   `X_API_KEY` `X_API_SECRET` `X_ACCESS_TOKEN` `X_ACCESS_TOKEN_SECRET` `BSKY_HANDLE`（例 `musicalnews.bsky.social`）`BSKY_APP_PASSWORD` `ANTHROPIC_API_KEY`（任意）
5. Actions タブ → daily-musical-digest → **Run workflow** で試運転。初期状態は `DRY_RUN=1`（投稿せずログに文面を表示）
6. ログで収集件数と文面を確認し、問題なければ **Variables** に `DRY_RUN` = `0` を追加 → 翌朝から自動投稿

片方だけ使う場合は `config.toml` の `[x] enabled` / `[bluesky] enabled` を `false` に。

## ローカルで試す

```bash
python3 bot.py --dry-run                 # 実サイトから収集して文面を表示（投稿しない）
python3 -m unittest discover tests       # オフラインテスト
python3 bot.py --dry-run --feed-file 手元のrss.xml
```

## 調整ポイント（config.toml）

- `watchlist` / `companies`：追う作品・カンパニーを追加削除。上演中・発表済みの作品に合わせて随時更新
- `allow_generic = false`：作品名かカンパニー名に一致した記事だけに絞る（2.5次元や小劇場ミュージカルを除外したい場合）
- `sources`：RSSを自動検出できないサイトはログに「RSSが見つからない」と出る。RSSのURLが分かれば `feeds = ["https://..."]` で直接指定
- `min_items`：ニュースが少ない日は投稿しない閾値

## 販売状況（向こう1週間のあり／わずか／なし）— `ticket_watch.py`

毎日、ニュースの後に実行して一覧ページ `docs/tickets/index.html` を更新し、`post_weekdays`（既定は月・木）に X / Bluesky へ要約を投稿します。

| 取得元 | 取得するページ | 細かさ |
|---|---|---|
| e+ | ミュージカル一覧（`/sf/play/musical`、1ページ50公演回） | 公演回ごと：受付中／予定枚数終了／受付前 |
| ローチケ | ミュージカル特集の作品 → 各受付の購入前ページに埋め込まれたJSON | 公演回ごと：発売中／予定枚数終了／受付終了 |
| ぴあ | ミュージカル特集の作品 → 「チケット情報」ページ | 公演回×席種：発売中／残りわずか／予定枚数終了 |
| 劇団四季 | 公式スケジュールのカレンダーデータ | 公演回ごと6段階（十分な余裕〜売り切れ） |
| 東宝ナビザーブ | 対象外（robots.txt で予約システム全体が取得禁止） | 東宝作品は上の3社で拾う |

- 同じ公演回に複数の取得元がある場合は「あり」側を採用。表示は各社取扱分の状況で、劇場全体の残席ではない（ページ・投稿に明記）
- 対象作品：ローチケ・ぴあのミュージカル特集に載る作品、劇団四季の常設公演、`watchlist` に一致する e+ の作品。追加は `config.toml` の `[tickets]` で
- 抽選受付・配信・貸切公演・四季の全国ツアーは対象外
- 1回の実行で各社に数十リクエスト（同一サイト2秒間隔）。所要3〜6分
- **一覧ページの公開**：リポジトリの Settings → Pages → Source を「Deploy from a branch」、Branch を `main` / `/docs` に設定 → `https://ユーザー名.github.io/リポジトリ名/tickets/` で公開。このURLを `page_url` に入れると Bluesky 投稿にリンクが付く。X はURLなし（料金対策）なので、プロフィール欄にこのURLを載せる
- 各社のページ構造は 2026-12-20 時点の確認に基づく。サイト改修で取れなくなった取得元はログに「0公演回」や「取得失敗」と出る（他社分と毎朝のニュースは止まらない）

## 運用上の注意

- 投稿するのは見出しの言い換えと記事リンクだけ。記事本文は転載しない（著作権）。Claude には「概要にない情報・推測を書かない」と指示済みだが、誤要約の可能性はゼロではない
- X のルール上、自動投稿アカウントはプロフィールで Bot であることと運営者を明示する（プロフィール設定の「自動化」ラベル）
- RSS を出していない公式サイト（HTMLのみ）は取得対象外。HTML解析はサイト改修で壊れやすく、利用規約上の問題も出やすいため実装していない
