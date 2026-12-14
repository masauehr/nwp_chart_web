# 時間高度断面図（timeheight.py）のテスト。合成データで、設定の検証・プロファイル保存・作図・index/manifest を確認する
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import timeheight as th


def _F(shift=0.0):
    lats = np.arange(20.0, 40.01, 0.25)
    lons = np.arange(120.0, 145.01, 0.25)
    ny, nx = len(lats), len(lons)
    F = {"lats": lats, "lons": lons, "sp": np.full((ny, nx), 1010.0), "p": {}}
    for lv in (925, 850, 700, 500, 300, 200):
        F["p"][lv] = {"t": np.full((ny, nx), 25.0 - (1000 - lv) * 0.06), "r": np.full((ny, nx), 60.0 + shift),
                      "u": np.full((ny, nx), 10.0), "v": np.full((ny, nx), 3.0), "w": np.full((ny, nx), -5.0),
                      "gh": np.full((ny, nx), 1000.0)}
    return F


def test_load_config_default_and_validation(tmp_path):
    assert [p["id"] for p in th.load_config(tmp_path / "none.json")["points"]] == ["naha", "fukuoka", "tokyo"]   # 無ければ既定の3地点
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"points": [{"id": "naha", "lat": 26.2, "lon": 127.7},
                                        {"id": "../x", "lat": 26, "lon": 127},        # ファイル名に使えない
                                        {"id": "far", "lat": 26, "lon": 10}],          # 範囲外（CROP の外）
                             "ptop": 500, "elements": ["omega", "zzz", "dd"]}), encoding="utf-8")
    c = th.load_config(p)
    assert [x["id"] for x in c["points"]] == ["naha"] and c["points"][0]["label"] == "naha"
    assert c["ptop"] == 500 and c["elements"] == ["dd", "omega"]                         # 不正な要素は除き、並びは固定
    p.write_text("{壊れた", encoding="utf-8")
    assert len(th.load_config(p)["points"]) == 3                                         # 壊れていても既定で動く
    p.write_text(json.dumps({"points": []}), encoding="utf-8")
    assert th.load_config(p)["points"] == []                                             # 空なら機能オフ


def test_save_profiles_build_and_index(tmp_path):
    cfg = {"points": [{"id": "naha", "label": "那覇", "lat": 26.2, "lon": 127.7}], "ptop": 300, "elements": list(th.ELEMENTS)}
    for i, ft in enumerate((0, 6, 12, 18)):
        assert th.save_profiles("ecmwf", "2026010100", ft, _F(shift=5.0 * i), cfg, data_dir=tmp_path / "d")
    fts, profs = th.load_profiles("ecmwf", "2026010100", "naha", tmp_path / "d")
    assert fts == [0, 6, 12, 18] and profs[0]["levels"][0] == 925.0 and abs(profs[0]["r"][0] - 60.0) < 1e-6
    n = th.build("ecmwf", "2026010100", cfg, data_dir=tmp_path / "d", output_dir=tmp_path / "o", log=lambda m: None)
    assert n == 1
    init_dir = tmp_path / "o" / "ecmwf" / "2026010100"
    assert (init_dir / "th" / "naha.png").stat().st_size > 5000
    assert th.read_index(init_dir)["points"][0]["label"] == "那覇"
    cfg["points"] = [{"id": "tokyo", "label": "東京", "lat": 35.7, "lon": 139.7}]       # 設定から外した地点の古い画像は消える
    th.save_profiles("ecmwf", "2026010100", 24, _F(), cfg, data_dir=tmp_path / "d")
    for ft in (0, 6, 12, 18):
        th.save_profiles("ecmwf", "2026010100", ft, _F(), cfg, data_dir=tmp_path / "d")
    th.build("ecmwf", "2026010100", cfg, data_dir=tmp_path / "d", output_dir=tmp_path / "o", log=lambda m: None)
    assert not (init_dir / "th" / "naha.png").exists() and (init_dir / "th" / "tokyo.png").exists()


def test_build_skips_when_too_few_steps(tmp_path):
    cfg = {"points": [{"id": "naha", "label": "那覇", "lat": 26.2, "lon": 127.7}], "ptop": 300, "elements": ["dd"]}
    th.save_profiles("gfs", "2026010100", 0, _F(), cfg, data_dir=tmp_path / "d")
    assert th.build("gfs", "2026010100", cfg, data_dir=tmp_path / "d", output_dir=tmp_path / "o", log=lambda m: None) == 0


def test_dewpoint_depression_is_zero_when_saturated(tmp_path):
    cfg = {"points": [{"id": "naha", "label": "那覇", "lat": 26.2, "lon": 127.7}], "ptop": 300, "elements": ["dd"]}
    for ft in (0, 6):
        th.save_profiles("ecmwf", "2026010100", ft, _F(shift=40.0), cfg, data_dir=tmp_path / "d")   # 相対湿度100%
    fts, profs = th.load_profiles("ecmwf", "2026010100", "naha", tmp_path / "d")
    G = th._grid(fts, profs, 300)
    assert np.nanmax(G["dd"]) < 0.5 and np.nanmin(G["dd"]) >= 0.0                                  # 飽和の湿数は0（負にならない）


def test_english_fallback_without_cjk_font(tmp_path, monkeypatch):
    """日本語フォントが無い環境（CI の Ubuntu）でも、□にならないよう英語表記で描ける（label_en が使われる）。"""
    monkeypatch.setattr(th, "has_cjk", lambda: False)
    cfg = th.load_config(tmp_path / "none.json")
    assert [p["label_en"] for p in cfg["points"]] == ["Naha", "Fukuoka", "Tokyo"]          # 設定が無くても英語名がある
    pt = {"id": "naha", "label": "那覇", "label_en": "Naha", "lat": 26.2, "lon": 127.7}
    for ft in (0, 6, 12):
        th.save_profiles("gfs", "2026010100", ft, _F(), {"points": [pt]}, data_dir=tmp_path / "d")
    fts, profs = th.load_profiles("gfs", "2026010100", "naha", tmp_path / "d")
    out = tmp_path / "en.png"
    th.render_timeheight(fts, profs, datetime(2026, 1, 1), pt, str(out), model="GFS", ptop=300, elements=list(th.ELEMENTS))
    assert out.stat().st_size > 5000


def test_grid_handles_steps_with_different_levels(tmp_path):
    """GSM のようにステップで気圧面の数が違っても描ける（全ステップの層を合わせ、無い層は時間方向に補間）。"""
    cfg = {"points": [{"id": "naha", "label": "那覇", "lat": 26.2, "lon": 127.7}]}
    for ft in (0, 3, 6):
        F = _F()
        if ft == 3:
            F["p"][950] = {k: v.copy() for k, v in F["p"][925].items()}
        th.save_profiles("gsm", "2026010100", ft, F, cfg, data_dir=tmp_path)
    fts, profs = th.load_profiles("gsm", "2026010100", "naha", tmp_path)
    G = th._grid(fts, profs, 300)
    assert G["lv"][0] == 950 and G["u"].shape == (len(G["lv"]), 3) and np.isfinite(G["dd"]).any()
