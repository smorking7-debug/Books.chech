# 都立公園 予約システム 空き通知（LINE）

[都立公園スポーツレクリエーション予約システム](https://kouen.sports.metro.tokyo.lg.jp/web/) の空き状況を定期的にチェックして、**新しく空きが出たときだけ** LINE に通知します。
GitHub Actions で動くので、パソコンの電源が切れていても動きます。

## しくみ

1. 15分ごとに GitHub Actions がブラウザ（Chromium）を起動
2. 予約サイトで「種目・公園・日付」を指定して検索し、指定した週数ぶん空き状況表を読む
3. 「空き」マークの枠のうち、曜日・時間帯の条件に合うものを抽出
4. 前回のチェックでは空いていなかった枠があれば LINE に送信
5. 今回の結果を `state.json` に保存（同じ空きを何度も通知しないため）

---

## セットアップ

### 1. LINE の準備（Messaging API）

※ 旧「LINE Notify」は 2025年3月に終了したため、Messaging API を使います。

1. [LINE Developers](https://developers.line.biz/console/) に LINE アカウントでログイン
2. プロバイダーを作成 → 「Messaging API」チャネルを作成（案内に従って LINE公式アカウントを作成）
3. チャネルの **「Messaging API設定」** タブ
   - 一番下の **チャネルアクセストークン（長期）** を「発行」してコピー → `LINE_CHANNEL_ACCESS_TOKEN`
   - 同じタブの QR コードを LINE で読み取り、**自分のスマホで友だち追加**
4. （任意）**「チャネル基本設定」** タブの一番下に **あなたのユーザーID**（`U` で始まる文字列）があれば `LINE_USER_ID` に登録
   - メールアドレス（ビジネスID）でログインしていると表示されません。その場合は登録不要です。
   - `LINE_USER_ID` が無いときは、公式アカウントの**友だち全員に一斉送信**します（友だちが自分だけなら同じことです）。

無料プランでは月200通まで送れます。

### 2. GitHub の準備

1. GitHub で新しいリポジトリを作成し、このフォルダの中身を全部アップロード
   （`.github/workflows/check.yml` も忘れずに）
2. リポジトリの **Settings → Secrets and variables → Actions → New repository secret** で登録
   - `LINE_CHANNEL_ACCESS_TOKEN`（必須）
   - `LINE_USER_ID`（ユーザーIDがわかる場合だけ）
3. **Actions** タブを開き、「空き状況チェック」→ **Run workflow** で一度手動実行して動作確認

> 💡 **公開（Public）リポジトリがおすすめ**です。非公開リポジトリだと GitHub Actions の無料枠（月2,000分）を15分間隔では超えてしまいます。トークンは Secrets に入れるので公開しても見えません（`config.json` の監視条件は見えます）。非公開にしたい場合は `check.yml` の cron を `"*/30 * * * *"`（30分ごと）くらいにしてください。

---

## 監視条件の変更（`config.json`）

```json
{
  "start_date": "",
  "targets": [
    {
      "sport": "テニス（ハード）",
      "park": "有明テニスＡ屋外ハードコート",
      "facility": "",
      "weeks": 4,
      "weekdays": ["土", "日"],
      "times": []
    }
  ]
}
```

| 項目 | 意味 |
|---|---|
| `start_date` | チェック開始日（`"2026-12-20"` 形式）。空なら今日から |
| `sport` | 種目。サイトの「種目」欄の表示名（一部でもOK） |
| `park` | 公園。サイトの「公園」欄の表示名（一部でもOK。全角・半角は区別しません） |
| `facility` | 施設を絞りたいときだけ指定。空ならその公園の全施設 |
| `weeks` | 何週間先までチェックするか |
| `weekdays` | 曜日で絞る（例 `["土","日"]`）。空 `[]` なら全曜日 |
| `times` | 開始時刻で絞る（例 `["9時","11時"]`）。空 `[]` なら全時間帯 |

`targets` に複数書けば、複数の公園・種目を同時に監視できます。

### 種目の例
野球 / 野球（小） / テニス（ハード） / テニス（人工芝） / サッカー / サッカー（小） / ラグビー / ホッケー / 和弓 / 洋弓 / 競技場 など

公園名を間違えると、Actions のログに「選べるのは: [...]」と候補一覧が出るので、そこからコピーしてください。

---

## 手元のパソコンで試す場合

```bash
pip install -r requirements.txt
python -m playwright install chromium

python check_vacancy.py --dry-run     # LINEに送らず結果だけ表示
export LINE_CHANNEL_ACCESS_TOKEN=...  # Windowsは set
export LINE_USER_ID=...
python check_vacancy.py --test-line   # LINEにテスト送信
```

## 注意

- チェック間隔は短くしすぎないでください（サイトへの負担になります。15分程度を推奨）。
- 予約サイトの画面が変わると動かなくなることがあります。その場合は Actions のログにエラーが出ます。
- GitHub の定期実行は、リポジトリに60日間動きがないと自動停止されることがあります。止まっていたら Actions タブから再度有効にしてください。
- このツールは通知だけです。予約はご自身でサイトから行ってください。
