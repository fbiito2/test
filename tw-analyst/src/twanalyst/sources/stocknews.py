"""個股新聞標題：FinMind 的 TaiwanStockNews（2026-12-22 加入）。

- 資料集：https://finmind.github.io/tutor/TaiwanMarket/Others/ 。一個請求是一檔股票的一天，欄位有時間、標題、媒體、連結，
  沒有內文。免費等級就能用（2026-12-22 讀 https://finmind.github.io/Pricing/ ：個人、非商業用途可以，不可再散布原始資料）。
- FinMind 的文件沒有寫這些新聞是從哪裡收集來的（2026-12-22 查過）。看收到的標題，歸類是照「標題有寫到公司簡稱或代號」。
- 時間是 UTC（2026-12-22 對過：標題寫「台股開盤」的都在 01 點多，也就是台北 09 點多），「一天」也是 UTC 的一天，
  所以某一天的新聞要到隔天台北時間 08:00 才齊。
- 只存標題、媒體、連結、時間；論壇貼文連存都不存。整理與過濾在 stocknews.py（讀的時候才做，規則改了不必重收）。

收哪些：篩選名單的成員（約 550 檔）、固定追蹤的標的與持股，不含 ETF（講 ETF 的多半是大盤整理）。每檔每天一個請求，所以一天約 550 個。
FinMind 的額度是最近 60 分鐘滾動計算：帶 token 600 次，本程式最多用 560 次，剛好收得完一天。

排程放在 07:45：週六 09:00 的週報也要用一兩百次，要隔一小時以上才不會互相擠掉。那時 UTC 的前一天只差 15 分鐘就過完，當成齊了
（READY_HOURS），07:45～08:00 之間發布的不補。下午再排一次，平常沒有東西要收就直接結束，漏收過的時候用來補。
收集不能反過來拖累週報，所以：
  - 早上那次晚開始時（前一個工作跑太久），週報開始前一小時就停（REPORT_GAP），剩下的之後再收；週報到時間之後的三小時內
    （REPORT_RUNS）也不收：電腦開機後同時補跑錯過的工作時，兩邊會搶同一份額度，而週報自己會收；
  - 收全部來源時（collect 不帶 --only、report --collect）只用多出來的額度，留一些給週報後面查候選股的除權息（QUOTA_RESERVE），
    也不等額度恢復。只有明確指定 --only stocknews --wait 才會一直等到收完。

收過的（檔、日）記在 fetch_log，不重收；最近的一天先收，同一天成交金額大的先收，所以額度不夠時缺的是比較舊、比較小的。"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone

from twanalyst import schedule, store, universe
from twanalyst.config import ConfigError
from twanalyst.context import Context
from twanalyst.sources import PartialFailure, finmind
from twanalyst.stocknews import is_forum

SOURCE = "stocknews"
DATASET = "TaiwanStockNews"
READY_HOURS = 23.5     # UTC 的某一天過了這麼多小時就當成齊了（台北隔天 07:30）
TITLE_MAX = 300        # 標題是主鍵的一部分，太長的截斷（PostgreSQL 索引的單筆大小有上限）
MAX_ERRORS = 10        # 連續這麼多次出錯就停：多半是網路或服務有狀況，不要一直送請求
QUOTA_RETRIES = 6      # 伺服器回 402 而且指定要等（--wait）時，隔 10 分鐘再試，最多連續試幾次
QUOTA_RESERVE = 100    # 收全部來源時，留給後面步驟的 FinMind 請求數（候選股的除權息：每檔 2 個，重篩後還會再補）
REPORT_GAP = timedelta(minutes=61)     # 週報開始前這麼久就停，讓出最近 60 分鐘滾動計算的額度
REPORT_RUNS = timedelta(hours=3)       # 週報到時間之後這麼久，當作可能還在跑


def _text(v) -> str:
    """去掉存不進資料庫的字元：PostgreSQL 不收 NUL，切到一半的表情符號不能編成 UTF-8。"""
    s = str(v or "").replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")
    return " ".join(s.split())


def parse(rows: list[dict], code: str, fetched_at: str) -> list[dict]:
    out: dict[tuple[str, str], dict] = {}
    for r in rows or []:
        title, source = _text(r.get("title"))[:TITLE_MAX], _text(r.get("source"))
        published = _text(r.get("date"))[:19]
        if not title or len(published) < 10 or is_forum(title, source):
            continue
        out[(published, title)] = {"code": code, "published": published, "title": title, "source": source or None,
                                   "link": _text(r.get("link")) or None, "fetched_at": fetched_at}
    return list(out.values())


def codes(ctx: Context) -> list[str]:
    """要收新聞的股票：篩選名單（成交金額大的在前），再加固定追蹤與持股。"""
    out = [m["code"] for m in universe.member_rows(ctx.conn)]
    out += [t.code for t in ctx.cfg.targets if t.kind != "etf"]
    out += [h.code for h in ctx.cfg.holdings]
    return [c for c in dict.fromkeys(out) if not c.startswith("00")]   # 兩個市場的 ETF 代號都是 00 開頭


def _ready_at(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=timezone.utc) + timedelta(hours=READY_HOURS)


def ready_days(now: datetime, days: int) -> list[date]:
    """已經齊了的最近 days 天（UTC），新的在前。"""
    d = now.astimezone(timezone.utc).date()
    if now < _ready_at(d):
        d -= timedelta(days=1)
    return [d - timedelta(days=i) for i in range(days)]


def pending(conn, codes: list[str], now: datetime, days: int) -> list[tuple[str, str]]:
    """還沒收的（代號, 日期）：最近的一天先，同一天照 codes 的順序。那天還沒到 READY_HOURS 就收過的，之後再收一次。"""
    got = store.last_fetches(conn, SOURCE)
    out = []
    for d in ready_days(now, days):
        ready = _ready_at(d).isoformat()
        out += [(c, d.isoformat()) for c in codes if got.get(f"{c}:{d.isoformat()}", "") < ready]
    return out


def next_report(cfg, now: datetime) -> datetime | None:
    """排程裡下一次週報的時間；REPORT_RUNS 之內剛到時間的那一次也算。沒有排週報、或設定看不懂就回傳 None。"""
    try:
        jobs = [j for j in schedule.parse_jobs(cfg.s("schedule", default=schedule.DEFAULT_JOBS)) if j.args[0] == "report"]
        return schedule.next_runs(now - REPORT_RUNS, jobs)[0] if jobs else None
    except ConfigError:
        return None


def collect(ctx: Context, now: datetime | None = None) -> int:
    cfg = ctx.cfg.settings.get("stocknews") or {}
    days, minutes = int(cfg.get("days", 7)), float(cfg.get("max_minutes", 30) or 0)
    conn = ctx.conn
    now = now or datetime.now(timezone.utc)
    want = codes(ctx)
    if not want:
        raise RuntimeError("還沒有篩選名單：請先收集 twse、tpex、universe")
    todo = pending(conn, want, now, days)
    if not todo:
        ctx.log(f"  個股新聞：最近 {days} 天的都收過了")
        return 0
    wait = ctx.wait_for_quota and not ctx.full_run
    client = finmind.Client(replace(ctx, wait_for_quota=wait))
    report = None if ctx.full_run else next_report(ctx.cfg, now)
    ctx.log(f"  個股新聞：{len(want)} 檔，還有 {len(todo)} 個「一檔一天」要收（每個一個 FinMind 請求，每小時上限設為 {client.limit} 次）")
    run_at = now.replace(microsecond=0).isoformat()
    started = ctx.http.clock()
    total = i = done = retries = streak = 0
    errors: list[str] = []
    why = ""
    while i < len(todo):
        spent = ctx.http.clock() - started
        if minutes and not wait and spent >= minutes * 60:
            why = f"到了這次的時間上限 {minutes:g} 分鐘"
            break
        if report and now + timedelta(seconds=spent) >= report - REPORT_GAP:
            why = f"{report:%m-%d %H:%M} 的週報要用 FinMind 的額度，前後這段時間不收"
            break
        if ctx.full_run and client.used() + QUOTA_RESERVE >= client.limit:
            why = f"FinMind 最近一小時已送出 {client.used()} 次，剩下的留給候選股的除權息"
            break
        code, day = todo[i]
        try:
            rows = parse(client.get(DATASET, data_id=code, start_date=day), code, store.utcnow())
            stored = store.upsert_stock_news(conn, rows)
            store.log_fetch(conn, SOURCE, f"{code}:{day}", run_at, i + 1, stored)
            conn.commit()
        except finmind.QuotaExceeded as e:
            if wait and "402" in str(e) and retries < QUOTA_RETRIES:
                retries += 1
                ctx.log(f"  FinMind 回應額度用完，10 分鐘後再試（第 {retries} 次）")
                ctx.http.sleep(600)
                continue
            why = str(e)
            break
        except Exception as e:   # 一檔失敗（連線、格式、存不進去）不影響其他檔；沒有記進 fetch_log，下次會再收
            conn.rollback()
            errors.append(f"{code} {day}: {str(e)[:200]}")
            i += 1
            streak += 1
            if streak >= MAX_ERRORS:
                why = f"連續 {streak} 次出錯，停止這次收集"
                break
            continue
        retries = streak = 0
        total += stored
        i += 1
        done += 1
        if done % 100 == 0:
            ctx.log(f"  個股新聞：已收 {done}/{len(todo)}（到 {day}）")
    # 收過的紀錄至少留到那一天離開 days 的範圍，不然會以為沒收過、一直重收
    keep = max(int(cfg.get("keep_days", 120)), days + 2)
    old = (now - timedelta(days=keep)).strftime("%Y-%m-%d")
    conn.execute("DELETE FROM stock_news WHERE published<?", (old,))
    conn.execute("DELETE FROM fetch_log WHERE source=? AND fetched_at<?", (SOURCE, old))
    conn.commit()
    left = len(todo) - done
    ctx.log(f"  個股新聞：收了 {done} 個、存下 {total} 則標題")
    if left or errors:
        note = [f"還有 {left} 個「一檔一天」沒收到（{why or '個別請求失敗'}），下次接著收"] if left else []
        raise PartialFailure(total, errors[:MAX_ERRORS] + note)
    return total
