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


def test_settings_from_the_environment():
    env = {"EXPANCE_DATA_DIR": "/app/data", "EXPANCE_SITE_URL": "https://x.example",
           "EXPANCE_GAME_HOST": "x.example", "EXPANCE_GAME_PORT": "20002",
           "EXPANCE_MAX_PLAYERS": "8", "EXPANCE_TRAINING_DRONES": "", "EXPANCE_LOG_LEVEL": "DEBUG"}
    a = parse_args([], env)
    assert (a.data_dir, a.site_url, a.game_host, a.game_port) == \
        ("/app/data", "https://x.example", "x.example", 20002)
    assert (a.max_players, a.training_drones, a.log_level) == (8, 0, "DEBUG")
    assert parse_args(["--data-dir", "/d", "--game-port", "1"], env).data_dir == "/d"
    assert parse_args([], {}).data_dir is None and parse_args([], {}).game_port == 0


def test_bad_environment_values_are_rejected():
    import pytest
    for k, v in (("EXPANCE_MAX_PLAYERS", "lots"), ("EXPANCE_GAME_PORT", "70000"),
                 ("EXPANCE_WORLD", "mars")):
        with pytest.raises(SystemExit):
            parse_args([], {k: v})


def test_oidc_settings():
    env = {"EXPANCE_OIDC_ISSUER": "https://auth.example/realms/ccl",
           "EXPANCE_OIDC_CLIENT_ID": "app-expance", "EXPANCE_OIDC_CLIENT_SECRET": "s3cret"}
    a = parse_args([], env)
    assert a.oidc.issuer == "https://auth.example/realms/ccl"
    assert a.oidc.client_secret == "s3cret" and a.oidc.auth_method == "client_secret_basic"
    assert parse_args([], {}).oidc is None


def test_bad_oidc_settings_are_rejected():
    import pytest
    for env in ({"EXPANCE_OIDC_ISSUER": "https://auth.example/realms/ccl"},      # no client id
                {"EXPANCE_OIDC_ISSUER": "http://auth.example", "EXPANCE_OIDC_CLIENT_ID": "x"},
                {"EXPANCE_OIDC_ISSUER": "https://a.example", "EXPANCE_OIDC_CLIENT_ID": "x",
                 "EXPANCE_OIDC_TOKEN_AUTH_METHOD": "private_key_jwt"}):
        with pytest.raises(SystemExit):
            parse_args([], env)
