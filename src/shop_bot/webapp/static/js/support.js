// Shared by /cabinet#support and the Mini App. Only the final POST creates
// a ticket: until then all inputs, including File objects, stay in this tab.
async function supportRequest(path, data = {}) {
    const auth = { init_data: window.getTgInitData?.() || '' };
    if (window.RENDERED_USER_ID) auth.expected_user_id = window.RENDERED_USER_ID;
    const headers = { 'X-Requested-With': 'XMLHttpRequest' };
    let body;
    if (data instanceof FormData) {
        for (const [name, value] of Object.entries(auth)) data.set(name, value);
        body = data;
    } else {
        headers['Content-Type'] = 'application/json';
        body = JSON.stringify({ ...data, ...auth });
    }
    const response = await window.apiFetch('/api/support/' + path, { method: 'POST', headers, body });
    if (response.status === 401) return { ok: false, error: 'Войдите в аккаунт заново.' };
    if (response.status === 429) return { ok: false, error: 'Слишком много запросов. Попробуйте позже.' };
    if (response.status === 413) return { ok: false, error: 'Слишком большой файл.' };
    return response.json();
}

class SupportDraft {
    constructor(category, existing, cancel) {
        this.data = { category };
        if (existing) this.data.existing_ticket_id = existing;
        this.files = {};
        this.stack = [];
        this.cancel = cancel;
        this.fields = document.getElementById('support-fields');
        this.submitButton = document.getElementById('support-create-btn');
        this.error = document.getElementById('support-error');
    }

    element(tag, text, className) {
        const el = document.createElement(tag);
        if (text) el.textContent = text;
        if (className) el.className = className;
        return el;
    }

    button(text, click, primary = false) {
        const button = this.element('button', text, primary ? 'support-action primary' : 'support-action');
        button.type = 'button';
        button.addEventListener('click', () => {
            if (!this.busy && !this.disposed) click();
        });
        return button;
    }

    showError(message) {
        this.error.textContent = message;
        if (message) this.error.scrollIntoView({ block: 'nearest' });
    }

    dispose() {
        this.disposed = true;
        this.fields.replaceChildren();
        this.files = {};
        this.showError('');
        this.submitButton.disabled = false;
        document.getElementById('support-draft-view').classList.add('hidden');
    }

    back() {
        if (this.busy) return;
        const previous = this.stack.pop();
        if (previous) this.render(previous);
        else this.cancel();
    }

    next(step) {
        this.stack.push(this.step);
        this.render(step);
    }

    render(step) {
        this.step = step;
        this.fields.replaceChildren();
        this.showError('');
        this.submitButton.classList.add('hidden');
        document.getElementById('support-page').scrollTop = 0;
        step.call(this);
    }

    async start() {
        const category = this.data.category;
        document.getElementById('support-draft-view').classList.remove('hidden');
        document.getElementById('support-draft-title').textContent = category === 'refund'
            ? `Возврат по обращению #${this.data.existing_ticket_id}`
            : document.querySelector(`[data-support-category="${category}"]`).lastChild.textContent;
        this.submitButton.textContent = category === 'idea' ? 'Отправить идею'
            : category === 'refund' ? 'Подать запрос на возврат' : 'Отправить обращение';
        if (category === 'idea') {
            this.render(this.finish);
            return;
        }
        this.submitButton.classList.add('hidden');
        this.fields.textContent = 'Загрузка…';
        try {
            const options = await supportRequest('options', { existing_ticket_id: this.data.existing_ticket_id });
            if (this.disposed) return;
            if (!options.ok) throw new Error(options.error || 'Не удалось загрузить данные');
            this.options = options;
            if (category === 'connection') {
                Object.assign(this.data, options.profile);
                this.render(this.connection);
            } else if (options.selected_payment) {
                this.payment = options.selected_payment;
                this.data.payment_id = this.payment.payment_id;
                this.render(this.finish);
            } else {
                this.render(this.payments);
            }
        } catch (e) {
            if (this.disposed) return;
            this.fields.replaceChildren(this.button('Повторить', () => this.start()));
            this.showError(e.message || 'Ошибка связи');
        }
    }

    select(name, title, choices, onChange) {
        const label = this.element('label', title);
        const select = this.element('select');
        select.name = name;
        for (const [value, text] of choices) {
            const item = this.element('option', text);
            item.value = value;
            select.append(item);
        }
        select.value = this.data[name] || '';
        select.addEventListener('change', () => onChange(select.value));
        label.append(select);
        this.fields.append(label);
        return select;
    }

