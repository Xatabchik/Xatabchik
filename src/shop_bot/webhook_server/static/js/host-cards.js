// The server still owns all form actions. Keep only navigation (never form values)
// in the current tab so a POST/redirect lands back at the same host and editor.
(() => {
  const root = document.querySelector('[data-host-catalog]');
  if (!root) return;
  const workspace = root.querySelector('.hc-workspace');
  const hosts = [...root.querySelectorAll('[data-host]')];
  const choices = [...root.querySelectorAll('[data-choose]')];
  const select = root.querySelector('[data-host-select]');
  const search = root.querySelector('[data-search]');
  const storageKey = 'settings.hostCards';
  const dirty = new Set();
  let current = {};
  let submitting = false;

  function remember(state) {
    try { sessionStorage.setItem(storageKey, JSON.stringify(state)); } catch {}
  }

  function show({host, pane, screen} = {}, focus = true) {
    const article = hosts.find(item => item.dataset.host === host) || hosts[0];
    const global = [...root.querySelectorAll('[data-screen]')].find(el => el.dataset.screen === screen);
    root.querySelectorAll('[data-screen]').forEach(el => { el.hidden = el !== global; });
    if (!article) root.querySelector('[data-empty]').hidden = !!global;
    hosts.forEach(el => { el.hidden = !!global || el !== article; });
    host = article?.dataset.host;
    choices.forEach(btn => btn.setAttribute('aria-pressed', !global && btn.dataset.choose === host));
    if (select) select.value = host;
    if (article) {
      const panels = [...article.querySelectorAll('[data-pane]')];
      const panel = panels.find(el => el.dataset.pane === pane) || panels[0];
      pane = panel.dataset.pane;
      panels.forEach(el => { el.hidden = el !== panel; });
      const section = ['settings', 'devices', 'lte'].includes(pane) ? pane : 'plans';
      article.querySelectorAll('.hc-tabs button').forEach(btn => {
        btn.setAttribute('aria-pressed', btn.dataset.open === section);
      });
    }
    current = {host, pane, screen: global?.dataset.screen};
    remember(current);
    if (focus) {
      workspace.focus({preventScroll: true});
      if (workspace.getBoundingClientRect().top < 65) workspace.scrollIntoView({block: 'start'});
    }
  }

  function discard(cancel = false) {
    if (dirty.size && !cancel && !confirm('Есть несохранённые изменения. Отменить их и перейти дальше?')) return false;
    dirty.forEach(form => form.reset());
    dirty.clear();
    return true;
  }

  root.addEventListener('click', event => {
    const btn = event.target.closest('[data-choose], [data-global], [data-open], [data-back]');
    if (!btn || !discard(btn.hasAttribute('data-cancel'))) return;
    if (btn.hasAttribute('data-choose')) show({host: btn.dataset.choose});
    else if (btn.hasAttribute('data-open')) show({host: current.host, pane: btn.dataset.open});
    else show({...current, screen: btn.dataset.global});
  });

  select?.addEventListener('change', () => {
    if (discard()) show({host: select.value});
    else select.value = current.host;
  });
  search?.addEventListener('input', () => {
    const query = search.value.trim().toLocaleLowerCase();
    choices.forEach(btn => { btn.hidden = !btn.dataset.choose.toLocaleLowerCase().includes(query); });
    root.querySelector('[data-no-results]').hidden = choices.some(btn => !btn.hidden);
  });

  root.addEventListener('input', event => {
    const form = event.target.form;
    if (!form) return;
    const changed = [...form.elements].some(field => {
      if (field.type === 'checkbox') return field.checked !== field.defaultChecked;
      if (field.tagName === 'SELECT') {
        const initial = [...field.options].find(option => option.defaultSelected) || field.options[0];
        return field.value !== initial?.value;
      }
      return field.tagName === 'INPUT' && field.type !== 'hidden' && field.value !== field.defaultValue;
    });
    if (changed) dirty.add(form);
    else dirty.delete(form);
  });
  window.addEventListener('beforeunload', event => {
    if (dirty.size && !submitting) {
      event.preventDefault();
      event.returnValue = true;
    }
  });
  window.addEventListener('pageshow', () => { submitting = false; });
  root.addEventListener('submit', event => {
    if (event.defaultPrevented) return;
    const form = event.target;
    if ([...dirty].some(item => item !== form) &&
        !confirm('Сохранится только эта форма. Отменить изменения в других формах?')) {
      event.preventDefault();
      return;
    }
    const next = {...current, y: window.scrollY};
    if (form.matches('[data-create-plan], [data-delete-plan]')) next.pane = 'plans';
    if (form.matches('[data-create-host], [data-rename-host]')) {
      next.host = (form.elements.new_host_name || form.elements.host_name).value.trim();
      next.screen = undefined;
      next.pane = 'plans';
    }
    submitting = true;
    remember(next);
  });

  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(storageKey)); } catch {}
  show(saved || {}, false);
  if (saved?.y && new URLSearchParams(location.search).get('tab') === 'hosts') {
    requestAnimationFrame(() => window.scrollTo(0, saved.y));
  }
})();
