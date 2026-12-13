"""美國地質調查所（USGS）地震目錄：台灣周邊規模 5 以上、全球規模 6.5 以上的地震。

API：https://earthquake.usgs.gov/fdsnws/event/1/ （不需要金鑰）。
重用規定（https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits ，2026-12-13 讀過）：
USGS 製作的資料屬於美國公有領域，請註明出處。

2026-12-13 加入（使用者：判斷台股要用全球的各項因素，不只財經——情勢、政治、氣候、輿論、流行、科學）。
地震是「天災」這一類：台灣周邊的強震會影響晶圓廠與供應鏈，其他地方的大地震影響當地的產能與航運。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from twanalyst import store
from twanalyst.context import Context

URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
HOST = "earthquake.usgs.gov"
THEME = "usgs"                       # articles 表的 theme 欄
TAIWAN_BOX = [20.0, 27.0, 118.0, 124.5]   # 南緯界、北緯界、西經界、東經界（度）：台灣本島與周邊海域


def parse(data: dict, region: str, fetched_at: str) -> list[dict]:
    """GeoJSON → articles 表的列。category 是 taiwan 或 global；summary 是「規模|深度公里|PAGER 警示|海嘯旗標」。"""
    out = []
    for f in data.get("features") or []:
        p = f.get("properties") or {}
        if p.get("mag") is None or not p.get("time") or not p.get("url"):
            continue
        coords = (f.get("geometry") or {}).get("coordinates") or [None, None, None]
        ts = datetime.fromtimestamp(p["time"] / 1000, timezone.utc)
        depth = coords[2] if len(coords) > 2 and coords[2] is not None else ""
        out.append({"theme": THEME, "url": p["url"], "title": f"M{float(p['mag']):.1f} {p.get('place') or ''}".strip(),
                    "seendate": ts.strftime("%Y%m%dT%H%M%SZ"), "domain": "usgs.gov", "language": "English",
                    "sourcecountry": "", "fetched_at": fetched_at, "category": region,
                    "summary": f"{float(p['mag']):.1f}|{depth}|{p.get('alert') or ''}|{int(p.get('tsunami') or 0)}"})
    return out


def collect(ctx: Context) -> int:
    cfg = ctx.cfg.settings.get("usgs") or {}
    if not cfg.get("enabled", True):
        return 0
    ctx.http.set_min_interval(HOST, float(cfg.get("min_interval_seconds", 2)))
    start = (datetime.now(timezone.utc) - timedelta(days=int(cfg.get("days", 30)))).strftime("%Y-%m-%d")
    box = [float(x) for x in (cfg.get("taiwan_box") or TAIWAN_BOX)]
    fetched_at = store.utcnow()
    base = {"format": "geojson", "starttime": start, "orderby": "time"}
    near = parse(ctx.http.get(URL, params={**base, "minmagnitude": float(cfg.get("taiwan_min_magnitude", 5.0)),
                                           "minlatitude": box[0], "maxlatitude": box[1], "minlongitude": box[2],
                                           "maxlongitude": box[3]}).json(), "taiwan", fetched_at)
    world = parse(ctx.http.get(URL, params={**base, "minmagnitude": float(cfg.get("global_min_magnitude", 6.5))}).json(),
                  "global", fetched_at)
    seen = {r["url"] for r in near}
    rows = near + [r for r in world if r["url"] not in seen]   # 台灣周邊的大地震兩邊都會查到：算台灣周邊
    total = store.upsert_articles(ctx.conn, rows)
    ctx.conn.commit()
    ctx.log(f"  USGS 地震：台灣周邊 {len(near)} 筆、全球 {len(rows) - len(near)} 筆（{start} 起）")
    return total