    regionSearch() {
        const input = this.element('input');
        input.type = 'search';
        input.name = 'region_search';
        input.maxLength = 100;
        input.placeholder = 'Например, моск или татар';
        input.setAttribute('aria-label', 'Поиск региона');
        const results = this.element('div', '', 'support-region-results');
        const fold = text => text.trim().replace(/\s+/g, ' ').toLowerCase().replace(/ё/g, 'е');
        const choose = region => {
            this.data.region = region;
            this.back();
        };
        input.addEventListener('input', () => {
            results.replaceChildren();
            const query = fold(input.value);
            if (!query) return;
            const matches = this.options.catalogs.region.filter(name => fold(name).includes(query));
            for (const name of matches) {
                results.append(this.button(name, () => choose(name)));
            }
            if (!matches.length) {
                results.append(this.element('p', 'Регион не найден. Измените запрос или укажите свой вариант.'),
                    this.button(`Свой вариант: ${input.value.trim()}`, () => choose(input.value.trim())));
            }
        });
        this.fields.append(this.element('p', 'Введите название региона или его часть и выберите результат.'), input, results);
        input.focus();
    }

    connection() {
        const fields = { region: 'Регион', operator: 'Оператор', program: 'Программа' };
        const saved = Object.keys(fields).every(name => this.data[name]);
        if (saved) this.fields.append(this.element('p', 'Проверьте данные подключения. Изменить можно любое поле.'));
        for (const [name, title] of Object.entries(fields)) {
            const choices = this.options.catalogs[name];
            const input = this.element('input');
            input.maxLength = 100;
            input.placeholder = `Свой вариант: ${title.toLowerCase()}`;
            input.setAttribute('aria-label', input.placeholder);
            input.addEventListener('input', () => { this.data[name] = input.value; });
            const custom = !choices.length || (this.data[name] && !choices.includes(this.data[name]));
            // Numeric option values make even a catalog entry named "Свой вариант" unambiguous.
            const select = this.select(name, title, [
                ['', 'Выберите из списка'], ...choices.map((text, i) => [String(i), text]), ['custom', 'Свой вариант'],
            ], value => {
                input.hidden = value !== 'custom';
                this.data[name] = input.hidden ? (choices[value] || '') : input.value;
                if (!input.hidden) input.focus();
            });
            const idx = choices.indexOf(this.data[name]);
            select.value = custom ? 'custom' : idx >= 0 ? String(idx) : '';
            input.value = custom ? this.data[name] || '' : '';
            input.hidden = !custom;
            this.fields.append(input);
            if (name === 'region' && choices.length) {
                this.fields.append(this.button('Найти регион', () => this.next(this.regionSearch)));
            }
        }
        this.fields.append(this.button(saved ? 'Всё верно' : 'Далее', () => {
            if (Object.keys(fields).some(name => !this.data[name]?.trim())) {
                this.showError('Укажите регион, оператора и программу.');
                return;
            }
            if (this.data.program !== this.previousProgram) {
                delete this.data.skip_ping;
                delete this.files.ping;
                delete this.files.settings;
                this.previousProgram = this.data.program;
            }
            this.next(this.finish);
        }, true));
    }

    paymentCard(payment, selectable) {
        const card = this.element('div', '', 'support-detail');
        card.append(this.element('strong', `${payment.amount} · ${payment.action}`),
            this.element('p', `${payment.date} · ${payment.method}\n${payment.status}`));
        if (selectable) card.append(this.button('Выбрать платёж', () => this.choosePayment(payment), true));
        return card;
    }

    payments() {
        const { payments, has_more } = this.options;
        this.fields.append(this.element('p', payments.length
            ? 'Выберите операцию. Время указано по Москве.' : 'Операций нет. Можно приложить подтверждение вручную.'));
        for (const payment of payments) this.fields.append(this.paymentCard(payment, true));
        if (has_more) {
            this.fields.append(this.button('Показать более ранние операции', async () => {
                const step = this.step;
                const offset = payments.length;
                try {
                    const page = await supportRequest('options', { offset, existing_ticket_id: this.data.existing_ticket_id });
                    if (this.disposed || this.step !== step || payments.length !== offset) return;
                    if (!page.ok) return this.showError(page.error);
                    payments.push(...page.payments);
                    this.options.has_more = page.has_more;
                    this.render(this.payments);
                    this.fields.children[offset + 1]?.scrollIntoView({ block: 'nearest' });
                } catch {
                    if (!this.disposed && this.step === step) this.showError('Не удалось загрузить операции.');
                }
            }));
        }
        this.fields.append(this.button('Другой платёж', () => this.choosePayment(null)));
        if (['missing', 'renewal', 'refund'].includes(this.data.category)) {
            this.fields.append(this.button('Списание с баланса не найдено', () => this.choosePayment(null, true)));
        }
    }

