(() => {
    const filters = document.querySelector('.sp-filters[data-options]');
    const status = filters.querySelector('[role="status"]');
    let loading = false;

    async function loadOptions() {
        if (!filters.open || loading) return;
        loading = true;
        status.textContent = 'Загрузка вариантов…';
        try {
            const response = await fetch(filters.dataset.options);
            if (!response.ok) throw new Error();
            const options = await response.json();
            for (const key of ['region', 'operator', 'program']) {
                const select = filters.querySelector(`select[name="${key}"]`);
                const selected = select.value;
                const values = options[key];
                if (selected && !values.includes(selected)) values.unshift(selected);
                select.replaceChildren(new Option('Все', ''), ...values.map(value => new Option(value, value)));
                select.value = selected;
            }
            status.textContent = '';
            filters.removeEventListener('toggle', loadOptions);
        } catch {
            status.textContent = 'Не удалось загрузить варианты. Закройте и откройте фильтры ещё раз.';
        } finally {
            loading = false;
        }
    }

    filters.addEventListener('toggle', loadOptions);
    loadOptions();
})();
