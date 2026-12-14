#!/usr/bin/env python
# coding: utf-8
"""特定地点の時間高度断面図（横軸=予報有効時刻、縦軸=気圧）を、天気図の作図と一緒に常時作る。

方式（容量・取得量を増やさない）:
  1. make_charts の各ステップ（FT）で、すでに読み込んだ格子データ F から、設定した地点の鉛直プロファイル
     （気温・相対湿度・風・ω・地表気圧）だけを小さな JSON にして data/th/<モデル>/<初期値>/fNNN.json に残す。
     → 追加のダウンロードは無い（自動更新の気圧面 nwp_data.PLEVELS をそのまま使う）。
  2. 全ステップが終わったら build() が、地点ごとに1枚の PNG（output/<モデル>/<初期値>/th/<地点ID>.png）を作る。
     同じ場所に index.json（地点名・緯度経度・要素）も置く。manifest.json にも載せて、web/timeheight.html が読む。
  設定は timeheight_config.json（地点・上端の気圧・要素）。無ければ下の DEFAULT_CONFIG。
  容量が増えすぎたら points を1つ（那覇のみ）にする。公開サイトの画像は初期値ごとに th/ ごと入れ替わる。

主な要素: 色=湿数（T−Td。3℃以下が湿潤）／青線=上昇流（ω<0）／赤線=相当温位／灰線=気温（0℃は太線）／風矢羽。
水蒸気は信頼できる 300hPa 以下だけ描く（xsection.py と同じ扱い）。
"""
import json
import os
import re
from datetime import timedelta
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
TH_DATA_DIR = ROOT / "data" / "th"
OUTPUT_DIR = ROOT / "output"
KT = 1.94384

ELEMENTS = {"dd": "湿数（色）", "omega": "上昇流ω（青線）", "theta": "温位（黒線）", "ept": "相当温位（赤線）",
            "t": "気温（灰線・0℃太線）", "wind": "風矢羽"}
PTOPS = (200, 250, 300, 400, 500, 600, 700)   # 表示する高度の上端[hPa]（水蒸気は300hPa以下だけ描く）

DEFAULT_CONFIG = {
    "points": [
        {"id": "naha", "label": "那覇", "label_en": "Naha", "lat": 26.21, "lon": 127.69},
        {"id": "fukuoka", "label": "福岡", "label_en": "Fukuoka", "lat": 33.59, "lon": 130.40},
        {"id": "tokyo", "label": "東京", "label_en": "Tokyo", "lat": 35.69, "lon": 139.69},
    ],
    "ptop": 300,
    "elements": ["dd", "omega", "ept", "wind"],
}
FONT = ["Hiragino Sans", "Noto Sans CJK JP", "IPAGothic", "IPAexGothic", "Arial Unicode MS", "DejaVu Sans"]   # 日本語が出る順（Mac→Linux。nwp_xsection_api と同じ）
CJK_FONTS = ("Hiragino Sans", "Noto Sans CJK JP", "IPAGothic", "IPAexGothic", "Arial Unicode MS")
ELEMENTS_EN = {"dd": "Dew-point depression", "omega": "Omega", "theta": "Theta", "ept": "Theta-e", "t": "Temperature", "wind": "Wind"}


def has_cjk():
    """日本語フォントがあるか。無い環境（CI の Ubuntu など）では日本語が□になるので、英語表記へ切り替える。"""
    from matplotlib import font_manager as fm
    names = {f.name for f in fm.fontManager.ttflist}
    return any(n in names for n in CJK_FONTS)