    choosePayment(payment, internal = false) {
        if (this.payment !== payment || this.data.internal !== internal) {
            delete this.files.receipt;
            delete this.data.key_id;
        }
        this.payment = payment;
        this.data.internal = internal;
        this.data.payment_id = payment?.payment_id;
        this.data.acknowledge_recent = false;
        this.next(payment?.recent && this.data.category !== 'refund' ? this.recent : this.finish);
    }

    recent() {
        this.fields.append(this.element('p', 'Обработка оплаты может занять до 5 минут.'),
            this.button('Подожду', this.cancel),
            this.button('Всё равно создать обращение', () => {
                this.data.acknowledge_recent = true;
                this.next(this.finish);
            }, true));
    }

    subscription() {
        const keys = this.options.keys;
        if (this.payment?.key_id) {
            const key = keys.find(item => item.key_id === this.payment.key_id);
            this.fields.append(this.element('p', `Подписка: ${key?.label || '#' + this.payment.key_id}`));
            this.data.key_id = this.payment.key_id;
            return;
        }
        const select = this.select('key_id', 'Подписка', [
            ['', 'Выберите подписку'], ...keys.map(key => [key.key_id, key.label]), ['none', 'Нет в списке'],
        ], value => {
            this.data.key_id = Number(value) || undefined;
            this.noKey = value === 'none';
        });
        if (this.noKey || !keys.length) select.value = 'none';
        this.keySelect = select;
    }

    refund() {
        const terms = this.element('div', '', 'support-detail');
        const renderTerms = reason => {
            terms.replaceChildren();
            if (!reason) return;
            if (reason === 'no_access') {
                terms.append(this.element('p', 'Если оплата поступила, доступ не предоставлен по вине сервиса и его невозможно обеспечить в разумный срок, предусмотрен полный возврат (п. 4.2).'));
            }
            if (reason === 'auto') {
                const link = this.element('a', 'Управлять автопродлением в разделе «Ключи»');
                link.href = '#keys';
                terms.append(this.element('p', 'Запрос не отключает автопродление. Списание до отключения обычно не возвращается, кроме п. 4.2 и случаев по закону. Срок 24 часа к таким списаниям не применяется. Спорные списания проверим вручную.'), link);
            } else {
                terms.append(this.element('p', 'После активации возврат обычно не предусмотрен. Запрос на исключение можно подать в течение 24 часов с начала доступа по этой покупке или добавленному периоду продления. Это не гарантирует одобрения. Срок не ограничивает п. 4.2 и права по закону.'));
            }
            terms.append(this.element('p', 'Нужно подтвердить платёж сервису (п. 4.4). Если платили посреднику, обратитесь к получателю перевода. Прямую оплату сервису проверим отдельно (пп. 4.5–4.6). Подача не отключает ключ.'));
        };
        this.select('reason', 'Причина', [['', 'Выберите причину'], ...Object.entries(this.options.reasons)], reason => {
            this.data.reason = reason;
            renderTerms(reason);
        });
        renderTerms(this.data.reason);
        this.fields.append(terms);
    }

    file(name, title, allowPdf = false, parent = this.fields) {
        const label = this.element('label', title, 'support-file support-action');
        const input = this.element('input');
        const hint = this.element('small', this.files[name] ? `Выбрано: ${this.files[name].name}` : 'Выбрать файл');
        hint.setAttribute('aria-live', 'polite');
        input.type = 'file';
        input.name = name;
        input.accept = 'image/jpeg,image/png' + (allowPdf ? ',application/pdf' : '');
        input.addEventListener('change', () => {
            const file = input.files[0];
            if (!file) return;
            if (file.size > 10 * 1024 * 1024 || !file.size) return this.showError('Нужен непустой файл до 10 МБ.');
            if (file.type && !input.accept.split(',').includes(file.type)) return this.showError('Проверьте формат файла.');
            this.files[name] = file;
            hint.textContent = `Выбрано: ${file.name}`;
            this.showError('');
        });
        label.append(input, hint);
        parent.append(label);
        this.requiredFiles.push(name);
    }

