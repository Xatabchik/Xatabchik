"""F-08: SSH-мониторинг принимает только сохранённый ключ хоста и порта."""
from __future__ import annotations

import sqlite3

import paramiko
import pytest

from shop_bot.data_manager import ssh_monitor


def _rsa_key() -> paramiko.RSAKey:
    return paramiko.RSAKey.generate(1024)


def test_mismatch_host_key_is_rejected():
    expected = _rsa_key()
    presented = _rsa_key()
    assert expected.get_base64() != presented.get_base64()

    policy = ssh_monitor.StoredHostKeyPolicy(expected.get_base64())
    client = paramiko.SSHClient()
    with pytest.raises(paramiko.SSHException, match="host key mismatch"):
        policy.missing_host_key(client, "vpn.example", presented)
    assert client.get_host_keys().lookup("vpn.example") is None


@pytest.mark.parametrize("stored", [None, "", "  "])
def test_unknown_host_key_is_rejected(stored):
    presented = _rsa_key()
    policy = ssh_monitor.StoredHostKeyPolicy(stored)
    client = paramiko.SSHClient()
    with pytest.raises(paramiko.SSHException, match="unknown SSH host key"):
        policy.missing_host_key(client, "vpn.example", presented)
    assert client.get_host_keys().lookup("vpn.example") is None


def test_matching_stored_key_is_accepted():
    key = _rsa_key()
    policy = ssh_monitor.StoredHostKeyPolicy(key.get_base64())
    client = paramiko.SSHClient()
    policy.missing_host_key(client, "vpn.example", key)
    assert client.get_host_keys().check("vpn.example", key)


def test_monitor_checks_stored_key_for_exact_host_and_port(temp_db, monkeypatch):
    key = _rsa_key()
    host = {"ssh_host": "vpn.example", "ssh_port": 2222, "ssh_user": "monitor"}
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute(
            "INSERT INTO ssh_known_hosts (host, port, key_type, key_base64) VALUES (?, ?, ?, ?)",
            ("vpn.example", 2222, key.get_name(), key.get_base64()),
        )

    presented = key

    def fake_connect(client, hostname, *, port, **kwargs):
        client._policy.missing_host_key(client, f"[{hostname}]:{port}", presented)

    monkeypatch.setattr(paramiko.SSHClient, "connect", fake_connect)
    with ssh_monitor.connect(host) as client:
        assert client.get_host_keys().check("[vpn.example]:2222", key)
    with pytest.raises(paramiko.SSHException, match="unknown SSH host key"):
        ssh_monitor.connect({**host, "ssh_port": 2223})
    with pytest.raises(paramiko.SSHException, match="unknown SSH host key"):
        ssh_monitor.connect({**host, "ssh_host": "other.example"})

    presented = _rsa_key()
    with pytest.raises(paramiko.SSHException, match="host key mismatch"):
        ssh_monitor.connect(host)
    assert temp_db.get_ssh_known_host_key("vpn.example", 2222)["key_base64"] == key.get_base64()
