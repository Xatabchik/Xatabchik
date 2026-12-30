(() => {
  const root = document.getElementById('analytics');
  const search = root.querySelector('#analytics-search');
  const sidebar = root.querySelector('.settings-nav');
  const links = [...sidebar.querySelectorAll('[data-terms]')];
  const picker = root.querySelector('#analytics-picker');
  const normalize = value => value.toLowerCase().replaceAll('ё', 'е');

  function filter() {
    const query = normalize(search.value.trim());
    const terms = query.split(/\s+/);
    sidebar.classList.toggle('has-search', Boolean(query));
    for (const link of links) {
      const text = normalize(link.dataset.terms);
      link.hidden = !terms.every(term => text.includes(term));
    }
    for (const group of sidebar.querySelectorAll('.analytics-group')) {
      group.hidden = !group.querySelector('a:not([hidden])');
    }
    sidebar.querySelector('[data-no-matches]').hidden = links.some(link => !link.hidden);
  }

  search.addEventListener('input', filter);
  search.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      search.value = '';
      filter();
    } else if (event.key === 'Enter' && !event.isComposing) {
      links.find(link => !link.hidden)?.click();
    }
  });
  picker.addEventListener('change', () => {
    const target = picker.value;
    picker.value = sidebar.querySelector('[aria-current]').getAttribute('href');
    window.location.assign(target);
  });
  window.addEventListener('pageshow', filter);

  for (const table of root.querySelectorAll('table.table:not(.analytics-scroll)')) {
    if (table.closest('.modal, dialog') || table.tHead?.rows.length !== 1) continue;
    const columns = [...table.tHead.rows[0].cells];
    if (columns.some(cell => cell.colSpan !== 1 || cell.querySelector('button, input, select'))) continue;
    const labels = columns.map(cell => cell.textContent.trim());
    for (const body of table.tBodies) {
      for (const row of body.rows) {
        if (row.cells.length !== columns.length) continue;
        for (const cell of row.cells) {
          if (!cell.hasAttribute('data-label')) cell.dataset.label = labels[cell.cellIndex];
        }
      }
    }
    // Keep sortable headings accessible when the table collapses to labelled rows.
    const sorts = [...table.tHead.querySelectorAll('a[href]')];
    if (sorts.length) {
      const nav = document.createElement('nav');
      nav.className = 'report-sort';
      nav.setAttribute('aria-label', 'Сортировка');
      for (const sort of sorts) {
        const link = document.createElement('a');
        link.href = sort.href;
        link.textContent = sort.textContent.trim();
        nav.append(link);
      }
      table.before(nav);
    }
    table.classList.add('report-rows');
  }
})();
