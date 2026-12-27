# Wiring excerpts from WEBAPP_MINIAPP_DOCUMENTATION

Only added hooks. Catalog files were not modified.

## src/shop_bot/__main__.py

```python
from shop_bot.npd_worker import run_npd_worker
from shop_bot.contests import draw_worker
```

```python
    npd_stop = threading.Event()

    async def shutdown(sig: signal.Signals, loop: asyncio.AbstractEventLoop):
        logger.info(f"Получен сигнал: {sig.name}. Запускаю завершение работы...")
        npd_stop.set()
```

```python
        threading.Thread(
            target=run_npd_worker, args=(npd_stop,), name='npd-receipts', daemon=True,
        ).start()
```

```python
            asyncio.run_coroutine_threadsafe(draw_worker(bot_controller), main_bot_loop)
```

## src/shop_bot/bot/user_router/fulfillment.py

```python
from shop_bot.contests import award_after_payment
```

Gift path, after `key_issued = True`:

```python
                            if gift_linked:
                                await award_after_payment(payment_id, user_id, action, price)
```

After key issue for new/extend:

```python
        if key_issued and action in ("new", "extend"):
            await award_after_payment(
                payment_id, user_id, action, price, subscription_days=days_to_add,
            )
```

No NPD call in fulfillment. Receipts are collected by `npd_worker`.

## src/shop_bot/bot/user_router/router.py

Other `user_router/*.py` files have no contest registration.

```python
from shop_bot.bot.contest_ui import register_contest
```

```python
def get_user_router() -> Router:
    user_router = Router()
    register_contest(user_router)
```

## src/shop_bot/webhook_server/app.py

```python
from shop_bot.webhook_server.npd_admin import npd_admin_context, register_npd_admin
from shop_bot.webhook_server.contest_admin import register_contest_admin
```

```python
    register_npd_admin(flask_app, login_required)
```

```python
    register_contest_admin(flask_app, login_required, get_common_template_data)
```

Settings page context:

```python
        return render_template(
            'settings.html',
            settings=current_settings,
            npd=npd_admin_context(),
```

Routes themselves live in `contest_admin.py` (`GET/POST /contests`) and `npd_admin.py` (`POST /settings/moy-nalog`).

## Nav: src/shop_bot/webhook_server/templates/base.html

Not listed for copy, but app nav is here, not in app.py.

Sidebar:

```html
						<a href="{{ url_for('contests_page') }}" class="nav-link {% if request.endpoint == 'contests_page' %}active{% endif %}">
							<i class="ti ti-ticket"></i>
							<span>Конкурсы</span>
						</a>
```

Burger:

```html
								<li><a href="{{ url_for('contests_page') }}"><i class="ti ti-ticket"></i> Конкурсы</a></li>
```

## src/shop_bot/webhook_server/templates/settings.html

Tab:

```html
  <li class="nav-item"><a class="nav-link" href="#moy-nalog"><i class="ti ti-receipt me-1"></i> Мой налог</a></li>
```

Section:

