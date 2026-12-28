"""Удаление устаревших замеров не должно затрагивать мониторинг и чужие кнопки."""
import sqlite3
from unittest.mock import Mock

import pytest


def _tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _legacy_db(db):
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.executescript("""
            CREATE TABLE host_speedtests (host_name TEXT, created_at TEXT);
            CREATE INDEX idx_host_speedtests_host_time ON host_speedtests(host_name, created_at);
            INSERT INTO host_speedtests VALUES ('alpha', CURRENT_TIMESTAMP);
            CREATE TABLE speedtest_ssh_targets (target_name TEXT PRIMARY KEY, ssh_password TEXT);
            INSERT INTO speedtest_ssh_targets VALUES ('alpha', 'old-value');
            INSERT INTO bot_settings VALUES ('btn_speed_text', 'Old label');
            INSERT INTO button_configs (menu_type, button_id, text, callback_data) VALUES
                ('main_menu', 'custom', 'Custom title', 'user_speedtest_last'),
                ('admin_menu', 'test', 'Old action', 'admin_speedtest'),
                ('admin_system_menu', 'install', 'Old action', 'admin_speedtest_autoinstall_target_alpha'),
                ('admin_system_menu', 'target', 'Old action', 'rmt:abc'),
                ('main_menu', 'speed', 'Custom action', 'show_help');
            INSERT INTO ssh_known_hosts VALUES ('alpha', 22, 'ssh-ed25519', 'trusted');
            INSERT INTO xui_hosts (host_name) VALUES ('alpha');
            INSERT INTO resource_metrics (scope, object_name) VALUES ('host', 'alpha');
        """)


def test_cleanup_is_backed_up_and_idempotent(temp_db, tmp_path):
    removed = {"host_speedtests", "speedtest_ssh_targets"}
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert not _tables(conn) & removed
        assert not conn.execute("SELECT 1 FROM button_configs WHERE callback_data LIKE '%speedtest%'").fetchone()
    assert not list(tmp_path.glob(".before-speedtest-removal-*.db"))
    _legacy_db(temp_db)
    temp_db.initialize_db()
    temp_db.run_migration()

    backup, = tmp_path.glob(".before-speedtest-removal-*.db")
    assert backup.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(backup) as old, sqlite3.connect(temp_db.DB_FILE) as current:
        assert old.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert old.execute("SELECT ssh_password FROM speedtest_ssh_targets").fetchone() == ("old-value",)
        assert old.execute("SELECT host_name FROM host_speedtests").fetchone() == ("alpha",)
        assert _tables(old) - _tables(current) == removed
        assert not current.execute("SELECT 1 FROM bot_settings WHERE key='btn_speed_text'").fetchone()
        assert not current.execute("SELECT 1 FROM button_configs WHERE text IN ('Custom title', 'Old action')").fetchone()
        assert current.execute("SELECT callback_data FROM button_configs WHERE button_id='speed'").fetchone() == ("show_help",)
        for table in ("ssh_known_hosts", "xui_hosts", "resource_metrics"):
            assert old.execute(f"SELECT * FROM {table}").fetchall() == current.execute(f"SELECT * FROM {table}").fetchall()


@pytest.mark.parametrize("failure", ["backup", "cleanup"])
def test_failed_removal_keeps_originals(temp_db, monkeypatch, failure):
    from shop_bot.data_manager.db import schema

    _legacy_db(temp_db)
    if failure == "backup":
        monkeypatch.setattr(schema, "_backup_before_speedtest_removal", Mock(side_effect=OSError("disk full")))
    else:
        with sqlite3.connect(temp_db.DB_FILE) as conn:
            conn.execute("""CREATE TRIGGER reject_cleanup BEFORE DELETE ON button_configs
                            BEGIN SELECT RAISE(ABORT, 'rollback'); END""")
    temp_db.run_migration()
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert {"host_speedtests", "speedtest_ssh_targets"} <= _tables(conn)
        assert conn.execute("SELECT value FROM bot_settings WHERE key='btn_speed_text'").fetchone() == ("Old label",)
        assert conn.execute("SELECT 1 FROM button_configs WHERE callback_data='admin_speedtest'").fetchone()


def test_panel_keeps_monitoring_without_speedtest(temp_db, monkeypatch, tmp_path):
    from shop_bot.webhook_server.app import create_webhook_app

    monkeypatch.setattr("shop_bot.data_manager.backup_manager.BACKUPS_DIR", tmp_path)
    controller = Mock()
    controller.get_status.return_value = {"is_running": False}
    controller.get_bot_instance.return_value = None
    controller.get_loop.return_value = None
    app = create_webhook_app(controller)
    for rule in app.url_map.iter_rules():
        assert not any(part in rule.rule for part in ("speedtest", "ssh-targets", "monitor/target"))
    client = app.test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
    for path in ("/dashboard", "/settings", "/monitor"):
        response = client.get(path)
        assert response.status_code == 200
        body = response.get_data(as_text=True).lower()
        assert not any(part in body for part in ("speedtest", "st-target", "st-top-canvas", "ssh-цел", "btn_speed_text"))
        if path == "/dashboard":
            assert "newuserschart" in body and "newkeyschart" in body
    assert client.get("/monitor/series/target/alpha.json").status_code == 404
    assert client.get("/monitor/series/host/alpha.json").status_code == 200
    assert client.get("/monitor/series/local/panel.json").status_code == 200
