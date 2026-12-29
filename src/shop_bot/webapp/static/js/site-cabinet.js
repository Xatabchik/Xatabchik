/* Cabinet sections shared by the public site and the Mini App. */
(function () {
    if (!document.body.classList.contains('website-cabinet')) return;

    function loginUrl() {
        return document.body.classList.contains('miniapp-cabinet') ? '/' : '/login';
    }

    const SITE_HASHES = ['contest', 'notifications', 'settings'];
    const MINI_PAGES = [
        'home-page', 'keys-page', 'finance-page', 'referral-page',
        'purchase-page', 'renew-page', 'setup-page', 'support-page',
    ];
    const NAV_BY_HASH = {
        contest: 'nav-contest',
        notifications: 'nav-notifications',
        settings: 'nav-settings',
        pro: 'nav-settings',
        bay: 'nav-buy',
        rebay: 'nav-renew',
        subscriptions: 'nav-keys',
        keys: 'nav-keys',
        earn: 'nav-referral',
        ref: 'nav-referral',
        referral: 'nav-referral',
    };
    const EMAIL_ONLY_ID = 999000000000;

    let notificationItems = [];
    let hasActiveKeys = true;
    let contestPage = 0;
    let contestTab = 'contest';
    let contestPayload = null;

    function hashName() {
        return (window.location.hash || '').replace('#', '');
    }

    function go(hash) {
        window.location.hash = hash || '';
    }

    function hideMiniPages() {
        MINI_PAGES.forEach((id) => {
            const page = document.getElementById(id);
            if (page) page.style.display = 'none';
        });
    }

    function hideSitePages() {
        SITE_HASHES.forEach((name) => {
            const page = document.getElementById(name + '-page');
            if (page) page.hidden = true;
        });
    }

    function markNav(activeId) {
        document.querySelectorAll('#bottom-nav .nav-tab').forEach((btn) => {
            btn.classList.remove('text-primary');
            btn.classList.add('text-gray-500');
        });
        const active = activeId && document.getElementById(activeId);
        if (active) {
            active.classList.remove('text-gray-500');
            active.classList.add('text-primary');
        }
    }

    function showMiniPage(id, navId) {
        hideSitePages();
        hideMiniPages();
        const page = document.getElementById(id);
        if (page) page.style.display = 'flex';
        const nav = document.getElementById('bottom-nav');
        if (nav) nav.style.display = 'flex';
        markNav(navId);
        if (id === 'keys-page' && typeof window._loadKeysPage === 'function') window._loadKeysPage();
        if (id === 'referral-page' && typeof window._loadReferralPage === 'function') window._loadReferralPage();
    }

    function showSitePage(name) {
        hideMiniPages();
        hideSitePages();
        const page = document.getElementById(name + '-page');
        if (page) page.hidden = false;
        const nav = document.getElementById('bottom-nav');
        if (nav) nav.style.display = 'flex';
        markNav(NAV_BY_HASH[name]);
        if (name === 'contest') loadContest(contestPage);
        if (name === 'notifications') loadNotifications();
        if (name === 'settings') loadSettings();
    }

    function applySiteHash() {
        const hash = hashName();
        if (hash === 'pro' || hash === 'settings') {
            showSitePage('settings');
            return;
        }
        if (hash === 'contest' && document.body.classList.contains('contest-ui-hidden')) {
            go('');
            return;
        }
        if (SITE_HASHES.includes(hash)) {
            showSitePage(hash);
            return;
        }
        hideSitePages();
        if (hash === 'subscriptions') {
            showMiniPage('keys-page', 'nav-keys');
            return;
        }
        if (hash === 'earn' || hash === 'ref') {
            showMiniPage('referral-page', 'nav-referral');
            return;
        }
        if (hash === 'setup' || hash === 'gifts') {
            go('');
            return;
        }
        if (!hasActiveKeys && hash === 'rebay') {
            go('');
            return;
        }
        if (NAV_BY_HASH[hash] && window.matchMedia('(min-width: 900px)').matches) {
            markNav(NAV_BY_HASH[hash]);
        }
    }

    function escapeText(value) {
        return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
            '&': '&amp;',
            '<': '&lt;',
            '>': '&gt;',
            '"': '&quot;',
            "'": '&#39;',
        }[ch]));
    }

    function pickHomeKey(keys) {
        const rows = (keys || []).filter((key) => key && key.key_id != null && !key.is_gift);
        if (!rows.length) return null;
        const personal = rows.find((key) => key.is_personal);
        if (personal) return personal;
        if (rows.length === 1) return rows[0];
        return rows.slice().sort((a, b) => {
            const left = String(a.created_at || '');
            const right = String(b.created_at || '');
            if (left !== right) return right.localeCompare(left);
            return Number(b.key_id || 0) - Number(a.key_id || 0);
        })[0];
    }

    function homeKeyCard(keyId) {
        const source = document.querySelector('#profile-keys-list-container .glass-card[data-key-id="' + keyId + '"]');
        if (!source) return null;
        const card = source.cloneNode(true);
        card.style.display = '';
        card.classList.add('site-home-key-card');
        card.querySelectorAll('[id]').forEach((node) => {
            node.id = 'home-' + node.id;
        });
        const content = card.querySelector('.key-content');
        const icon = card.querySelector('.rotate-icon');
        if (content) {
            content.classList.add('expanded');
            content.style.maxHeight = '';
        }
        if (icon) icon.classList.add('expanded');
        return card;
    }

    function renderHomeOverview(keys) {
        const list = document.getElementById('site-home-overview-list');
        if (!list) return;
        const key = pickHomeKey(keys);
        if (!key) {
            list.innerHTML = '<div class="site-cabinet-muted">Активных подписок пока нет</div>';
            return;
        }
        const card = homeKeyCard(key.key_id);
        if (!card) {
            list.innerHTML = '<div class="site-cabinet-muted">Активных подписок пока нет</div>';
            return;
        }
        list.replaceChildren(card);
    }

    function formatWhen(value) {
        if (!value) return '';
        const date = new Date(String(value).replace(' ', 'T'));
        if (Number.isNaN(date.getTime())) return String(value);
        return date.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
    }

    function note(text) {
        if (typeof showNotification === 'function') showNotification(text, 'error');
    }

    function okNote(text) {
        if (typeof showNotification === 'function') showNotification(text, 'success');
    }

    function readKey() {
        return 'xatab-notifications-read-' + (window.RENDERED_USER_ID || 'account');
    }

    function readIds() {
        try {
            return new Set(JSON.parse(localStorage.getItem(readKey()) || '[]'));
        } catch (error) {
            return new Set();
        }
    }

    function setBadge(count) {
        ['site-notification-badge', 'site-home-notification-badge'].forEach((id) => {
            const badge = document.getElementById(id);
            if (!badge) return;
            badge.hidden = !count;
            badge.textContent = count > 9 ? '9+' : String(count);
        });
    }

    function renderNotificationRows() {
        const status = document.getElementById('site-notifications-status');
        const list = document.getElementById('site-notifications-list');
        if (!status || !list) return;
        const read = readIds();
        list.replaceChildren();
        if (!notificationItems.length) {
            status.textContent = 'Пока нет уведомлений';
            setBadge(0);
            return;
        }
        status.textContent = '';
        notificationItems.forEach((item) => {
            const card = document.createElement('article');
            card.className = 'site-cabinet-card glass-card' + (read.has(item.id) ? '' : ' is-unread');
            if (!read.has(item.id)) {
                const mark = document.createElement('span');
                mark.className = 'site-notification-new';
                mark.textContent = 'Новое';
                card.append(mark);
            }
            const head = document.createElement('strong');
            head.textContent = item.title || 'Уведомление';
            const body = document.createElement('p');
            body.textContent = item.message || '';
            body.style.whiteSpace = 'pre-wrap';
            card.append(head, body);
            if (item.created_at) {
                const time = document.createElement('time');
                time.textContent = formatWhen(item.created_at);
                card.append(time);
            }
            list.append(card);
        });
        setBadge(notificationItems.filter((item) => !read.has(item.id)).length);
    }

    function contestCard(title) {
        const card = document.createElement('article');
        card.className = 'site-cabinet-card glass-card';
        if (title) {
            const head = document.createElement('strong');
            head.textContent = title;
            card.append(head);
        }
        return card;
    }

    function ticketStatusText(contest, number) {
        const stored = contest && contest.ticket_statuses
            ? contest.ticket_statuses[String(number)]
            : '';
        if (stored) return stored;
        if (!contest || contest.status !== 'drawn') return 'Участвует';
        const won = (contest.won_tickets || []).map((ticket) => String(ticket));
        return won.includes(String(number)) ? 'Выиграл' : 'Не участвует';
    }

    function contestTicket(number, statusText, placeText) {
        const ticket = document.createElement('div');
        ticket.className = statusText === 'Выиграл' ? 'site-contest-ticket is-winner' : 'site-contest-ticket';
        const stub = document.createElement('span');
        stub.className = 'site-contest-ticket-stub';
        const gift = document.createElement('img');
        gift.src = '/static/img/contest-gift.png';
        gift.alt = '';
        stub.append(gift);
        const copy = document.createElement('span');
        copy.className = 'site-contest-ticket-copy';
        const label = document.createElement('strong');
        label.textContent = '#' + String(number);
        const status = document.createElement('span');
        status.className = 'site-contest-ticket-status';
        status.textContent = placeText ? placeText + ' · ' + statusText : statusText;
        copy.append(label, status);
        ticket.append(stub, copy);
        return ticket;
    }

    function contestLine(card, text) {
        if (!text) return;
        const line = document.createElement('p');
        line.textContent = text;
        card.append(line);
    }

    function contestTabButton(id, label) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = contestTab === id ? 'is-active' : '';
        button.setAttribute('role', 'tab');
        button.setAttribute('aria-selected', contestTab === id ? 'true' : 'false');
        button.textContent = label;
        button.addEventListener('click', () => {
            contestTab = id;
            if (contestPayload) renderContest(contestPayload);
        });
        return button;
    }

    function renderContestPanel(contest) {
        if (contestTab === 'conditions') {
            const rules = contestCard('Условия');
            contestLine(rules, contest.description || 'Условия пока не указаны.');
            return rules;
        }
        if (contestTab === 'help') {
            const help = contestCard('Как получить билеты');
            const rules = contest.rules || [];
            if (!rules.length && !contest.help_text) {
                contestLine(help, 'Правила начисления билетов пока не указаны.');
            }
            rules.forEach((rule) => {
                contestLine(help, rule.label + ' — +' + String(rule.count));
            });
            contestLine(help, contest.help_text || '');
            return help;
        }
        const summary = contestCard(contest.title || 'Конкурс');
        contestLine(summary, contest.status_text || '');
        if (contest.status !== 'drawn') {
            contestLine(summary, 'Билеты до: ' + (contest.ends_at || ''));
            contestLine(summary, 'Розыгрыш: ' + (contest.draw_at || ''));
        }
        if (contest.prizes) contestLine(summary, 'Призы: ' + contest.prizes);
        contestLine(summary, 'Ваши билеты: ' + String(contest.ticket_count || 0));
        return summary;
    }

    function contestPhoneCard(phone) {
        const card = contestCard('Телефон');
        card.classList.add('site-contest-phone');
        contestLine(card, phone
            ? 'Номер можно изменить. Он нужен, чтобы связаться по конкурсу.'
            : 'Укажите телефон, чтобы открыть конкурс и билеты. Позже номер можно изменить в настройках.');
        const form = document.createElement('form');
        form.className = 'site-settings-form';
        form.id = 'site-contest-phone-form';
        const label = document.createElement('label');
        label.textContent = 'Номер телефона';
        const input = document.createElement('input');
        input.type = 'tel';
        input.name = 'phone';
        input.inputMode = 'tel';
        input.autocomplete = 'tel';
        input.required = true;
        input.placeholder = '+7 900 000-00-00';
        input.value = phone || '';
        label.append(input);
        const button = document.createElement('button');
        button.type = 'submit';
        button.className = 'site-cabinet-primary';
        button.textContent = phone ? 'Изменить телефон' : 'Сохранить телефон';
        form.append(label, button);
        form.addEventListener('submit', (event) => {
            event.preventDefault();
            savePhone(input.value, () => loadContest(contestPage));
        });
        card.append(form);
        return card;
    }

    async function savePhone(value, onSaved) {
        try {
            const response = await window.apiFetch('/api/site/phone', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ phone: value }),
            });
            const data = await response.json();
            if (!response.ok || !data.ok) {
                note(data.detail || data.error || 'Не удалось сохранить телефон');
                return;
            }
            okNote('Телефон сохранён');
            if (typeof onSaved === 'function') onSaved(data.phone);
        } catch (error) {
            note('Не удалось сохранить телефон');
        }
    }

    function renderContest(data) {
        const status = document.getElementById('site-contest-status');
        const body = document.getElementById('site-contest-body');
        if (!status || !body) return;
        body.replaceChildren();
        const contest = data && data.contest;
        if (!contest) {
            contestPayload = null;
            status.textContent = 'Сейчас нет открытых конкурсов.';
            return;
        }
        contestPayload = data;
        status.textContent = '';
        if (contest.needs_phone) {
            body.append(contestPhoneCard(contest.phone || ''));
            return;
        }
        const tabs = document.createElement('div');
        tabs.className = 'site-contest-tabs';
        tabs.setAttribute('role', 'tablist');
        tabs.append(
            contestTabButton('contest', 'Конкурс'),
            contestTabButton('conditions', 'Условия'),
            contestTabButton('help', 'Как получить билеты'),
        );
        body.append(tabs, renderContestPanel(contest));

        const tickets = contestCard('Мои билеты');
        const numbers = contest.tickets || [];
        if (!numbers.length) {
            contestLine(tickets, 'Билетов пока нет.');
        } else {
            const row = document.createElement('div');
            row.className = 'site-contest-tickets';
            numbers.forEach((number) => {
                row.append(contestTicket(number, ticketStatusText(contest, number)));
            });
            tickets.append(row);
        }
        if ((contest.pages || 1) > 1) {
            const pager = document.createElement('div');
            pager.className = 'site-contest-pager';
            const prev = document.createElement('button');
            prev.type = 'button';
            prev.setAttribute('aria-label', 'Предыдущие билеты');
            prev.innerHTML = '<span class="material-symbols-rounded">chevron_left</span>';
            prev.disabled = contest.page <= 0;
            prev.addEventListener('click', () => loadContest(contest.page - 1, true));
            const label = document.createElement('span');
            label.textContent = String((contest.page || 0) + 1) + ' / ' + String(contest.pages);
            const next = document.createElement('button');
            next.type = 'button';
            next.setAttribute('aria-label', 'Следующие билеты');
            next.innerHTML = '<span class="material-symbols-rounded">chevron_right</span>';
            next.disabled = contest.page >= contest.pages - 1;
            next.addEventListener('click', () => loadContest(contest.page + 1, true));
            pager.append(prev, label, next);
            tickets.append(pager);
        }
        body.append(tickets);

        if (contest.status === 'drawn') {
            const results = contestCard('Итоги розыгрыша');
            const winners = contest.winners || [];
            if (!winners.length) {
                contestLine(results, 'Розыгрыш завершён. Билетов для выбора победителя не было.');
            } else {
                const row = document.createElement('div');
                row.className = 'site-contest-tickets';
                winners.forEach((ticket, index) => {
                    row.append(contestTicket(ticket, 'Выиграл', String(index + 1) + ' место'));
                });
                results.append(row);
            }
            body.append(results);
        }
    }

    async function loadContest(page, keepView) {
        const status = document.getElementById('site-contest-status');
        const body = document.getElementById('site-contest-body');
        if (!status || !body) return;
        contestPage = Math.max(0, Number(page) || 0);
        if (!keepView) {
            status.textContent = 'Загрузка...';
            body.replaceChildren();
        }
        try {
            const response = await window.apiFetch('/api/site/contest?page=' + contestPage);
            if (response.status === 401) {
                window.location.href = loginUrl();
                return;
            }
            const data = await response.json();
            if (!response.ok || !data.ok) throw new Error('contest');
            // The admin may have disabled contests after this cabinet was opened.
            if (data.hidden) {
                contestPayload = null;
                body.replaceChildren();
                document.body.classList.add('contest-ui-hidden');
                document.querySelectorAll('[data-site-hash="contest"]').forEach(el => el.remove());
                if (hashName() === 'contest') go('');
                return;
            }
            if (document.body.classList.contains('contest-ui-hidden')) return;
            contestPayload = data;
            renderContest(data);
        } catch (error) {
            status.textContent = 'Не удалось загрузить конкурс';
        }
    }

    async function loadNotifications() {
        const status = document.getElementById('site-notifications-status');
        const list = document.getElementById('site-notifications-list');
        if (!status || !list) return;
        status.textContent = 'Загрузка...';
        list.replaceChildren();
        try {
            const response = await window.apiFetch('/api/site/notifications');
            if (response.status === 401) {
                window.location.href = loginUrl();
                return;
            }
            const data = await response.json();
            notificationItems = data.notifications || [];
            renderNotificationRows();
        } catch (error) {
            status.textContent = 'Не удалось загрузить уведомления';
        }
    }

    function setSwitch(enabled) {
        const toggle = document.getElementById('site-expiry-toggle');
        if (!toggle) return;
        toggle.setAttribute('aria-pressed', enabled ? 'true' : 'false');
        toggle.classList.toggle('is-on', !!enabled);
    }

    async function loadSettings() {
        const email = document.getElementById('site-settings-email');
        const telegram = document.getElementById('site-settings-telegram');
        const passwordCard = document.getElementById('site-settings-password-card');
        const userId = Number(window.RENDERED_USER_ID || 0);
        if (telegram) telegram.textContent = userId > 0 && userId < EMAIL_ONLY_ID ? 'Привязан' : 'Не привязан';
        try {
            const profile = await window.apiFetch('/api/user/profile-info', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ token: window.getAuthToken() }),
            });
            const info = await profile.json();
            if (email) {
                email.textContent = info.has_email_auth
                    ? (info.auth_email || 'Почта указана')
                    : 'Не указан';
            }
            const phoneValue = document.getElementById('site-settings-phone');
            const phoneInput = document.getElementById('site-settings-phone-input');
            const phoneSave = document.getElementById('site-settings-phone-save');
            if (phoneValue) phoneValue.textContent = info.phone || 'Не указан';
            if (phoneInput && info.phone) phoneInput.value = info.phone;
            if (phoneSave) phoneSave.textContent = info.phone ? 'Изменить телефон' : 'Указать телефон';
            const phoneDelete = document.getElementById('site-settings-phone-delete');
            if (phoneDelete) phoneDelete.hidden = !info.phone;
            if (passwordCard) passwordCard.hidden = false;
            const profileBtn = document.getElementById('site-settings-profile');
            if (profileBtn) profileBtn.hidden = false;
        } catch (error) {
            if (email) email.textContent = 'Не удалось загрузить профиль';
        }
        try {
            const response = await window.apiFetch('/api/site/settings');
            const data = await response.json();
            setSwitch(!!data.expiry_notifications);
            const phoneCard = document.querySelector('.site-settings-contact-phone');
            if (phoneCard) phoneCard.hidden = data.phone_request_enabled === false;
        } catch (error) {
            setSwitch(true);
        }
    }

    let searchTimer = null;

    function renderHomeBalance(balance) {
        const node = document.querySelector('#site-home-balance [data-balance-display]');
        if (!node) return;
        const numeric = Number(balance);
        node.textContent = Number.isFinite(numeric) ? numeric.toFixed(2) + ' ₽' : '—';
    }

    function closeKeySearch() {
        const panel = document.getElementById('site-key-search-panel');
        if (panel) {
            panel.hidden = true;
            panel.innerHTML = '';
        }
    }

    function openFoundKey(item) {
        closeKeySearch();
        const field = document.getElementById('site-key-search-input');
        const clearBtn = document.getElementById('site-key-search-clear');
        if (field) field.value = '';
        if (clearBtn) clearBtn.hidden = true;
        const keyId = parseInt(item && item.key_id, 10);
        if (keyId) {
            window._pendingKeysPageFocus = { keyId: keyId, isGift: !!(item && item.is_gift) };
        }
        if (hashName() === 'subscriptions') {
            showMiniPage('keys-page', 'nav-keys');
            return;
        }
        go('subscriptions');
    }

    async function renderKeySearch(query) {
        const panel = document.getElementById('site-key-search-panel');
        const clearBtn = document.getElementById('site-key-search-clear');
        if (!panel) return;
        const q = query.trim().slice(0, 128);
        if (clearBtn) clearBtn.hidden = !q;
        if (q.length < 2) {
            closeKeySearch();
            return;
        }
        panel.hidden = false;
        panel.innerHTML = '<div class="site-cabinet-muted">Ищем ключи...</div>';
        try {
            const response = await window.apiFetch('/api/keys/search', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ query: q, token: window.getAuthToken() || '' }),
            });
            const data = await response.json();
            if (!data.ok) {
                panel.innerHTML = `<div class="site-cabinet-muted">${escapeText(data.error || 'Не удалось найти ключи')}</div>`;
                return;
            }
            const items = Array.isArray(data.items) ? data.items : [];
            if (!data.total || !items.length) {
                panel.innerHTML = '<div class="site-cabinet-muted">Ключи не найдены</div>';
                return;
            }
            panel.innerHTML = `<div class="site-key-search-meta">Найдено: ${Number(data.total) || items.length}</div>` + items.map((item, index) => {
                const title = escapeText(item.name || 'Подписка');
                const meta = [item.host_name, item.expire_date_str ? 'до ' + item.expire_date_str : '', item.remaining_str]
                    .filter(Boolean)
                    .map(escapeText)
                    .join(' · ');
                return `<button type="button" class="site-key-search-hit" data-search-hit="${index}">
                    <span><strong>${title}</strong><span>${meta}</span></span>
                    <b>${escapeText(item.status_text || '')}</b>
                </button>`;
            }).join('');
            panel.querySelectorAll('.site-key-search-hit').forEach((node) => {
                const index = parseInt(node.getAttribute('data-search-hit') || '', 10);
                node.addEventListener('click', () => openFoundKey(items[index]));
            });
        } catch (error) {
            panel.innerHTML = '<div class="site-cabinet-muted">Не удалось найти ключи</div>';
        }
    }

    function bindKeySearch() {
        const input = document.getElementById('site-key-search-input');
        const clearBtn = document.getElementById('site-key-search-clear');
        if (!input) return;
        input.addEventListener('input', () => {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(() => renderKeySearch(input.value || ''), 180);
        });
        input.addEventListener('keydown', (event) => {
            if (event.key === 'Escape') {
                input.value = '';
                renderKeySearch('');
            }
        });
        clearBtn?.addEventListener('click', () => {
            input.value = '';
            renderKeySearch('');
            input.focus();
        });
        document.addEventListener('click', (event) => {
            const chrome = document.getElementById('site-cabinet-chrome');
            if (chrome && !chrome.contains(event.target)) closeKeySearch();
        });
    }

    async function refreshKeyRules() {
        try {
            const response = await window.apiFetch('/api/user-status');
            const data = await response.json();
            const keys = data.keys || [];
            hasActiveKeys = keys.some((key) => key && key.status_text && key.status_text !== 'Истёк');
            renderHomeOverview(keys);
            renderHomeBalance(data.balance);
            window.refreshSiteHomeOverview = refreshKeyRules;
        } catch (error) {
            hasActiveKeys = true;
            renderHomeOverview([]);
        }
        ['nav-renew', 'renew-btn'].forEach((id) => {
            const el = document.getElementById(id);
            if (el && window.matchMedia('(min-width: 900px)').matches) {
                el.style.display = hasActiveKeys ? '' : 'none';
            }
        });
        applySiteHash();
    }

    function bindDesktopBrand() {
        const brand = document.querySelector('.site-desk-brand');
        const top = document.querySelector('#site-cabinet-chrome .site-cabinet-top');
        const logo = document.querySelector('#home-page header img');
        const title = document.querySelector('#home-page header h1');
        if (!brand) return;
        if (top && brand.parentElement !== top) top.prepend(brand);
        const image = brand.querySelector('img');
        const label = brand.querySelector('.site-desk-brand-title');
        if (image && logo) {
            image.src = logo.getAttribute('src') || '';
            image.hidden = logo.hidden || !image.src;
        }
        if (label && title) label.textContent = title.textContent.trim();
    }

    function placeDesktopLogout() {
        const nav = document.getElementById('bottom-nav');
        const logout = document.getElementById('site-nav-logout');
        if (!nav || !logout) return;
        const desktop = window.matchMedia('(min-width: 900px)').matches;
        if (desktop) {
            if (logout.parentElement !== document.body) document.body.append(logout);
            return;
        }
        if (logout.parentElement !== nav) nav.append(logout);
    }

    function bindDesktopLabels() {
        const desktop = window.matchMedia('(min-width: 900px)').matches;
        const keysTitle = document.querySelector('#keys-page h1');
        const referralTitle = document.querySelector('#referral-page h1');
        if (keysTitle) keysTitle.textContent = 'Ключи';
        if (referralTitle) referralTitle.textContent = desktop ? 'Партнёрка' : 'Рефералка';
        const keysLabel = document.querySelector('#nav-keys span:last-child');
        if (keysLabel) keysLabel.textContent = 'Ключи';
        const referralLabel = document.querySelector('#nav-referral span:last-child');
        if (referralLabel) referralLabel.textContent = desktop ? 'Партнёрка' : 'Рефералка';
        if (!desktop) return;
    }

    function bind() {
        bindDesktopBrand();
        bindDesktopLabels();
        placeDesktopLogout();
        window.addEventListener('resize', () => {
            bindDesktopLabels();
            placeDesktopLogout();
        });
        const homeLinks = document.getElementById('site-home-links');
        const homeMain = document.querySelector('#home-page main');
        if (homeLinks && homeMain) homeMain.append(homeLinks);
        const purchaseBtn = document.getElementById('purchase-btn');
        const renewBtn = document.getElementById('renew-btn');
        if (homeMain && purchaseBtn && renewBtn && !document.getElementById('site-home-actions')) {
            const actions = document.createElement('div');
            actions.id = 'site-home-actions';
            purchaseBtn.before(actions);
            actions.append(purchaseBtn, renewBtn);
            const contestTicketLink = document.getElementById('site-home-contest-ticket');
            if (contestTicketLink) actions.append(contestTicketLink);
        }
        const homeOverview = document.getElementById('site-home-overview');
        if (homeOverview && homeMain) homeMain.append(homeOverview);
        window.refreshSiteHomeOverview = refreshKeyRules;
        bindKeySearch();
        document.querySelectorAll('[data-site-hash]').forEach((node) => {
            node.addEventListener('click', () => {
                const menu = document.getElementById('settings-menu');
                if (menu) menu.classList.add('hidden');
                const hash = node.getAttribute('data-site-hash') || '';
                if (hash === 'support') {
                    window.location.hash = 'support';
                    return;
                }
                go(hash);
            });
        });
        document.getElementById('site-notifications-read-all')?.addEventListener('click', () => {
            localStorage.setItem(readKey(), JSON.stringify(notificationItems.map((item) => item.id)));
            renderNotificationRows();
        });
        document.getElementById('site-settings-profile')?.addEventListener('click', () => {
            if (typeof openEditProfileModal === 'function') openEditProfileModal();
        });
        document.getElementById('site-settings-promo')?.addEventListener('click', () => go('bay'));
        document.getElementById('site-settings-password')?.addEventListener('submit', async (event) => {
            event.preventDefault();
            const form = event.currentTarget;
            const current = form.elements.namedItem('current_password').value;
            const next = form.elements.namedItem('new_password').value;
            const confirm = form.elements.namedItem('confirm_password').value;
            if (next !== confirm) {
                note('Пароли не совпадают');
                return;
            }
            try {
                const response = await window.apiFetch('/api/user/profile/change-password', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        current_password: current,
                        new_password: next,
                        token: window.getAuthToken() || '',
                    }),
                });
                const result = await response.json();
                if (result.ok) {
                    okNote('Пароль обновлён');
                    form.reset();
                } else {
                    note(result.error || 'Не удалось обновить пароль');
                }
            } catch (error) {
                note('Не удалось связаться с сервером');
            }
        });
        document.getElementById('site-settings-phone-form')?.addEventListener('submit', (event) => {
            event.preventDefault();
            const input = document.getElementById('site-settings-phone-input');
            savePhone(input ? input.value : '', (phone) => {
                const phoneValue = document.getElementById('site-settings-phone');
                const phoneSave = document.getElementById('site-settings-phone-save');
                if (phoneValue) phoneValue.textContent = phone;
                if (input) input.value = phone;
                if (phoneSave) phoneSave.textContent = 'Изменить телефон';
                const phoneDelete = document.getElementById('site-settings-phone-delete');
                if (phoneDelete) phoneDelete.hidden = false;
            });
        });
        document.getElementById('site-settings-phone-delete')?.addEventListener('click', async () => {
            try {
                const response = await window.apiFetch('/api/site/phone', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ clear: true }),
                });
                const data = await response.json();
                if (!response.ok || !data.ok) {
                    note(data.detail || data.error || 'Не удалось удалить телефон');
                    return;
                }
                const phoneValue = document.getElementById('site-settings-phone');
                const phoneInput = document.getElementById('site-settings-phone-input');
                const phoneSave = document.getElementById('site-settings-phone-save');
                const phoneDelete = document.getElementById('site-settings-phone-delete');
                if (phoneValue) phoneValue.textContent = 'Не указан';
                if (phoneInput) phoneInput.value = '';
                if (phoneSave) phoneSave.textContent = 'Указать телефон';
                if (phoneDelete) phoneDelete.hidden = true;
                okNote('Телефон удалён');
            } catch (error) {
                note('Не удалось удалить телефон');
            }
        });
        document.getElementById('site-expiry-toggle')?.addEventListener('click', async () => {
            const toggle = document.getElementById('site-expiry-toggle');
            const next = toggle.getAttribute('aria-pressed') !== 'true';
            try {
                const response = await window.apiFetch('/api/site/settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ expiry_notifications: next }),
                });
                const data = await response.json();
                if (!response.ok) throw new Error('settings');
                setSwitch(!!data.expiry_notifications);
            } catch (error) {
                note('Не удалось сохранить настройку');
            }
        });
        document.getElementById('site-close-sessions')?.addEventListener('click', async () => {
            try {
                const response = await window.apiFetch('/api/site/close-sessions', {
                    method: 'POST',
                    headers: { 'X-Site-Action': 'close-sessions' },
                });
                const data = await response.json();
                if (!response.ok || !data.ok) throw new Error('sessions');
                okNote('Другие сессии завершены');
            } catch (error) {
                note('Не удалось завершить сессии');
            }
        });
        const logout = () => {
            const done = () => {
                window.removeAuthToken();
                window.location.href = loginUrl();
            };
            if (typeof window.apiFetch === 'function') {
                window.apiFetch('/api/auth/logout', { method: 'POST' }).finally(done);
            } else {
                done();
            }
        };
        document.getElementById('site-settings-logout')?.addEventListener('click', logout);
        document.getElementById('site-nav-logout')?.addEventListener('click', logout);
        window.addEventListener('hashchange', applySiteHash);
        window.addEventListener('appReady', () => {
            applySiteHash();
            refreshKeyRules();
            loadNotifications();
        });
        applySiteHash();
        loadNotifications();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bind);
    } else {
        bind();
    }
})();
