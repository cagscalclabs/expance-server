from expance_server.__main__ import parse_args


def test_defaults():
    a = parse_args([])
    assert (a.host, a.port, a.seed, a.max_players) == ("0.0.0.0", 7470, 7470, 16)


def test_overrides():
    a = parse_args(["--host", "127.0.0.1", "--port", "9000", "--seed", "5", "--max-players", "2"])
    assert (a.host, a.port, a.seed, a.max_players) == ("127.0.0.1", 9000, 5, 2)


def test_invalid_motd_rejected():
    import pytest
    with pytest.raises(SystemExit):
        parse_args(["--motd", "x" * 300])
    with pytest.raises(SystemExit):
        parse_args(["--motd", "tab\there"])


def test_web_flags():
    a = parse_args(["--http-port", "8081", "--site-url", "http://x/", "--stock-only"])
    assert (a.http_port, a.site_url, a.stock_only, a.no_http) == (8081, "http://x/", True, False)
    assert parse_args([]).http_port == 8080