def load_config(path=None):
    """設定を読む。ファイルが無い・壊れているときは既定（3地点）。不正な項目は既定へ戻す（作図を止めない）。"""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    p = Path(path or os.environ.get("NWP_TH_CONFIG") or ROOT / "timeheight_config.json")
    try:
        user = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    pts = []
    for x in user.get("points", []) if isinstance(user.get("points"), list) else []:
        try:
            pid = str(x["id"])
            lat, lon = float(x["lat"]), float(x["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        if re.fullmatch(r"[A-Za-z0-9_]+", pid) and -15 <= lat <= 82 and 50 <= lon <= 185:   # ファイル名になるので英数字のみ。範囲は nwp_data.CROP
            pts.append({"id": pid, "label": str(x.get("label") or pid), "label_en": str(x.get("label_en") or pid.title()), "lat": lat, "lon": lon})
    if "points" in user:
        cfg["points"] = pts                 # 空リストなら作らない（機能を止める）
    if user.get("ptop") in PTOPS:
        cfg["ptop"] = user["ptop"]
    els = [e for e in user.get("elements", cfg["elements"]) if e in ELEMENTS]
    cfg["elements"] = [e for e in ELEMENTS if e in els]
    return cfg


# ---------------------------------------------------------------- 1. プロファイルの抽出・保存

def _point(arr, lats, lons, lat, lon):
    """2次元場から地点の値（双一次補間）。"""
    from xsection import _sample
    return float(_sample(arr, lats, lons, np.array([lat]), np.array([lon]))[0])


def _box_mean(arr, lats, lons, lat, lon, n=2):
    """地点まわり ±n 格子の平均（ω は細かいノイズが多いので平滑化）。"""
    i = int(np.clip(round((lat - lats[0]) / (lats[1] - lats[0])), 0, len(lats) - 1))
    j = int(np.clip(round(((lon - lons[0]) % 360.0) / (lons[1] - lons[0])), 0, len(lons) - 1))
    return float(np.nanmean(arr[max(i - n, 0):i + n + 1, max(j - n, 0):j + n + 1]))


def extract_profile(F, lat, lon):
    """格子データ F から、地点の鉛直プロファイル（気圧は大きい順）を返す。"""
    lats, lons = F["lats"], F["lons"]
    levels = sorted(F["p"], reverse=True)
    prof = {"levels": [float(l) for l in levels], "sp": _point(F["sp"], lats, lons, lat, lon)}
    for k in ("t", "r", "u", "v"):
        prof[k] = [_point(F["p"][l][k], lats, lons, lat, lon) for l in levels]
    prof["w"] = [_box_mean(F["p"][l]["w"], lats, lons, lat, lon) for l in levels]
    return prof


def save_profiles(model, init_s, ft, F, cfg=None, data_dir=None):
    """設定した全地点のプロファイルを1ファイルに保存する。地点が無い設定なら何もしない。"""
    cfg = cfg or load_config()
    if not cfg["points"] or not F.get("p"):
        return None
    d = Path(data_dir or TH_DATA_DIR) / model / init_s
    d.mkdir(parents=True, exist_ok=True)
    out = {p["id"]: extract_profile(F, p["lat"], p["lon"]) for p in cfg["points"]}
    path = d / f"f{ft:03d}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out), encoding="utf-8")
    tmp.replace(path)
    return path


def load_profiles(model, init_s, pid, data_dir=None):
    """保存済みの全ステップから、地点 pid の (ft のリスト, プロファイルのリスト) を返す（FT順）。"""
    d = Path(data_dir or TH_DATA_DIR) / model / init_s
    fts, profs = [], []
    for f in sorted(d.glob("f*.json")):
        m = re.fullmatch(r"f(\d{3})\.json", f.name)
        if not m:
            continue
        try:
            prof = json.loads(f.read_text(encoding="utf-8")).get(pid)
        except (OSError, ValueError):
            continue
        if prof:
            fts.append(int(m.group(1)))
            profs.append(prof)
    return fts, profs


# ---------------------------------------------------------------- 2. 時間高度断面図の作図

def _grid(fts, profs, ptop, dt=1.0, nz=60):
    """ステップごとのプロファイルを、(層, 時間) の細かい格子へ補間する（時間は線形、鉛直は log 気圧で線形）。
    地面より下・300hPaより上の水蒸気（湿数・相当温位）は NaN。"""
    from xsection import _dewpoint, _ept
    fts = np.asarray(fts, dtype=float)
    lv = np.array(sorted({l for p in profs for l in p["levels"]}, reverse=True))     # ステップで層の数が違ってもよいように、全ステップの層を合わせる
    lv = lv[lv >= ptop]
    if len(lv) < 2:
        raise ValueError(f"上端 {ptop}hPa までの気圧面が2層未満です")
    def column(p, k):                                   # そのステップに無い層は NaN（時間方向の補間で埋まる）
        have = dict(zip(p["levels"], p[k]))
        return [have.get(l, np.nan) for l in lv]
    A = {k: np.array([column(p, k) for p in profs]).T for k in ("t", "r", "u", "v", "w")}   # (層, 時間)
    sp = np.array([p["sp"] for p in profs])
    below = lv[:, None] > sp[None, :]
    wet = (lv >= 300)[:, None]                                                                  # 水蒸気が信頼できる層
    t, r = A["t"], np.clip(A["r"], 0.0, 100.0)
    td = _dewpoint(t, r)
    A["dd"] = np.where(wet, np.maximum(t - td, 0.0), np.nan)                                    # 湿数（飽和付近の負値は0）
    A["ept"] = np.full_like(t, np.nan)
    for i, p in enumerate(lv):
        if p >= 300:
            A["ept"][i] = _ept(p, t[i], td[i])
    A["theta"] = (t + 273.15) * (1000.0 / lv[:, None]) ** 0.2857                                # 温位 [K]（全層）
    for k in ("t", "dd", "ept", "theta", "w", "u", "v"):
        A[k] = np.where(below, np.nan, A[k])
    tt = np.arange(fts[0], fts[-1] + 0.01, dt) if len(fts) > 1 else fts
    lf = np.exp(np.linspace(np.log(lv.max()), np.log(lv.min()), nz))
    G = {}
    for k in ("dd", "ept", "theta", "t", "w"):
        T = np.full((len(lv), len(tt)), np.nan)                        # まず時間方向（層ごと。NaN は除いて補間）
        for i in range(len(lv)):
            ok = np.isfinite(A[k][i])
            if ok.sum() >= 2:
                T[i] = np.interp(tt, fts[ok], A[k][i][ok], left=np.nan, right=np.nan)
            elif ok.sum() == 1 and len(fts) == 1:
                T[i] = A[k][i][ok][0]
        Z = np.full((nz, len(tt)), np.nan)                             # 次に鉛直方向（log 気圧）
        la = np.log(lv)[::-1]
        for j in range(len(tt)):
            ok = np.isfinite(T[::-1, j])
            if ok.sum() >= 2:
                Z[:, j] = np.interp(np.log(lf)[::-1], la[ok], T[::-1, j][ok], left=np.nan, right=np.nan)[::-1]
        sp_t = np.interp(tt, fts, sp) if len(fts) > 1 else np.full(len(tt), sp[0])
        G[k] = np.where(lf[:, None] > sp_t[None, :], np.nan, Z)
    G.update(tt=tt, lf=lf, lv=lv, fts=fts, sp=np.interp(tt, fts, sp) if len(fts) > 1 else np.full(len(tt), sp[0]),
             u=A["u"] * KT, v=A["v"] * KT)
    return G


def _halo(cs, w=1.6):
    """等値線に白い縁取りを付ける（濃い色塗りの上でも線が埋もれないように）。"""
    import matplotlib.patheffects as pe
    for col in cs.collections if hasattr(cs, "collections") else [cs]:
        col.set_path_effects([pe.Stroke(linewidth=col.get_linewidth()[0] + w * 0.5, foreground="white", alpha=0.85), pe.Normal()])


def render_timeheight(fts, profs, init, point, outpath, model="", ptop=300, elements=None, quantize=True):
    """時間高度断面図を1枚描いて outpath へ保存する。point は {"label","lat","lon"}。"""
    import matplotlib
    import matplotlib.pyplot as plt
    from matplotlib.colors import BoundaryNorm, ListedColormap
    import nwp_charts as nc
    els = [e for e in ELEMENTS if e in (elements or DEFAULT_CONFIG["elements"])]
    ja = has_cjk()                                   # 日本語フォントが無ければ英語表記（文字化けさせない）
    def T(j, e):
        return j if ja else e
    G = _grid(fts, profs, ptop)
    tt, lf = G["tt"], G["lf"]
    W, H = 11.0, 6.4
    fig = plt.figure(figsize=(W, H), dpi=nc.DPI)
    ax = fig.add_axes([0.07, 0.12, 0.72, 0.76])
    X, Y = np.meshgrid(tt, lf)
    cf = None
    if "dd" in els:
        # 湿数: 3℃以下が湿潤（緑。濃いほど飽和に近い）。乾燥は黄〜橙。5〜9℃は塗らない
        levels = [0, 1, 2, 3, 5, 9, 15, 100]
        cols = ["#1b7837", "#5aae61", "#a6dba0", "#e3f3dc", "#ffffff", "#fdf6cc", "#fae59a"]
        dd = np.ma.masked_invalid(G["dd"])
        cf = ax.contourf(X, Y, np.clip(dd, 0, 99), levels=levels, colors=cols, alpha=0.8, extend="neither", zorder=1)
        cs = ax.contour(X, Y, dd, levels=[3], colors="#14602a", linewidths=1.6, zorder=3)     # 湿潤域の縁
        ax.clabel(cs, fmt="%d℃", fontsize=7, inline=True)
    ax.fill_between(tt, G["sp"], 1100, color="#9a8f80", zorder=6)                              # 地面
    if "t" in els:
        tc = np.ma.masked_invalid(G["t"])
        c = ax.contour(X, Y, tc, levels=np.arange(-80, 41, 5), colors="#777777", linewidths=0.6, zorder=2)
        ax.clabel(c, c.levels[::2], fmt="%d", fontsize=6, inline=True)
        if np.nanmin(tc) < 0 < np.nanmax(tc):
            ax.contour(X, Y, tc, levels=[0], colors="#3a3a3a", linewidths=1.8, zorder=2)
    if "theta" in els:
        th_ = np.ma.masked_invalid(G["theta"])
        c = ax.contour(X, Y, th_, levels=np.arange(252, 450, 3), colors="k", linewidths=1.2, zorder=3)
        ax.clabel(c, c.levels[1::2], fmt="%d", fontsize=7, inline=True)
    if "ept" in els:
        ep = np.ma.masked_invalid(G["ept"])
        if ep.count():
            c = ax.contour(X, Y, ep, levels=np.arange(252, 450, 6), colors="#d00000", linewidths=1.0, zorder=3)   # 6Kおき（3Kだと鉛直に詰まって見にくい）
            _halo(c)
            ax.clabel(c, fmt="%d", fontsize=7, inline=True)
    if "omega" in els:
        om = np.ma.masked_invalid(G["w"])
        lv_up = [v for v in (-40, -20, -10, -5) if np.nanmin(om) < v]
        if lv_up:
            c = ax.contour(X, Y, om, levels=lv_up, colors="#1f4fd8", zorder=4, negative_linestyles="solid",
                           linewidths=[0.7 if v == -5 else 1.6 for v in lv_up])               # 弱い上昇流（−5）は細線
            _halo(c)
            ax.clabel(c, fmt="%d", fontsize=7, inline=True)
    if "wind" in els:
        step = max(1, int(round(6 / (fts[1] - fts[0])))) if len(fts) > 1 else 1               # 6時間おきの時刻に矢羽
        ax.barbs(G["fts"][::step], G["lv"], G["u"][:, ::step], G["v"][:, ::step], length=5.0, linewidth=0.6, color="k", zorder=7)   # 風は元のステップの列
    ax.set_yscale("log")
    pbot = min(1000.0, float(G["lv"].max()) * 1.04)          # 下端は最下層の少し下（ECMWFは925hPaが最下層。空白を作らない）
    ax.set_ylim(pbot, ptop)
    ticks = [t for t in (1000, 925, 850, 700, 600, 500, 400, 300, 250, 200) if ptop - 1 <= t <= pbot + 1]
    ax.set_yticks(ticks)
    ax.set_yticklabels([str(t) for t in ticks])
    ax.minorticks_off()
    ax.set_ylabel("Pressure (hPa)")
    ax.set_xlim(tt[0], tt[-1])
    xt = np.arange(0, tt[-1] + 0.1, 12 if tt[-1] > 36 else 6)
    ax.set_xticks(xt)
    ax.set_xticklabels([(f"{(init + timedelta(hours=float(h))):%d日%H}Z" if ja else f"{(init + timedelta(hours=float(h))):%d/%H}Z")
                        for h in xt], fontsize=8, family=FONT)
    ax.set_xlabel(T("有効時刻（UTC）", "Valid time (UTC)"), family=FONT)
    ax.grid(alpha=0.25)
    for h in xt:                                                                                # 日付変わり目（UTC 0時）を強調
        if (init + timedelta(hours=float(h))).hour == 0:
            ax.axvline(h, color="#666666", lw=0.9, alpha=0.6, zorder=5)
    legend = []
    if "dd" in els:
        legend.append(T("色: 湿数 T−Td (℃)\n  緑=湿潤(≦3℃) 黄〜橙=乾燥\n  緑太線: 3℃", "Color: T-Td (C)\n  green=moist (<=3C)\n  yellow/orange=dry\n  bold green: 3C"))
    if "omega" in els:
        legend.append(T("青線: 上昇流 ω (hPa/h)\n  （負=上昇）", "Blue: omega (hPa/h)\n  (negative=ascent)"))
    if "theta" in els:
        legend.append(T("黒線: 温位 (K)", "Black: theta (K)"))
    if "ept" in els:
        legend.append(T("赤線: 相当温位 (K)", "Red: theta-e (K)"))
    if "t" in els:
        legend.append(T("灰線: 気温 (℃)・太線=0℃", "Gray: temperature (C)\n  bold=0C"))
    if "wind" in els:
        legend.append(T("矢羽: 風 (kt)", "Barbs: wind (kt)"))
    legend.append(T("※水蒸気は300hPa以下のみ", "* moisture: 300hPa and below only"))
    fig.text(0.81, 0.86, "\n\n".join(legend), fontsize=8, va="top", family=FONT)
    if cf is not None:
        cax = fig.add_axes([0.81, 0.14, 0.16, 0.016])
        cb = fig.colorbar(cf, cax=cax, orientation="horizontal", ticks=[0, 1, 2, 3, 5, 9, 15])
        cb.set_label(T("湿数 (℃)", "T-Td (C)"), fontsize=7, family=FONT)
        cb.ax.tick_params(labelsize=6)
    name = point["label"] if ja else (point.get("label_en") or str(point.get("id", "")).title() or "Point")
    fig.text(0.07, 0.945, f"{name} ({point['lat']:.2f}N, {point['lon']:.2f}E) " + T("時間高度断面図", "Time-height section"),
             fontsize=14, family=FONT, va="center")
    if ja:
        sub = "・".join(ELEMENTS[e].split("（")[0] for e in els) + f"　上端{ptop}hPa　格子点の値を補間"
    else:
        sub = ", ".join(ELEMENTS_EN[e] for e in els) + f"   top {ptop}hPa   interpolated from grid points"
    fig.text(0.07, 0.91, sub, fontsize=8, color="#555555", family=FONT, va="center")
    fig.text(0.006, 0.012, f"{model} INIT:{init:%m/%d %H:%M}(UTC)".strip(), fontsize=9, va="bottom")
    fig.savefig(outpath, dpi=nc.DPI)
    plt.close(fig)
    if quantize:
        nc._quantize_png(outpath)


# ---------------------------------------------------------------- 3. 初期値ごとの一括作成

def build(model, init_s, cfg=None, data_dir=None, output_dir=None, label=None, log=print):
    """保存済みプロファイルから、設定した全地点の PNG と index.json を作る。作れた地点数を返す。"""
    import nwp_data
    cfg = cfg or load_config()
    if not cfg["points"]:
        return 0
    init = nwp_data.parse_init(init_s)
    out = Path(output_dir or OUTPUT_DIR) / model / init_s / "th"
    label = label or nwp_data.MODELS[model]["label"]
    made = []
    for pt in cfg["points"]:
        fts, profs = load_profiles(model, init_s, pt["id"], data_dir)
        if len(fts) < 2:
            log(f"  時間高度断面図 {pt['label']}: プロファイルが2ステップ未満（スキップ）")
            continue
        out.mkdir(parents=True, exist_ok=True)
        try:
            render_timeheight(fts, profs, init, pt, out / f"{pt['id']}.png", model=label,
                              ptop=cfg["ptop"], elements=cfg["elements"])
            made.append(pt)
        except Exception as e:                               # 1地点の失敗で全体を止めない
            log(f"  時間高度断面図 失敗: {model} {init_s} {pt['id']}: {e!r}")
    if made:
        # 取り除いた地点の古い画像を残さない（設定から外した地点は次の更新で消える）
        keep = {f"{p['id']}.png" for p in made}
        for f in out.glob("*.png"):
            if f.name not in keep:
                f.unlink()
        (out / "index.json").write_text(json.dumps(
            {"points": [{"id": p["id"], "label": p["label"], "lat": p["lat"], "lon": p["lon"]} for p in made],
             "elements": cfg["elements"], "ptop": cfg["ptop"], "ft_max": max(fts)}, ensure_ascii=False), encoding="utf-8")
        log(f"  時間高度断面図: {len(made)} 地点 → {out}")
    return len(made)


def read_index(init_dir):
    """初期値のディレクトリの th/index.json を読む（manifest 用）。無ければ None。"""
    try:
        j = json.loads((Path(init_dir) / "th" / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pts = [p for p in j.get("points", []) if (Path(init_dir) / "th" / f"{p['id']}.png").exists()]
    return {"points": pts, "ft_max": j.get("ft_max")} if pts else None


def prune_data(keep_days=4, data_dir=None):
    """古い初期値のプロファイル（data/th/）を消す（小さいが溜めない）。.keep の付いた初期値は output 側を見て残す。"""
    from datetime import datetime
    border = datetime.utcnow() - timedelta(days=keep_days)
    root = Path(data_dir or TH_DATA_DIR)
    for md in root.glob("*") if root.is_dir() else []:
        for d in md.glob("*"):
            if re.fullmatch(r"\d{10}", d.name) and datetime.strptime(d.name, "%Y%m%d%H") < border \
                    and not (OUTPUT_DIR / md.name / d.name / ".keep").exists():
                for f in d.glob("*.json"):
                    f.unlink()
                try:
                    d.rmdir()
                except OSError:
                    pass