```html
        <section class="settings-section is-hidden" id="moy-nalog" aria-labelledby="npd-title">
          <div class="card">
            <div class="card-body">
              <h2 id="npd-title">Мой налог</h2>
              <p class="text-secondary">Авточеки НПД по новым оплатам ЮKassa в боте и Mini App. Старые счета не обрабатываются. Покупателям чеки автоматически не отправляются.</p>
              {% if not npd.secure %}
                <p class="alert alert-warning">Откройте настройки через HTTPS, чтобы вводить данные кабинета ФНС.</p>
              {% elif npd.unavailable %}
                <p class="alert alert-warning">Не удалось прочитать состояние подключения ФНС. Попробуйте позже.</p>
              {% else %}
                <div class="d-flex flex-wrap gap-2 mb-3">
                  <span class="badge {{ 'text-bg-success' if npd.connected else 'text-bg-secondary' }}">{{ 'Кабинет подключён · ИНН …' ~ npd.inn_suffix if npd.connected else 'Кабинет не подключён' }}</span>
                  <span class="badge {{ 'text-bg-success' if npd.active else 'text-bg-secondary' }}">{{ 'Авточеки включены' if npd.active else 'Авточеки выключены' }}</span>
                </div>
                {% if npd.connected %}
                  <p class="text-secondary small">Зарегистрировано: {{ npd.registered }} · В очереди: {{ npd.waiting }} · Нужно сверить в ФНС: {{ npd.review }}</p>
                  <form action="{{ url_for('npd_settings_action') }}" method="post" class="mb-4">
                    <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                    {% if npd.active %}
                      <button class="btn btn-outline-secondary align-self-start" type="submit" name="action" value="pause">Приостановить авточеки</button>
                    {% else %}
                      <div class="form-check mb-3">
                        <input class="form-check-input" type="checkbox" id="npd-confirm" name="confirm" required>
                        <label class="form-check-label" for="npd-confirm">ЮKassa принимает оплаты от физлиц. Чеки покупателям передаю самостоятельно.</label>
                      </div>
                      <button class="btn btn-primary align-self-start" type="submit" name="action" value="enable">Включить авточеки</button>
                    {% endif %}
                  </form>
                {% endif %}
                {% if not npd.active %}
                  <form action="{{ url_for('npd_settings_action') }}" method="post" autocomplete="off">
                    <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                    <div class="row g-3 mb-3">
                      <div class="col-12 col-md-6"><label class="form-label" for="npd-inn">ИНН самозанятого</label><input class="form-control" id="npd-inn" name="inn" inputmode="numeric" minlength="12" maxlength="12" pattern="[0-9]{12}" required></div>
                      <div class="col-12 col-md-6"><label class="form-label" for="npd-password">Пароль кабинета ФНС</label><input class="form-control" id="npd-password" name="password" type="password" maxlength="1024" autocomplete="new-password" required></div>
                    </div>
                    <p class="text-secondary small">Пароль используется только для входа в ФНС и не сохраняется.</p>
                    <button class="btn btn-primary align-self-start" type="submit" name="action" value="login">{{ 'Подключить заново' if npd.connected else 'Подключить кабинет ФНС' }}</button>
                  </form>
                {% endif %}
              {% endif %}
            </div>
          </div>
        </section>
```

## docker-compose.yml

Service `supernet95-site` plus NPD env on `xatabchik`:

```yaml
  supernet95-site:
    image: xatabchik-xatabchik-webapp:latest
    restart: unless-stopped
    command: /app/.venv/bin/uvicorn shop_bot.webapp.site:app --host 0.0.0.0 --port 8000 --no-access-log --proxy-headers --forwarded-allow-ips ${WEBAPP_FORWARDED_ALLOW_IPS:-127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}
    ports:
      - 127.0.0.1:8002:8000
    volumes:
      - .:/app/project
    environment:
      SHOPBOT_SITE_ORIGIN: ${SHOPBOT_SITE_ORIGIN:-https://dodo.xatabvpn.cc}
      TELEGRAM_PROXY: ${TELEGRAM_PROXY:-}
      TICKET_FILES_DIR: /app/project/ticket_files
    stop_grace_period: 40s
    logging:
      driver: "json-file"
      options:
        max-size: "10m"
        max-file: "5"
```

On service `xatabchik`:

```yaml
      SHOPBOT_NPD_PROXY_PEER: ${SHOPBOT_NPD_PROXY_PEER:-}
      SHOPBOT_NPD_ADMIN_ORIGIN: ${SHOPBOT_NPD_ADMIN_ORIGIN:-}
```

## web_router lines mentioning site wiring

### gifts.py

```python
from shop_bot.webapp.site_settings import SITE_ORIGIN
```

