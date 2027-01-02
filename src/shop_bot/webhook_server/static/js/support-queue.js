(() => {
    const form = document.getElementById('sp-bulk');
    const toggle = document.querySelector('[aria-controls="sp-bulk"]');
    const page = document.getElementById('sp-page-all');
    if (!page) return;

    const boxes = [...document.querySelectorAll('input[form="sp-bulk"][name="ticket_id"]')];
    const matchAll = document.getElementById('sp-match-all');
    const clear = document.getElementById('sp-clear');
    const summary = document.getElementById('sp-selection');
    const close = form.querySelector('[data-action="close"]');
    const remove = form.querySelector('[data-action="delete"]');
    const total = Number(form.elements.total.value);
    let matching = false;

    function expand(open) {
        form.hidden = !open;
        toggle.setAttribute('aria-expanded', String(open));
    }

    function update() {
        const selected = boxes.filter(box => box.checked);
        const count = matching ? total : selected.length;
        page.checked = selected.length === boxes.length;
        page.indeterminate = selected.length > 0 && !page.checked;
        form.elements.scope.value = matching ? 'matching' : 'selected';
        if (matchAll) matchAll.hidden = matching;
        clear.hidden = !count;
        close.disabled = matching ? form.dataset.closed === 'yes' : !selected.some(box => box.dataset.status === 'open');
        remove.disabled = !count;
        summary.textContent = count ? `Выбрано: ${count} · ${matching ? 'все страницы' : 'эта страница'}`
            : 'Отметьте тикеты в списке';
        if (count) expand(true);
    }

    function selectPage(checked, allResults = false) {
        matching = allResults;
        boxes.forEach(box => { box.checked = checked; });
        update();
    }

    toggle.addEventListener('click', () => expand(form.hidden));
    page.addEventListener('change', () => selectPage(page.checked));
    clear.addEventListener('click', () => selectPage(false));
    matchAll?.addEventListener('click', () => selectPage(true, true));
    for (const box of boxes) {
        box.addEventListener('change', () => {
            matching = false;
            update();
        });
    }
    form.addEventListener('submit', event => {
        const selected = boxes.filter(box => box.checked);
        const button = event.submitter;
        if (!selected.length || (button !== close && button !== remove) || button.disabled) {
            event.preventDefault();
            return;
        }
        const scope = matching ? `Все найденные тикеты на всех страницах: ${total}.`
            : `Выбрано на странице: ${selected.length} (${selected.map(box => '#' + box.value).join(', ')}).`;
        const question = button === close ? 'Закрыть открытые из них без личных уведомлений?'
            : 'Удалить выбранные тикеты, переписку и файлы безвозвратно?';
        if (!window.confirm(`${scope}\n${question}`)) {
            event.preventDefault();
            return;
        }
        close.disabled = remove.disabled = true;
    });
    window.addEventListener('pageshow', () => selectPage(false));
})();
