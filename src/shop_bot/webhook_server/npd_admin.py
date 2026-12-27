"""Private browser forms for managing the NPD cabinet session."""

import logging
import os
from ipaddress import ip_address
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from flask import abort, flash, redirect, request, url_for

from shop_bot import npd_worker
from shop_bot.core.client_ip import TRUSTED_PROXIES_ENV, parse_trusted_proxies

log = logging.getLogger(__name__)


def configured_https_origin():
    if request.is_secure:
        return request.host_url.rstrip('/')

    if request.headers.get('X-Forwarded-Proto') != 'https':
        return None
    try:
        remote = ip_address(request.remote_addr)
    except ValueError:
        return None

    # Compose binds the Flask port to loopback. Use the panel's proxy trust
    # policy unless this deployment pins NPD requests to one proxy.
    proxy_peer = os.getenv('SHOPBOT_NPD_PROXY_PEER')
    networks = parse_trusted_proxies(proxy_peer or os.getenv(TRUSTED_PROXIES_ENV))
    if not any(remote in network for network in networks):
        return None

    origin = os.getenv('SHOPBOT_NPD_ADMIN_ORIGIN') or f'https://{request.host}'
    try:
        expected = urlsplit(origin)
        incoming_host = urlsplit(request.host_url).hostname
    except ValueError:
        return None
    if (
        expected.scheme != 'https'
        or expected.hostname != incoming_host
        or expected.username is not None
        or expected.path not in ('', '/')
        or expected.query
        or expected.fragment
    ):
        return None
    return f'{expected.scheme}://{expected.netloc}'


def npd_admin_context():
    if not configured_https_origin():
        return {'secure': False}
    try:
        return {'secure': True, **npd_worker.npd_admin_status()}
    except Exception as exc:
        log.warning('NPD settings status unavailable (%s)', type(exc).__name__)
        return {'secure': True, 'unavailable': True}


def register_npd_admin(app, login_required):
    attempts = []
    attempt_lock = Lock()

    @app.post('/settings/moy-nalog')
    @login_required
    def npd_settings_action():
        origin = configured_https_origin()
        try:
            ref = urlsplit(
                request.headers.get('Origin') or request.headers.get('Referer') or ''
            )
        except ValueError:
            abort(403)
        if not origin or f'{ref.scheme}://{ref.netloc}' != origin:
            abort(403)
        if request.content_length is not None and request.content_length > 8192:
            abort(413)
        action = request.form.get('action')
        if action not in ('login', 'enable', 'pause'):
            abort(400)
        back = url_for('settings_page', tab='moy-nalog', _anchor='moy-nalog')
        try:
            if action == 'login':
                with attempt_lock:
                    moment = monotonic()
                    attempts[:] = [t for t in attempts if moment - t < 300]
                    if len(attempts) >= 5:
                        flash(
                            'Слишком много попыток входа в ФНС. Подождите пять минут.',
                            'warning',
                        )
                        return redirect(back, 303)
                    attempts.append(moment)
                npd_worker.connect_cabinet(
                    (request.form.get('inn') or '').strip(),
                    request.form.get('password') or '',
                )
                flash(
                    'Кабинет ФНС подключён. Чтобы начать, включите авточеки.', 'success'
                )
            elif action == 'enable':
                if request.form.get('confirm') != 'on':
                    flash('Подтвердите условия перед включением авточеков.', 'warning')
                    return redirect(back, 303)
                npd_worker.set_cabinet_enabled(True)
                flash('Авточеки включены для новых оплат ЮKassa.', 'success')
            else:
                npd_worker.set_cabinet_enabled(False)
                flash('Авточеки приостановлены.', 'success')
        except npd_worker.NalogError as exc:
            log.warning('NPD settings action rejected (%s)', type(exc).__name__)
            if action == 'login':
                # Do not reflect upstream errors or credential text in the page.
                flash(
                    'Не удалось подключить ФНС. Проверьте ИНН и пароль кабинета ФНС. Для повторного входа сначала приостановите авточеки.',
                    'danger',
                )
            else:
                flash(
                    'Не удалось изменить режим. Проверьте подключение ФНС и настройки магазина ЮKassa.',
                    'danger',
                )
        except Exception as exc:
            log.warning('NPD settings action failed (%s)', type(exc).__name__)
            flash('Не удалось сохранить настройку. Попробуйте позже.', 'danger')
        result = redirect(back, 303)
        result.headers['Cache-Control'] = 'no-store'
        return result
