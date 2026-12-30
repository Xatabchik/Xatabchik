(() => {
  const root = document.getElementById('settings');
  const groups = [...root.querySelectorAll('[data-settings-group]')];
  const links = [...root.querySelectorAll('[data-group]')];
  const picker = root.querySelector('#settings-picker');
  const search = root.querySelector('#settings-search');
  const results = root.querySelector('#settings-results');
  const other = root.querySelector('#other-payments');
  const dirty = new Set();
  const editedSecrets = new WeakSet();
  const unsaved = document.getElementById('settings-unsaved');
  const leave = document.getElementById('settings-leave');
  let pendingLeave = null;

  // Password managers fill empty secret fields with the panel login.
  // Those values are not edits until the user types in the field.
  function clearAutofill(form) {
    for (const field of form.elements) {
      if (field.type === 'password' && !editedSecrets.has(field) && field.value !== field.defaultValue) {
        field.value = field.defaultValue;
      }
    }
  }
  function clearPageAutofill() {
    for (const form of root.querySelectorAll('[data-settings-form]')) {
      clearAutofill(form);
      updateDirty(form);
    }
  }

  function groupPayments() {
    for (const block of root.querySelectorAll('[data-configured]')) {
      if (block.dataset.configured === 'no' && block.parentElement !== other) {
        other.append(block);
        if (block.open) other.open = true;
      } else if (block.dataset.configured === 'yes' && block.parentElement === other) {
        other.before(block);
      }
    }
    const count = other.querySelectorAll('.settings-block').length;
    other.hidden = !count;
    other.querySelector('[data-count]').textContent = count;
  }

  function navigate(id, scroll = false) {
    if (id === 'buttons') {
      location.replace(root.dataset.buttonsUrl || location.pathname);
      return;
    }
    if (id === 'instructions') id = 'bots';
    if (id === 'hosts') {
      const hosts = document.querySelector('a[href*="tab=hosts"]');
      location.replace(hosts ? hosts.href : location.pathname + '?tab=hosts');
      return;
    }
    const target = document.getElementById(id);
    const group = target?.closest('[data-settings-group]') ||
      (id === 'referrals' ? document.getElementById('partners') : groups[0]);
    const block = target?.closest('.settings-block');
    search.value = '';
    results.hidden = true;
    for (const section of groups) section.hidden = section !== group;
    for (const link of links) {
      if (link.dataset.group === group.id) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    picker.value = group.id;
    if (block) {
      if (other.contains(block)) other.open = true;
      block.open = true;
      if (scroll) {
        block.querySelector('summary').focus({preventScroll: true});
        block.scrollIntoView({block: 'start'});
      }
    } else if (scroll && root.getBoundingClientRect().top < 0) {
      root.scrollIntoView({block: 'start'});
    }
  }

  function remember(id) {
    const url = new URL(location.href);
    url.searchParams.set('tab', id);
    url.hash = id;
    history.replaceState(null, '', url);
  }

  root.addEventListener('click', event => {
    const link = event.target.closest('a[href^="#"]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const id = link.hash.slice(1);
    remember(id);
    navigate(id, true);
    const field = document.getElementById(link.dataset.field);
    if (field) {
      field.scrollIntoView({block: 'center'});
      // Do not open the soft keyboard just because the user picked a result.
      if (matchMedia('(pointer: fine)').matches) field.focus({preventScroll: true});
      field.animate([{outline: '2px solid currentColor'}, {outline: '2px solid transparent'}], 1500);
    }
  });
  picker.addEventListener('change', () => {
    remember(picker.value);
    navigate(picker.value);
  });
  let fitting = false;
  root.addEventListener('toggle', event => {
    const block = event.target;
    if (fitting || !block.matches('.settings-block') || block.closest('[hidden]')) return;
    if (block.open) remember(block.id);
    else if (location.hash === '#' + block.id) remember(picker.value);
  }, true);
  window.addEventListener('hashchange', () => navigate(location.hash.slice(1), true));

  // Search labels and aliases, never input values (including tokens and drafts).
  const normalize = value => value.toLowerCase().replaceAll('ё', 'е').replace(/[-_‑]/g, ' ');
  search.addEventListener('input', () => {
    const query = normalize(search.value.trim());
    if (!query) return navigate(picker.value);
    const terms = query.split(/\s+/);
    const list = results.querySelector('div');
    list.replaceChildren();
    for (const section of groups) {
      section.hidden = true;
      for (const item of section.querySelectorAll('[data-search]')) {
        const title = item.querySelector('strong')?.textContent || item.querySelector('span').firstChild.textContent;
        const labels = [...item.querySelectorAll('label')];
        const text = normalize([section.dataset.settingsGroup, title, item.dataset.search,
          ...labels.map(label => label.textContent)].join(' '));
        if (!terms.every(term => text.includes(term))) continue;
        const matches = labels.filter(label => normalize(label.textContent).includes(query));
        const match = matches.find(label => label.control?.type === 'checkbox') || matches[0];
        const link = document.createElement('a');
        link.href = item.id ? '#' + item.id : item.href;
        if (match?.control?.id) link.dataset.field = match.control.id;
        link.className = 'settings-link';
        const name = document.createElement('span');
        name.textContent = title;
        const path = document.createElement('small');
        path.textContent = [section.dataset.settingsGroup, match?.textContent.trim()].filter(Boolean).join(' · ');
        name.append(path);
        link.append(name);
        list.append(link);
      }
    }
    results.querySelector('h2').textContent = list.childElementCount ?
      `Результаты поиска · ${list.childElementCount}` : 'Ничего не найдено';
    results.hidden = false;
  });
  search.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !results.hidden) {
      event.preventDefault();
      results.querySelector('a')?.click();
    }
    if (event.key === 'Escape') navigate(picker.value);
  });

  function updateDirty(form) {
    clearAutofill(form);
    const changed = [...form.elements].some(field => {
      if (!field.name || field.type === 'hidden' || field.name === 'smtp_test_email') return false;
      if (field.type === 'checkbox') return field.checked !== field.defaultChecked;
      if (field.tagName === 'SELECT') {
        const initial = [...field.options].find(opt => opt.defaultSelected) || field.options[0];
        return field.value !== initial?.value;
      }
      return field.value !== field.defaultValue || field.validity.badInput;
    });
    if (changed) dirty.add(form);
    else dirty.delete(form);
    form.closest('details').classList.toggle('is-dirty', changed);
    updateBadges();
  }

  function dirtyNames() {
    return [...dirty].map(form => form.closest('.settings-block').querySelector('strong').textContent.trim());
  }

  function updateBadges() {
    for (const option of picker.options) {
      const group = document.getElementById(option.value);
      const changed = !!group.querySelector('.is-dirty');
      option.textContent = group.dataset.settingsGroup + (changed ? ' · изменено' : '');
      links.find(link => link.dataset.group === group.id).classList.toggle('is-dirty', changed);
    }
    const names = dirtyNames();
    unsaved.hidden = !names.length;
    unsaved.querySelector('#settings-unsaved-list').textContent = names.join(', ');
  }

  function askLeave(href) {
    pendingLeave = href;
    const list = leave.querySelector('#settings-leave-list');
    list.replaceChildren(...dirtyNames().map(name => {
      const item = document.createElement('li');
      item.textContent = name;
      return item;
    }));
    leave.showModal();
  }

  function onEdit(event) {
    const form = event.target.closest('[data-settings-form]');
    if (!form) return;
    if (event.target.matches?.('input[type=password]') && document.activeElement === event.target) {
      editedSecrets.add(event.target);
    }
    form.querySelector('.settings-feedback').textContent = '';
    updateDirty(form);
  }
  root.addEventListener('input', onEdit);
  root.addEventListener('change', onEdit);
  // Native reset runs after the reset event (including its microtasks).
  root.addEventListener('reset', event => requestAnimationFrame(() => onEdit(event)));
  window.addEventListener('beforeunload', event => {
    if (!dirty.size) return;
    event.preventDefault();
    event.returnValue = true;
  });
  // In-app links get a panel dialog. Closing the tab still uses the browser prompt.
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || !dirty.size || event.defaultPrevented || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (link.target && link.target !== '_self') return;
    const href = link.getAttribute('href') || '';
    if (href.startsWith('#') || href.startsWith('javascript:')) return;
    const url = new URL(link.href, location.href);
    if (url.origin !== location.origin) return;
    if (url.pathname === location.pathname && url.searchParams.get('tab') !== 'hosts' && !url.pathname.endsWith('/settings') && url.hash) return;
    if (url.pathname === location.pathname && (url.searchParams.get('tab') || '') === (new URLSearchParams(location.search).get('tab') || '') && url.hash) return;
    event.preventDefault();
    askLeave(url.href);
  });
  leave.addEventListener('close', () => {
    const href = pendingLeave;
    pendingLeave = null;
    if (leave.returnValue !== 'leave' || !href) return;
    dirty.clear();
    location.href = href;
  });
  document.getElementById('settings-unsaved-jump').addEventListener('click', () => {
    const block = [...dirty][0]?.closest('.settings-block');
    if (!block) return;
    remember(block.id);
    navigate(block.id, true);
  });

  // Refresh server-derived summaries, masked credentials and QR state without
  // replacing other forms. Unsaved values never leave their own form.
  async function refreshBlock(block, url) {
    const response = await fetch(url, {cache: 'no-store', redirect: 'error'});
    if (!response.ok) throw new Error();
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    const next = page.getElementById(block.id);
    if (!next) throw new Error();
    if (block.id === 'bot' || block.id === 'support-bot') {
      root.querySelector('#settings-readiness').replaceWith(page.getElementById('settings-readiness'));
      for (const id of ['auto_start_main_bot', 'auto_start_support_bot']) {
        document.getElementById(id).disabled = page.getElementById(id).disabled;
      }
      for (const selector of ['.bot-control', '#mobileBotModal .modal-body']) {
        const controls = page.querySelector(selector);
        if (controls) document.querySelector(selector)?.replaceWith(controls);
      }
    }
    next.open = block.open;
    block.replaceWith(next);
    next.dispatchEvent(new Event('settings:refreshed', {bubbles: true}));
    if (next.hasAttribute('data-configured')) groupPayments();
    return next;
  }

  root.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('[data-settings-form]')) return;
    if (event.submitter?.hasAttribute('formaction')) {
      // The SMTP test endpoint saves these settings before sending.
      if (form.closest('#email') && !event.defaultPrevented) dirty.delete(form);
      return;
    }
    event.preventDefault();
    clearAutofill(form);
    updateDirty(form);
    const fields = form.querySelector('fieldset');
    if (fields.disabled || !dirty.has(form)) return;
    const block = form.closest('details');
    const feedback = form.querySelector('.settings-feedback');
    const body = new FormData(form);
    fields.disabled = true;
    feedback.classList.remove('is-error');
    feedback.textContent = 'Сохранение…';
    try {
      const response = await fetch(form.action, {
        method: 'POST', body, headers: {Accept: 'application/json'}, redirect: 'error',
      });
      const data = await response.json();
      if (!response.ok || !data.ok) {
        feedback.classList.add('is-error');
        feedback.textContent = data.message || 'Не удалось сохранить настройки.';
        return;
      }
      dirty.delete(form);
      const next = await refreshBlock(block, form.action);
      next.querySelector('.settings-feedback').textContent = data.message;
      updateBadges();
    } catch {
      feedback.classList.add('is-error');
      feedback.textContent = dirty.has(form) ? 'Не удалось подтвердить сохранение. Проверьте соединение.' :
        'Изменения сохранены. Обновите страницу, чтобы увидеть их.';
    } finally {
      fields.disabled = false;
    }
  });

  root.addEventListener('click', event => {
    if (!event.target.closest('#panel-totp-copy')) return;
    const secret = root.querySelector('#panel_totp_secret_display');
    if (navigator.clipboard) navigator.clipboard.writeText(secret.value);
    else {
      secret.select();
      document.execCommand('copy');
    }
  });
  const archive = root.querySelector('#existing_backup');
  const upload = root.querySelector('#db_file');
  archive.addEventListener('change', () => { upload.value = ''; });
  upload.addEventListener('change', () => { archive.value = ''; });
  function fitCards() {
    const workspace = root.querySelector('.settings-workspace');
    const nav = root.querySelector('.settings-nav');
    fitting = true;
    try {
    workspace.style.minHeight = '';
    nav.style.minHeight = '';
    const open = [...root.querySelectorAll('.settings-block')].filter(block => block.open);
    open.forEach(block => { block.open = false; });
    const shown = groups.find(group => !group.hidden) || groups[0];
    const query = search.value;
    const resultsHidden = results.hidden;
    results.hidden = true;
    let max = nav.offsetHeight;
    for (const group of groups) {
      for (const other of groups) other.hidden = other !== group;
      max = Math.max(max, workspace.offsetHeight);
    }
    for (const group of groups) group.hidden = group !== shown;
    results.hidden = resultsHidden;
    search.value = query;
    open.forEach(block => { block.open = true; });
    workspace.style.minHeight = max + 'px';
    nav.style.minHeight = getComputedStyle(nav.querySelector('nav')).display === 'none' ? '' : max + 'px';
    } finally {
      fitting = false;
    }
  }
  groupPayments();
  const initial = location.hash.slice(1) || new URLSearchParams(location.search).get('tab');
  navigate(initial, !!initial);
  root.classList.add('settings-ready');
  fitCards();
  window.addEventListener('resize', fitCards);
  clearPageAutofill();
  for (const delay of [300, 1200, 3000]) setTimeout(clearPageAutofill, delay);
})();
