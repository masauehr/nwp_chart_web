"""公開分の取り込み（publish.pull_many・remote_tip）のテスト。"""
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import publish  # noqa: E402


def test_pull_many_clones_once_into_a_temp_dir_and_cleans_up(tmp_path, monkeypatch):
    """取り込みは一時ディレクトリへ1回だけクローンして、終わったら捨てる（作業中の .git に何も溜めない）。"""
    clones = []

    def fake_git(*args, **kw):
        if args[0] == "remote":
            return NS(returncode=0, stdout="https://example.invalid/site.git\n", stderr="")
        assert args[0] == "clone" and "--depth" in args and args[args.index("--depth") + 1] == "1"
        dest = Path(args[-1])
        clones.append(dest)
        for name in ("ecmwf", "gfs"):
            (dest / "output" / name).mkdir(parents=True)
            (dest / "output" / name / "a.png").write_bytes(b"x")
        return NS(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(publish, "ROOT", tmp_path / "root")
    monkeypatch.setattr(publish, "git", fake_git)
    publish.pull_many("origin", "gh-pages", ["ecmwf", "missing", "gfs"])      # missing は公開側に無い
    assert len(clones) == 1 and not clones[0].exists() and not clones[0].parent.exists()   # 一時ディレクトリは残らない
    assert (tmp_path / "root" / "output" / "ecmwf" / "a.png").exists() and (tmp_path / "root" / "output" / "gfs" / "a.png").exists()
    assert not (tmp_path / "root" / "output" / "missing").exists()


def test_pull_many_reports_clone_failure_without_raising(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(publish, "ROOT", tmp_path / "root")
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=128 if a[0] == "clone" else 0, stdout="u\n", stderr="x"))
    assert publish.pull_many("origin", "gh-pages", ["ecmwf"]) == 0
    assert "取得できません" in capsys.readouterr().out


def test_remote_tip_parses_ls_remote(monkeypatch):
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=0, stdout="0123abcd\trefs/heads/gh-pages\n", stderr=""))
    assert publish.remote_tip("origin", "gh-pages") == "0123abcd"
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    assert publish.remote_tip("origin", "gh-pages") is None                  # ブランチが無い
    monkeypatch.setattr(publish, "git", lambda *a, **k: NS(returncode=128, stdout="", stderr="x"))
    assert publish.remote_tip("origin", "gh-pages") is None                  # ネットワーク失敗
