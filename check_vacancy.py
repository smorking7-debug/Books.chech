"""施設予約システム（都立公園・港区）の空きをチェックして通知する。

使い方:
  python check_vacancy.py            # チェックして、新しい空きがあれば通知（Discord / LINE）
  python check_vacancy.py --dry-run  # 通知せず、結果を画面に表示するだけ
  python check_vacancy.py --test     # 通知先にテストメッセージを1通送る

通知先は環境変数で決まります（両方あれば両方に送ります）:
  DISCORD_WEBHOOK_URL        Discord のウェブフックURL
  LINE_CHANNEL_ACCESS_TOKEN  LINE のチャネルアクセストークン
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import unicodedata
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout

BASE_URL = "https://kouen.sports.metro.tokyo.lg.jp/web/"
# 予約システムごとの違い（config.json の各公園に "site" で指定。省略時は tokyo）
SITES = {
    "tokyo": {  # 都立公園スポーツレクリエーション予約システム
        "url": "https://kouen.sports.metro.tokyo.lg.jp/web/",
        "purpose": "#purpose-home", "park": "#bname-home", "date": "#daystart-home",
    },
    "minato": {  # 港区施設予約システム
        "url": "https://web101.rsv.ws-scs.jp/web/",
        "purpose": "#purpose", "park": "#bname", "date": "#daystart",
    },
}
JST = ZoneInfo("Asia/Tokyo")
WEEKDAYS = "月火水木金土日"
HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
STATE_PATH = HERE / "state.json"


def norm(s: str) -> str:
    """全角数字・全角英字などを半角にそろえて比較しやすくする。"""
    return unicodedata.normalize("NFKC", s or "").replace(" ", "").replace("　", "")


# ---------------------------------------------------------------- LINE
def send_line(text: str) -> None:
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    user_id = os.environ.get("LINE_USER_ID", "").strip()
    if not token:
        raise RuntimeError("環境変数 LINE_CHANNEL_ACCESS_TOKEN を設定してください。")
    # LINE のテキストメッセージは 1 通 5000 文字まで
    if len(text) > 4900:
        text = text[:4900] + "\n…（以下省略）"
    messages = [{"type": "text", "text": text}]
    if user_id:
        # ユーザーIDがあればその人だけに送る
        url, body = "https://api.line.me/v2/bot/message/push", {"to": user_id, "messages": messages}
    else:
        # ユーザーIDがなければ、公式アカウントの友だち全員に一斉送信
        url, body = "https://api.line.me/v2/bot/message/broadcast", {"messages": messages}
    r = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=body,
        timeout=20,
    )
    if r.status_code != 200:
        raise RuntimeError(f"LINE送信に失敗しました: {r.status_code} {r.text}")


def send_discord(text: str) -> None:
    url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    # Discord のメッセージは 1 通 2000 文字まで
    if len(text) > 1900:
        text = text[:1900] + "\n…（以下省略）"
    r = requests.post(url, json={"content": text}, timeout=20)
    if r.status_code not in (200, 204):
        raise RuntimeError(f"Discord送信に失敗しました: {r.status_code} {r.text}")


def send_notification(text: str) -> None:
    """設定されている通知先（Discord / LINE）すべてに送る。"""
    sent = False
    errors = []
    if os.environ.get("DISCORD_WEBHOOK_URL", "").strip():
        try:
            send_discord(text)
            sent = True
        except Exception as e:
            errors.append(str(e))
    if os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip():
        try:
            send_line(text)
            sent = True
        except Exception as e:
            errors.append(str(e))
    if not sent:
        raise RuntimeError(" / ".join(errors) or "通知先が設定されていません（DISCORD_WEBHOOK_URL か LINE_CHANNEL_ACCESS_TOKEN）。")
    for e in errors:  # 片方だけ失敗した場合は警告だけ出す
        print(f"[警告] {e}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- scraping
def select_by_text(page, selector: str, wanted: str) -> str:
    """<select> の中から、表示名に wanted を含む選択肢を選ぶ。"""
    options = page.eval_on_selector_all(
        f"{selector} option", "os => os.map(o => [o.value, o.text])"
    )
    # 完全一致を優先（「テニス」で「ソフトテニス」を選ばないように）、なければ部分一致
    for match in (lambda l: norm(wanted) == norm(l), lambda l: norm(wanted) in norm(l)):
        for value, label in options:
            if value != "0" and match(label):
                page.select_option(selector, value)
                return label
    choices = [label for value, label in options if value != "0"]
    raise RuntimeError(f"「{wanted}」が見つかりません。選べるのは: {choices}")


READ_WEEK_JS = """
() => {
  // 列見出しの class（saturday / holiday）から土曜・日祝を判定する
  const heads = [...document.querySelectorAll('#week-info thead th')].slice(1).map(th => th.className);
  return [...document.querySelectorAll('#week-info tbody tr')].flatMap(tr => {
    const th = tr.querySelector('th');
    const time = th ? th.innerText.trim() : '';
    return [...tr.querySelectorAll('td[id]')].map((td, i) => {
      const img = td.querySelector('img.calendar-status');
      const span = td.querySelector('.calendar-availability span');
      return {
        id: td.id,
        time: time,
        dayClass: heads[i] || '',
        alt: img ? (img.getAttribute('alt') || '') : '',
        src: img ? (img.getAttribute('src') || '') : '',
        count: span ? span.innerText.trim() : '',
      };
    });
  });
}
"""


def first_cell_id(page) -> str:
    return page.evaluate(
        "() => { const t = document.querySelector('#week-info td[id]'); return t ? t.id : ''; }"
    )


def wait_week_loaded(page, previous_first_id: str = "", timeout: int = 20000) -> None:
    page.wait_for_function(
        """prev => {
            const t = document.querySelector('#week-info td[id]');
            return t && t.id !== prev && t.querySelector('img.calendar-status');
        }""",
        arg=previous_first_id,
        timeout=timeout,
    )
    time.sleep(0.5)  # 描画が終わるのを少し待つ


def open_search(page, target: dict, start_date: str) -> None:
    """ホーム画面から種目・公園・日付を指定して空き状況画面を開く。"""
    site = SITES[target.get("site", "tokyo")]
    page.goto(site["url"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_selector(site["purpose"])
    select_by_text(page, site["purpose"], target["sport"])
    # 種目を選ぶと公園の一覧が読み込まれる（サイトによっては最初から全部ある）
    want = norm(target["park"])
    try:
        page.wait_for_function(
            """([sel, want]) => [...document.querySelectorAll(sel + ' option')].some(o =>
                o.text.normalize('NFKC').replace(/\\s/g, '').includes(want))""",
            arg=[site["park"], want],
            timeout=20000,
        )
    except PwTimeout:
        pass  # 見つからなければ次の select_by_text が候補一覧つきでエラーを出す
    select_by_text(page, site["park"], target["park"])
    # 日付欄は「詳細表示」の中に隠れていることがあるので、画面操作ではなく直接値を入れる
    page.evaluate(
        """([sel, v]) => {
            const d = document.querySelector(sel);
            d.value = v;
            d.dispatchEvent(new Event('input', {bubbles: true}));
            d.dispatchEvent(new Event('change', {bubbles: true}));
        }""",
        [site["date"], start_date],
    )
    try:
        page.evaluate("() => { setTimeout(() => document.getElementById('btn-go').click(), 0); }")
    except Exception:
        pass  # 押した直後に画面が切り替わって出るエラーは無視してよい
    page.wait_for_url("**/rsvWOpeInstSrchVacantAction.do*", timeout=30000)
    # 検索直後は表が出ないことが多いので、すぐに施設を選び直して読み込ませる
    page.wait_for_function("() => typeof selectInst === 'function'", timeout=20000)
    page.evaluate("() => selectInst(2)")
    try:
        wait_week_loaded(page, timeout=15000)
    except PwTimeout:
        page.evaluate("() => selectInst(2)")
        wait_week_loaded(page)


def time_label_of(raw: str) -> str:
    """行見出しの時刻を「19時」の形にそろえる（港区は「1900」、都立公園は「１９時」）。"""
    t = norm(raw)
    if re.fullmatch(r"\d{3,4}", t):
        h, m = divmod(int(t), 100)
        return f"{h}時" if m == 0 else f"{h}時{m}分"
    return t


def facility_names(page) -> list[str]:
    return page.eval_on_selector_all(
        "#facility-select option", "os => os.filter(o => o.value !== '0').map(o => o.text)"
    )


def day_matches(rule_days: list[str], wd: str, is_holiday: bool) -> bool:
    """rule_days: ["平日"] / ["土","日","祝"] など。空なら全日。"""
    if not rule_days:
        return True
    if "祝" in rule_days and is_holiday:
        return True
    if "平日" in rule_days and wd in "月火水木金" and not is_holiday:
        return True
    # 祝日の月曜などは「月」ではなく「祝」として扱う
    return wd in rule_days and not (is_holiday and wd in "月火水木金")


def slot_wanted(rules: list[dict], wd: str, is_holiday: bool, time_label: str) -> bool:
    for rule in rules:
        times = {norm(t) for t in rule.get("times", [])}
        if day_matches(rule.get("days", []), wd, is_holiday) and (not times or time_label in times):
            return True
    return False


def scan_target(page, target: dict, start_date: str) -> list[dict]:
    """1つの監視対象（種目×公園）について、条件に合う空き枠の一覧を返す。"""
    open_search(page, target, start_date)
    facilities = facility_names(page)
    if target.get("facility"):
        facilities = [f for f in facilities if norm(target["facility"]) in norm(f)]
        if not facilities:
            raise RuntimeError(f"施設「{target['facility']}」が見つかりません。")

    rules = target.get("rules") or [{"days": [], "times": []}]
    weeks = int(target.get("weeks", 4))

    found = []
    for i, facility in enumerate(facilities):
        if i > 0:
            open_search(page, target, start_date)  # 施設ごとに検索し直す（週の位置をリセット）
        if len(facility_names(page)) > 1:
            select_by_text(page, "#facility-select", facility)
            # 表の見出し（例「芝浦中央公園運動場 テニスコートＢ」）が切り替わるまで待つ
            page.wait_for_function(
                """f => {
                    const c = document.querySelector('#week-info caption');
                    const ok = !c || c.textContent.normalize('NFKC').replace(/\\s/g, '').includes(f);
                    return ok && document.querySelector('#week-info td[id] img.calendar-status');
                }""",
                arg=norm(facility),
                timeout=20000,
            )
            time.sleep(1)

        for w in range(weeks):
            for cell in page.evaluate(READ_WEEK_JS):
                if "calendar_available" not in cell["src"]:
                    continue
                ymd, _, _ = cell["id"].partition("_")
                day = dt.date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8]))
                wd = WEEKDAYS[day.weekday()]
                is_holiday = "holiday" in cell["dayClass"] and wd != "日"
                time_label = time_label_of(cell["time"])
                if not slot_wanted(rules, wd, is_holiday, time_label):
                    continue
                day_label = f"{wd}・祝" if is_holiday else wd
                found.append({
                    "key": f"{target['park']}|{facility}|{cell['id']}",
                    "park": target["park"],
                    "facility": facility,
                    "date": day.isoformat(),
                    "label": f"{day.month}/{day.day}({day_label}) {time_label}〜",
                    "count": cell["count"],
                    "url": SITES[target.get("site", "tokyo")]["url"],
                })
            if w < weeks - 1:
                before = first_cell_id(page)
                moved = False
                for _ in range(2):  # 切り替わらなかったら「次週」をもう一度押す
                    page.click("#next-week")
                    try:
                        wait_week_loaded(page, before)
                        moved = True
                        break
                    except PwTimeout:
                        if first_cell_id(page) != before:  # 実は切り替わっていた
                            time.sleep(2)
                            moved = True
                            break
                if not moved:
                    print(f"  {target['park']}: {w + 2}週目以降は表示されなかったので終了します", flush=True)
                    break
    return found


def notify_new(name: str, slots: list[dict], previous: set[str], dry_run: bool) -> set[str]:
    """前回までに通知していない空きをすぐLINEに送る。送れなかった枠のキーを返す。"""
    new_slots = [s for s in slots if s["key"] not in previous]
    if not new_slots:
        return set()
    msg = build_message(new_slots)
    print(msg, flush=True)
    if dry_run:
        return set()
    try:
        send_notification(msg)
        return set()
    except Exception as e:
        print(f"[警告] {name} の通知に失敗: {e}", file=sys.stderr, flush=True)
        return {s["key"] for s in new_slots}  # 次回もう一度通知する


def run_target(args):
    """1つの監視対象を専用のブラウザでチェックし、新しい空きがあればすぐ通知する（並列実行用）。"""
    target, start_date, previous, dry_run = args
    name = f"{target['sport']} / {target['park']}"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(locale="ja-JP", timezone_id="Asia/Tokyo")
        # 画像やフォントは読み込まない（判定には不要。サイトへの負担も減らす）
        context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in ("image", "font", "media")
            else route.continue_(),
        )
        page = context.new_page()
        error = None
        for attempt in (1, 2):  # サイトが遅いことがあるので1回だけやり直す
            try:
                slots = scan_target(page, target, start_date)
                print(f"{name}: 空き {len(slots)} 枠", flush=True)
                browser.close()
                unsent = notify_new(name, slots, previous, dry_run)
                return target, slots, None, unsent
            except Exception as e:  # 1件失敗しても他の対象は続ける
                error = str(e)
                print(f"[警告] {name} のチェックに失敗（{attempt}回目）: {e}", file=sys.stderr, flush=True)
                if attempt == 1:
                    time.sleep(10)
        browser.close()
        return target, [], error, set()


# ---------------------------------------------------------------- main
def load_state() -> set[str]:
    if STATE_PATH.exists():
        return set(json.loads(STATE_PATH.read_text(encoding="utf-8")).get("available", []))
    return set()


def save_state(keys: set[str]) -> None:
    STATE_PATH.write_text(
        json.dumps({"available": sorted(keys)}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def build_message(slots: list[dict]) -> str:
    lines = ["🔔 空きが出ました！"]
    current = None
    for s in sorted(slots, key=lambda s: (s["park"], s["facility"], s["date"], s["label"])):
        head = f"\n【{s['park']} / {s['facility']}】"
        if head != current:
            lines.append(head)
            current = head
        count = f"（{s['count']}面）" if s["count"] else ""
        lines.append(f"・{s['label']}{count}")
    for url in sorted({s.get("url", BASE_URL) for s in slots}):
        lines.append(f"\n予約はこちら: {url}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="LINEに送らず表示だけ")
    ap.add_argument("--test", "--test-line", dest="test", action="store_true", help="通知先にテスト送信")
    args = ap.parse_args()

    if args.test:
        send_notification("✅ 空き通知のテストです。このメッセージが届けば設定OKです。")
        print("テストメッセージを送りました。")
        return 0

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    today = dt.datetime.now(JST).date()
    start_date = config.get("start_date") or today.isoformat()

    targets = config["targets"]
    workers = max(1, min(int(config.get("parallel", 3)), len(targets)))
    previous = load_state()
    all_found: list[dict] = []
    failed_parks: set[str] = set()
    failed_count = 0
    unsent_keys: set[str] = set()
    # 上から順にチェックを始め、公園ごとに見つけた時点で通知する
    with ProcessPoolExecutor(max_workers=workers) as pool:
        jobs = [(t, start_date, previous, args.dry_run) for t in targets]
        for target, slots, error, unsent in pool.map(run_target, jobs):
            if error is None:
                all_found.extend(slots)
                unsent_keys |= unsent
            else:
                failed_parks.add(target.get("park", ""))
                failed_count += 1

    current = {s["key"] for s in all_found} - unsent_keys
    # チェックに失敗した公園は前回の状態を引き継ぐ（次回に同じ空きを重複通知しないため）
    current |= {k for k in previous if k.split("|", 1)[0] in failed_parks}
    if not any(s["key"] not in previous for s in all_found):
        print("新しい空きはありません。")

    if not args.dry_run:
        save_state(current)
    if failed_count and failed_count == len(targets):
        print("[エラー] すべての監視対象でチェックに失敗しました。", file=sys.stderr)
        return 1  # GitHub Actions で ❌ になるようにする
    return 0


if __name__ == "__main__":
    sys.exit(main())
