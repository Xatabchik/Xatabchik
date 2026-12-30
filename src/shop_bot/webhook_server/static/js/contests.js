(() => {
  const root = document.getElementById('contests');
  const dialog = root.querySelector('#ct-confirm');
  const picker = root.querySelector('#ct-picker');
  const dirty = new Set();
  let saving = false;

  function ask(title, text, action = 'Подтвердить') {
    const trigger = document.activeElement;
    dialog.querySelector('h2').textContent = title;
    dialog.querySelector('p').textContent = text;
    dialog.querySelector('[value="ok"]').textContent = action;
    dialog.returnValue = '';
    dialog.showModal();
    return new Promise(resolve => dialog.addEventListener('close', () => {
      trigger?.focus({preventScroll: true});
      resolve(dialog.returnValue === 'ok');
    }, {once: true}));
  }

  function feedback(form, message, error = false, field = '') {
    let note = form.querySelector('.ct-feedback');
    if (!note) {
      note = document.createElement('span');
      note.className = 'ct-feedback';
      form.append(note);
    }
    note.setAttribute('role', error ? 'alert' : 'status');
    note.textContent = message;
    if (!error) return;
    const input = [...form.elements].find(el => el.name === field && el.type !== 'hidden');
    if (input) {
      input.setAttribute('aria-invalid', 'true');
      input.closest('label')?.after(note);
      input.focus();
    } else {
      note.scrollIntoView({block: 'nearest'});
    }
  }

  function effectiveRates() {
    const base = root.querySelector('[name="rule_all_tickets"]');
    if (!base) return;
    const extension = root.querySelector('[name="extend_tickets"]').value;
    for (const group of root.querySelectorAll('[data-package]')) {
      const host = group.querySelector('[name="rule_host_tickets"]').value;
      for (const input of group.querySelectorAll('[name="rule_plan_tickets"]')) {
        const amount = input.value || host || base.value || '0';
        const source = input.value ? 'тариф' : host ? 'пакет' : 'общее правило';
        const extra = !input.value && !host && extension ? ` · продление: ${extension}` : '';
        input.closest('label').querySelector('[data-effective]').textContent = `${amount} · ${source}${extra}`;
      }
    }
  }

  function refresh(form) {
    if (!form?.matches('[data-editor]')) return;
    const changed = [...form.elements].some(el => {
      if (!el.name || el.type === 'hidden') return false;
      if (el.type === 'checkbox') return el.checked !== el.defaultChecked;
      if (el.tagName === 'SELECT') return el.value !== ([...el.options].find(o => o.defaultSelected) || el.options[0])?.value;
      return el.value !== el.defaultValue || el.validity.badInput;
    });
    if (changed) dirty.add(form);
    else dirty.delete(form);
    form.classList.toggle('is-dirty', changed);
    form.closest('.ct-block')?.classList.toggle('has-edits', changed);
    for (const el of form.querySelectorAll('[aria-invalid]')) el.removeAttribute('aria-invalid');
    const note = form.querySelector('.ct-feedback');
    if (note) {
      note.setAttribute('role', 'status');
      note.textContent = changed ? 'Есть несохранённые изменения' : '';
      form.querySelector('.ct-save')?.append(note);
    }
    effectiveRates();
  }
  root.addEventListener('input', e => refresh(e.target.form));
  root.addEventListener('change', e => refresh(e.target.form));
  root.addEventListener('reset', e => requestAnimationFrame(() => refresh(e.target)));
  root.addEventListener('invalid', e => {
    const input = e.target;
    if (!input.form?.matches('[data-editor]')) return;
    if (input.type === 'number') e.preventDefault();
    if (input !== input.form.querySelector('input:invalid, textarea:invalid, select:invalid')) return;
    const message = input.type === 'number' ? 'Введите целое число от 0 до 20.' : input.validationMessage;
    feedback(input.form, message, true);
    input.setAttribute('aria-invalid', 'true');
    input.focus();
  }, true);
  window.addEventListener('beforeunload', e => {
    if (dirty.size) {
      e.preventDefault();
      e.returnValue = true;
    }
  });

  async function mayLeave() {
    return !dirty.size || await ask('Есть несохранённые изменения', 'При переходе введённые данные будут потеряны.', 'Уйти без сохранения');
  }

  document.addEventListener('click', async e => {
    const link = e.target.closest('a[href]');
    if (!link || link.hasAttribute('download') || e.defaultPrevented || e.button !== 0 ||
        e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || link.target === '_blank' || !dirty.size) return;
    e.preventDefault();
    if (await mayLeave()) {
      dirty.clear();
      location.assign(link.href);
    }
  });
  picker?.addEventListener('change', async () => {
    if (await mayLeave()) {
      dirty.clear();
      location.assign(picker.value);
    } else {
      picker.selectedIndex = [...picker.options].findIndex(o => o.defaultSelected);
    }
  });

  function updateSelection() {
    const all = root.querySelector('#ct-select-all');
    if (!all) return;
    const boxes = root.querySelectorAll('input[form="ct-bulk"]');
    const count = [...boxes].filter(el => el.checked).length;
    all.checked = count === boxes.length;
    all.indeterminate = count > 0 && count < boxes.length;
    const bar = root.querySelector('#ct-selected');
    bar.hidden = count === 0;
    bar.querySelector('b').textContent = count;
  }
  root.addEventListener('change', e => {
    if (e.target.id === 'ct-select-all') {
      root.querySelectorAll('input[form="ct-bulk"]').forEach(el => el.checked = e.target.checked);
    }
    if (e.target.form?.id === 'ct-bulk') updateSelection();
  });

  async function json(url, options = {}) {
    const response = await fetch(url, {...options, headers: {Accept: 'application/json'}});
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw new Error('Обновите страницу, проверьте вход в панель и повторите попытку.');
    }
    const data = await response.json();
    if (!response.ok || !data.ok) throw Object.assign(new Error(data.message), {field: data.field});
    return data;
  }

  async function confirmAction(form, data, button) {
    if (form.hasAttribute('data-delete')) {
      const tickets = [...form.elements].filter(el => el.name === 'ticket_ids' && (el.checked || el.type === 'hidden'));
      const links = new Set(tickets.flatMap(el => JSON.parse(el.dataset.links)).map(item => `${item.title} (#${item.id})`));
      const numbers = tickets.map(el => `№${el.dataset.label}`).join(', ');
      return ask(`Удалить билеты: ${tickets.length}?`,
        `${numbers}\nКонкурсы: ${[...links].join(', ')}.\nНомера не вернутся в оборот. История выигрышей сохранится.`, 'Удалить');
    }
    if (form.dataset.preview) {
      const url = new URL(form.dataset.preview, location.href);
      url.searchParams.set('label', data.get('label'));
      const ticket = await json(url);
      const place = form.dataset.place || form.elements.place.selectedOptions[0].textContent;
      const owner = `${ticket.username || 'Участник'} · ID ${ticket.user_id}`;
      const previous = form.dataset.previous;
      const change = previous ? `Вместо №${previous}\nПричина: ${data.get('reason')}\n` : '';
      return ask(previous ? 'Исправить результат?' : 'Записать выигрыш?',
        `${form.dataset.contest}\n${place}\n${change}Билет №${data.get('label')}\n${owner}`,
        previous ? 'Подтвердить исправление' : 'Подтвердить результат');
    }
    return !form.dataset.ask || await ask(button.textContent.trim(), form.dataset.ask);
  }

  // Replace the saved block only: neighbouring drafts must survive each save.
  async function savedBlock(block, data, revision) {
    const page = await fetch(data.target);
    const doc = new DOMParser().parseFromString(await page.text(), 'text/html');
    const next = doc.getElementById(block.id);
    if (!page.ok || !next || next.querySelector('[name="revision"]')?.value !== String(Number(revision) + 1)) {
      throw new Error('Блок сохранён, но данные изменились. Обновите страницу.');
    }
    next.open = true;
    block.replaceWith(next);
    for (const field of root.querySelectorAll('[name="revision"]')) field.value = String(Number(revision) + 1);
    for (const selector of ['.ct-head', '.ct-catalog', '#ct-picker']) {
      const fresh = doc.querySelector(selector);
      const current = root.querySelector(selector);
      if (fresh && current) current.replaceChildren(...fresh.childNodes);
    }
    if (block.id === 'new' && !doc.querySelector('.ct-workspace .ct-note')) {
      root.querySelector('.ct-workspace .ct-note')?.remove();
    }
    history.replaceState(null, '', data.target);
    effectiveRates();
    feedback(next.querySelector('form'), data.message);
    next.querySelector('button[type="submit"]').focus({preventScroll: true});
  }

  root.addEventListener('submit', async e => {
    const form = e.target;
    if (form.method !== 'post') return;
    e.preventDefault();
    if (saving) return;
    saving = true;
    const button = e.submitter || form.querySelector('button[type="submit"]');
    const data = new FormData(form);
    const block = form.closest('.ct-block');
    let redirecting = false;
    try {
      if (!block && [...dirty].some(other => other !== form) && !(await mayLeave())) return;
      button.disabled = true;
      form.setAttribute('aria-busy', 'true');
      form.inert = true;
      if (!await confirmAction(form, data, button)) return;
      data.set('confirm', '1');
      // A named <input name="action"> shadows HTMLFormElement.action.
      const result = await json(form.getAttribute('action'), {method: 'POST', body: data});
      dirty.delete(form);
      if (block) {
        await savedBlock(block, result, data.get('revision'));
      } else {
        dirty.clear();
        redirecting = true;
        location.assign(result.target);
      }
    } catch (error) {
      form.inert = false;
      feedback(form, error instanceof TypeError ? 'Не удалось связаться с сервером. Проверьте соединение.' : error.message, true, error.field);
    } finally {
      if (!redirecting) {
        saving = false;
        button.disabled = false;
        form.inert = false;
        form.removeAttribute('aria-busy');
        if (form.isConnected && document.activeElement === document.body) button.focus();
      }
    }
  });
  window.addEventListener('pageshow', () => {
    saving = false;
    for (const form of root.querySelectorAll('[aria-busy]')) {
      form.inert = false;
      form.removeAttribute('aria-busy');
      form.querySelector('button[type="submit"]').disabled = false;
    }
    root.querySelectorAll('[data-editor]').forEach(refresh);
    updateSelection();
    const block = document.getElementById(location.hash.slice(1));
    if (block?.matches('.ct-block')) block.open = true;
  });
})();
