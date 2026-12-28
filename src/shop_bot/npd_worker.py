"""Opt-in NPD worker and private, interactive setup (no customer delivery)."""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from getpass import getpass
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile
from time import monotonic
from uuid import uuid4

import requests

from shop_bot.data_manager import database
from shop_bot.modules.moy_nalog import MoyNalogClient, NalogAuthRejected, NalogError
from shop_bot.npd_receipts import (
    ensure_np_receipt_outbox,
    stage_confirmed_yookassa_receipt,
)

PRIVATE = database.DB_FILE.resolve().parent / '.npd-private'
STATE = PRIVATE / 'cabinet.json'
QUEUE = PRIVATE / 'outbox.sqlite'
INTERVAL = 30
log = logging.getLogger(__name__)
LABELS = {
    'new': 'Оплата подписки',
    'extend': 'Продление подписки',
    'top_up': 'Пополнение баланса сервиса',
    'lte_gb_topup': 'Оплата дополнительного LTE-трафика',
    'device_topup': 'Увеличение лимита устройств подписки',
    'traffic_gb_topup': 'Оплата дополнительного трафика',
    'main_traffic_reset': 'Досрочный сброс основного пула трафика',
    'gift': 'Оплата подарочной подписки',
}
_deferred = {}


def now():
    return datetime.now(timezone.utc)


def _private_mode(path, mode):
    info = path.lstat()
    if (
        stat.S_IMODE(info.st_mode) != mode
        or info.st_uid != os.geteuid()
        or stat.S_ISLNK(info.st_mode)
    ):
        raise NalogError('Invalid ownership or permissions of NPD storage')


def read_state():
    if not STATE.exists():
        return None
    _private_mode(PRIVATE, 0o700)
    _private_mode(STATE, 0o600)
    with STATE.open(encoding='utf-8') as stream:
        return json.load(stream)


def write_state(state):
    _private_mode(PRIVATE, 0o700)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=PRIVATE, delete=False
        ) as stream:
            tmp = Path(stream.name)
            json.dump(state, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, STATE)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _tokens(state, data):
    token, refresh = data.get('token'), data.get('refreshToken')
    if not all(isinstance(value, str) and value for value in (token, refresh)):
        raise NalogError('Cabinet did not return usable session tokens')
    raw_expiry = data.get('tokenExpireIn') or data.get('tokenExpiresIn')
    try:
        expires = datetime.fromisoformat(str(raw_expiry).replace('Z', '+00:00'))
        if expires.utcoffset() is None:
            expires = expires.replace(tzinfo=timezone.utc)
        expiry = expires.isoformat()
    except (ValueError, TypeError):
        expiry = None
    return {**state, 'token': token, 'refresh': refresh, 'token_expires_at': expiry}


def _session_for_send(client, state):
    expiry = state.get('token_expires_at')
    refresh_soon = expiry and datetime.fromisoformat(expiry) <= now() + timedelta(
        minutes=3
    )
    profile = None
    if not refresh_soon:
        try:
            profile = client.profile(state['token'])
        except NalogAuthRejected:
            pass
    if profile is None:
        with _settings_lock():
            if read_state() != state:
                raise NalogError('NPD settings changed; deferred')
            state = _tokens(state, client.refresh(state['refresh']))
            write_state(state)
        profile = client.profile(state['token'])
    if str(profile.get('inn')) != state['inn']:
        raise NalogError('Confirmed FNS taxpayer differs from configured account')
    return state


