"""公開分の取り込み（publish.pull_many・remote_tip）のテスト。"""
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import publish  # noqa: E402


def _site(tmp_path):
    """公開ブランチ（gh-pages）相当の origin と、それを手元で fetch するクローンを作る。作業用リポジトリ work から公開を更新する。"""
    origin, work, clone = tmp_path / "origin.git", tmp_path / "work", tmp_path / "clone"

    def sh(cwd, *a):
        r = subprocess.run(list(a), cwd=cwd, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    sh(tmp_path, "git", "clone", "-q", str(origin), str(work))
    sh(work, "git", "config", "user.email", "t"), sh(work, "git", "config", "user.name", "t")
    (work / "a.txt").write_text("m")
    sh(work, "git", "add", "."), sh(work, "git", "commit", "-q", "-m", "m"), sh(work, "git", "push", "-q", "origin", "main")
    sh(tmp_path, "git", "clone", "-q", str(origin), str(clone))

    def publish_site(files, msg="p"):
        """files は {相対パス: バイト列}。履歴なしの単独コミットで gh-pages を更新する（実際の公開と同じ）。"""
        sh(work, "git", "checkout", "-q", "--orphan", "gp")
        sh(work, "git", "rm", "-rqf", "--cached", ".")
        for old in work.glob("output"):
            shutil.rmtree(old)
        for rel, data in files.items():
            f = work / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
        sh(work, "git", "add", "-A", "output"), sh(work, "git", "commit", "-q", "-m", msg)
        sh(work, "git", "push", "-q", "-f", "origin", "gp:gh-pages")
        sh(work, "git", "checkout", "-qf", "main"), sh(work, "git", "branch", "-qD", "gp")
    return clone, publish_site


def test_pull_many_writes_only_new_or_changed_files(tmp_path, monkeypatch, capsys):
    """差分の取り込み: 2回目は何も書かず、新しい初期値・内容が変わった画像だけを書く。初期値以外のフォルダ・取り込み対象外のモデルには触れない。"""
    clone, publish_site = _site(tmp_path)
    monkeypatch.setattr(publish, "ROOT", clone)
    site = {"output/ecmwf/2026121000/asia/a.png": b"A" * 1000, "output/ecmwf/2026121000/asia/b.png": b"B" * 1000,
            "output/gfs/2026121000/x.png": b"X" * 500, "output/ecmwf/manifest.json": b"{}", "output/gsm/2026121000/g.png": b"G"}
    publish_site(site)
    publish.pull_many("origin", "gh-pages", ["ecmwf", "gfs", "nodata"])
    out = clone / "output"
    assert (out / "ecmwf/2026121000/asia/a.png").read_bytes() == b"A" * 1000 and (out / "gfs/2026121000/x.png").exists()
    assert not (out / "ecmwf/manifest.json").exists() and not (out / "gsm").exists()          # 初期値の下だけ・指定した名前だけ
    msg = capsys.readouterr().out
    assert "新規・更新 2 枚" in msg and "nodata がありません" in msg
    (out / "gsm").mkdir()
    (out / "gsm" / "local.png").write_bytes(b"L")                                              # ローカル専用データ
    mtime = (out / "ecmwf/2026121000/asia/a.png").stat().st_mtime_ns
    publish.pull_many("origin", "gh-pages", ["ecmwf"])
    assert "新規・更新 0 枚" in capsys.readouterr().out and (out / "ecmwf/2026121000/asia/a.png").stat().st_mtime_ns == mtime   # 変化なし＝書かない
    site["output/ecmwf/2026121012/asia/a.png"] = b"N" * 1000                                   # 新しい初期値
    site["output/ecmwf/2026121000/asia/b.png"] = b"b" * 1000                                   # 同じ名前で内容が変わった（作り直し）
    publish_site(site, "p2")
    publish.pull_many("origin", "gh-pages", ["ecmwf"])
    assert "新規・更新 2 枚" in capsys.readouterr().out
    assert (out / "ecmwf/2026121012/asia/a.png").read_bytes() == b"N" * 1000 and (out / "ecmwf/2026121000/asia/b.png").read_bytes() == b"b" * 1000
    assert (out / "ecmwf/2026121000/asia/a.png").stat().st_mtime_ns == mtime and (out / "gsm" / "local.png").exists()
    assert not list(out.rglob("*.tmp"))


def test_pull_many_reports_missing_branch(tmp_path, monkeypatch, capsys):
    clone, _ = _site(tmp_path)
    monkeypatch.setattr(publish, "ROOT", clone)
    assert publish.pull_many("origin", "gh-pages", ["ecmwf"]) == 0                           # 公開ブランチが無い
    assert "まだありません" in capsys.readouterr().out


def test_remote_tip_parses_ls_remote(monkeypatch):
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=0, stdout="0123abcd\trefs/heads/gh-pages\n", stderr=""))
    assert publish.remote_tip("origin", "gh-pages") == "0123abcd"
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    assert publish.remote_tip("origin", "gh-pages") is None                  # ブランチが無い
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=128, stdout="", stderr="x"))
    assert publish.remote_tip("origin", "gh-pages") is None                  # ネットワーク失敗


def test_fetch_tip_missing_branch_is_none_but_failure_raises(tmp_path, monkeypatch):
    """ブランチが無いときだけ None。通信の失敗は例外にして、取り込めないまま公開しない。"""
    clone, publish_site = _site(tmp_path)
    monkeypatch.setattr(publish, "ROOT", clone)
    monkeypatch.setattr(publish.time, "sleep", lambda s: None)
    assert publish.fetch_tip("origin", "gh-pages") is None
    publish_site({"output/ecmwf/2026121000/a.png": b"A"})
    assert len(publish.fetch_tip("origin", "gh-pages")) == 40
    with pytest.raises(RuntimeError):
        publish.pull_many(str(tmp_path / "nowhere.git"), "gh-pages", ["ecmwf"])


def test_git_timeout_raises(tmp_path, monkeypatch):
    """git が終わらないときは、時間制限で子プロセスごと止めて例外にする。"""
    monkeypatch.setattr(publish, "ROOT", tmp_path)
    with pytest.raises(RuntimeError, match="終わりません"):
        publish.git("-c", "alias.wait=!sleep 30", "wait", timeout=1)
