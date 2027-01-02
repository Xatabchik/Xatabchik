(() => {
    'use strict';
    const root = document.querySelector('.issues');
    const el = id => document.getElementById('issues-' + id);
    const dates = el('dates');
    const kinds = ['region', 'operator', 'program'];
    const selected = new Map();
    const lists = new Map();
    let data, chart, pending;
    let period = {days: 7};

    // Each facet is narrowed by the other two. An operator can be switched
    // directly without first clearing it, while the chart uses all filters.
    function aggregate() {
        const total = data.labels.map(() => 0);
        const open = data.labels.map(() => 0);
        const regions = new Set();
        const groups = Object.fromEntries(kinds.map(kind => [kind, new Map()]));
        for (const row of data.rows) {
            const mismatch = kinds.filter(kind => selected.has(kind) && row[kind] !== selected.get(kind));
            if (!mismatch.length) {
                total[row.bucket] += row.count;
                open[row.bucket] += row.open;
                regions.add(row.region);
            }
            for (const kind of kinds) {
                if (mismatch.length && (mismatch.length !== 1 || mismatch[0] !== kind)) continue;
                const group = groups[kind];
                group.set(row[kind], (group.get(row[kind]) || 0) + row.count);
            }
        }
        return {total, open, regions, groups};
    }

    function choose(kind, value) {
        if (selected.get(kind) === value) selected.delete(kind);
        else selected.set(kind, value);
        resetSearch();
        render();
        const summary = root.querySelector('.issues-selection');
        if (summary.getBoundingClientRect().top < 80) summary.scrollIntoView({block: 'start'});
    }

    function resetSearch() {
        for (const {search, list} of lists.values()) {
            search.value = '';
            list.scrollTop = 0;
        }
    }

    function filters() {
        const box = el('filters');
        box.replaceChildren();
        if (!selected.size) box.textContent = 'Выберите регион на карте или строку в одном из списков.';
        for (const [kind, value] of selected) {
            const chip = document.createElement('button');
            chip.textContent = value + '  ×';
            chip.setAttribute('aria-label', 'Снять фильтр: ' + value);
            chip.onclick = () => choose(kind, value);
            box.append(chip);
        }
        el('clear').hidden = !selected.size;
    }

    function breakdown() {
        const box = el('breakdown');
        box.replaceChildren();
        if (!selected.size) return;
        for (const [kind, {list, items}] of lists) {
            if (selected.has(kind) || !items.length) continue;
            const row = document.createElement('div');
            row.className = 'sp-line';
            row.textContent = list.getAttribute('aria-label') + ': ';
            for (const [name, count] of items.slice(0, 3)) {
                const button = document.createElement('button');
                const number = document.createElement('strong');
                number.textContent = count;
                button.append(name, number);
                button.onclick = () => choose(kind, name);
                row.append(button);
            }
            box.append(row);
        }
    }
    el('clear').onclick = () => {
        selected.clear();
        resetSearch();
        render();
    };

    function ranking(kind) {
        const {list, search, items} = lists.get(kind);
        const query = search.value.trim().toLowerCase();
        const max = items[0]?.[1] || 1;
        list.replaceChildren();
        for (const [name, count] of items) {
            if (!name.toLowerCase().includes(query)) continue;
            const button = document.createElement('button');
            const label = document.createElement('span');
            const number = document.createElement('strong');
            label.textContent = name;
            number.textContent = count;
            button.append(label, number);
            button.setAttribute('aria-pressed', selected.get(kind) === name);
            button.style.setProperty('--share', `${100 * count / max}%`);
            button.onclick = () => choose(kind, name);
            list.append(button);
        }
        if (!list.childElementCount) list.textContent = query ? 'Ничего не найдено' : 'Нет жалоб';
    }
    for (const block of root.querySelectorAll('[data-kind]')) {
        const kind = block.dataset.kind;
        const search = block.querySelector('input');
        lists.set(kind, {search, list: block.querySelector('.issues-list'), items: []});
        search.addEventListener('input', () => ranking(kind));
    }

    const svg = el('map');
    const paths = new Map([...svg.querySelectorAll('path')].map(path => [path.dataset.region, path]));
    const view = svg.viewBox.baseVal;
    const width = view.width, height = view.height;
    let zoom = 1, drag, moved = false;
    function pan(x, y) {
        view.x = Math.max(0, Math.min(width - view.width, x));
        view.y = Math.max(0, Math.min(height - view.height, y));
    }
    for (const button of root.querySelectorAll('[data-zoom]')) {
        button.onclick = () => {
            const action = button.dataset.zoom;
            const region = paths.get(selected.get('region'));
            const x = region && action === 'in' ? Number(region.dataset.x) : view.x + view.width / 2;
            const y = region && action === 'in' ? Number(region.dataset.y) : view.y + view.height / 2;
            zoom = action === 'reset' ? 1 : Math.max(1, Math.min(8, zoom * (action === 'in' ? 2 : 0.5)));
            view.width = width / zoom;
            view.height = height / zoom;
            pan(x - view.width / 2, y - view.height / 2);
            svg.classList.toggle('zoomed', zoom > 1);
            if (data) drawMap();
        };
    }
    svg.onpointerdown = event => {
        moved = false;
        if (zoom > 1) drag = {x: event.clientX, y: event.clientY, left: view.x, top: view.y};
    };
    svg.onpointermove = event => {
        if (!drag) return;
        const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
        if (!moved && Math.hypot(dx, dy) < 5) return;
        moved = true;
        svg.setPointerCapture(event.pointerId);
        const scale = svg.getScreenCTM().a;
        pan(drag.left - dx / scale, drag.top - dy / scale);
    };
    svg.onpointerup = svg.onpointercancel = () => { drag = null; };
    svg.onclick = event => {
        const name = event.target.dataset.region;
        if (data && name && !moved) choose('region', name);
    };
    function locationLabel(name) {
        const count = lists.get('region').counts?.get(name) || 0;
        el('location').textContent = name ? `${name} · ${count}` : 'Все регионы';
    }
    svg.onpointerover = event => locationLabel(event.target.dataset.region || selected.get('region'));
    svg.onpointerleave = () => locationLabel(selected.get('region'));

    function drawMap() {
        const {counts, items} = lists.get('region');
        const pins = el('pins');
        pins.replaceChildren();
        const mapped = items.filter(([name]) => paths.has(name));
        const max = mapped[0]?.[1] || 0;
        const missing = items.reduce((n, [name, count]) => n + (paths.has(name) ? 0 : count), 0);
        el('max').textContent = max ? `${max} макс.` : '0';
        el('other').textContent = missing ? `Вне карты: ${missing}. Смотрите список регионов.` : '';
        locationLabel(selected.get('region'));
        for (const [name, path] of paths) {
            const count = counts.get(name) || 0;
            path.classList.toggle('selected', selected.get('region') === name);
            path.style.fill = count ? `hsl(12 78% ${27 + 39 * Math.sqrt(count / max)}%)` : '';
        }
        // Collision-free labels for the busiest regions; zoom reveals smaller neighbours.
        const placed = [];
        const unit = 1 / svg.getScreenCTM().a;
        for (const [name, count] of mapped) {
            const path = paths.get(name);
            const x = Number(path.dataset.x), y = Number(path.dataset.y);
            const radius = (8 + String(count).length * 3) * unit;
            if (placed.some(p => Math.hypot(x - p.x, y - p.y) < radius + p.radius + 2 * unit)) continue;
            placed.push({x, y, radius});
            const circle = document.createElementNS(svg.namespaceURI, 'circle');
            circle.dataset.region = name;
            circle.classList.toggle('selected', selected.get('region') === name);
            circle.setAttribute('cx', x);
            circle.setAttribute('cy', y);
            circle.setAttribute('r', radius);
            const text = document.createElementNS(svg.namespaceURI, 'text');
            text.setAttribute('x', x);
            text.setAttribute('y', y);
            text.setAttribute('text-anchor', 'middle');
            text.setAttribute('dominant-baseline', 'central');
            text.style.fontSize = `${11 * unit}px`;
            text.textContent = count;
            pins.append(circle, text);
        }
    }
    new ResizeObserver(() => { if (data) drawMap(); }).observe(svg);

    function trend({total, open, regions}) {
        const sum = values => values.reduce((a, b) => a + b, 0);
        el('total').textContent = sum(total);
        el('open').textContent = sum(open);
        el('regions').textContent = regions.size;
        const hourly = data.start === data.end;
        el('hint').textContent = !sum(total) ? 'За этот период по выбранным условиям жалоб нет.'
            : hourly ? 'По часам · МСК' : 'По дням · Нажмите на дату графика, чтобы увидеть часы.';
        const canvas = el('plot');
        canvas.setAttribute('aria-label', data.labels.map((label, i) => `${label}: ${total[i]}, открыто ${open[i]}`).join('; '));
        const series = {
            labels: data.labels,
            datasets: [
                {label: 'Всего', data: total, borderColor: '#ff8665', backgroundColor: '#ff866521', fill: true},
                {label: 'Открыто', data: open, borderColor: '#6bdaca', borderDash: [4, 4]},
            ],
        };
        if (chart) {
            chart.data = series;
            chart.update();
            return;
        }
        chart = new Chart(canvas, {
            type: 'line', data: series,
            options: {
                responsive: true, maintainAspectRatio: false, animation: false,
                interaction: {mode: 'index', intersect: false},
                plugins: {legend: {display: false}},
                elements: {line: {borderWidth: 2}, point: {radius: 2, hoverRadius: 5}},
                scales: {
                    x: {grid: {display: false}, ticks: {maxRotation: 0, maxTicksLimit: 6, color: '#a8adb5'}},
                    y: {beginAtZero: true, suggestedMax: 1, ticks: {precision: 0, maxTicksLimit: 6, color: '#a8adb5'}, grid: {color: '#ffffff12'}},
                },
                onClick(event, points) {
                    if (!points.length || data.start === data.end) return;
                    const day = new Date(Date.parse(data.start) + points[0].index * 86400000).toISOString().slice(0, 10);
                    load({start: day, end: day});
                },
            },
        });
    }

    function render() {
        const result = aggregate();
        filters();
        for (const kind of kinds) {
            const block = lists.get(kind);
            block.counts = result.groups[kind];
            block.items = [...block.counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'ru'));
            ranking(kind);
        }
        breakdown();
        drawMap();
        trend(result);
    }

    async function load(next, background = false) {
        if (background && (pending || document.hidden || dates.contains(document.activeElement))) return;
        pending?.abort();
        const request = new AbortController();
        pending = request;
        try {
            const res = await fetch(`${root.dataset.source}?${new URLSearchParams(next)}`, {signal: request.signal});
            if (res.redirected) return location.reload();
            const result = await res.json();
            if (request !== pending) return;
            if (!res.ok) {
                if (background && res.status === 400 && next.start) return load({days: 30});
                el('error').textContent = result.error || 'Не удалось загрузить статистику.';
                return;
            }
            const rollover = data && data.today !== result.today;
            data = result;
            period = next;
            for (const field of dates.querySelectorAll('input')) {
                field.min = data.earliest;
                field.max = data.today;
                if (!background || rollover) field.value = data[field.name];
            }
            for (const button of root.querySelectorAll('[data-days]')) {
                button.setAttribute('aria-pressed', Number(button.dataset.days) === period.days);
            }
            el('updated').textContent = 'Обновлено ' + data.updated;
            el('error').textContent = '';
            render();
        } catch (err) {
            if (err.name !== 'AbortError') el('error').textContent = 'Не удалось обновить данные. Повторите попытку.';
        } finally {
            if (request === pending) pending = null;
        }
    }
    for (const button of root.querySelectorAll('[data-days]')) {
        button.onclick = () => load({days: Number(button.dataset.days)});
    }
    dates.onsubmit = event => {
        event.preventDefault();
        load(Object.fromEntries(new FormData(dates)));
    };
    el('refresh').onclick = () => load(period);
    load(period);
    setInterval(() => load(period, true), 60000);
})();
