from datetime import date

import pytest

from twanalyst.config import ConfigError, deep_merge, load_config
from twanalyst.dates import parse_gdelt_ts, parse_roc_ym, parse_tw_date, to_float


def test_parse_tw_date_formats():
    assert parse_tw_date("1151208") == date(2026, 12, 8)      # 證交所民國 7 碼
    assert parse_tw_date("20261201") == date(2026, 12, 1)     # 櫃買指數西元 8 碼
    assert parse_tw_date("2026-12-01") == date(2026, 12, 1)
    assert parse_tw_date("115/12/08") == date(2026, 12, 8)
    assert parse_tw_date("99/01/04") == date(2010, 1, 4)
    with pytest.raises(ValueError):
        parse_tw_date("12/08")


def test_parse_roc_ym_and_gdelt():
    assert parse_roc_ym("11510") == "2026-10"
    assert parse_roc_ym("9912") == "2010-12"
    with pytest.raises(ValueError):
        parse_roc_ym("11513")
    assert parse_gdelt_ts("20260911T000000Z").isoformat() == "2026-09-11T00:00:00+00:00"


def test_to_float():
    assert to_float("1,234.50") == 1234.5
    assert to_float("+0.05") == 0.05
    assert to_float("-0.03 ") == -0.03
    assert to_float("") is None and to_float("--") is None and to_float("尚未公告") is None


def test_deep_merge_dicts_merge_lists_replace():
    base = {"a": 1, "d": {"x": 1, "y": 2}, "l": [1, 2]}
    assert deep_merge(base, {"d": {"y": 3}, "l": [9]}) == {"a": 1, "d": {"x": 1, "y": 3}, "l": [9]}


def test_example_config_loads(cfg):
    assert [t.code for t in cfg.targets][:2] == ["0050", "2330"]
    assert cfg.target("6488").market == "tpex"
    assert all(h.code in cfg.target_codes() for h in cfg.hypotheses)
    assert {"nasdaq", "us10y", "gprd"} <= set(cfg.factors)
    assert cfg.s("gdelt", "artlist_max") == 20 and cfg.s("gdelt", "headlines_per_theme") == 8
    strait = next(t for t in cfg.themes if t.key == "taiwan_strait")
    assert {"Taiwan", "台灣", "台湾"} <= set(strait.title_terms)
    assert all(t.title_terms == () for t in cfg.themes if t.key != "taiwan_strait")
    assert cfg.factors["foreign_flow"].scale == 1e-8 and cfg.factors["nasdaq"].scale == 1
    assert cfg.warnings == []


@pytest.mark.parametrize("scale, ok", [("1e-8", True), ("1.0e-8", True), ("0", False), ("-1", False), ("abc", False)])
def test_factor_scale_parsing(tmp_path, scale, ok):
    d = tmp_path / "config"
    d.mkdir()
    (d / "settings.yaml").write_text("model: ''\n", encoding="utf-8")
    (d / "themes.yaml").write_text("themes: []\n", encoding="utf-8")
    (d / "watchlist.yaml").write_text("targets: [{code: '0050', name: A, market: twse, kind: etf}]\n", encoding="utf-8")
    (d / "exposure.yaml").write_text("factors:\n  f: {label: L, source: finmind, series: S, transform: level, agg: sum, "
                                     f"scale: {scale}}}\n", encoding="utf-8")
    if ok:
        assert load_config(d, tmp_path / "data", tmp_path / "r").factors["f"].scale == pytest.approx(1e-8)
    else:
        with pytest.raises(ConfigError, match="scale"):
            load_config(d, tmp_path / "data", tmp_path / "r")


def test_local_override_and_unquoted_code(tmp_path):
    d = tmp_path / "config"
    d.mkdir()
    (d / "settings.yaml").write_text("model: ''\nbenchmark: '0050'\ngdelt: {artlist_max: 8, min_interval_seconds: 6}\n",
                                     encoding="utf-8")
    (d / "settings.local.yaml").write_text("model: test-model\ngdelt: {artlist_max: 3}\n", encoding="utf-8")
    (d / "themes.yaml").write_text("themes: [{key: k, label: L, query: q}]\n", encoding="utf-8")
    (d / "watchlist.yaml").write_text("targets: [{code: '0050', name: A, market: twse, kind: etf, themes: [k, nope]}]\n",
                                      encoding="utf-8")
    cfg = load_config(d, tmp_path / "data", tmp_path / "r")
    assert cfg.model == "test-model"
    assert cfg.s("gdelt", "artlist_max") == 3 and cfg.s("gdelt", "min_interval_seconds") == 6
    assert any("nope" in w for w in cfg.warnings)

    (d / "watchlist.local.yaml").write_text("targets: [{code: 0050, name: A, market: twse}]\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="加引號"):
        load_config(d, tmp_path / "data", tmp_path / "r")


def test_model_env_overrides(cfg, monkeypatch):
    monkeypatch.setenv("TWANALYST_MODEL", "env-model")
    assert cfg.model == "env-model"