```python
    webapp_domain = SITE_ORIGIN or (get_setting("webapp_domain") or "").strip().rstrip("/")
```

### referral_info.py

```python
from shop_bot.webapp.site_settings import SITE_ORIGIN
```

```python
    webapp_domain = SITE_ORIGIN or (get_setting("webapp_domain") or "").rstrip("/")
```

### payments_create.py

```python
from shop_bot.webapp.site_settings import payment_return_url
```

```python
                "confirmation": {"type": "redirect", "return_url": payment_return_url(f"https://t.me/{get_setting('telegram_bot_username')}", "keys")},
```

```python
            return_url = payment_return_url(f"https://t.me/{get_setting('telegram_bot_username')}", "keys")
```

```python
                    return_url=payment_return_url(f"https://t.me/{get_setting('telegram_bot_username')}", "keys"),
```

### payments_topup.py

```python
from shop_bot.webapp.site_settings import payment_return_url
```

```python
        return_url = payment_return_url(
            f"https://t.me/{bot_username}" if bot_username else "https://t.me", "finance"
        )
```

### payments_lte.py

```python
from shop_bot.webapp.site_settings import payment_return_url
```

```python
        return_url = payment_return_url(
            f"https://t.me/{bot_username}" if bot_username else "https://t.me", "keys"
        )
```

### render_page.py

```python
from shop_bot.webapp.site_settings import SITE_BRAND, SITE_LOGO, SITE_ORIGIN, site_template_context
```

```python
async def _render_main_page(user_id: int, *, website: bool = False):
    webapp_settings = get_webapp_settings()
    if website:
        webapp_settings = {
            **webapp_settings, "webapp_title": SITE_BRAND, "webapp_logo": SITE_LOGO, "webapp_icon": SITE_LOGO,
        }
```

```python
    template = os.path.join("site_templates", "cabinet.html") if website else "app.html"
```

```python
    if website:
        context.update(site_template_context())
        uid = int(user_id)
        email = user.get("auth_email") or ""
        name = user.get("first_name") or user.get("username") or email or f"ID {uid}"
        support_username = (get_setting("support_contact_username") or get_setting("support_bot_username") or "").lstrip("@")
        reward_type = get_setting("referral_reward_type")
        if reward_type == "fixed_purchase":
            reward = f"{get_setting('fixed_referral_bonus_amount') or '50'} ₽ за покупку"
        elif reward_type == "fixed_start_referrer":
            reward = f"{get_setting('referral_on_start_referrer_amount') or '20'} ₽ за друга"
        else:
            reward = f"{get_setting('referral_percentage') or '10'}% от пополнений"
        site_fields = {
            "desktop_user_name": name,
            "desktop_user_email": email or user.get("username") or f"ID {uid}",
            "desktop_contact_email": email,
            "desktop_user_balance": f"{float(database.get_balance(uid) or 0):.2f} ₽".replace(".", ","),
            "has_active_keys": int(bool(active_keys)),
            "active_keys_count": len(active_keys),
            "desktop_referral_count": ref_count,
            "desktop_referral_active": sum(
                float(ref.get("total_spent") or 0) > 0 for ref in database.get_referrals_for_user(uid)
            ),
            "desktop_referral_earned": f"{float(ref_earned):.2f} ₽".replace(".", ","),
            "desktop_referral_reward": reward,
            "desktop_referral_link": f"{SITE_ORIGIN}/ref/{uid}",
            "desktop_gift_count": len(database.get_user_inactive_gifts(uid)),
            "desktop_telegram_linked": int(not database.is_email_only_user(uid)),
            "desktop_has_password": int(bool(email)),
            "referral_page_content": "",
            "support_bot_username": support_username if re.fullmatch(r"[A-Za-z0-9_]{5,32}", support_username) else "",
        }
        context["site_fields"] = {name: escape(str(value), quote=True) for name, value in site_fields.items()}
```

Cabinet template and site_static were not copied, as instructed.
