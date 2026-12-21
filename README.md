# 施設予約システム 空き通知（都立公園・港区 / Discord・LINE）

[都立公園スポーツレクリエーション予約システム](https://kouen.sports.metro.tokyo.lg.jp/web/) の空き状況を定期的にチェックして、**新しく空きが出たときだけ** Discord（または LINE）に通知します。
GitHub Actions で動くので、パソコンの電源が切れていても動きます。

## しくみ

1. **cron-job.org** が10分おきに GitHub Actions の「Run workflow」を押す（深夜は止めている）
2. GitHub Actions がブラウザ（Chromium）を起動し、`config.json` の公園を **3か所ずつ並列で** チェック
3. 「空き」マークの枠のうち、曜日・時間帯の条件に合うものを抽出
4. 前回までに通知していない枠があれば、**その公園のチェックが終わった時点ですぐ通知**
5. 今回の結果を `state.json` に保存（同じ空きを何度も通知しないため）

`config.json` の上の方にある公園ほど先にチェックされます（今は大井ふ頭Ａ・有明が優先）。

---

## 通知先の設定

GitHub の **Settings → Secrets and variables → Actions** に登録します。両方あれば両方に送ります。

| Secret 名 | 内容 |
|---|---|
| `DISCORD_WEBHOOK_URL` | Discord のウェブフックURL（**おすすめ・回数制限なし**） |
| `LINE_CHANNEL_ACCESS_TOKEN` | LINE のチャネルアクセストークン（無料プランは月200通まで） |
| `LINE_USER_ID` | （任意）LINE で自分だけに送りたいとき。なければ友だち全員に送る |

### Discord のウェブフックの作り方

1. Discord アプリでサーバーを作成（＋ → オリジナルの作成 → 自分と友達のため）
2. 通知を流すチャンネルの ⚙（チャンネルの編集）→ **連携サービス → ウェブフック → 新しいウェブフック**
3. **ウェブフックURLをコピー** して、Secrets の `DISCORD_WEBHOOK_URL` に登録
4. 家族にも届けたいときは、そのサーバーに招待するだけ
5. スマホで通知を受けるには、チャンネルの通知設定を「すべてのメッセージ」に

ウェブフックURLは、知っている人なら誰でも投稿できてしまうので、人に見せないでください。

### LINE（Messaging API）を使う場合

1. [LINE Developers](https://developers.line.biz/console/) で Messaging API チャネルを作成（LINE公式アカウントとつなぐ）
2. 「Messaging API設定」タブで **チャネルアクセストークン（長期）** を発行 → `LINE_CHANNEL_ACCESS_TOKEN`
3. 同じタブの QR コードで、自分のスマホから友だち追加

LINE をやめるときは、Secrets の `LINE_CHANNEL_ACCESS_TOKEN` を削除するだけです。

---

## 定期実行（cron-job.org）

GitHub 自体の定期実行は遅れたり動かなかったりするので、cron-job.org から起動しています。

- URL：`https://api.github.com/repos/<ユーザー名>/<リポジトリ名>/actions/workflows/check.yml/dispatches`
- Request method：POST
- Headers：
  - `Authorization`：`Bearer <GitHubのトークン>`（Fine-grained token、このリポジトリの Actions: Read and write）
  - `Accept`：`application/vnd.github+json`
  - `X-GitHub-Api-Version`：`2022-11-28`
- Request body：`{"ref":"main"}`
- スケジュール：`*/10 0,7-23 * * *`（10分おき、1:00〜6:59は止める）

⚠ GitHub のトークンには**有効期限**があります。切れると自動チェックが止まるので、期限前に作り直して cron-job.org の `Authorization` を差し替えてください。

---

## 監視条件の変更（`config.json`）

```json
{
  "start_date": "",
  "parallel": 3,
  "targets": [
    {
      "sport": "テニス（ハード）",
      "park": "大井ふ頭海浜公園Ａ",
      "facility": "",
      "weeks": 5,
      "rules": [
        { "days": ["平日"], "times": ["19時", "20時"] },
        { "days": ["土", "日", "祝"], "times": [] }
      ]
    }
  ]
}
```

上の例は「平日は19:00〜21:00に始まる枠、土日祝は終日」です。

| 項目 | 意味 |
|---|---|
| `site` | 予約システム。`tokyo`（都立公園・省略時）か `minato`（港区） |
| `start_date` | チェック開始日（`"2026-12-20"` 形式）。空なら今日から |
| `parallel` | 同時にチェックする数（初期値 3）。増やすと速くなるがサイトへの負担も増える |
| `sport` | 種目。サイトの「種目」欄の表示名（一部でもOK） |
| `park` | 公園。サイトの「公園」欄の表示名（一部でもOK。全角・半角は区別しません） |
| `facility` | 施設を絞りたいときだけ指定。空ならその公園の全施設 |
| `weeks` | 何週間先までチェックするか（受付期間外の週は空きが出ないので、多めでも問題ありません） |
| `rules` | 通知する曜日と時間帯の組み合わせ。どれか1つに当てはまれば通知 |
| `rules[].days` | `"平日"`、`"月"`〜`"日"`、`"祝"` を組み合わせ。空 `[]` なら全日 |
| `rules[].times` | 枠の**開始時刻**（例 `"19時"`）。空 `[]` なら終日 |

- 祝日はサイトのカレンダー表示（日祝の色）で判定します。祝日の平日は「平日」ではなく「祝」として扱います。
- 公園名を間違えると、Actions のログに「選べるのは: [...]」と候補一覧が出るので、そこからコピーしてください。
- 港区は `"site": "minato"`、種目は `"テニス"`、公園は館の名前（例：`芝浦中央公園運動場`）。コートＡ〜Ｄはまとめてチェックします。
- テニスは「テニス（ハード）」と「テニス（人工芝）」で選べる公園が違います（例：日比谷・芝・大島小松川・光が丘は人工芝）。

---

## ログの見方

Actions の実行 → **check** → **空きをチェック** を開くと、公園ごとの結果が出ます。

```
テニス（ハード） / 大井ふ頭海浜公園Ａ: 空き 0 枠
テニス（人工芝） / 光が丘公園: 空き 1 枠
新しい空きはありません。
```

- `[警告] … のチェックに失敗（1回目）` → 1回目が失敗しただけ。下に `空き ○ 枠` が出ていれば、やり直しで成功しています
- `… 週目以降は表示されなかったので終了します` → その公園は途中の週までしか見られなかった。たまになら問題なし
- 画面に手順一覧が出ないときは、歯車 → **Download log archive** でログを取り出せます

---

## 手元のパソコンで試す場合

```bash
pip install -r requirements.txt
python -m playwright install chromium

python check_vacancy.py --dry-run                 # 通知せず結果だけ表示
export DISCORD_WEBHOOK_URL=...                    # Windowsは set
python check_vacancy.py --test                    # 通知先にテスト送信
```

## 注意

- チェック間隔は短くしすぎないでください（サイトへの負担になります。10分程度を推奨）。
- 予約サイトの画面が変わると動かなくなることがあります。その場合は Actions のログにエラーが出ます。
- このツールは通知だけです。予約はご自身でサイトから行ってください（自動予約は規約違反やアカウント停止のおそれがあります）。
