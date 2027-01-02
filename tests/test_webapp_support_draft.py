"""Exercise the shared native support wizard with the actual JS entry point."""
import shutil
import subprocess
from pathlib import Path


def test_support_drafts_in_node():
    node = shutil.which("node")
    assert node
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const src = fs.readFileSync('src/shop_bot/webapp/static/js/support.js', 'utf8');
class Element {
    constructor(tag) {
        this.tag = tag;
        this.children = [];
        this.events = {};
        this.classList = { add() {}, remove() {} };
    }
    addEventListener(name, action) { this.events[name] = action; }
    setAttribute() {}
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    scrollIntoView() {}
    focus() {}
    set innerHTML(_) { throw Error('HTML sinks forbidden'); }
    get nodes() { return [this, ...this.children.flatMap(child => child.nodes)]; }
    change(value) { this.value = value; this.events.change(); }
    file(file) { this.files = [file]; this.events.change(); }
}
const ids = {};
const document = {
    createElement: tag => new Element(tag),
    querySelector: () => ({lastChild: {textContent: 'Поддержка'}}),
    getElementById: id => ids[id] ||= new Element('div'),
};
const requests = [];
const opts = {
    ok: true, profile: {region: 'А', operator: 'Б', program: 'В'},
    catalogs: {region: ['А', '<script>'], operator: [], program: ['В', 'Happ']},
    ping_guides: {default: 'Универсальная инструкция', happ: 'Нажмите спидометр'},
    ping_result: 'Сделайте снимок экрана',
    reasons: {auto: 'Автопродление', no_access: 'Нет доступа'},
    keys: [{key_id: 1, label: '<img src=x>'}],
    payments: [{payment_id:'own', recent:true, key_id:1, method:'<b>123</b>'}],
};
const window = {
    RENDERED_USER_ID: 123,
    getTgInitData: () => 'signed',
    async apiFetch(path, {body, headers}) {
        assert.equal(headers['X-Requested-With'], 'XMLHttpRequest');
        if (path.endsWith('/options')) {
            if (opts.selected_payment) assert.equal(JSON.parse(body).existing_ticket_id, 12);
            return {json: async () => opts};
        }
        assert.equal(path, '/api/support/create');
        assert.ok(body instanceof FormData);
        assert.equal(body.get('init_data'), 'signed');
        assert.equal(body.get('expected_user_id'), '123');
        requests.push(Object.fromEntries(body));
        return {json: async () => ({ok:true, ticket_id:11})};
    },
};
const Draft = vm.runInNewContext(src + '\nSupportDraft', {window, document, FormData});
const fields = document.getElementById('support-fields');
const click = text => fields.nodes.find(n => n.textContent === text).events.click();
const field = name => fields.nodes.find(n => n.name === name);
const img = new File(['png'], 'test.png', {type:'image/png'});
const pdf = new File(['pdf'], 'test.pdf', {type:'application/pdf'});
async function start(category, existing) {
    const draft = new Draft(category, existing, () => draft.dispose());
    await draft.start();
    return draft;
}
(async () => {
    let draft = await start('missing');
    click('Выбрать платёж');
    click('Подожду');
    assert.equal(requests.length, 0);
    assert.equal(fields.children.length, 0);
    draft = await start('missing');
    click('Выбрать платёж');
    click('Всё равно создать обращение');
    assert.ok(!field('key_id'));
    field('receipt').file(pdf);
    await draft.submit();
    assert.equal(requests[0].acknowledge_recent, 'true');
    assert.equal(requests[0].payment_id, 'own');
    assert.ok(!requests[0].key_id);

    opts.payments[0].recent = false;
    opts.payments[0].verified_debit = true;
    draft = await start('renewal');
    click('Выбрать платёж');
    assert.ok(!field('key_id') && !field('receipt'));
    await draft.submit();
    assert.equal(requests[1].key_id, '1');
    assert.ok(!requests[1].receipt);

    draft = await start('balance');
    click('Другой платёж');
    assert.ok(!field('key_id') && !field('reason'));
    field('receipt').file(pdf);
    await draft.submit();
    assert.ok(!requests[2].payment_id);

    draft = await start('connection');
    assert.equal(field('operator').value, 'custom');
    opts.catalogs.region.push('Москва', 'Московская область', 'Орёл');
    click('Найти регион');
    const query = field('region_search');
    const results = fields.nodes.find(n=>n.className==='support-region-results');
    query.value='  мОск '; query.events.input();
    assert.deepEqual(results.children.map(n=>n.textContent), ['Москва','Московская область']);
    assert.equal(draft.data.region, 'А');
    query.value='орел'; query.events.input();
    assert.equal(results.children[0].textContent, 'Орёл');
    query.value='Новый край'; query.events.input();
    click('Свой вариант: Новый край');
    assert.equal(field('region').value, 'custom');
    assert.equal(draft.data.region, 'Новый край');
    click('Найти регион');
    field('region_search').value='script'; field('region_search').events.input();
    click('<script>');
    assert.equal(field('region').value, '1');
    click('Всё верно');
    assert.ok(fields.nodes.some(n => n.textContent?.includes('Универсальная инструкция')));
    field('ping').file(img);
    field('settings').file(pdf);
    assert.equal(await draft.submit(), undefined);
    draft.back();
    click('Всё верно');
    field('settings').file(img);
    await draft.submit();
    assert.equal(requests[3].region, '<script>');
    assert.equal(requests[3].operator, 'Б');
    assert.equal(requests[3].ping.name, 'test.png');
    assert.equal(requests[3].settings.name, 'test.png');

    draft = await start('refund', 11);
    click('Другой платёж');
    assert.equal(await draft.submit(), undefined);
    field('key_id').change('none');
    field('reason').change('auto');
    assert.ok(fields.nodes.some(n => n.href === '#keys'));
    field('receipt').file(pdf);
    await draft.submit();
    assert.equal(requests[4].existing_ticket_id, '11');
    assert.equal(requests[4].reason, 'auto');
    assert.ok(!requests[4].key_id);
    opts.selected_payment = {...opts.payments[0], verified_debit: false, receipt_on_file: true};
    draft = await start('refund', 12);
    assert.ok(!field('key_id') && !field('receipt'));
    assert.ok(fields.nodes.some(n => n.textContent?.includes('Чек уже приложен')));
    field('reason').change('no_access');
    await draft.submit();
    assert.equal(requests[5].existing_ticket_id, '12');
    assert.equal(requests[5].payment_id, 'own');
    assert.ok(!requests[5].receipt && !requests[5].receipt_on_file);
    assert.equal(requests.length, 6);

    delete opts.selected_payment;
    draft = await start('connection');
    field('program').change('1');
    click('Всё верно');
    assert.ok(fields.nodes.some(n => n.textContent?.includes('Нажмите спидометр')));
    field('ping').file(img);
    click('Пропустить, я не знаю');
    assert.ok(!field('ping'));
    assert.equal(await draft.submit(), undefined);
    field('settings').file(img);
    click('Добавить скриншот пинга');
    assert.equal(await draft.submit(), undefined);
    click('Пропустить, я не знаю');
    await draft.submit();
    assert.equal(requests[6].skip_ping, 'true');
    assert.ok(!requests[6].ping);
    assert.equal(requests[6].settings.name, 'test.png');
    assert.equal(requests.length, 7);
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    result = subprocess.run([node, "-e", script], capture_output=True, text=True,
                            timeout=15, cwd=Path(__file__).resolve().parents[1])
    assert result.returncode == 0, result.stderr
