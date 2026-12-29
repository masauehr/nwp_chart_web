"""取得に失敗した予報時間の取り直し（make_charts.fetch_all）と GSM の取得済み判定。"""
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gsm_source  # noqa: E402
from make_charts import fetch_all  # noqa: E402


def run(states, rounds=2):
    """states: {ft: [1回目の状態, 2回目, ...]}。(作図に回した順, 呼び出し回数) を返す。"""
    calls = {ft: 0 for ft in states}
    ready = []

    def dl(ft):
        s = states[ft][min(calls[ft], len(states[ft]) - 1)]
        calls[ft] += 1
        return ft, s

    with ThreadPoolExecutor(max_workers=2) as ex:
        fetch_all("msm", list(states), dl, ready.append, ex, rounds, wait_s=0)
    return ready, calls


def test_failed_ft_is_retried():
    ready, calls = run({33: ["ok"], 36: ["fail", "ok"], 39: ["ok"]})
    assert sorted(ready) == [33, 36, 39] and ready[-1] == 36
    assert calls == {33: 1, 36: 2, 39: 1}


def test_gives_up_after_rounds():
    ready, calls = run({36: ["fail"]})
    assert ready == [] and calls[36] == 3


def test_partial_is_rendered_once_after_retries():
    ready, calls = run({36: ["partial"], 39: ["partial", "ok"], 42: ["partial", "fail"]})
    assert sorted(ready) == [36, 39, 42]
    assert calls == {36: 3, 39: 2, 42: 3}


def test_no_retry_when_rounds_zero():
    assert run({36: ["fail", "ok"]}, rounds=0) == ([], {36: 1})


def test_gsm_is_fetched(tmp_path):
    init = datetime(2026, 12, 29, 12)
    (tmp_path / gsm_source.gsm_filename(init, 6)).write_bytes(b"x")
    assert gsm_source.is_fetched(init, 6, tmp_path, True, False)
    assert not gsm_source.is_fetched(init, 6, tmp_path, True, True)    # 日本域が無い
    assert not gsm_source.is_fetched(init, 12, tmp_path, True, False)
