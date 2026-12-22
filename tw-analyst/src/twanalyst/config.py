"""讀取 config/*.yaml（可用 *.local.yaml 覆蓋），轉成有型別的設定物件。"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from twanalyst import domains

PROJECT_ROOT = Path(__file__).resolve().parents[2]

MARKETS = {"twse", "tpex"}
KINDS = {"stock", "etf"}
TRANSFORMS = {"diff", "pct", "level"}
AGGS = {"last", "mean", "sum"}
# 總經序列（settings.yaml 的 macro_series）可以用的來源：名稱也是資料庫 series_obs.source（見 sources/macro.py）。
# 2026-12-21 起不再用 FRED：它的網站拒絕腳本下載，使用條款也不准用腳本擷取、不准把內容存進資料庫。
MACRO_SOURCE_LABELS = {"finmind": "FinMind", "nyfed": "紐約聯準銀行", "bls": "美國勞工統計局",
                       "epu": "policyuncertainty.com", "frb": "聯準會理事會"}
MACRO_SOURCES = set(MACRO_SOURCE_LABELS)
# 因子的 source 對應資料庫 series_obs.source（見 store.py）。
FACTOR_SOURCES = {"gpr", "finmind", "twse", "tpex", "gdelt", "polymarket", "ptt", "ndc", "noaa"} | MACRO_SOURCES


class ConfigError(ValueError):
    pass


def deep_merge(base: Any, override: Any) -> Any:
    """字典逐鍵合併（override 優先）；其他型別（含清單）整個取代。"""
    if isinstance(base, dict) and isinstance(override, dict):
        out = dict(base)
        for k, v in override.items():
            out[k] = deep_merge(base[k], v) if k in base else v
        return out
    return override


def load_yaml(config_dir: Path, name: str) -> dict:
    data: dict = {}
    base_path = config_dir / f"{name}.yaml"
    local_path = config_dir / f"{name}.local.yaml"
    if base_path.exists():
        data = yaml.safe_load(base_path.read_text(encoding="utf-8")) or {}
    if local_path.exists():
        local = yaml.safe_load(local_path.read_text(encoding="utf-8")) or {}
        data = deep_merge(data, local)
    return data


def _code(value: Any, where: str) -> str:
    # YAML 會把未加引號的 0050 讀成八進位整數 40，因此代號一律要求是字串。
    if not isinstance(value, str):
        raise ConfigError(f"{where}：證券代號必須加引號寫成字串（例如 \"0050\"），讀到的是 {value!r}")
    return value.strip()


@dataclass(frozen=True)
class Target:
    code: str
    name: str
    market: str
    kind: str
    aliases: tuple[str, ...] = ()
    themes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Holding:
    code: str
    shares: float              # 股數（1 張＝1000 股）
    cost: float | None = None  # 每股買進均價（元，選填）；沒填就只列市值與占比，不算損益
    bought: str | None = None  # 買進日期（選填，YYYY-MM-DD）；同一檔分批買進時取最早的一天


@dataclass(frozen=True)
class Theme:
    key: str
    label: str
    query: str
    title_terms: tuple[str, ...] = ()  # 代表性標題只留標題含任一詞的文章；空白＝不篩
    domain: str = "finance"            # 面向（見 domains.py）：finance、politics、climate、epidemic、opinion、trends、science


@dataclass(frozen=True)
class Group:
    """題材股名單：使用者想追蹤「市場有沒有開始注意」的一組股票（例如新聞整理的概念股）。"""
    key: str
    label: str
    stocks: tuple[str, ...]
    note: str = ""    # 名單的出處或備註（選填）
    theme: str = ""   # 對應 themes.yaml 的新聞主題代號（選填）：報告會把新聞熱度列在旁邊


@dataclass(frozen=True)
class MacroSeries:
    """一個總經序列（美國與全球的利率、指數、物價、新聞指數）。資料庫的 series_obs 用（source, id）找它。"""
    id: str                   # 自己取的代號（不是任何來源的代號），例：US10Y
    label: str
    unit: str
    transform: str
    freq: str
    source: str = ""          # 向誰收（MACRO_SOURCES）
    dataset: str = ""         # 那個來源的哪一份資料（各來源自己的名字，見 sources/ 下各模組的說明）
    key: str = ""             # 那份資料裡的哪一個序列（代號或欄名）
    minus: tuple[str, str] | None = None   # 不向來源收：用同一個來源的兩個序列相減（被減數, 減數），例如 10 年減 2 年利差
    smooth_days: int | None = None
    domain: str = "finance"   # 面向（見 domains.py）


@dataclass(frozen=True)
class Factor:
    key: str
    label: str
    source: str
    series: str
    transform: str
    agg: str
    scale: float = 1.0  # 先把原始序列乘上這個數，例如 1e-8 把「元」換成「億元」
    short: str = ""     # 圖表欄位用的短名稱；沒填就用 label
    ffill: bool = False  # 月資料：沒有新資料的週沿用上一筆（週變化是 0），一直延伸到最近一週
    # 序列的日期往後移幾天再算週變化。月指數（政策不確定性、新聞指數等）把整個月的值記在當月 1 日，
    # 實際要到下個月初才公布：不往後移的話，會把「還不知道的數字」算進那個月的週報酬關係裡。
    lag_days: int = 0
    domain: str = "finance"   # 面向（見 domains.py）


@dataclass(frozen=True)
class Hypothesis:
    code: str
    factor: str
    sign: int
    mechanism: str


@dataclass
class Config:
    config_dir: Path
    data_dir: Path
    reports_dir: Path
    settings: dict
    targets: list[Target]
    themes: list[Theme]
    macro_series: list[MacroSeries]
    factors: dict[str, Factor]
    hypotheses: list[Hypothesis]
    warnings: list[str] = field(default_factory=list)
    holdings: list[Holding] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "twanalyst.db"

    @property
    def database(self) -> str:
        """要連的資料庫：TWANALYST_DATABASE_URL（優先）或 settings 的 database_url；都沒設就用 data/twanalyst.db（SQLite）。"""
        url = (os.environ.get("TWANALYST_DATABASE_URL") or self.settings.get("database_url") or "").strip()
        if not url:
            return str(self.db_path)
        if not url.startswith(("postgresql://", "postgres://")):
            # 不印出內容：網址裡可能有密碼
            raise ConfigError("TWANALYST_DATABASE_URL／database_url 要以 postgresql:// 開頭（不使用 PostgreSQL 就留空）")
        return url

    @property
    def model(self) -> str:
        return (os.environ.get("TWANALYST_MODEL") or self.settings.get("model") or "").strip()

    def target(self, code: str) -> Target:
        for t in self.targets:
            if t.code == code:
                return t
        raise KeyError(code)

    def target_codes(self, market: str | None = None) -> list[str]:
        return [t.code for t in self.targets if market is None or t.market == market]

    def s(self, *keys: str, default: Any = None) -> Any:
        """巢狀取設定值：cfg.s("gdelt", "artlist_max")。"""
        cur: Any = self.settings
        for k in keys:
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur


def parse_holdings(items: Any) -> list[Holding]:
    """持股清單。同一個代號寫了多筆（分批買進）就合併：股數相加、成本取加權平均。

    cost（每股買進均價）可以不填：那一檔照樣列出股數、市值、占比與參考價位，只是不算損益。
    同一檔的幾筆裡只要有一筆沒填成本，加權平均就算不出來，整檔當作沒填。"""
    if items is None:
        return []
    if not isinstance(items, list):
        raise ConfigError("holdings 必須是清單")
    merged: dict[str, dict] = {}
    for i, h in enumerate(items):
        where = f"holdings 第 {i + 1} 筆"
        if not isinstance(h, dict):
            raise ConfigError(f"{where}：每筆要寫成 {{code: \"2330\", shares: 1000, cost: 950}}")
        code = _code(h.get("code"), where)
        try:
            shares = float(h.get("shares"))
            cost = None if h.get("cost") is None else float(h.get("cost"))
        except (TypeError, ValueError):
            raise ConfigError(f"{where}（{code}）：shares（股數）要填數字；cost（每股買進均價）有填的話也要是數字") from None
        if not (math.isfinite(shares) and shares > 0):
            raise ConfigError(f"{where}（{code}）：shares 必須大於 0")
        if cost is not None and not (math.isfinite(cost) and cost > 0):
            raise ConfigError(f"{where}（{code}）：cost 必須大於 0（不知道成本就不要寫 cost 這一項）")
        bought = h.get("bought")
        if bought is not None:
            bought = str(bought)  # YAML 會把 2026-03-01 讀成日期物件，轉回字串
            try:
                date.fromisoformat(bought)
            except ValueError:
                raise ConfigError(f"{where}（{code}）：bought 要寫成 YYYY-MM-DD，讀到的是 {bought!r}") from None
        m = merged.setdefault(code, {"shares": 0.0, "amount": 0.0, "costed": True, "bought": None})
        m["shares"] += shares
        if cost is None:
            m["costed"] = False
        else:
            m["amount"] += shares * cost
        if bought and (m["bought"] is None or bought < m["bought"]):
            m["bought"] = bought
    return [Holding(code=c, shares=m["shares"], cost=m["amount"] / m["shares"] if m["costed"] else None, bought=m["bought"])
            for c, m in merged.items()]


def parse_groups(items: Any, theme_keys: set[str], warnings: list[str]) -> list[Group]:
    """題材股名單（groups.yaml）。同一份名單裡重複的代號只算一次。"""
    if items is None:
        return []
    if not isinstance(items, list):
        raise ConfigError("groups 必須是清單")
    out: list[Group] = []
    seen: set[str] = set()
    for i, g in enumerate(items):
        where = f"groups 第 {i + 1} 筆"
        if not isinstance(g, dict) or not str(g.get("key") or "").strip():
            raise ConfigError(f"{where}：每筆要寫成 {{key: example, label: \"範例題材\", stocks: [\"2330\", \"2454\"]}}")
        key = str(g["key"]).strip()
        if key in seen:
            raise ConfigError(f"groups：key {key} 重複")
        seen.add(key)
        stocks = g.get("stocks")
        if not isinstance(stocks, list) or not stocks:
            raise ConfigError(f"{where}（{key}）：stocks 要列出至少一個證券代號")
        codes = tuple(dict.fromkeys(_code(c, f"{where}（{key}）") for c in stocks))
        theme = str(g.get("theme") or "").strip()
        if theme and theme not in theme_keys:
            warnings.append(f"groups {key}：主題 {theme} 不在 themes.yaml 中，已忽略")
            theme = ""
        out.append(Group(key=key, label=str(g.get("label") or key).strip(), stocks=codes,
                         note=" ".join(str(g.get("note") or "").split()), theme=theme))
    return out


def parse_macro_series(items: Any) -> list[MacroSeries]:
    """settings.yaml 的 macro_series。每個序列寫向誰收（source）與收哪一個（dataset、key），或寫 minus 用兩個序列相減。"""
    if items is None:
        return []
    if not isinstance(items, list):
        raise ConfigError("macro_series 必須是清單")
    out: list[MacroSeries] = []
    seen: set[str] = set()
    for i, s in enumerate(items):
        if not isinstance(s, dict) or not str(s.get("id") or "").strip():
            raise ConfigError(f"macro_series 第 {i + 1} 筆：每筆要有 id")
        sid = str(s["id"]).strip()
        where = f"macro_series {sid}"
        if sid in seen:
            raise ConfigError(f"{where}：id 重複")
        seen.add(sid)
        if s.get("transform") not in {"diff", "pct"} or s.get("freq") not in {"daily", "monthly"}:
            raise ConfigError(f"{where}：transform 需為 diff/pct，freq 需為 daily/monthly")
        if s.get("source") not in MACRO_SOURCES:
            raise ConfigError(f"{where}：source 需為 {sorted(MACRO_SOURCES)}")
        minus = s.get("minus")
        if minus is not None:
            if not isinstance(minus, list) or len(minus) != 2:
                raise ConfigError(f"{where}：minus 要寫成兩個序列的 id，例如 [US10Y, US2Y]")
            minus = (str(minus[0]).strip(), str(minus[1]).strip())
        try:
            dom = domains.check(s.get("domain"), where)
        except ValueError as e:
            raise ConfigError(str(e)) from e
        out.append(MacroSeries(id=sid, label=str(s.get("label") or sid), unit=str(s.get("unit", "")),
                               transform=s["transform"], freq=s["freq"], source=s["source"],
                               dataset=str(s.get("dataset") or "").strip(), key=str(s.get("key") or "").strip(),
                               minus=minus, smooth_days=int(s["smooth_days"]) if s.get("smooth_days") else None,
                               domain=dom))
    by_id = {m.id: m for m in out}
    for m in out:
        for ref in m.minus or ():
            other = by_id.get(ref)
            if other is None or other.minus or other.source != m.source or other.freq != m.freq:
                raise ConfigError(f"macro_series {m.id}：minus 的 {ref} 要是同一個來源、同樣頻率、而且自己不是相減出來的序列")
    return out


def load_config(config_dir: Path | None = None, data_dir: Path | None = None,
                reports_dir: Path | None = None) -> Config:
    config_dir = Path(config_dir or PROJECT_ROOT / "config")
    data_dir = Path(data_dir or PROJECT_ROOT / "data")
    reports_dir = Path(reports_dir or PROJECT_ROOT / "reports")
    warnings: list[str] = []

    settings = load_yaml(config_dir, "settings")
    wl = load_yaml(config_dir, "watchlist")
    th = load_yaml(config_dir, "themes")
    ex = load_yaml(config_dir, "exposure")

    try:
        themes = [Theme(key=str(t["key"]), label=str(t["label"]), query=str(t["query"]),
                        title_terms=tuple(str(x) for x in t.get("title_terms") or [] if str(x).strip()),
                        domain=domains.check(t.get("domain"), f"themes {t.get('key')}"))
                  for t in th.get("themes") or []]
    except ValueError as e:
        raise ConfigError(str(e)) from e
    theme_keys = {t.key for t in themes}
    bad = [d for d in ((settings.get("news") or {}).get("cna_term_domains") or {}) if d not in domains.KEYS]
    if bad:
        raise ConfigError(f"settings 的 news.cna_term_domains：{bad} 不是面向的代號（可用：{'、'.join(domains.KEYS)}）")

    targets: list[Target] = []
    seen: set[str] = set()
    for i, t in enumerate(wl.get("targets") or []):
        code = _code(t.get("code"), f"watchlist 第 {i + 1} 筆")
        if code in seen:
            raise ConfigError(f"watchlist：代號 {code} 重複")
        seen.add(code)
        market = str(t.get("market", "")).strip()
        kind = str(t.get("kind", "stock")).strip()
        if market not in MARKETS:
            raise ConfigError(f"watchlist {code}：market 必須是 twse 或 tpex")
        if kind not in KINDS:
            raise ConfigError(f"watchlist {code}：kind 必須是 stock 或 etf")
        tthemes = tuple(str(x) for x in t.get("themes") or [])
        for k in tthemes:
            if k not in theme_keys:
                warnings.append(f"watchlist {code}：主題 {k} 不在 themes.yaml 中，已忽略")
        targets.append(Target(code=code, name=str(t.get("name", code)), market=market, kind=kind,
                              aliases=tuple(str(a) for a in t.get("aliases") or []),
                              themes=tuple(k for k in tthemes if k in theme_keys)))
    if not targets:
        raise ConfigError("watchlist 沒有任何標的")

    macro = parse_macro_series(settings.get("macro_series"))
    if settings.get("fred_series"):
        warnings.append("settings 的 fred_series 已經停用、不會讀（2026-12-21 起不再向 FRED 取資料）；"
                        "要的序列請改寫在 macro_series，寫法見 config/settings.yaml")

    factors: dict[str, Factor] = {}
    for key, f in (ex.get("factors") or {}).items():
        if f.get("source") not in FACTOR_SOURCES:
            raise ConfigError(f"exposure 因子 {key}：source 需為 {sorted(FACTOR_SOURCES)}")
        if f.get("transform") not in TRANSFORMS or f.get("agg") not in AGGS:
            raise ConfigError(f"exposure 因子 {key}：transform 需為 {sorted(TRANSFORMS)}，agg 需為 {sorted(AGGS)}")
        try:
            scale = float(f.get("scale", 1))  # PyYAML 把 1e-8（沒有小數點）讀成字串，這裡一併轉成數字
        except (TypeError, ValueError):
            scale = float("nan")
        if not math.isfinite(scale) or scale <= 0:
            raise ConfigError(f"exposure 因子 {key}：scale 需為正數")
        try:
            lag_days = int(f.get("lag_days", 0) or 0)
        except (TypeError, ValueError):
            lag_days = -1
        if lag_days < 0:
            raise ConfigError(f"exposure 因子 {key}：lag_days 需為 0 以上的整數")
        try:
            dom = domains.check(f.get("domain"), f"exposure 因子 {key}")
        except ValueError as e:
            raise ConfigError(str(e)) from e
        factors[str(key)] = Factor(key=str(key), label=str(f["label"]), source=f["source"],
                                   series=str(f["series"]), transform=f["transform"], agg=f["agg"], scale=scale,
                                   short=str(f.get("short") or ""), ffill=bool(f.get("ffill", False)),
                                   lag_days=lag_days, domain=dom)

    holdings = parse_holdings(load_yaml(config_dir, "holdings").get("holdings"))
    groups = parse_groups(load_yaml(config_dir, "groups").get("groups"), theme_keys, warnings)
    evaluated = seen | {h.code for h in holdings}

    hypotheses: list[Hypothesis] = []
    for raw_code, items in (ex.get("hypotheses") or {}).items():
        code = _code(raw_code, "exposure.hypotheses")
        if code not in evaluated:
            continue  # 不在觀察清單、也不是持股的假設直接略過
        for h in items or []:
            fk = str(h.get("factor"))
            if fk not in factors:
                raise ConfigError(f"exposure {code}：因子 {fk} 未定義")
            sign = int(h.get("sign", 0))
            if sign not in (-1, 0, 1):
                raise ConfigError(f"exposure {code}/{fk}：sign 必須是 -1、0 或 1")
            hypotheses.append(Hypothesis(code=code, factor=fk, sign=sign, mechanism=str(h.get("mechanism", ""))))

    bench = str(settings.get("benchmark", ""))
    if bench and bench not in seen:
        warnings.append(f"benchmark {bench} 不在觀察清單中，報告將不計算相對表現")

    return Config(config_dir=config_dir, data_dir=data_dir, reports_dir=reports_dir, settings=settings,
                  targets=targets, themes=themes, macro_series=macro, factors=factors,
                  hypotheses=hypotheses, warnings=warnings, holdings=holdings, groups=groups)
