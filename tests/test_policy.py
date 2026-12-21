import os
import time

from expance_server.policy import REPEAT_INFRINGER, AssetPolicy, main


def test_strikes_hide_then_suspend(tmp_path):
    pol = AssetPolicy(tmp_path / "asset_policy.json")
    assert pol.shareable("Ace") and not pol.suspended("Ace")
    assert pol.strike("ace", "notice 1") == 1
    assert not pol.shareable("ACE") and not pol.suspended("Ace")
    for _ in range(REPEAT_INFRINGER - 1):
        pol.strike("Ace")
    assert pol.suspended("Ace")
    assert "notice 1" in pol.record("Ace")["notes"][0]
    assert pol.clear("Ace") and pol.shareable("Ace") and not pol.clear("Ace")


def test_running_server_sees_cli_changes(tmp_path, capsys):
    path = tmp_path / "asset_policy.json"
    live = AssetPolicy(path)
    assert live.shareable("Ace")
    assert main(["--data-dir", str(tmp_path), "strike", "Ace", "--note", "x"]) == 0
    assert "1 strike" in capsys.readouterr().out
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 5))        # mtime granularity
    live._checked = time.monotonic() - 2                  # skip the 1 s throttle
    assert not live.shareable("Ace")
    main(["--data-dir", str(tmp_path), "list"])
    assert "ace" in capsys.readouterr().out


def test_corrupt_or_missing_file_is_harmless(tmp_path):
    path = tmp_path / "asset_policy.json"
    path.write_text("{not json")
    pol = AssetPolicy(path)
    assert pol.shareable("Ace")
    path.write_text('{"ace": {"strikes": "lots"}, "bob": 3}')
    pol.reload(force=True)
    assert pol.strikes("ace") == 0 and pol.shareable("bob")
    assert AssetPolicy(None).shareable("anyone")
