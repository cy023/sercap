from pathlib import Path

import pytest

from sercap.config import default_log_dir, load_config


def test_default_log_dir_per_platform(tmp_path: Path) -> None:
    linux_xdg = default_log_dir("linux", {"XDG_STATE_HOME": str(tmp_path / "xdg")}, home=tmp_path)
    assert linux_xdg == tmp_path / "xdg" / "sercap" / "logs"

    linux_fallback = default_log_dir("linux", {}, home=tmp_path)
    assert linux_fallback == tmp_path / ".local" / "state" / "sercap" / "logs"

    win_env = default_log_dir("win32", {"LOCALAPPDATA": str(tmp_path / "local")}, home=tmp_path)
    assert win_env == tmp_path / "local" / "sercap" / "logs"

    win_fallback = default_log_dir("win32", {}, home=tmp_path)
    assert win_fallback == tmp_path / "AppData" / "Local" / "sercap" / "logs"

    mac = default_log_dir("darwin", {}, home=tmp_path)
    assert mac == tmp_path / "Library" / "Logs" / "sercap"


def test_load_config_precedence_cli_over_env_over_default(tmp_path: Path) -> None:
    env = {
        "SERCAP_LOG_DIR": str(tmp_path / "env_logs"),
        "SERCAP_MAX_BUFFER_LINES": "2048",
        "SERCAP_ALLOW_WRITE": "true",
    }
    from_env = load_config(env=env, platform_name="linux")
    assert from_env.log_dir == tmp_path / "env_logs"
    assert from_env.max_buffer_lines == 2048
    assert from_env.allow_write is True

    from_cli = load_config(
        log_dir=tmp_path / "cli_logs",
        max_buffer_lines=500,
        allow_write=False,
        env=env,
        platform_name="linux",
    )
    assert from_cli.log_dir == tmp_path / "cli_logs"
    assert from_cli.max_buffer_lines == 500
    assert from_cli.allow_write is False


def test_load_config_defaults_read_only_and_validates_inputs() -> None:
    cfg = load_config(env={}, platform_name="linux")
    assert cfg.allow_write is False
    assert cfg.max_buffer_lines == 10_000
    assert cfg.partial_flush_ms == 100

    with pytest.raises(ValueError, match="max_buffer_lines"):
        load_config(max_buffer_lines=0, env={})

    with pytest.raises(ValueError, match="SERCAP_ALLOW_WRITE"):
        load_config(env={"SERCAP_ALLOW_WRITE": "maybe"})
