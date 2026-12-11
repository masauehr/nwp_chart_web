"""公開分の取り込み（publish.pull_many・remote_tip）のテスト。"""
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import publish  # noqa: E402


def test_pull_many_makes_one_worktree_and_copies_each_model(tmp_path, monkeypatch):
    """モデルが複数でも、取得・作業コピーは1回（ディスクへの書き込みを減らす）。"""
    wt = tmp_path / "wt"
    for name in ("ecmwf", "gfs"):
        (wt / "output" / name).mkdir(parents=True)
        (wt / "output" / name / "a.png").write_bytes(b"x")
    calls = {"fetch": 0, "worktree": 0, "remove": 0}
    monkeypatch.setattr(publish, "ROOT", tmp_path / "root")
    monkeypatch.setattr(publish, "fetch_tip", lambda r, b: calls.__setitem__("fetch", calls["fetch"] + 1) or "tip")
    monkeypatch.setattr(publish, "make_worktree", lambda tip: calls.__setitem__("worktree", calls["worktree"] + 1) or wt)
    monkeypatch.setattr(publish, "remove_worktree", lambda w, *a: calls.__setitem__("remove", calls["remove"] + 1))
    publish.pull_many("origin", "gh-pages", ["ecmwf", "aifs", "gfs"])     # aifs は公開側に無い
    assert calls == {"fetch": 1, "worktree": 1, "remove": 1}
    assert (tmp_path / "root" / "output" / "ecmwf" / "a.png").exists() and (tmp_path / "root" / "output" / "gfs" / "a.png").exists()
    assert not (tmp_path / "root" / "output" / "aifs").exists()


def test_remote_tip_parses_ls_remote(monkeypatch):
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=0, stdout="0123abcd\trefs/heads/gh-pages\n", stderr=""))
    assert publish.remote_tip("origin", "gh-pages") == "0123abcd"
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    assert publish.remote_tip("origin", "gh-pages") is None                  # ブランチが無い
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=128, stdout="", stderr="x"))
    assert publish.remote_tip("origin", "gh-pages") is None                  # ネットワーク失敗