    ping() {
        const card = this.element('div', '', 'support-detail');
        const program = this.data.program.trim().replace(/\s+/g, ' ');
        const guides = this.options.ping_guides;
        const key = program.toLowerCase();
        if (this.data.skip_ping) {
            card.append(this.element('strong', 'Проверка пинга пропущена.'),
                this.button('Добавить скриншот пинга', () => {
                    delete this.data.skip_ping;
                    this.render(this.finish);
                }));
        } else {
            const guide = Object.hasOwn(guides, key) ? guides[key] : guides.default;
            card.append(this.element('strong', `Как измерить пинг в ${program}`),
                this.element('p', `${guide}\n${this.options.ping_result}`));
            this.file('ping', 'Скриншот пинга', false, card);
            card.append(this.button('Пропустить, я не знаю', () => {
                delete this.files.ping;
                this.data.skip_ping = true;
                this.render(this.finish);
            }));
        }
        this.fields.append(card);
    }

    finish() {
        const category = this.data.category;
        this.requiredFiles = [];
        this.keySelect = null;
        if (category === 'connection') {
            this.fields.append(this.element('p', 'Скриншоты: JPEG или PNG до 10 МБ каждый.'));
            this.ping();
            this.file('settings', 'Скриншот настроек программы');
        } else if (category !== 'idea') {
            if (this.payment) this.fields.append(this.paymentCard(this.payment, false));
            if (['renewal', 'refund'].includes(category)) this.subscription();
            if (category === 'refund') this.refund();
            if (this.payment?.verified_debit) {
                this.fields.append(this.element('p', 'Запись о списании с баланса будет приложена автоматически.'));
            } else if (this.data.existing_ticket_id && this.data.payment_id && this.payment?.receipt_on_file) {
                this.fields.append(this.element('p', 'Чек уже приложен к этому обращению. Повторная загрузка не нужна.'));
            } else if (this.payment?.internal || this.data.internal) {
                this.file('receipt', 'Скриншот истории операций (JPEG или PNG до 10 МБ)');
            } else {
                this.file('receipt', (category === 'refund' ? 'Чек или иной документ об оплате' : 'Чек')
                    + ' (JPEG, PNG или PDF до 10 МБ)', true);
            }
        }
        const label = this.element('label', category === 'idea' ? 'Ваша идея' : 'Комментарий (необязательно)');
        const input = this.element('textarea');
        input.name = 'text';
        input.rows = category === 'idea' ? 5 : 3;
        input.maxLength = 2000;
        input.value = this.data.text || '';
        input.addEventListener('input', () => { this.data.text = input.value; });
        label.append(input);
        this.fields.append(label);
        this.submitButton.classList.remove('hidden');
        if (category === 'idea') input.focus();
    }

    async submit() {
        if (this.busy || this.disposed || this.step !== this.finish) return;
        if (this.data.category === 'idea' && !this.data.text?.trim()) return this.showError('Опишите идею.');
        if (this.keySelect && !this.keySelect.value) return this.showError('Выберите подписку или «Нет в списке».');
        if (this.data.category === 'refund' && !this.data.reason) return this.showError('Выберите причину.');
        if (this.data.category === 'connection') {
            if (!this.data.skip_ping && !this.files.ping) return this.showError('Добавьте скриншот пинга или нажмите «Пропустить, я не знаю».');
            if (!this.files.settings) return this.showError('Добавьте скриншот настроек программы.');
        }
        if (this.requiredFiles.some(name => !this.files[name])) return this.showError('Приложите необходимые файлы.');
        const form = new FormData();
        for (const [name, value] of Object.entries(this.data)) {
            if (value != null && value !== '') form.set(name, value);
        }
        for (const name of this.requiredFiles) form.set(name, this.files[name]);
        this.busy = true;
        this.submitButton.disabled = true;
        this.showError('');
        try {
            const response = await supportRequest('create', form);
            if (this.disposed) return;
            if (!response.ok) return this.showError(response.error || 'Проверьте данные обращения.');
            return response.ticket_id;
        } catch {
            if (!this.disposed) this.showError('Проверьте связь и историю обращений перед повторной отправкой.');
        } finally {
            this.busy = false;
            if (!this.disposed) this.submitButton.disabled = false;
        }
    }
}