def _outbox():
    _private_mode(QUEUE, 0o600)
    conn = sqlite3.connect(QUEUE, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _shop_credentials():
    # The target database encrypts payment secrets at rest.
    return (
        (database.get_setting('yookassa_shop_id') or '').strip(),
        (database.get_setting('yookassa_secret_key') or '').strip(),
    )


@contextmanager
def _settings_lock():
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    _private_mode(PRIVATE, 0o700)
    import fcntl

    fd = os.open(
        PRIVATE / 'settings.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, 'rb') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        yield


def npd_admin_status():
    state = read_state()
    if not state:
        return {
            'connected': False,
            'active': False,
            'waiting': 0,
            'review': 0,
            'registered': 0,
        }
    with closing(_outbox()) as db:
        counts = dict(
            db.execute(
                'SELECT status, count(*) FROM npd_receipt_outbox GROUP BY status'
            )
        )
    return {
        'connected': True,
        'active': bool(state.get('enabled_from') and not state.get('paused')),
        'inn_suffix': state['inn'][-4:],
        'waiting': counts.get('awaiting_connector', 0),
        'review': counts.get('review', 0) + counts.get('sending', 0),
        'registered': counts.get('registered', 0),
    }


def connect_cabinet(inn, password):
    if not re.fullmatch(r'[0-9]{12}', inn) or not password or len(password) > 1024:
        raise NalogError('Введите 12 цифр ИНН и пароль кабинета ФНС.')
    with _settings_lock():
        state = read_state()
        if state and inn != state['inn']:
            raise NalogError('Смена ИНН требует сверки уже зарегистрированных чеков.')
        if state and state.get('enabled_from') and not state.get('paused'):
            raise NalogError('Перед повторным входом приостановите авточеки.')
        device = state['device_id'] if state else uuid4().hex[:21]
        with MoyNalogClient(device) as client:
            data = client.login(inn, password)
            updated = _tokens({**(state or {}), 'inn': inn, 'device_id': device}, data)
            if str(client.profile(updated['token']).get('inn')) != inn:
                raise NalogError(
                    'Confirmed FNS taxpayer differs from configured account'
                )
        if not state:
            if not QUEUE.exists():
                fd = os.open(QUEUE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            with closing(_outbox()) as db, db:
                ensure_np_receipt_outbox(db)
                if db.execute('SELECT 1 FROM npd_receipt_outbox LIMIT 1').fetchone():
                    raise NalogError(
                        'NPD cabinet state is missing for an existing receipt journal'
                    )
        with closing(_outbox()) as db:
            db.execute('SELECT 1 FROM npd_receipt_outbox LIMIT 1').fetchone()
        write_state(updated)


def set_cabinet_enabled(enabled):
    with _settings_lock():
        state = read_state()
        if not state:
            raise NalogError('Сначала подключите кабинет ФНС.')
        if not enabled:
            write_state({**state, 'paused': True})
            return
        if state.get('enabled_from') and not state.get('paused'):
            return
        with closing(_outbox()) as db:
            db.execute('SELECT 1 FROM npd_receipt_outbox LIMIT 1').fetchone()
        shop, key = _shop_credentials()
        if not shop or not key or (state.get('shop_id') and state['shop_id'] != shop):
            raise NalogError(
                'Магазин ЮKassa не настроен или изменился. Авточеки не включены.'
            )
        write_state(
            {
                **state,
                'paused': False,
                'shop_id': shop,
                'enabled_from': now().isoformat(),
            }
        )


def _verify_receipt(row, remote, shop):
    if not isinstance(remote, dict) or remote.get('id') != row['provider_id']:
        return None
    if (
        remote.get('status') != 'succeeded'
        or remote.get('paid') is not True
        or remote.get('test') is not False
    ):
        return None
    meta, amount, recipient, refunded = (
        remote.get(k) for k in ('metadata', 'amount', 'recipient', 'refunded_amount')
    )
    if not all(isinstance(obj, dict) for obj in (meta, amount, recipient)):
        return None
    if (
        meta.get('payment_id') != row['payment_id']
        or str(recipient.get('account_id')) != shop
        or amount.get('currency') != 'RUB'
    ):
        return None
    try:
        if Decimal(str(amount.get('value'))) != Decimal(str(row['amount_rub'])):
            return None
        if refunded is not None and (
            not isinstance(refunded, dict)
            or refunded.get('currency') != 'RUB'
            or Decimal(str(refunded.get('value'))) != 0
        ):
            return None
        created = datetime.fromisoformat(remote['created_at'].replace('Z', '+00:00'))
        paid = datetime.fromisoformat(remote['captured_at'].replace('Z', '+00:00'))
        if created.utcoffset() is not None and paid.utcoffset() is not None:
            if created <= paid <= now() + timedelta(minutes=1):
                return created, paid
        return None
    except (InvalidOperation, ValueError, TypeError, AttributeError, KeyError):
        return None


def _candidates(activated):
    payments_uri = database.DB_FILE.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(payments_uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        # Local invoices are recorded in UTC with second precision. The
        # provider's creation timestamp is checked again against activation.
        rows = conn.execute(
            '''SELECT payment_id, user_id, amount_rub, metadata
            FROM pending_transactions
            WHERE status='paid' AND created_at>=?
            ORDER BY created_at, payment_id''',
            (activated.strftime('%Y-%m-%d %H:%M:%S'),),
        ).fetchall()
        for row in rows:
            try:
                meta = json.loads(row['metadata'])
                provider_id = meta.get('yookassa_payment_id')
                if (
                    meta.get('payment_method', '').lower() != 'yookassa'
                    or meta.get('payment_id') != row['payment_id']
                    or not database.is_valid_yookassa_payment_id(row['payment_id'])
                    or not database.is_valid_yookassa_payment_id(provider_id)
                    or int(meta['user_id']) != row['user_id']
                    or meta.get('factory_bot_id')
                    or meta.get('action') not in LABELS
                ):
                    continue
                yield dict(row, provider_id=provider_id, action=meta['action'])
            except (TypeError, AttributeError, ValueError, KeyError):
                continue


def _fetch_payment(session, shop, key, provider_id):
    try:
        with session.get(
            'https://api.yookassa.ru/v3/payments/' + provider_id,
            auth=(shop, key),
            timeout=(5, 12),
            allow_redirects=False,
        ) as response:
            return response.json() if response.status_code == 200 else None
    except (requests.RequestException, ValueError) as exc:
        log.warning('NPD could not read YooKassa payment (%s)', type(exc).__name__)
        return None


def _collect(state, activated, shop, fetch, stop_event):
    with closing(_outbox()) as queue:
        known = {
            row[0] for row in queue.execute('SELECT payment_id FROM npd_receipt_outbox')
        }
        clock = monotonic()
        for pid, timestamp in tuple(_deferred.items()):
            if timestamp <= clock or pid in known:
                _deferred.pop(pid, None)
        attempts = 0
        for row in _candidates(activated):
            if stop_event.is_set():
                break
            if row['payment_id'] in known or row['payment_id'] in _deferred:
                continue
            attempts += 1
            _deferred[row['payment_id']] = clock + 300
            try:
                verified = _verify_receipt(row, fetch(row['provider_id']), shop)
                if verified is not None:
                    created, paid = verified
                    with _settings_lock():
                        if read_state() != state or stop_event.is_set():
                            break
                        with queue:
                            stage_confirmed_yookassa_receipt(
                                queue,
                                payment_id=row['payment_id'],
                                provider_payment_id=row['provider_id'],
                                amount_rub=row['amount_rub'],
                                action=row['action'],
                                paid_at=paid,
                                invoice_created_at=created,
                                enabled_from=activated,
                            )
            except Exception as exc:
                log.warning(
                    'NPD candidate could not be verified (%s)', type(exc).__name__
                )
            if attempts >= 20:
                break


def _send_one(queue, client, state, row):
    pid = row['payment_id']
    with _settings_lock():
        if read_state() != state:
            return state, False
        with queue:
            claimed = queue.execute(
                "UPDATE npd_receipt_outbox SET status='sending' WHERE payment_id=? AND status='awaiting_connector'",
                (pid,),
            ).rowcount
    if not claimed:
        return state, True
    try:
        receipt_id = client.register_income(
            state['token'],
            label=LABELS[row['action']],
            amount_kopecks=row['amount_kopecks'],
            paid_at=row['paid_at'],
        )
    except NalogAuthRejected:
        # A definite 401 is not a registration. Every other uncertain outcome stays held.
        with queue:
            queue.execute(
                "UPDATE npd_receipt_outbox SET status='awaiting_connector' WHERE payment_id=?",
                (pid,),
            )
        with _settings_lock():
            if read_state() != state:
                return state, False
            state = _tokens(state, client.refresh(state['refresh']))
            write_state(state)
        return state, False
    except Exception as exc:
        with queue:
            queue.execute(
                "UPDATE npd_receipt_outbox SET status='review' WHERE payment_id=?",
                (pid,),
            )
        log.error(
            'NPD receipt requires reconciliation: payment_id=%s (%s; http=%s; transport=%s)',
            pid,
            type(exc).__name__,
            getattr(exc, 'status', None),
            getattr(exc, 'reason', None),
        )
        return state, True
    with queue:
        queue.execute(
            "UPDATE npd_receipt_outbox SET status='registered',receipt_id=? WHERE payment_id=? AND status='sending'",
            (receipt_id, pid),
        )
    return state, True


def run_npd_cycle(stop_event):
    state = read_state()
    if not state or not state.get('enabled_from') or state.get('paused'):
        return
    activated = datetime.fromisoformat(state['enabled_from'])
    shop, key = _shop_credentials()
    if not shop or not key or shop != state.get('shop_id'):
        raise NalogError('YooKassa account changed; NPD registration held')
    with requests.Session() as session, closing(_outbox()) as queue:
        session.trust_env = False

        def fetch(provider_id):
            return _fetch_payment(session, shop, key, provider_id)

        _collect(state, activated, shop, fetch, stop_event)
        rows = queue.execute(
            "SELECT * FROM npd_receipt_outbox WHERE status='awaiting_connector' ORDER BY paid_at LIMIT 12"
        ).fetchall()
        if not rows or stop_event.is_set():
            return
        with MoyNalogClient(state['device_id']) as client:
            state = _session_for_send(client, state)
            for row in rows:
                if (
                    stop_event.is_set()
                    or read_state() != state
                    or _shop_credentials() != (shop, key)
                ):
                    break
                # A queued payment may have been refunded while the cabinet was down.
                payment = dict(
                    row,
                    provider_id=row['provider_payment_id'],
                    amount_rub=Decimal(row['amount_kopecks']) / 100,
                )
                remote = fetch(row['provider_payment_id'])
                if not remote:
                    continue
                verified = _verify_receipt(payment, remote, shop)
                if verified is None or verified[1] != datetime.fromisoformat(
                    row['paid_at']
                ):
                    with queue:
                        queue.execute(
                            "UPDATE npd_receipt_outbox SET status='review' WHERE payment_id=? AND status='awaiting_connector'",
                            (row['payment_id'],),
                        )
                    continue
                if stop_event.is_set():
                    break
                state, proceed = _send_one(queue, client, state, row)
                if not proceed:
                    break


def run_npd_worker(stop_event):
    while not stop_event.is_set():
        try:
            run_npd_cycle(stop_event)
        except Exception as exc:
            log.warning(
                'NPD worker held (%s; http=%s; transport=%s)',
                type(exc).__name__,
                getattr(exc, 'status', None),
                getattr(exc, 'reason', None),
            )
        stop_event.wait(INTERVAL)


def main():
    parser = argparse.ArgumentParser(description='Настройка авточек НПД на сервере')
    parser.add_argument('command', choices=('login', 'enable', 'pause', 'status'))
    cmd = parser.parse_args().command
    state = read_state()
    if cmd == 'status':
        print(
            'Авточеки:',
            (
                'включены'
                if state and state.get('enabled_from') and not state.get('paused')
                else 'выключены'
            ),
        )
        print('Кабинет:', 'подключён' if state else 'не подключён')
        if state and QUEUE.exists():
            with closing(_outbox()) as db:
                for row in db.execute(
                    'SELECT status, count(*) FROM npd_receipt_outbox GROUP BY status'
                ):
                    print(*row)
                for row in db.execute(
                    "SELECT payment_id,amount_kopecks,paid_at FROM npd_receipt_outbox WHERE status IN ('review','sending') LIMIT 20"
                ):
                    print('Требует сверки:', *row)
        return
    if cmd == 'login':
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise NalogError('Use an interactive server console with a TTY')
        inn = input('ИНН плательщика НПД: ').strip()
        connect_cabinet(inn, getpass('Пароль кабинета ФНС (не отображается): '))
        print('Вход подтверждён. Пароль не сохранён. Авточеки ещё не включены.')
        return
    if not state:
        raise NalogError('Connect the cabinet first')
    if cmd == 'pause':
        set_cabinet_enabled(False)
        print('Авточеки приостановлены.')
        return
    if not sys.stdin.isatty():
        raise NalogError('Activation requires an interactive TTY')
    if state.get('enabled_from') and not state.get('paused'):
        print('Авточеки уже включены.')
        return
    print(
        'Только платежи ЮKassa от физлиц. Чеки покупателям не отправляются; передача остаётся за продавцом.'
    )
    if input('Для включения введите ВКЛЮЧИТЬ: ').strip() != 'ВКЛЮЧИТЬ':
        print('Не включено.')
        return
    # Never use an operator-entered historical date or silently backfill a pause.
    set_cabinet_enabled(True)
    print('Авточеки включены только для новых счетов.')


if __name__ == '__main__':
    try:
        main()
    except (NalogError, OSError, sqlite3.Error) as exc:
        print(
            (
                str(exc)
                if isinstance(exc, NalogError)
                else f'Ошибка настройки: {type(exc).__name__}'
            ),
            file=sys.stderr,
        )
        sys.exit(1)
