#!/usr/bin/env python
# coding: utf-8
"""ECMWF / GFS 天気図の一括作成CLI（取得 → 作図 → 一時データ削除 → manifest更新）。

使用例:
  python make_charts.py ecmwf --latest                      # 最新の揃った初期値を取得して作図（FT0〜72h、6時間毎）
  python make_charts.py gfs 2026110312 --max-ft 24          # 初期値指定
  python make_charts.py aifs --latest                       # ECMWFのAI予報モデル（6時間刻みのみ）
  python make_charts.py ecmwf --latest --interval 3 --jobs 3
  python make_charts.py gfs --latest --charts surf z500 --regions japan
  python make_charts.py --manifest-only                     # output/ を走査して manifest.json だけ更新
  python make_charts.py ? / -? / --?                        # ヘルプ

取得したGRIB2（必要な変数だけ、1ステップ ECMWF約20MB・GFS約40MB）は作図後に削除する（--keep-data で残す）。
サーバーに残るのは output/{model}/{初期値}/{地域}/{図種}_{FT}.png と manifest.json だけ。
"""
import argparse
import json
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import nwp_data
import nwp_charts
import gsm_source
import msm_source
import jra55_source
import timeheight

ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"


def parse_args():
    p = argparse.ArgumentParser(description="ECMWF / GFS / AIFS / GSM / MSM から天気図PNGを作成する",
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("model", nargs="?", choices=list(nwp_data.MODELS), help="ecmwf / gfs / aifs / gsm / msm / jra55（gsm・msm・jra55 はローカル専用）")
    p.add_argument("init_time", nargs="?", help="初期時刻 YYYYMMDDHH（UTC）。--latest 指定時は省略可")
    p.add_argument("--latest", action="store_true", help="必要な予報時間が全部揃った最新の初期値を自動検索する")
    p.add_argument("--max-ft", type=int, default=72, help="作成する最大予報時間[h]（既定: 72）")
    p.add_argument("--min-ft", type=int, default=0, help="作成する最小予報時間[h]（既定: 0）")
    p.add_argument("--interval", type=int, default=None,
                   help="FT間隔[h]（既定: モデルごと。GSMは3＝日本域0.125°が3時間毎、他は6）")
    p.add_argument("--charts", nargs="+", default=list(nwp_charts.CHARTS), choices=list(nwp_charts.CHARTS))
    p.add_argument("--regions", nargs="+", default=None, choices=list(nwp_charts.REGIONS),
                   help="地域（既定: そのモデルで作れる全地域）")
    p.add_argument("--data-dir", default=str(nwp_data.DEFAULT_DATA_DIR), help="取得GRIB2の置き場（既定: data/、GSMは data/gsm/。既存の gsm_chart_web/data/gsm も指定可）")
    p.add_argument("--jobs", type=int, default=2, help="作図の並列数（既定: 2）")
    p.add_argument("--dl-jobs", type=int, default=4, help="ダウンロードの並列数（既定: 4）")
    p.add_argument("--keep-data", action="store_true", help="作図後も取得GRIB2を残す（GSMは常に残す）")
    p.add_argument("--no-download", action="store_true", help="ダウンロードせず手元のファイルだけ使う")
    p.add_argument("--days", type=int, default=1, help="JRA-55 のみ: init_time から何日分（6時間毎）を作るか（既定: 1）")
    p.add_argument("--manifest-only", action="store_true", help="manifest.json の更新だけ行う")
    if any(a in sys.argv[1:] for a in ("?", "-?", "--?")):
        p.print_help()
        sys.exit(0)
    a = p.parse_args()
    if not a.manifest_only and not a.model:
        p.error("model（ecmwf / gfs / aifs / gsm）を指定してください")
    if a.interval is None and a.model:
        a.interval = nwp_data.default_interval(a.model)
    if a.regions is None and a.model:
        a.regions = nwp_charts.regions_for(a.model)
    if a.model and any(r not in nwp_charts.regions_for(a.model) for r in (a.regions or [])):
        p.error(f"{a.model} で作れない地域が含まれています（作れる地域: {' '.join(nwp_charts.regions_for(a.model))}）")
    return a


def _render_ft(args):
    """1つのFT分（全図種・全地域）を描画する。サブプロセスで実行される。"""
    model, init_s, ft, charts, regions, data_dir, interval, keep = args
    init = nwp_data.parse_init(init_s)
    d = Path(data_dir)
    cache = {}  # データ系統（GSMの main/rjp）ごとに1回だけ読む

    if model == "jra55":
        # JRA-55 は系列: init_s=開始時刻、ft=開始からの経過時間[h]。解析時刻のキャッシュ(npz)を読む
        valid_s = f"{init + timedelta(hours=ft):%Y%m%d%H}"
        F0 = jra55_source.load(valid_s, jra55_source.series_dir(init_s))
        if F0 is None:
            return ft, 0, "データなし"

        def fields(region):
            return F0
        path = None
    elif model == "msm":
        def fields(region):
            if "msm" not in cache:
                cache["msm"] = msm_source.load(init, ft, "rjp", d)
            return cache["msm"]
        path = None
    elif model == "gsm":
        def fields(region):
            src = nwp_charts.REGIONS[region].get("src", "main")
            if src not in cache:
                cache[src] = gsm_source.load(init, ft, src, d)
            return cache[src]
        path = None
    else:
        path = d / model / init_s / f"f{ft:03d}.grib2"
        if not path.exists():
            return ft, 0, "データなし"
        tp_prev, zero = None, False
        if model in nwp_data.ECMWF_LIKE:
            if ft - interval >= 1:
                tp_prev = d / model / init_s / f"tp_f{ft - interval:03d}.grib2"
            elif ft == interval:
                zero = True
        F0 = nwp_data.load_fields(model, path, tp_prev if tp_prev and tp_prev.exists() else None, interval, zero)

        def fields(region):
            return F0

    if model != "jra55":   # 時間高度断面図用に、設定した地点のプロファイルだけ保存する（追加の取得は無い）
        # GSM は全球(main)と日本域(rjp)で気圧面と格子が違う → 全ステップで同じ rjp（3時間毎・細かい）を使う
        for region in sorted(regions, key=lambda r: nwp_charts.REGIONS[r].get("src") != "rjp"):
            Fth = fields(region)
            if Fth is not None:
                try:
                    timeheight.save_profiles(model, init_s, ft, Fth)
                except Exception as e:
                    print(f"  時間高度プロファイル失敗: {model} {init_s} FT{ft}: {e!r}", flush=True)
                break

    n = 0
    for region in regions:
        F = fields(region)
        if F is None:
            continue  # この予報時間に、その地域のデータ系統が無い（例: GSMの全球は6時間毎）
        out = OUTPUT_DIR / model / init_s / region
        out.mkdir(parents=True, exist_ok=True)
        for chart in charts:
            if region not in nwp_charts.CHARTS[chart].get("regions", (region,)):
                continue  # 図種ごとに作る地域を限っている（容量のため。jet200・t300はアジア域のみ）
            if nwp_charts.CHARTS[chart].get("cloud") and F.get("no_cloud"):
                continue  # 雲量が無いデータ（JRA-55）では天気図は作らない
            if any(lv not in F["p"] for lv in nwp_charts.CHARTS[chart].get("levels", [])):
                continue  # このモデルに無い気圧面（ECMWF/AIFS/GSM全球の950hPa）はスキップ
            try:
                nwp_charts.render_chart(chart, region, F, init, ft, out / f"{chart}_{ft:03d}.png",
                                        model=nwp_data.MODELS[model]["label"], model_key=model)
                n += 1
            except Exception as e:  # 1枚の失敗で全体を止めない
                print(f"  失敗: {model} {init_s} FT{ft} {region}/{chart}: {e!r}", flush=True)
    if not keep and path is not None:  # GSM は Rjp を複数のFTで共有するため削除しない
        path.unlink(missing_ok=True)  # 作図が終わったら一時データを捨てる（ファイル単位で削除）
        if model in nwp_data.ECMWF_LIKE:
            (d / model / init_s / f"tp_f{ft - interval:03d}.grib2").unlink(missing_ok=True)
    return ft, n, "ok" if n else "データなし"


def write_manifest(output_dir=None, public_only=False):
    """output/ を走査して output/manifest.json を作る（Webアプリはこれを読む）。
    output_dir を渡すと、そのディレクトリ（公開用サイトの output/ など）を対象にする。
    public_only=True なら local_only のモデル（GSM）は、画像が出力先にあっても manifest に載せない（公開用）。"""
    out_dir = Path(output_dir) if output_dir else OUTPUT_DIR
    models = {}
    for model, info in nwp_data.MODELS.items():
        if public_only and info.get("local_only"):
            continue
        md = out_dir / model
        inits = []
        if md.is_dir():
            for d in sorted(md.iterdir(), reverse=True):
                if not (d.is_dir() and re.fullmatch(r"\d{10}", d.name)):
                    continue
                regions = {}
                for rd in sorted(d.iterdir()):
                    if not rd.is_dir() or rd.name not in nwp_charts.REGIONS:
                        continue
                    charts = {}
                    for f in rd.glob("*_*.png"):
                        m = re.fullmatch(r"(\w+?)_(\d{3})\.png", f.name)
                        if m and m.group(1) in nwp_charts.CHARTS:
                            charts.setdefault(m.group(1), []).append(int(m.group(2)))
                    if charts:
                        regions[rd.name] = {c: sorted(charts[c]) for c in nwp_charts.CHARTS if c in charts}   # 図種は高層→地上（CHARTSの順）
                if regions:
                    ent = {"init": d.name, "regions": regions}
                    th = timeheight.read_index(d)       # 時間高度断面図（地点ごとの画像 th/<id>.png）があれば載せる
                    if th:
                        ent["th"] = th
                    inits.append(ent)
        if inits:
            now = datetime.now(timezone.utc)
            legal = nwp_data.legal_text(model, now.year, now.strftime("%Y-%m-%d"))
            models[model] = {"label": info["label"], "credit": legal["short"], "notice": legal["notice"],
                             "license_url": legal["license_url"], "inits": inits}
            if info.get("analysis"):
                models[model]["analysis"] = True        # 再解析（JRA-55）: 「初期値」＝開始時刻、FT＝開始からの経過時間（画面の文言を変える）
    manifest = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "disclaimer": ("本サイトの図は、上記の元データを加工して本アプリが作図した参考図で、各提供元（ECMWF・NOAA/NCEP・気象庁）の公式な図ではなく、いかなる国・機関の公式予報でもありません。"
                       "予報は不確実性を含みます。防災・安全に関わる判断には、気象庁など公的機関の公式情報を使ってください。"
                       "図の内容や利用による損害について、本サイトの作成者は責任を負いません。"),
        "charts": {k: v["label"] for k, v in nwp_charts.CHARTS.items()},
        "regions": {k: v["label"] for k, v in nwp_charts.REGIONS.items()
                    if not (public_only and "models" in v and not any(m in v["models"] for m in nwp_data.public_models()))},
        "models": models,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = ", ".join("%s %d件" % (m, len(v["inits"])) for m, v in models.items()) or "画像なし"
    print("manifest.json 更新: " + summary, flush=True)


def build_jra55(a):
    """JRA-55 の有効時刻（init_time から --days 日分・6時間毎）を取得して作図する（FT0のみ）。"""
    try:
        times = jra55_source.times_from(a.init_time, a.days) if a.init_time else []
    except ValueError as e:
        print("エラー:", e, flush=True)
        return 2
    if not times:
        print("エラー: JRA-55 は有効時刻 YYYYMMDDHH（UTC・00/06/12/18時）を指定してください（--latest は使えません）", flush=True)
        return 2
    start = times[0]
    jra55_source.migrate_flat()
    ddir = jra55_source.series_dir(start)
    if a.no_download:
        ok = [t for t in times if jra55_source.have(t, ddir)]
    else:
        ok = jra55_source.fetch(times, data_dir=ddir, workers=max(1, a.dl_jobs), log=lambda m: print(m, flush=True))
    if not ok:
        print("JRA-55: 取得できた時刻がありません", flush=True)
        return 1
    print(f"jra55: 作図します（開始 {start}・{len(ok)} 時刻＝FT0〜{6 * (len(times) - 1)}h）", flush=True)
    d0 = datetime.strptime(start, "%Y%m%d%H")
    tasks = [("jra55", start, int((datetime.strptime(t, "%Y%m%d%H") - d0).total_seconds() // 3600),
              a.charts, a.regions, str(a.data_dir), 6, True) for t in ok]
    results = []
    if a.jobs > 1:
        with ProcessPoolExecutor(max_workers=a.jobs) as ex:
            for r in ex.map(_render_ft, tasks):
                results.append(r)
    else:
        results = [_render_ft(tk) for tk in tasks]
    total = sum(r[1] for r in results)
    print(f"完了(jra55): {total} 枚 → {OUTPUT_DIR / 'jra55'}", flush=True)
    return 0 if total else 1


RETRY_ROUNDS = 2      # 取得に失敗した予報時間を、同じ回の最後に取り直す回数
RETRY_WAIT_S = 30     # 取り直す前に待つ秒数（接続切断が続いているのを避ける）


def fetch_all(model, ft_list, dl, on_ready, ex, rounds=RETRY_ROUNDS, wait_s=RETRY_WAIT_S):
    """全予報時間を取得し、揃ったものから on_ready(ft) に渡す。揃わなかったものは最後に取り直す。

    dl(ft) は (ft, 状態) を返す。状態は "ok"（揃った）/"partial"（一部だけ取れた）/"fail"。
    取り直しても揃わない場合、"partial" は取れた分だけ作図し、"fail" はスキップする。
    """
    pending, partial = list(ft_list), set()
    for attempt in range(rounds + 1):
        if attempt:
            print(f"  {model}: 取得できなかった予報時間 {len(pending)} 個を {wait_s} 秒後に再取得"
                  f"（{attempt}/{rounds} 回目）", flush=True)
            time.sleep(wait_s)
        failed = []
        for f in as_completed([ex.submit(dl, ft) for ft in pending]):
            ft, state = f.result()
            if state == "ok":
                on_ready(ft)
                print(f"  {model} FT{ft}h 取得完了 → 作図開始", flush=True)
                continue
            failed.append(ft)
            if state == "partial":
                partial.add(ft)
        pending = sorted(failed)
        if not pending:
            return
    for ft in pending:
        if ft in partial:
            on_ready(ft)
            print(f"  {model} FT{ft}h は一部のみ取得 → 取れた分を作図", flush=True)
        else:
            print(f"  {model} FT{ft}h 取得失敗（スキップ）", flush=True)


def build(a):
    """1モデル・1初期値を作る。"""
    model = a.model
    if model == "jra55":
        return build_jra55(a)
    data_dir = Path(a.data_dir)
    if model in ("gsm", "msm") and a.data_dir == str(nwp_data.DEFAULT_DATA_DIR):
        data_dir = nwp_data.DEFAULT_DATA_DIR / model  # GSM・MSMは元のファイル名のまま data/<モデル>/ に置く（削除しない）
    if a.latest or not a.init_time:
        init = nwp_data.find_latest_complete(model, a.max_ft, a.interval)
        if init is None:
            print(f"{model}: FT{a.max_ft}hまで揃った初期値が見つかりません")
            return 1
        print(f"{model}: 最新初期値 {init:%Y-%m-%d %H}UTC", flush=True)
    else:
        init = nwp_data.parse_init(a.init_time)
    init_s = f"{init:%Y%m%d%H}"
    ft_list = list(range(a.min_ft, a.max_ft + 1, a.interval))

    def make_task(ft):
        return (model, init_s, ft, a.charts, a.regions, str(data_dir), a.interval, a.keep_data)

    def dl(ft):
        """1ステップ分を取得する。ECMWF系は降水の差分用に1つ前のステップの tp も取る。(ft, 状態) を返す。"""
        if model == "msm":
            return ft, "ok" if a.no_download or msm_source.fetch(init, ft, data_dir) else "fail"
        if model == "gsm":
            if a.no_download:
                return ft, "ok"
            srcs = {nwp_charts.REGIONS[r].get("src", "main") for r in a.regions}
            want = ("main" in srcs, "rjp" in srcs)
            if not gsm_source.fetch(init, ft, data_dir, *want):
                return ft, "fail"
            return ft, "ok" if gsm_source.is_fetched(init, ft, data_dir, *want) else "partial"
        if a.no_download:
            return ft, "ok" if (data_dir / model / init_s / f"f{ft:03d}.grib2").exists() else "fail"
        if nwp_data.fetch_subset(model, init, ft, data_dir) is None:
            return ft, "fail"
        if model in nwp_data.ECMWF_LIKE and ft - a.interval >= 1:
            if nwp_data.fetch_tp_only(init, ft - a.interval, data_dir, model) is None:
                return ft, "partial"
        return ft, "ok"

    # 取得と作図は「全ステップの取得が終わるまで待たず」重ねて進める:
    # 1ステップ取得できたらすぐ作図に回す（取得は別スレッド、作図は別プロセス）
    print(f"{model}: 取得と作図を並行して実行（FT {len(ft_list)} 個、必要な変数だけ取得）", flush=True)
    rounds = 0 if a.no_download else RETRY_ROUNDS
    results = []
    with ThreadPoolExecutor(max_workers=a.dl_jobs) as dl_ex:
        if a.jobs > 1:
            with ProcessPoolExecutor(max_workers=a.jobs) as rn_ex:
                # 作図プロセスは、ダウンロードのスレッドを動かす前に全部起動しておく。
                # macOSでは通信中のスレッドがある状態で子プロセスを起動(fork)するとデッドロックする
                for f in [rn_ex.submit(time.sleep, 0.5) for _ in range(a.jobs)]:
                    f.result()
                rn_futs = []
                fetch_all(model, ft_list, dl, lambda ft: rn_futs.append(rn_ex.submit(_render_ft, make_task(ft))),
                          dl_ex, rounds)
                results = [f.result() for f in rn_futs]
        else:
            fetch_all(model, ft_list, dl, lambda ft: results.append(_render_ft(make_task(ft))), dl_ex, rounds)
    total = sum(r[1] for r in results)
    try:   # 全ステップが済んだら、地点ごとの時間高度断面図を作る（失敗しても天気図の結果は変えない）
        timeheight.build(model, init_s, label=nwp_data.MODELS[model]["label"], log=lambda m: print(m, flush=True))
        timeheight.prune_data()
    except Exception as e:
        print(f"  時間高度断面図の作成に失敗: {e!r}", flush=True)
    for ft, n, msg in results:
        if msg != "ok":
            print(f"  FT{ft}: {msg}")
    print(f"完了({model}): {total} 枚 → {OUTPUT_DIR / model / init_s}", flush=True)
    return 0 if total else 1


def main():
    a = parse_args()
    if a.manifest_only:
        write_manifest()
        return
    rc = build(a)
    write_manifest()
    sys.exit(rc)


if __name__ == "__main__":
    main()
