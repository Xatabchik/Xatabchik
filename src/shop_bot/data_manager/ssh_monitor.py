"""SSH-подключение для сбора метрик хостов."""

import hmac

import paramiko

from shop_bot.data_manager import remnawave_repository as rw_repo


class StoredHostKeyPolicy(paramiko.MissingHostKeyPolicy):
    """Разрешать только ранее сохранённый ключ хоста и порта."""

    def __init__(self, expected_b64: str | None):
        self.expected_b64 = (expected_b64 or "").strip()

    def missing_host_key(self, client, hostname, key):
        if not self.expected_b64:
            raise paramiko.SSHException("unknown SSH host key")
        if not hmac.compare_digest(self.expected_b64, key.get_base64()):
            raise paramiko.SSHException("SSH host key mismatch")
        client.get_host_keys().add(hostname, key.get_name(), key)


def connect(host_row: dict) -> paramiko.SSHClient:
    ssh_host = (host_row.get("ssh_host") or "").strip()
    ssh_port = int(host_row.get("ssh_port") or 22)
    ssh_user = (host_row.get("ssh_user") or "").strip()
    ssh_password = host_row.get("ssh_password")
    ssh_key_path = (host_row.get("ssh_key_path") or "").strip() or None
    if not ssh_host or not ssh_user:
        raise RuntimeError("SSH settings are not configured for host")

    stored = rw_repo.get_ssh_known_host_key(ssh_host, ssh_port) or {}
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(StoredHostKeyPolicy(stored.get("key_base64")))
    pkey = None
    if ssh_key_path:
        try:
            pkey = paramiko.RSAKey.from_private_key_file(ssh_key_path)
        except Exception:
            try:
                pkey = paramiko.Ed25519Key.from_private_key_file(ssh_key_path)
            except Exception:
                pkey = None
    try:
        ssh.connect(ssh_host, port=ssh_port, username=ssh_user, password=ssh_password, pkey=pkey, timeout=20)
    except Exception:
        ssh.close()
        raise
    return ssh


def exec_command(ssh: paramiko.SSHClient, cmd: str, timeout: int = 180) -> tuple[int, str, str]:
    _, stdout, stderr = ssh.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode("utf-8", errors="ignore")
    err = stderr.read().decode("utf-8", errors="ignore")
    rc = stdout.channel.recv_exit_status() if hasattr(stdout, "channel") else 0
    return rc, out, err
