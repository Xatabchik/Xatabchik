/* Mini App frontend entrypoint.
 *
 * Loaded as a classic deferred script from app.html (not type=module).
 * Inline onclick handlers were removed in Stage 2 (#153–#163); clicks go
 * through addEventListener and document-level data-* delegation.
 *
 * API client (apiFetch / authHeaders / getAuthToken) stays in the <head>
 * bootstrap of app.html: it must run before first paint to strip ?token=
 * from the URL. store.js and domain scripts load before this file.
 *
 * Logical splits for later PRs (helpers also live in sibling files):
 *   telegram.js     — Bot API version / appearance / haptic
 *   ui.js           — toast / popup / notification
 *   transactions.js — история операций на «Финансы» (грузится до этого файла)
 *   keys-page.js    — табы/поиск/пагинация ключей и подарки (грузится до этого файла)
 */

// --- Telegram WebApp version-safe helpers ---
// setHeaderColor / setBackgroundColor / HapticFeedback: Bot API 6.1+.
// isVersionAtLeast itself is 6.1+; on 6.0 the missing method means skip.
function telegramVersionAtLeast(minVersion) {
    const tg = window.Telegram && window.Telegram.WebApp;
    if (!tg) return false;
    try {
        if (typeof tg.isVersionAtLeast === 'function') {
            return !!tg.isVersionAtLeast(minVersion);
        }
    } catch (e) { }
    return false;
}

function safeTelegramAppearance(options) {
    const tg = window.Telegram && window.Telegram.WebApp;
    if (!tg) return;
    const opts = options || {};
    try {
        if (!telegramVersionAtLeast('6.1')) return;
        if (opts.header && typeof tg.setHeaderColor === 'function') {
            tg.setHeaderColor(opts.header);
        }
        if (opts.background && typeof tg.setBackgroundColor === 'function') {
            tg.setBackgroundColor(opts.background);
        }
    } catch (error) {
        console.warn('Telegram appearance API unavailable');
    }
}

function safeTelegramHaptic(kind) {
    const tg = window.Telegram && window.Telegram.WebApp;
    if (!tg) return;
    try {
        if (!telegramVersionAtLeast('6.1')) return;
        if (tg.HapticFeedback && typeof tg.HapticFeedback.notificationOccurred === 'function') {
            tg.HapticFeedback.notificationOccurred(kind);
        }
    } catch (e) { }
}
// --- end Telegram WebApp version-safe helpers ---

// Check local storage or system preference, default to dark for this "VPN" aesthetic
if (localStorage.theme === 'dark' || (!('theme' in localStorage) && window.matchMedia('(prefers-color-scheme: dark)').matches)) {
    document.documentElement.classList.add('dark')
} else {
    document.documentElement.classList.add('dark')
}


if (window.Telegram?.WebApp) {
    try {
        const tgApp = Telegram.WebApp;
        if ((tgApp.initDataUnsafe && tgApp.initDataUnsafe.user) || (tgApp.platform && tgApp.platform !== 'unknown')) {
            document.body.classList.add('tg-miniapp');
        }
        tgApp.ready();
        tgApp.expand();
        safeTelegramAppearance({ header: '#0a0a0a', background: '#0a0a0a' });
    } catch (e) { }
}

// --- Динамическая высота видимой области (клавиатура / UI Telegram) ---
// Поддерживает CSS-переменную --app-vh, отражающую реальную видимую высоту
// (visualViewport или Telegram viewportHeight), чтобы модальные окна и
// полноэкранные контейнеры не обрезались клавиатурой или чужим UI.
function updateAppViewportMetrics() {
    const tgApp = window.Telegram?.WebApp;
    let visibleHeight = window.innerHeight;
    let stableHeight = window.innerHeight;

    if (tgApp && typeof tgApp.viewportHeight === 'number' && tgApp.viewportHeight > 0) {
        visibleHeight = tgApp.viewportHeight;
        stableHeight = (typeof tgApp.viewportStableHeight === 'number' && tgApp.viewportStableHeight > 0)
            ? tgApp.viewportStableHeight
            : visibleHeight;
    } else if (window.visualViewport) {
        visibleHeight = window.visualViewport.height;
    }

    document.documentElement.style.setProperty('--app-vh', visibleHeight + 'px');

    const keyboardInset = Math.max(0, Math.round(stableHeight - visibleHeight));
    document.documentElement.style.setProperty('--kb-inset', keyboardInset + 'px');
    document.body.classList.toggle('keyboard-open', keyboardInset > 80);
}

updateAppViewportMetrics();
window.addEventListener('resize', updateAppViewportMetrics);
window.addEventListener('orientationchange', updateAppViewportMetrics);
if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', updateAppViewportMetrics);
    window.visualViewport.addEventListener('scroll', updateAppViewportMetrics);
}
if (window.Telegram?.WebApp?.onEvent) {
    try { window.Telegram.WebApp.onEvent('viewportChanged', updateAppViewportMetrics); } catch (e) { }
}

// Автоматически подводим сфокусированное поле ввода в видимую область,
// когда открывается экранная клавиатура (работает для всех текущих и
// будущих полей внутри модалок/страниц — делегирование на document).
document.addEventListener('focusin', (e) => {
    const el = e.target;
    if (!el || (el.tagName !== 'INPUT' && el.tagName !== 'TEXTAREA')) return;
    setTimeout(() => {
        el.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }, 300);
});

const homePage = document.getElementById('home-page');
const keysPage = document.getElementById('keys-page');
const financePage = document.getElementById('finance-page');
const referralPage = document.getElementById('referral-page');
const purchasePage = document.getElementById('purchase-page');
const renewPage = document.getElementById('renew-page');
const setupPage = document.getElementById('setup-page');
const supportPage = document.getElementById('support-page');
const backBtn = document.getElementById('back-btn');
const backRenewBtn = document.getElementById('back-renew-btn');
const backSetupBtn = document.getElementById('back-setup-btn');
const backSupportBtn = document.getElementById('back-support-btn');
const logoutBtn = document.getElementById('logout-btn');

const _ALL_PAGES = [homePage, keysPage, financePage, referralPage, purchasePage, renewPage, setupPage, supportPage];
const _MAIN_TABS = [homePage, keysPage, financePage, referralPage, supportPage];
const _PAGE_NAV_IDS = new Map([[homePage, 'nav-home'], [keysPage, 'nav-keys'], [financePage, 'nav-finance'], [referralPage, 'nav-referral'], [supportPage, 'nav-support']]);

function updateThemeColor() {
    const meta = document.getElementById('dynamic-theme-color');
    if (!meta) return;
    const x = window.innerWidth / 2;
    const y = 2;
    const el = document.elementFromPoint(x, y);
    if (!el) return;
    let node = el;
    let color = '';
    while (node && node !== document.documentElement) {
        const bg = getComputedStyle(node).backgroundColor;
        if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent') {
            color = bg;
            break;
        }
        node = node.parentElement;
    }
    if (!color) color = getComputedStyle(document.body).backgroundColor;
    if (!color) return;
    const canvas = document.createElement('canvas');
    canvas.width = 1;
    canvas.height = 1;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = color;
    ctx.fillRect(0, 0, 1, 1);
    const hex = '#' + [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3).map(c => c.toString(16).padStart(2, '0')).join('');
    if (meta.content !== hex) {
        meta.content = hex;
        safeTelegramAppearance({ header: hex });
    }
}

window.openLinkSafe = function (url) {
    if (window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData) {
        try {
            window.Telegram.WebApp.openLink(url);
        } catch (e) {
            window.open(url, '_blank', 'noopener,noreferrer');
        }
    } else {
        window.open(url, '_blank', 'noopener,noreferrer');
    }
};

let themeColorTimer = null;
function onPageScroll() {
    if (themeColorTimer) return;
    themeColorTimer = setTimeout(() => {
        themeColorTimer = null;
        updateThemeColor();
    }, 100);
}

[homePage, keysPage, financePage, referralPage, purchasePage, renewPage, setupPage, supportPage].forEach(p => {
    if (p) p.addEventListener('scroll', onPageScroll, { passive: true });
});

setTimeout(updateThemeColor, 100);

if (logoutBtn) {
    logoutBtn.addEventListener('click', () => {
        window.apiFetch('/api/auth/logout', { method: 'POST' }).finally(function () {
            window.removeAuthToken();
            window.location.href = "/";
        });
    });
}

// --- Поддержка (Чат) Логика ---
let currentTicketId = null;
let viewingTicket = false;
let preferSupportHome = false;
let supportPollInterval = null;
let lastMessageCount = 0;
let lastTicketListKey = '';
let supportDraft = null;
let supportVersion = 0;
let supportIdeasOnly = false;
let supportUploadAfter = 0;

function startSupportPolling() {
    if (supportPollInterval) clearInterval(supportPollInterval);
    supportPollInterval = setInterval(fetchSupportStatus, 5000);
}

function stopSupportPolling() {
    if (supportPollInterval) {
        clearInterval(supportPollInterval);
        supportPollInterval = null;
    }
}

function scrollToBottom(el) {
    requestAnimationFrame(() => {
        el.scrollTop = el.scrollHeight;
    });
}

function formatMessageTime(dateString) {
    if (!dateString) return '';
    try {
        const parts = dateString.split(' ');
        if (parts.length === 2) {
            const timeParts = parts[1].split(':');
            return `${timeParts[0]}:${timeParts[1]}`;
        }
        return dateString;
    } catch (e) { return dateString; }
}

function supportFileUrl(messageId) {
    return '/api/support/ticket-file/' + encodeURIComponent(messageId);
}

function renderSupportAttachment(msg) {
    const box = document.createElement('div');
    box.className = 'mt-2';
    const messageId = Number(msg.message_id);
    if (!msg.has_media || !Number.isInteger(messageId) || messageId <= 0) return box;
    const url = supportFileUrl(messageId);
    const link = document.createElement('a');
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener';
    if (msg.media_kind === 'image') {
        const img = document.createElement('img');
        img.src = url;
        img.alt = 'Вложение';
        img.loading = 'lazy';
        img.className = 'max-w-[220px] max-h-[220px] rounded-lg block';
        link.appendChild(img);
    } else {
        link.className = 'inline-flex items-center gap-1 text-[12px] font-bold text-primary';
        link.textContent = msg.media_kind === 'pdf' ? 'PDF' : 'Вложение';
    }
    box.appendChild(link);
    return box;
}

function renderMessages(messages) {
    const container = document.getElementById('support-messages-container');
    if (!container) return;
    if (messages.length === lastMessageCount && container.childElementCount) return;
    lastMessageCount = messages.length;
    container.replaceChildren();

    messages.forEach((msg, idx) => {
        const isUser = msg.sender === 'user';
        const timeStr = formatMessageTime(msg.created_at);
        const showAvatar = idx === 0 || messages[idx - 1].sender !== msg.sender;
        const row = document.createElement('div');
        row.className = isUser
            ? 'flex justify-end w-full mb-3'
            : 'flex items-end justify-start gap-2 w-full mb-3';
        if (!isUser) {
            if (showAvatar) {
                const av = document.createElement('div');
                av.className = 'w-8 h-8 glass-card border border-white/5 rounded-full flex items-center justify-center shrink-0 mb-0.5';
                av.innerHTML = '<span class="material-symbols-rounded text-[16px] text-gray-400">support_agent</span>';
                row.appendChild(av);
            } else {
                const spacer = document.createElement('div');
                spacer.className = 'w-8 shrink-0';
                row.appendChild(spacer);
            }
        }
        const bubble = document.createElement('div');
        bubble.className = isUser
            ? 'max-w-[85%] w-fit bg-primary/20 border border-primary/30 text-white rounded-2xl rounded-br-sm px-3 pt-2 pb-1.5 shadow-lg flex flex-col gap-1'
            : 'max-w-[85%] w-fit bg-white/5 border border-white/10 text-gray-100 rounded-2xl rounded-bl-sm px-3 pt-2 pb-1.5 shadow-lg flex flex-col gap-1';
        const textRow = document.createElement('div');
        textRow.className = 'flex items-end gap-2';
        const text = document.createElement('span');
        text.className = 'text-[14px] leading-snug break-words whitespace-pre-wrap';
        text.textContent = msg.content || '';
        const time = document.createElement('span');
        time.className = isUser
            ? 'text-[10px] text-primary/80 font-bold leading-none shrink-0 mb-0.5'
            : 'text-[10px] text-gray-500 font-bold leading-none shrink-0 mb-0.5';
        time.textContent = timeStr;
        if (msg.content) textRow.appendChild(text);
        textRow.appendChild(time);
        bubble.appendChild(textRow);
        const attach = renderSupportAttachment(msg);
        if (attach.childElementCount) bubble.appendChild(attach);
        row.appendChild(bubble);
        container.appendChild(row);
    });
    scrollToBottom(container);
}

function renderTicketsList(tickets) {
    const box = document.getElementById('support-tickets-list');
    if (!box) return;
    const key = JSON.stringify([supportIdeasOnly, tickets]);
    if (key === lastTicketListKey && box.childElementCount) return;
    lastTicketListKey = key;
    box.replaceChildren();
    if (!tickets || !tickets.length) {
        box.classList.add('hidden');
        return;
    }
    box.classList.remove('hidden');
    const tabs = document.createElement('div');
    tabs.className = 'support-actions';
    for (const ideas of [false, true]) {
        const tab = document.createElement('button');
        tab.type = 'button';
        tab.className = 'support-action' + (ideas === supportIdeasOnly ? ' primary' : '');
        tab.textContent = ideas ? 'Идеи' : 'Мои обращения';
        tab.addEventListener('click', () => {
            supportIdeasOnly = ideas;
            renderTicketsList(tickets);
        });
        tabs.appendChild(tab);
    }
    box.appendChild(tabs);
    if (supportIdeasOnly && !tickets.some(t => t.category === 'idea')) {
        const empty = document.createElement('p');
        empty.textContent = 'Вы ещё не отправляли идеи.';
        box.appendChild(empty);
    }
    tickets.forEach((t) => {
        if (supportIdeasOnly && t.category !== 'idea') return;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'w-full glass-card border border-white/10 rounded-xl px-4 py-3 flex items-center justify-between gap-2 text-left hover:bg-white/5';
        const left = document.createElement('div');
        left.className = 'min-w-0';
        const name = document.createElement('div');
        name.className = 'text-[13px] text-white font-semibold truncate';
        name.textContent = '#' + t.ticket_id + ' · ' + (t.subject || 'Без темы');
        const when = document.createElement('div');
        when.className = 'text-[10px] text-gray-500';
        when.textContent = t.updated_at || '';
        left.appendChild(name);
        left.appendChild(when);
        const badge = document.createElement('span');
        const open = t.status === 'open';
        badge.className = open
            ? 'text-[10px] shrink-0 bg-green-500/10 text-green-400 px-2 py-0.5 rounded-full font-bold'
            : 'text-[10px] shrink-0 bg-red-500/10 text-red-400 px-2 py-0.5 rounded-full font-bold';
        badge.textContent = open ? 'Открыт' : 'Закрыт';
        btn.appendChild(left);
        btn.appendChild(badge);
        btn.addEventListener('click', () => openSupportTicket(t.ticket_id));
        box.appendChild(btn);
    });
}

function showSupportHome(tickets) {
    viewingTicket = false;
    currentTicketId = null;
    lastMessageCount = 0;
    document.getElementById('support-loading').classList.add('hidden');
    document.getElementById('support-create-view').classList.remove('hidden');
    document.getElementById('support-chat-view').classList.add('hidden');
    document.getElementById('support-header-title').textContent = 'Служба заботы';
    document.getElementById('support-status-badge').classList.add('hidden');
    document.getElementById('support-close-btn')?.classList.add('hidden');
    const open = tickets.find(t => t.status === 'open');
    document.getElementById('support-categories').classList.toggle('hidden', !!open);
    const resume = document.getElementById('support-continue');
    resume.classList.toggle('hidden', !open);
    if (open) {
        resume.textContent = `Продолжить обращение #${open.ticket_id}`;
        resume.value = open.ticket_id;
    }
    renderTicketsList(tickets || []);
}

function showSupportChat(data) {
    viewingTicket = true;
    currentTicketId = data.ticket_id;
    document.getElementById('support-loading').classList.add('hidden');
    document.getElementById('support-create-view').classList.add('hidden');
    document.getElementById('support-chat-view').classList.remove('hidden');
    document.getElementById('support-header-title').textContent = `#${data.ticket_id} · ${data.subject || 'Обращение'}`;
    document.getElementById('support-refund').classList.toggle('hidden',
        data.status !== 'open' || data.can_request_refund !== true);
    const badge = document.getElementById('support-status-badge');
    const closeBtn = document.getElementById('support-close-btn');
    badge.classList.remove('hidden');
    if (data.status === 'open') {
        badge.innerHTML = '<span class="text-[10px] bg-green-500/10 text-green-400 px-2 py-0.5 rounded-full font-bold">Открыт</span>';
        document.getElementById('support-input-area').classList.remove('hidden');
        document.getElementById('support-closed-area').classList.add('hidden');
        closeBtn?.classList.remove('hidden');
    } else {
        badge.innerHTML = '<span class="text-[10px] bg-red-500/10 text-red-500 px-2 py-0.5 rounded-full font-bold">Закрыт</span>';
        document.getElementById('support-input-area').classList.add('hidden');
        document.getElementById('support-closed-area').classList.remove('hidden');
        closeBtn?.classList.add('hidden');
    }
    renderMessages(data.messages || []);
    if (data.tickets) renderTicketsList(data.tickets);
}

async function fetchSupportStatus() {
    if (supportDraft) return;
    const version = ++supportVersion;
    try {
        const data = viewingTicket && currentTicketId
            ? await supportRequest('ticket', { ticket_id: currentTicketId })
            : await supportRequest('status');
        if (version !== supportVersion) return;
        if (!data.ok) {
            showNotification(data.error || 'Не удалось загрузить обращения', 'error');
        } else if (viewingTicket || (data.has_ticket && !preferSupportHome)) {
            showSupportChat(data);
        } else {
            showSupportHome(data.tickets || []);
        }
    } catch (e) {
        console.error(e);
    }
}

async function openSupportTicket(ticketId) {
    lastMessageCount = 0;
    document.getElementById('support-refund').classList.add('hidden');
    currentTicketId = ticketId;
    viewingTicket = true;
    document.getElementById('support-page').scrollTop = 0;
    document.getElementById('support-message-input').value = '';
    document.getElementById('support-confirmation').textContent = '';
    document.getElementById('support-loading').classList.remove('hidden');
    document.getElementById('support-create-view').classList.add('hidden');
    await fetchSupportStatus();
}

function discardSupportDraft() {
    supportDraft?.dispose();
    supportDraft = null;
}

function beginSupportDraft(category, existing = null) {
    if (supportDraft || (category === 'refund' && !existing)) return;
    supportVersion++;
    document.getElementById('support-create-view').classList.add('hidden');
    document.getElementById('support-chat-view').classList.add('hidden');
    document.getElementById('support-close-btn').classList.add('hidden');
    document.getElementById('support-status-badge').classList.add('hidden');
    document.getElementById('support-header-title').textContent = 'Служба заботы';
    supportDraft = new SupportDraft(category, existing, () => {
        if (supportDraft.busy) return;
        discardSupportDraft();
        document.getElementById('support-loading').classList.remove('hidden');
        fetchSupportStatus();
    });
    supportDraft.start();
}

async function createSupportTicket() {
    const draft = supportDraft;
    const ticketId = await draft?.submit();
    if (!ticketId || draft !== supportDraft) return;
    discardSupportDraft();
    preferSupportHome = false;
    await openSupportTicket(ticketId);
    if (ticketId === currentTicketId) {
        document.getElementById('support-confirmation').textContent = `#${ticketId} · ` +
            (draft.data.category === 'refund'
                ? 'Обращение зарегистрировано. Проверим оплату и условия возврата, затем сообщим решение.'
                : 'Обращение отправлено.');
    }
}

async function sendSupportMessage() {
    if (!currentTicketId) return;
    const input = document.getElementById('support-message-input');
    const text = input.value.trim();
    if (!text) return;

    const btn = document.getElementById('support-send-btn');
    btn.disabled = true;
    btn.style.opacity = '0.5';

    try {
        const data = await supportRequest('send', { ticket_id: currentTicketId, message: text });
        if (data.ok) {
            // Text and attachments share the server's 1.5-second cooldown.
            supportUploadAfter = Date.now() + 1500;
            input.value = '';
            input.style.height = '';
            lastMessageCount = 0;
            await fetchSupportStatus();
        } else {
            showNotification(data.error || 'Ошибка отправки', 'error');
        }
    } catch (e) {
        showNotification('Ошибка связи', 'error');
    } finally {
        btn.disabled = false;
        btn.style.opacity = '1';
        input.focus();
    }
}

async function uploadSupportFile(file) {
    if (!currentTicketId || !file) return;
    if (file.size > 10 * 1024 * 1024) return showNotification('Файл больше 10 МБ', 'error');
    const btn = document.getElementById('support-attach-btn');
    if (btn) btn.disabled = true;
    try {
        const fd = new FormData();
        const target = currentTicketId;
        fd.append('file', file);
        fd.append('ticket_id', String(target));
        const caption = (document.getElementById('support-message-input')?.value || '').trim();
        if (caption) fd.append('caption', caption);
        const remaining = supportUploadAfter - Date.now();
        if (remaining > 0) await new Promise(resolve => setTimeout(resolve, remaining));
        if (currentTicketId !== target) return;
        const data = await supportRequest('upload', fd);
        if (currentTicketId !== target) return;
        if (data.ok) {
            const input = document.getElementById('support-message-input');
            if (input && input.value.trim() === caption) {
                input.value = '';
                input.style.height = '';
            }
            lastMessageCount = 0;
            await fetchSupportStatus();
        } else {
            showNotification(data.error || 'Не удалось отправить файл', 'error');
        }
    } catch (e) {
        showNotification('Ошибка связи', 'error');
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function closeSupportTicket() {
    if (!currentTicketId) return;
    if (!window.confirm(`Закрыть обращение #${currentTicketId}? Переписка останется в истории.`)) return;
    try {
        const data = await supportRequest('close', { ticket_id: currentTicketId });
        if (data.ok) {
            lastMessageCount = 0;
            await fetchSupportStatus();
        } else {
            showNotification(data.error || 'Не удалось закрыть', 'error');
        }
    } catch (e) {
        showNotification('Ошибка связи', 'error');
    }
}

function resetSupportChat() {
    preferSupportHome = true;
    viewingTicket = false;
    currentTicketId = null;
    lastMessageCount = 0;
    lastTicketListKey = '';
    document.getElementById('support-messages-container').replaceChildren();
    document.getElementById('support-confirmation').textContent = '';
    document.getElementById('support-page').scrollTop = 0;
    document.getElementById('support-chat-view').classList.add('hidden');
    document.getElementById('support-loading').classList.remove('hidden');
    document.getElementById('support-header-title').textContent = 'Служба заботы';
    document.getElementById('support-status-badge').classList.add('hidden');
    document.getElementById('support-close-btn')?.classList.add('hidden');
    fetchSupportStatus();
}

document.getElementById('support-message-input')?.addEventListener('keypress', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        sendSupportMessage();
    }
});
document.getElementById('support-file-input')?.addEventListener('change', function (e) {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    if (file) uploadSupportFile(file);
});
// Кнопки саппорта статичны в app.html (не пересоздаются при polling).
// Сообщения чата рендерятся через createElement без onclick — delegation не нужна.
document.querySelectorAll('[data-support-category]').forEach(button => {
    button.addEventListener('click', () => beginSupportDraft(button.dataset.supportCategory));
});
document.getElementById('support-back')?.addEventListener('click', () => supportDraft?.back());
document.getElementById('support-cancel')?.addEventListener('click', () => supportDraft?.cancel());
document.getElementById('support-history')?.addEventListener('click', resetSupportChat);
document.getElementById('support-continue')?.addEventListener('click', event => openSupportTicket(Number(event.target.value)));
document.getElementById('support-refund')?.addEventListener('click', () => beginSupportDraft('refund', currentTicketId));
document.getElementById('support-create-btn')?.addEventListener('click', createSupportTicket);
document.getElementById('support-send-btn')?.addEventListener('click', sendSupportMessage);
document.getElementById('support-close-btn')?.addEventListener('click', closeSupportTicket);
document.getElementById('support-reset-btn')?.addEventListener('click', resetSupportChat);
document.getElementById('support-attach-btn')?.addEventListener('click', () => {
    document.getElementById('support-file-input')?.click();
});


function _updateBottomNav(activePage) {
    const nav = document.getElementById('bottom-nav');
    if (!nav) return;
    const isMain = _MAIN_TABS.includes(activePage);
    nav.style.display = isMain ? 'flex' : 'none';
    document.querySelectorAll('.nav-tab').forEach(btn => {
        btn.classList.remove('text-primary');
        btn.classList.add('text-gray-500');
    });
    const navId = _PAGE_NAV_IDS.get(activePage);
    if (navId) {
        const btn = document.getElementById(navId);
        if (btn) { btn.classList.remove('text-gray-500'); btn.classList.add('text-primary'); }
    }
}

function showPage(page) {
    _ALL_PAGES.forEach(p => { if (p) p.style.display = 'none'; });
    if (page) page.style.display = 'flex';
    _updateBottomNav(page);

    supportVersion++;
    discardSupportDraft();
    if (page === supportPage) {
        preferSupportHome = false;
        viewingTicket = false;
        currentTicketId = null;
        lastMessageCount = 0;
        lastTicketListKey = '';
        document.getElementById('support-confirmation').textContent = '';
        document.getElementById('support-message-input').value = '';
        document.getElementById('support-loading').classList.remove('hidden');
        document.getElementById('support-create-view').classList.add('hidden');
        document.getElementById('support-chat-view').classList.add('hidden');
        fetchSupportStatus();
        startSupportPolling();
    } else {
        stopSupportPolling();
    }
    if (page === financePage) window._loadFinancePage && window._loadFinancePage();
    if (page === referralPage) window._loadReferralPage && window._loadReferralPage();
    if (page === homePage) window._loadHomeStats && window._loadHomeStats();
    if (page === keysPage) window._loadKeysPage && window._loadKeysPage();
    setTimeout(updateThemeColor, 50);
}
const purchaseBtn = document.getElementById('purchase-btn');
const renewBtn = document.getElementById('renew-btn');
if (purchaseBtn) purchaseBtn.addEventListener('click', () => { window.location.hash = 'bay'; });
if (renewBtn) renewBtn.addEventListener('click', () => { window.location.hash = 'rebay'; });

const goBackToMain = () => { window.location.hash = ''; };
// Экраны покупки/продления/установки доступны с нескольких главных вкладок
// (Главная и Ключи), поэтому стрелка "назад" должна возвращать пользователя
// туда, откуда он пришёл, а не всегда на Главную.
const _MAIN_HASHES = ['', 'keys', 'finance', 'referral', 'support'];
let _lastMainHash = '';
const goBackToLastMain = () => { window.location.hash = _lastMainHash; };
if (backBtn) backBtn.addEventListener('click', goBackToLastMain);
if (backRenewBtn) backRenewBtn.addEventListener('click', goBackToLastMain);
if (backSetupBtn) backSetupBtn.addEventListener('click', goBackToLastMain);
if (backSupportBtn) backSupportBtn.addEventListener('click', () => {
    if (supportDraft) supportDraft.back();
    else if (viewingTicket) resetSupportChat();
    else goBackToMain();
});

function navigateTo(tab) {
    window.location.hash = (tab === 'home') ? '' : tab;
}

// Нижнее меню: те же пять вкладок, без inline onclick.
document.getElementById('nav-keys')?.addEventListener('click', () => navigateTo('keys'));
document.getElementById('nav-finance')?.addEventListener('click', () => navigateTo('finance'));
document.getElementById('nav-home')?.addEventListener('click', () => navigateTo('home'));
document.getElementById('nav-referral')?.addEventListener('click', () => navigateTo('referral'));
document.getElementById('nav-support')?.addEventListener('click', () => navigateTo('support'));

function handleHashChange() {
    const hash = window.location.hash.replace('#', '');
    if (_MAIN_HASHES.includes(hash)) _lastMainHash = hash;
    if (hash === 'keys') showPage(keysPage);
    else if (hash === 'finance') showPage(financePage);
    else if (hash === 'referral') showPage(referralPage);
    else if (hash === 'support') showPage(supportPage);
    else if (hash === 'bay') showPage(purchasePage);
    else if (hash === 'rebay') showPage(renewPage);
    else if (hash === 'setup') showPage(setupPage);
    else showPage(homePage);
}

window.addEventListener('hashchange', handleHashChange);

// Signal that JS is ready (for deferred init like gift activation)
setTimeout(() => window.dispatchEvent(new Event('appReady')), 200);

// Карточки ключей приходят с сервера (SSR, поиск, подарки). Текст заметки
// и имени в onclick больше не кладётся: обработчик читает data-* и
// #comment-text-<id>.textContent, поэтому старый вредоносный payload
// в БД не становится исполняемым JS.
// Accordion (.key-toggle) — в keys-page.js. Save/delete заметки здесь:
// делегирование, без повторного forEach после search/gifts и без window.toggleKeyCard.
// Модалка устройств: hwid/host читаются из data-*, не из onclick (тот же
// приём, что #145 для заметок). Пагинация и «удалить все» — data-device-action.
// Формы пароля/email профиля пересобираются innerHTML на каждом шаге:
// data-profile-action без секретов в атрибутах, значения читаются из input.value.
// Реферальные выплаты: шаги тип → банк → реквизиты тоже innerHTML, поэтому
// data-payout-action. Реквизиты только из input.value, не из data-*.
// Платежи/top-up: статичная модалка ключа — data-payment-action; мастер
// пополнения каждый шаг пишет innerHTML — data-topup-action. Сумма и
// промокод из input.value, URL оплаты из window._topUpPaymentUrl /
// activePaymentUrl, не из data-*.
// Leftover #152: универсальная модалка и копирование —
// data-action-modal, data-copy-action (текст из соседнего .font-mono,
// не из data-*). SSR-карточки ключей — data-key-action renew/auto-renew/
// lte-topup, device-topup; планы — .plan-btn. data-tx-action — в transactions.js,
// data-gifts-page / data-profile-keys-page / data-gift-action — в keys-page.js.
document.addEventListener('click', (event) => {
    const topupBtn = event.target.closest('[data-topup-action]');
    if (topupBtn) {
        if (topupBtn.disabled) return;
        const topupAction = topupBtn.getAttribute('data-topup-action');
        const topupContent = document.getElementById('action-modal-content');
        if (topupAction === 'preset-amount') {
            const input = document.getElementById('topup-amount-input');
            if (input) input.value = topupBtn.getAttribute('data-topup-amount') || '';
        } else if (topupAction === 'continue') {
            _topUpContinueToMethods();
        } else if (topupAction === 'back-amount') {
            if (topupContent) _renderTopUpAmountStep(topupContent);
        } else if (topupAction === 'submit-method') {
            const idx = parseInt(topupBtn.getAttribute('data-topup-index') || '', 10);
            const methods = window._topUpMethodsVisible || [];
            const picked = methods[idx];
            if (picked && picked.id) _submitTopUpPayment(picked.id, picked.name);
        } else if (topupAction === 'reopen-link') {
            _reopenTopUpPaymentLink();
        } else if (topupAction === 'verify') {
            verifyPlategaTopUp();
        } else if (topupAction === 'close') {
            closeActionModal();
        } else if (topupAction === 'stop-tracking') {
            _stopTrackingTopUp();
        }
        return;
    }
    const paymentBtn = event.target.closest('[data-payment-action]');
    if (paymentBtn) {
        if (paymentBtn.disabled) return;
        const paymentAction = paymentBtn.getAttribute('data-payment-action');
        if (paymentAction === 'close') {
            closePaymentModal();
        } else if (paymentAction === 'close-home') {
            closePaymentModal();
            window.location.hash = '';
        } else if (paymentAction === 'open-methods') {
            openMethodsList();
        } else if (paymentAction === 'apply-promo') {
            applyDiscountPromo();
        } else if (paymentAction === 'process') {
            processPayment();
        } else if (paymentAction === 'step-confirm') {
            changePaymentStep('confirm');
        } else if (paymentAction === 'go-link') {
            goToPaymentLink();
        } else if (paymentAction === 'verify') {
            verifyPlategaPayment();
        } else if (paymentAction === 'cancel') {
            cancelPayment();
        } else if (paymentAction === 'copy-key') {
            copySuccessKey();
        } else if (paymentAction === 'connect-key') {
            const keyEl = document.getElementById('success-key');
            const keyText = ((keyEl && keyEl.textContent) || '').trim();
            if (typeof window.openLinkSafe === 'function') window.openLinkSafe(keyText);
        } else if (paymentAction === 'confirm-method') {
            const idx = parseInt(paymentBtn.getAttribute('data-payment-index') || '', 10);
            const methods = window._paymentMethodsVisible || [];
            const picked = methods[idx];
            if (picked) confirmMethod(picked.id, picked.name, picked.icon);
        } else if (paymentAction === 'pick-package') {
            const idx = parseInt(paymentBtn.getAttribute('data-payment-index') || '', 10);
            const pkg = packageState?.packages?.[idx];
            if (pkg) pickTopupPackage(pkg, packageState);
        }
        return;
    }
    const payoutBtn = event.target.closest('[data-payout-action]');
    if (payoutBtn) {
        if (payoutBtn.disabled) return;
        const payoutAction = payoutBtn.getAttribute('data-payout-action');
        const payoutContent = document.getElementById('action-modal-content');
        if (payoutAction === 'back-methods') {
            _loadReferralPayoutMethods(payoutContent);
        } else if (payoutAction === 'select-type') {
            const typeIdx = parseInt(payoutBtn.getAttribute('data-payout-index') || '', 10);
            const methods = (window._payoutMethodState && window._payoutMethodState.methods) || [];
            const picked = methods[typeIdx];
            if (picked && picked.type) _selectPayoutType(picked.type);
        } else if (payoutAction === 'select-bank') {
            const bankIdx = parseInt(payoutBtn.getAttribute('data-payout-index') || '', 10);
            _selectPayoutBankByIndex(bankIdx);
        } else if (payoutAction === 'submit-method') {
            _submitPayoutMethod();
        } else if (payoutAction === 'back-type') {
            _renderPayoutTypeStep(payoutContent);
        } else if (payoutAction === 'back-bank') {
            _renderPayoutBankStep(payoutContent);
        }
        return;
    }
    const profileBtn = event.target.closest('[data-profile-action]');
    if (profileBtn) {
        if (profileBtn.disabled) return;
        const profileAction = profileBtn.getAttribute('data-profile-action');
        if (profileAction === 'submit-password') {
            _submitProfileChangePassword();
        } else if (profileAction === 'submit-email-request') {
            _submitProfileChangeEmailRequest();
        } else if (profileAction === 'back-profile') {
            _loadProfileMain(document.getElementById('action-modal-content'));
        } else if (profileAction === 'cancel-email') {
            _cancelProfileEmailChange();
        } else if (profileAction === 'verify-email') {
            _submitProfileVerifyEmailCode();
        } else if (profileAction === 'resend-email') {
            _resendProfileEmailChangeCode();
        }
        return;
    }
    const actionModalBtn = event.target.closest('[data-action-modal]');
    if (actionModalBtn) {
        if (actionModalBtn.disabled) return;
        const modalAction = actionModalBtn.getAttribute('data-action-modal');
        if (modalAction === 'close') closeActionModal();
        else if (modalAction === 'transactions') openActionModal('transactions', null);
        return;
    }
    const copyBtn = event.target.closest('[data-copy-action="clipboard"]');
    if (copyBtn) {
        const prev = copyBtn.previousElementSibling;
        copyToClipboard(((prev && prev.textContent) || '').trim(), copyBtn);
        return;
    }
    const qrBtn = event.target.closest('[data-qr-action="link"]');
    if (qrBtn) {
        toggleLinkQr(qrBtn);
        return;
    }
    const syncBtn = event.target.closest('[data-sync-telegram]');
    if (syncBtn) {
        syncTelegram(syncBtn.getAttribute('data-bot-username') || '');
        return;
    }
    const planBtn = event.target.closest('.plan-btn');
    if (planBtn) {
        selectPlan(planBtn);
        return;
    }
    const noteSave = event.target.closest('#comment-save-btn');
    const noteDelete = event.target.closest('#comment-delete-btn');
    if (noteSave || noteDelete) {
        const noteKeyId = parseInt((noteSave || noteDelete).getAttribute('data-key-id') || '', 10);
        if (noteKeyId) saveComment(noteKeyId, Boolean(noteDelete));
        return;
    }
    const deviceBtn = event.target.closest('[data-device-action]');
    if (deviceBtn) {
        if (deviceBtn.disabled) return;
        const deviceAction = deviceBtn.getAttribute('data-device-action');
        const deviceKeyId = parseInt(deviceBtn.getAttribute('data-key-id') || '', 10);
        const deviceId = deviceBtn.getAttribute('data-device-id') || '';
        const deviceHost = deviceBtn.getAttribute('data-host') || '';
        if (deviceAction === 'delete' && deviceKeyId) {
            deleteDevice(deviceKeyId, deviceId, deviceHost, deviceBtn);
        } else if (deviceAction === 'delete-all' && deviceKeyId) {
            deleteAllDevices(deviceKeyId, deviceHost);
        } else if (deviceAction === 'page-prev' || deviceAction === 'page-next') {
            const state = window._deviceModalState;
            if (!state) return;
            const totalPages = Math.ceil((state.devices || []).length / 5);
            if (deviceAction === 'page-prev') {
                state.page = Math.max(0, state.page - 1);
            } else {
                state.page = Math.min(Math.max(totalPages - 1, 0), state.page + 1);
            }
            renderDeviceModalPage();
        }
        return;
    }
    const btn = event.target.closest('[data-key-action]');
    if (!btn) return;
    const action = btn.getAttribute('data-key-action');
    const keyId = parseInt(btn.getAttribute('data-key-id') || '', 10);
    const url = btn.getAttribute('data-url') || '';
    const host = btn.getAttribute('data-host') || '';
    if (action === 'copy-key') {
        copyKey(btn, url);
    } else if (action === 'open-key') {
        if (typeof openLinkSafe === 'function') openLinkSafe(url);
    } else if (action === 'devices' && keyId) {
        openActionModal('devices', keyId, host);
    } else if (action === 'rename' && keyId) {
        openActionModal('rename', keyId);
    } else if (action === 'comment' && keyId) {
        openActionModal('comment', keyId);
    } else if (action === 'renew' && keyId) {
        goToRenewKey(keyId);
    } else if (action === 'auto-renew' && keyId) {
        toggleKeyAutoRenew(keyId, btn.getAttribute('data-auto-renew') === 'true', btn);
    } else if (action === 'lte-topup' && keyId) {
        openLteTopup(keyId);
    } else if (action === 'device-topup' && keyId) {
        openDeviceTopup(keyId);
    } else if (action === 'personal' && keyId) {
        togglePersonalKey(keyId, btn.getAttribute('data-personal') === 'true', btn);
    }
});

function personalKeyButtonHtml(keyId, personal) {
    const label = personal ? 'Убрать отметку как личный' : 'Отметить как личный';
    return '<button type="button" data-key-action="personal" data-key-id="' + keyId + '" data-personal="' + (personal ? 'false' : 'true') + '"'
        + ' class="w-full bg-white/5 text-white py-2 rounded-xl font-bold text-[10px] uppercase tracking-wider hover:bg-white/10 active:scale-[0.98] transition-all flex items-center justify-center gap-1 border border-white/5 hover:border-white/10 mt-1">'
        + '<span class="material-symbols-rounded text-sm">person</span><span>' + label + '</span></button>';
}

function syncPersonalKeyCards(personalKeyId) {
    const cards = document.querySelectorAll('#profile-keys-list-container .glass-card[data-key-id]');
    cards.forEach((card) => {
        const keyId = parseInt(card.getAttribute('data-key-id') || '', 10);
        if (!keyId) return;
        const marked = personalKeyId != null && keyId === personalKeyId;
        const statusRow = card.querySelector('.key-toggle .flex.items-center.gap-2.shrink-0');
        if (statusRow) {
            statusRow.querySelectorAll('[data-personal-badge]').forEach((node) => node.remove());
            if (marked) {
                const badge = document.createElement('span');
                badge.setAttribute('data-personal-badge', '1');
                badge.className = 'text-[9px] text-primary bg-primary/10 px-2 py-0.5 rounded-full font-bold uppercase tracking-wider';
                badge.textContent = 'Личный';
                statusRow.insertBefore(badge, statusRow.firstChild);
            }
        }
        const current = card.querySelector('[data-key-action="personal"]');
        if (personalKeyId && !marked) {
            if (current) current.remove();
            return;
        }
        const holder = document.createElement('div');
        holder.innerHTML = personalKeyButtonHtml(keyId, marked);
        const next = holder.firstElementChild;
        if (current) current.replaceWith(next);
        else {
            const body = card.querySelector('.key-content .flex.flex-col');
            if (body && next) body.appendChild(next);
        }
    });
}

async function togglePersonalKey(keyId, personal, btn) {
    if (btn) btn.disabled = true;
    try {
        const res = await fetch('/api/key/personal', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ key_id: keyId, personal: !!personal, token: window.getAuthToken() || '' })
        });
        const data = await res.json();
        if (!data.ok) {
            showNotification(data.error || 'Не удалось сохранить отметку', 'error');
            return;
        }
        showNotification(personal ? 'Ключ отмечен как личный' : 'Отметка снята', 'success');
        syncPersonalKeyCards(personal ? keyId : null);
        if (typeof refreshAppData === 'function') await refreshAppData();
        syncPersonalKeyCards(personal ? keyId : null);
        if (typeof window.refreshSiteHomeOverview === 'function') await window.refreshSiteHomeOverview();
    } catch (e) {
        showNotification('Ошибка сети', 'error');
    } finally {
        if (btn) btn.disabled = false;
    }
}
// Dropdown Logic
const dropdownTrigger = document.getElementById('dropdown-trigger');
const keyDropdown = document.getElementById('key-dropdown');
const dropdownArrow = document.getElementById('dropdown-arrow');
const displaySelectedKey = document.getElementById('display-selected-key');

function setKeyDropdownOpen(open) {
    const wrap = document.getElementById('key-dropdown-wrap');
    const renewMain = document.querySelector('#renew-page > main');
    if (open) {
        keyDropdown.classList.remove('opacity-0', 'scale-95', 'pointer-events-none');
        dropdownArrow.style.transform = 'rotate(180deg)';
        wrap?.classList.add('z-50');
        renewMain?.classList.add('z-20');
    } else {
        keyDropdown.classList.add('opacity-0', 'scale-95', 'pointer-events-none');
        dropdownArrow.style.transform = 'rotate(0deg)';
        wrap?.classList.remove('z-50');
        renewMain?.classList.remove('z-20');
    }
}
function toggleDropdown() {
    const isOpen = !keyDropdown.classList.contains('pointer-events-none');
    setKeyDropdownOpen(!isOpen);
}
dropdownTrigger.addEventListener('click', (e) => {
    e.stopPropagation();
    toggleDropdown();
});
keyDropdown.addEventListener('click', (e) => {
    e.stopPropagation();
    const option = e.target.closest('.dropdown-option');
    if (option) selectRenewKey(option);
});
document.addEventListener('click', () => {
    setKeyDropdownOpen(false);
});
function selectRenewKey(option, skipToggle = false) {
    const keyNum = option.getAttribute('data-key');
    if (!keyNum) return;
    window.selectedKeyId = keyNum.replace('#', '');
    const keyName = option.getAttribute('data-name') || `Ключ ${keyNum}`;
    const keyDate = option.getAttribute('data-date');
    const keyIndex = option.getAttribute('data-index');

    const displayKeyEl = document.getElementById('display-selected-key');
    if (displayKeyEl) displayKeyEl.textContent = `${keyName} • До ${keyDate}`;

    document.querySelectorAll('#renew-keys-dropdown-container .dropdown-option').forEach(opt => {
        const isSelected = opt === option;
        const icon = opt.querySelector('.selected-icon');
        if (icon) {
            icon.classList.toggle('text-primary', isSelected);
            icon.classList.toggle('text-transparent', !isSelected);
        }
        const firstIcon = opt.querySelector('.material-symbols-rounded:first-child');
        if (firstIcon) {
            firstIcon.classList.toggle('text-primary', isSelected);
            firstIcon.classList.toggle('text-gray-500', !isSelected);
        }
        const boldText = opt.querySelector('.font-bold');
        if (boldText) {
            boldText.classList.toggle('text-white', isSelected);
            boldText.classList.toggle('text-gray-300', !isSelected);
        }
    });

    document.querySelectorAll('[id^="renew-plans-"]').forEach(el => {
        if (el.classList.contains('server-plans-container')) el.style.display = 'none';
    });
    const renewPlanGrid = document.getElementById('renew-plans-' + keyIndex);
    if (renewPlanGrid) renewPlanGrid.style.display = 'grid';

    const renewInfoBlock = document.getElementById('renew-info-block');
    const renewDescContent = document.getElementById('renew-desc-content-' + keyIndex);
    if (renewInfoBlock && renewDescContent) {
        renewInfoBlock.innerHTML = renewDescContent.innerHTML;
    }
    if (typeof updateRenewInfoToggle === 'function') updateRenewInfoToggle();

    document.querySelectorAll('#renew-page .plan-btn').forEach(btn => {
        btn.classList.remove('border-primary', 'bg-primary/10', 'border-2');
        btn.classList.add('border-white/10');
    });

    const renewPayBtn = document.getElementById('renew-pay-button');
    const renewPayText = document.getElementById('renew-pay-button-text');
    if (renewPayBtn) {
        renewPayBtn.disabled = true;
        renewPayBtn.classList.remove('bg-white', 'text-black', 'shadow-[0_8px_30px_rgba(255,255,255,0.2)]', 'hover:shadow-white/40', 'active:scale-[0.97]');
        renewPayBtn.classList.add('bg-white/5', 'text-gray-500', 'pointer-events-none');
    }
    if (renewPayText) renewPayText.textContent = 'Выберите тариф';

    if (renewPlanGrid) {
        const firstPlan = renewPlanGrid.querySelector('.plan-btn[data-host]');
        if (firstPlan && typeof loadDeviceTiers === 'function') {
            loadDeviceTiers(firstPlan.getAttribute('data-host'), 'renew');
        }
    }

    if (!skipToggle && typeof toggleDropdown === 'function') {
        toggleDropdown();
    }
};
// Server Dropdown Logic
const serverDropdownTrigger = document.getElementById('server-dropdown-trigger');
const serverDropdown = document.getElementById('server-dropdown');
const serverDropdownArrow = document.getElementById('server-dropdown-arrow');
const displaySelectedServer = document.getElementById('display-selected-server');

function setServerDropdownOpen(open) {
    const wrap = document.getElementById('server-dropdown-wrap');
    const purchaseMain = document.querySelector('#purchase-page > main');
    if (open) {
        serverDropdown.classList.remove('opacity-0', 'scale-95', 'pointer-events-none');
        serverDropdownArrow.style.transform = 'rotate(180deg)';
        wrap?.classList.add('z-50');
        // Raise main above footer so the list is not covered by «Для себя» / «Подарок»
        purchaseMain?.classList.add('z-20');
    } else {
        serverDropdown.classList.add('opacity-0', 'scale-95', 'pointer-events-none');
        serverDropdownArrow.style.transform = 'rotate(0deg)';
        wrap?.classList.remove('z-50');
        purchaseMain?.classList.remove('z-20');
    }
}
function toggleServerDropdown() {
    const isOpen = !serverDropdown.classList.contains('pointer-events-none');
    setServerDropdownOpen(!isOpen);
}

serverDropdownTrigger.addEventListener('click', (e) => {
    e.stopPropagation();
    toggleServerDropdown();
});

serverDropdown.addEventListener('click', (e) => {
    e.stopPropagation();
    const opt = e.target.closest('.server-option');
    if (opt) selectServer(opt);
});

document.addEventListener('click', () => {
    setServerDropdownOpen(false);
});

// Global function to handle server selection
function selectServer(element) {
    const serverName = element.getAttribute('data-server');
    const serverIndex = element.getAttribute('data-index');

    displaySelectedServer.textContent = serverName;

    document.querySelectorAll('.server-option').forEach(opt => {
        const isSelected = opt === element;

        const icon = opt.querySelector('.server-selected-icon');
        if (icon) {
            icon.classList.toggle('text-primary', isSelected);
            icon.classList.toggle('text-transparent', !isSelected);
        }

        const textDiv = opt.querySelector('.font-bold');
        if (textDiv) {
            textDiv.classList.toggle('text-white', isSelected);
            textDiv.classList.toggle('text-gray-300', !isSelected);
        }

        const leftIcon = opt.querySelector('.material-symbols-rounded:first-child');
        if (leftIcon) {
            leftIcon.classList.toggle('text-primary', isSelected);
            leftIcon.classList.toggle('text-gray-500', !isSelected);
        }
    });

    document.querySelectorAll('.server-plans-container').forEach(el => {
        el.style.display = 'none';
    });

    const planGrid = document.getElementById('plans-' + serverIndex);
    if (planGrid) {
        planGrid.style.display = 'grid';
    }

    const infoBlock = document.getElementById('server-info-block');
    const descContent = document.getElementById('desc-content-' + serverIndex);

    if (infoBlock && descContent) {
        infoBlock.innerHTML = descContent.innerHTML;
    }
    updateInfoToggle();

    document.querySelectorAll('.plan-btn').forEach(btn => {
        btn.classList.remove('border-primary', 'bg-primary/10', 'border-2');
        btn.classList.add('border-white/10');
    });
    const payBtn = document.getElementById('pay-button');
    const payText = document.getElementById('pay-button-text');
    if (payBtn) {
        payBtn.disabled = true;
        payBtn.classList.remove('bg-white', 'text-black', 'shadow-[0_8px_30px_rgba(255,255,255,0.2)]', 'hover:shadow-white/40', 'active:scale-[0.97]');
        payBtn.classList.add('bg-white/5', 'text-gray-500', 'pointer-events-none');
    }
    if (payText) payText.textContent = 'Выберите тариф';

    toggleServerDropdown();
    loadDeviceTiers(serverName, 'purchase');
};

function selectPlan(element) {
    const isRenewPage = !!element.closest('#renew-page');
    const pageScope = isRenewPage ? '#renew-page' : '#purchase-page';
    document.querySelectorAll(pageScope + ' .plan-btn').forEach(btn => {
        btn.classList.remove('border-primary', 'bg-primary/10', 'border-2');
        btn.classList.add('border-white/10');
    });
    element.classList.remove('border-white/10');
    element.classList.add('border-primary', 'bg-primary/10', 'border-2');
    const price = element.getAttribute('data-price');
    const basePrice = element.getAttribute('data-base-price') || price;
    const host = element.getAttribute('data-host');
    const planId = element.getAttribute('data-plan-id');
    const planName = element.getAttribute('data-plan-name');
    const btnId = isRenewPage ? 'renew-pay-button' : 'pay-button';
    const textId = isRenewPage ? 'renew-pay-button-text' : 'pay-button-text';
    const btnLabel = isRenewPage ? 'Продлить за ' : 'Оплатить ';
    const payBtn = document.getElementById(btnId);
    const payText = document.getElementById(textId);
    if (payBtn) {
        payBtn.disabled = false;
        payBtn.classList.remove('bg-white/5', 'text-gray-500', 'pointer-events-none');
        payBtn.classList.add('bg-white', 'text-black', 'shadow-[0_8px_30px_rgba(255,255,255,0.2)]', 'hover:shadow-white/40', 'active:scale-[0.97]');
        payBtn.setAttribute('data-host', host);
        payBtn.setAttribute('data-plan-id', planId);
        payBtn.setAttribute('data-base-price', basePrice);
        payBtn.setAttribute('data-price', price);
        payBtn.setAttribute('data-plan-name', planName);
        payBtn.setAttribute('data-months', element.getAttribute('data-months') || "0");
        payBtn.setAttribute('data-duration-days', element.getAttribute('data-duration-days') || "0");
    }
    if (payText) payText.textContent = btnLabel + price + ' ₽';

    const target = isRenewPage ? 'renew' : 'purchase';
    recalcSelectedPlanPrice(target);
};

function toggleInfoGeneric(blockId, toggleId) {
    const block = document.getElementById(blockId);
    const toggle = document.getElementById(toggleId);
    if (!block || !toggle) return;
    const isCollapsed = block.style.maxHeight !== 'none';
    block.style.maxHeight = isCollapsed ? 'none' : '3.25em';
    toggle.textContent = isCollapsed ? 'Свернуть ▲' : 'Развернуть ▼';
}

function updateInfoToggleGeneric(blockId, toggleId) {
    const block = document.getElementById(blockId);
    const toggle = document.getElementById(toggleId);
    if (!block || !toggle) return;
    const text = block.textContent || '';
    const lineCount = (text.match(/\n/g) || []).length + 1;
    const needsToggle = lineCount > 2;
    block.style.maxHeight = needsToggle ? '3.25em' : 'none';
    toggle.classList.toggle('hidden', !needsToggle);
    toggle.textContent = 'Развернуть ▼';
}

function toggleInfoBlock() {
    toggleInfoGeneric('server-info-block', 'server-info-toggle');
}
function updateInfoToggle() {
    updateInfoToggleGeneric('server-info-block', 'server-info-toggle');
}
function toggleRenewInfoBlock() {
    toggleInfoGeneric('renew-info-block', 'renew-info-toggle');
}
function updateRenewInfoToggle() {
    updateInfoToggleGeneric('renew-info-block', 'renew-info-toggle');
}

function initApp() {
    const firstServer = document.querySelector('.server-option[data-index="0"]');
    if (firstServer) {
        const serverName = firstServer.getAttribute('data-server');
        const display = document.getElementById('display-selected-server');
        if (display) display.textContent = serverName;
        const infoBlock = document.getElementById('server-info-block');
        const initialDesc = document.getElementById('desc-content-0');
        if (infoBlock && initialDesc) {
            infoBlock.innerHTML = initialDesc.innerHTML;
        }
        updateInfoToggle();
    }
    const renewInfoBlock = document.getElementById('renew-info-block');
    const renewInitialDesc = document.getElementById('renew-desc-content-0');
    if (renewInfoBlock && renewInitialDesc) {
        renewInfoBlock.innerHTML = renewInitialDesc.innerHTML;
    }
    updateRenewInfoToggle();

    const firstKey = document.querySelector('.dropdown-option[data-index="0"]');
    if (firstKey && typeof selectRenewKey === 'function') {
        selectRenewKey(firstKey, true);
    }

    const firstServerEl = document.querySelector('.server-option[data-index="0"]');
    if (firstServerEl) {
        loadDeviceTiers(firstServerEl.getAttribute('data-server'), 'purchase');
    }

    if (typeof handleHashChange === 'function') {
        handleHashChange();
    }
}

function telegramPopupSupported() {
    const tg = window.Telegram && window.Telegram.WebApp;
    if (!tg) return false;
    try {
        if (typeof tg.isVersionAtLeast === 'function') {
            return !!tg.isVersionAtLeast('6.2');
        }
    } catch (e) {
        return false;
    }
    const parts = String(tg.version || '0').split('.');
    const major = parseInt(parts[0], 10) || 0;
    const minor = parseInt(parts[1], 10) || 0;
    return major > 6 || (major === 6 && minor >= 2);
}

function showLocalToast(message, type) {
    const container = document.getElementById('toast-container');
    if (!container || typeof document.createElement !== 'function') return;
    const toast = document.createElement('div');
    toast.className = `px-6 py-3 rounded-2xl text-sm font-bold shadow-2xl transition-all duration-300 translate-y-10 opacity-0 pointer-events-auto border border-white/10 ${type === 'error' ? 'bg-red-500/90 text-white' : 'bg-white text-black'}`;
    toast.textContent = message;
    container.appendChild(toast);
    const reveal = () => {
        if (toast.classList) toast.classList.remove('translate-y-10', 'opacity-0');
    };
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(reveal);
    else reveal();
    setTimeout(() => {
        if (toast.classList) toast.classList.add('opacity-0', 'translate-y-2');
        setTimeout(() => { if (toast.remove) toast.remove(); }, 300);
    }, 3000);
}

function safeTelegramPopup(message, type) {
    const text = String(message == null ? '' : message);
    const fallback = () => { showLocalToast(text, type); };
    try {
        const tg = window.Telegram && window.Telegram.WebApp;
        if (!telegramPopupSupported() || !tg) {
            fallback();
            return;
        }
        let result;
        if (typeof tg.showPopup === 'function') {
            result = tg.showPopup({ message: text });
        } else if (typeof tg.showAlert === 'function') {
            result = tg.showAlert(text);
        } else {
            fallback();
            return;
        }
        if (result && typeof result.then === 'function') {
            result.then(undefined, fallback);
        }
    } catch (e) {
        fallback();
    }
}

function showNotification(message, type = 'info') {
    try {
        safeTelegramPopup(message, type);
    } catch (e) {
        try { showLocalToast(message, type); } catch (e2) { /* feedback UI не ломает действие */ }
    }
}

// Иконки методов оплаты (Более эстетичные с использованием Tailwind градиентов и цветов)
const PAYMENT_ICONS = {
    card: {
        svg: '<path fill="currentColor" d="M20 4H4c-1.11 0-1.99.89-1.99 2L2 18c0 1.11.89 2 2 2h16c1.11 0 2-.89 2-2V6c0-1.11-.89-2-2-2zm0 14H4v-6h16v6zm0-10H4V6h16v2z"/>',
        color: 'text-blue-400',
        bg: 'bg-blue-400/10'
    },
    crypto: {
        svg: '<path fill="currentColor" d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1.41 16.09V19h-2.67v-1.08c-.57.04-1.12.06-1.67.06H7.13v-1.48c.64.04 1.28.06 1.9.06h.03c.89 0 1.4-.4.4-1.48v-8.08c0-1.08-.5-1.48-1.39-1.48h-.04a20.08 20.08 0 0 1-1.9.05V4.08h1.96c.55 0 1.1.02 1.67.06V3h2.67v1.07c2.37.1 3.52 1.35 3.52 3.19 0 1.19-.57 2.14-1.57 2.65 1.15.42 2.01 1.48 2.01 2.9 0 2.21-1.4 3.79-4.32 3.91zM12 10.3c.79 0 1.18-.39 1.18-1.17 0-.78-.39-1.18-1.18-1.18H10.8v2.35H12zm.28 4.79c.92 0 1.38-.46 1.38-1.38 0-.92-.46-1.38-1.38-1.38h-1.46v2.75h1.46z"/>',
        color: 'text-orange-400',
        bg: 'bg-orange-400/10'
    },
    sbp: {
        svg: '<path fill="currentColor" d="M12 2L2 19h20L12 2zm0 3.5L18.5 17H5.5L12 5.5z"/>',
        color: 'text-pink-500',
        bg: 'bg-pink-500/10'
    },
    stars: {
        svg: '<path fill="currentColor" d="M12 17.27L18.18 21l-1.64-7.03L22 9.24l-7.19-.61L12 2 9.19 8.63 2 9.24l5.46 4.73L5.82 21z"/>',
        color: 'text-yellow-400',
        bg: 'bg-yellow-400/10'
    },
    wallet: {
        svg: '<path fill="currentColor" d="M21 18v1c0 1.1-.9 2-2 2H5c-1.11 0-2-.9-2-2V5c0-1.1.89-2 2-2h14c1.1 0 2 .9 2 2v1h-9c-1.11 0-2 .9-2 2v8c0 1.1.89 2 2 2h9zm-9-2h10V8H12v8zm4-2.5c-.83 0-1.5-.67-1.5-1.5s.67-1.5 1.5-1.5 1.5.67 1.5 1.5-.67 1.5-1.5 1.5z"/>',
        color: 'text-emerald-400',
        bg: 'bg-emerald-400/10'
    }
};

function getMethodIconSvg(id) {
    const lowerId = id ? id.toLowerCase() : '';
    let src = '/module/ico/balance.png';

    if (lowerId.includes('card') || lowerId.includes('yoo')) src = '/module/ico/sbp-kards.png';
    else if (lowerId.includes('crypto') || lowerId.includes('heleket') || lowerId.includes('platega_crypto')) src = '/module/ico/crypto.png';
    else if (lowerId.includes('sbp') || lowerId.includes('platega') || lowerId.includes('rollypay')) src = '/module/ico/sbp-kards.png';
    else if (lowerId.includes('star')) src = '/module/ico/telegram-sters.png';
    else if (lowerId.includes('balance') || lowerId.includes('wallet')) src = '/module/ico/balance.png';

    return {
        html: `<img src="${src}" class="w-6 h-6 rounded-full object-contain" alt="icon">`,
        classes: 'bg-white/5'
    };
}

let currentPaymentData = null;
let selectedMethod = null;
let activePaymentUrl = null;
let pollingInterval = null;
let _paymentPollTimer = null;
let _paymentPollInFlight = false;
let _paymentPollStopped = true;
let _paymentPollDelayMs = 8000;
let _paymentPollStartedAt = 0;
let _paymentPollPid = null;
let _paymentPollOnPaid = null;
let _paymentPollOnProcessing = null;
let _paymentPollProcessingShown = false;
const PAYMENT_POLL_MIN_MS = 8000;
const PAYMENT_POLL_MAX_MS = 20000;
const PAYMENT_POLL_MAX_WAIT_MS = 40 * 60 * 1000;
let activePaymentId = null;
const RENDERED_USER_ID = parseInt(String(window.RENDERED_USER_ID || 0), 10) || 0;
window._currentUserId = RENDERED_USER_ID || null;

let activeTierData = { purchase: { tiers: [], selected: 0, deviceCount: 1, tierPrice: 0 }, renew: { tiers: [], selected: 0, deviceCount: 1, tierPrice: 0 } };
let tierCache = {};

async function loadDeviceTiers(hostName, target) {
    if (!hostName) return;
    const isRenew = target === 'renew';
    const key = hostName + (isRenew ? '_renew' : '_new');
    const slider = document.getElementById(isRenew ? 'device-tier-slider-renew' : 'device-tier-slider');

    if (tierCache[key]) {
        renderTierDots(tierCache[key].tiers, target, tierCache[key].baseCount);
        return;
    }

    try {
        const resp = await fetch('/api/device-tiers', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ host_name: hostName })
        });
        const data = await resp.json();

        if (data.ok && data.device_mode === 'tiers' && data.tiers && data.tiers.length > 0) {
            if (isRenew && data.tier_lock_extend) {
                slider.style.display = 'none';
                activeTierData[target] = { tiers: [], selected: 0, deviceCount: data.base_device_count || 1, tierPrice: 0 };
                return;
            }

            const baseCount = data.base_device_count || 1;
            tierCache[key] = { tiers: data.tiers, baseCount: baseCount };
            renderTierDots(data.tiers, target, baseCount);
        } else {
            slider.style.display = 'none';
            activeTierData[target] = { tiers: [], selected: 0, deviceCount: data.base_device_count || 1, tierPrice: 0 };
        }
    } catch (e) {
        slider.style.display = 'none';
        activeTierData[target] = { tiers: [], selected: 0, deviceCount: 1, tierPrice: 0 };
    }
}

function getTierIndexFromEvent(e, container, totalTiers) {
    const rect = container.getBoundingClientRect();
    let clientX;
    if (e.touches && e.touches.length > 0) {
        clientX = e.touches[0].clientX;
    } else if (e.changedTouches && e.changedTouches.length > 0) {
        clientX = e.changedTouches[0].clientX;
    } else {
        clientX = e.clientX;
    }
    let x = clientX - rect.left;
    let pct = x / rect.width;
    pct = Math.max(0, Math.min(1, pct));
    return Math.round(pct * (totalTiers - 1));
}

function bindTierDragEvents(container, totalTiers, target) {
    let isDragging = false;

    function handleMove(e) {
        if (!isDragging) return;
        if (e.cancelable && e.type === 'touchmove') {
            e.preventDefault();
        }
        const idx = getTierIndexFromEvent(e, container, totalTiers);
        const data = activeTierData[target];
        if (data && data.selected !== idx) {
            const dot = container.querySelector(`.tier-dot[data-idx="${idx}"]`);
            if (dot) window.selectTierDot(dot);
        }
    }

    function handleStart(e) {
        isDragging = true;
        const idx = getTierIndexFromEvent(e, container, totalTiers);
        const dot = container.querySelector(`.tier-dot[data-idx="${idx}"]`);
        if (dot) window.selectTierDot(dot);
    }

    function handleEnd(e) {
        isDragging = false;
    }

    container.addEventListener('mousedown', handleStart);
    document.addEventListener('mousemove', handleMove, { passive: false });
    document.addEventListener('mouseup', handleEnd);

    container.addEventListener('touchstart', handleStart, { passive: true });
    document.addEventListener('touchmove', handleMove, { passive: false });
    document.addEventListener('touchend', handleEnd);
    document.addEventListener('touchcancel', handleEnd);
}

function renderTierDots(tiers, target, baseCount = 1) {
    const isRenew = target === 'renew';
    const slider = document.getElementById(isRenew ? 'device-tier-slider-renew' : 'device-tier-slider');
    const container = document.getElementById(isRenew ? 'tier-dots-container-renew' : 'tier-dots-container');

    const allOptions = [{ tier_id: 0, device_count: baseCount, price: 0 }, ...tiers];
    activeTierData[target] = { tiers: allOptions, selected: 0, deviceCount: baseCount, tierPrice: 0 };

    let dotsHtml = '<div class="relative flex-1 flex items-center tier-drag-container" style="cursor: pointer; touch-action: pan-y; padding: 15px 0; margin: -10px 0;">';
    dotsHtml += '<div class="absolute left-0 right-0 h-[7px] bg-white/10 rounded-full pointer-events-none"></div>';
    dotsHtml += '<div id="' + (isRenew ? 'tier-track-fill-renew' : 'tier-track-fill') + '" class="absolute left-0 h-[7px] bg-primary rounded-full transition-all duration-150 pointer-events-none" style="width:0%"></div>';
    dotsHtml += '<div class="relative flex justify-between w-full pointer-events-none">';

    allOptions.forEach((opt, idx) => {
        const isActive = idx === 0;
        const activeClass = isActive ? 'bg-primary border-primary shadow-[0_0_6px_rgba(16,185,129,0.4)]' : 'bg-[#1a1a1a] border-white/20';
        dotsHtml += `<div class="tier-dot w-5 h-5 rounded-full border-2 ${activeClass} transition-all duration-150 relative z-10 pointer-events-none" data-idx="${idx}" data-target="${target}"></div>`;
    });

    dotsHtml += '</div></div>';
    container.innerHTML = dotsHtml;
    slider.style.display = 'block';
    updateTierLabels(target, 0);

    bindTierDragEvents(container.querySelector('.tier-drag-container'), allOptions.length, target);
}

window.selectTierDot = function (el) {
    const idx = parseInt(el.getAttribute('data-idx'));
    const target = el.getAttribute('data-target');
    const data = activeTierData[target];
    if (!data || !data.tiers[idx]) return;

    data.selected = idx;
    const opt = data.tiers[idx];
    data.deviceCount = opt.device_count;
    data.tierPrice = opt.device_count > data.tiers[0].device_count ? (opt.device_count - data.tiers[0].device_count) * opt.price : 0;

    const isRenew = target === 'renew';
    const dots = el.closest('.tier-drag-container').querySelectorAll('.tier-dot');
    dots.forEach((d, i) => {
        if (i <= idx) {
            d.className = 'tier-dot w-5 h-5 rounded-full border-2 bg-primary border-primary shadow-[0_0_6px_rgba(16,185,129,0.4)] transition-all duration-150 relative z-10 pointer-events-none';
        } else {
            d.className = 'tier-dot w-5 h-5 rounded-full border-2 bg-[#1a1a1a] border-white/20 transition-all duration-150 relative z-10 pointer-events-none';
        }
    });

    const pct = data.tiers.length > 1 ? (idx / (data.tiers.length - 1)) * 100 : 0;
    const fill = document.getElementById(isRenew ? 'tier-track-fill-renew' : 'tier-track-fill');
    if (fill) fill.style.width = pct + '%';

    updateTierLabels(target, idx);
    recalcSelectedPlanPrice(target);
};

function updateTierLabels(target, idx) {
    const isRenew = target === 'renew';
    const data = activeTierData[target];
    const opt = data.tiers[idx];
    const countEl = document.getElementById(isRenew ? 'tier-count-label-renew' : 'tier-count-label');
    const priceEl = document.getElementById(isRenew ? 'tier-price-label-renew' : 'tier-price-label');
    if (countEl) countEl.textContent = opt.device_count;
    if (priceEl) {
        if (opt.device_count === data.tiers[0].device_count) {
            priceEl.textContent = 'Одновременно в подписке';
        } else {
            priceEl.innerHTML = 'Доплата <span class="text-primary font-bold">+' + Math.round(data.tierPrice) + ' ₽/мес</span>';
        }
    }
}

function getPlanDays(months, durationDays) {
    const days = parseInt(durationDays || '0');
    if (days > 0) return days;
    const m = parseInt(months || '0');
    return (m > 0 ? m : 1) * 30;
}

function getPlanBillingUnits(months, durationDays) {
    return Math.max(1 / 30, getPlanDays(months, durationDays) / 30);
}

function formatPlanDuration(months, durationDays) {
    const days = getPlanDays(months, durationDays);
    if (days % 30 === 0) {
        const m = days / 30;
        if (m === 1) return '1 месяц';
        if (m > 1 && m < 5) return m + ' месяца';
        return m + ' месяцев';
    }
    if (days % 7 === 0) {
        const w = days / 7;
        if (w === 1) return '1 неделя';
        if (w > 1 && w < 5) return w + ' недели';
        return w + ' недель';
    }
    if (days === 1) return '1 день';
    if (days > 1 && days < 5) return days + ' дня';
    return days + ' дней';
}

function recalcSelectedPlanPrice(target) {
    const isRenew = target === 'renew';
    const pageScope = isRenew ? '#renew-page' : '#purchase-page';
    const btnId = isRenew ? 'renew-pay-button' : 'pay-button';
    const textId = isRenew ? 'renew-pay-button-text' : 'pay-button-text';
    const data = activeTierData[target];

    document.querySelectorAll(pageScope + ' .plan-btn').forEach(btn => {
        if (btn.closest('.server-plans-container') && btn.closest('.server-plans-container').style.display === 'none') return;
        const basePrice = parseFloat(btn.getAttribute('data-base-price') || btn.getAttribute('data-price') || '0');
        if (!btn.getAttribute('data-base-price')) btn.setAttribute('data-base-price', basePrice);
        const m = btn.getAttribute('data-months') || '0';
        const dd = btn.getAttribute('data-duration-days') || '0';
        const tierTotal = (data.tierPrice || 0) * getPlanBillingUnits(m, dd);
        const newPrice = Math.round(basePrice + tierTotal);
        btn.setAttribute('data-price', newPrice);
        const priceEl = btn.querySelector('.plan-price');
        if (priceEl) priceEl.textContent = newPrice;
    });

    const payBtn = document.getElementById(btnId);
    if (!payBtn || payBtn.disabled) return;
    const basePrice = parseFloat(payBtn.getAttribute('data-base-price') || payBtn.getAttribute('data-price') || '0');
    const months = payBtn.getAttribute('data-months') || '0';
    const durationDays = payBtn.getAttribute('data-duration-days') || '0';
    const tierTotal = (data.tierPrice || 0) * getPlanBillingUnits(months, durationDays);
    const newPrice = Math.round(basePrice + tierTotal);
    payBtn.setAttribute('data-price', newPrice);
    const label = isRenew ? 'Продлить за ' : 'Оплатить ';
    const payText = document.getElementById(textId);
    if (payText) payText.textContent = label + newPrice + ' ₽';
}

document.getElementById('pay-button').onclick = function () {
    const planId = this.getAttribute('data-plan-id');
    const host = this.getAttribute('data-host');
    const price = this.getAttribute('data-price');
    const name = this.getAttribute('data-plan-name') || "Подписка";
    const months = this.getAttribute('data-months') || "0";
    const durationDays = this.getAttribute('data-duration-days') || "0";
    const td = activeTierData.purchase;
    const action = window._purchaseMode || 'new';
    const label = action === 'gift' ? ('Подарок: ' + name) : name;
    if (planId) openPaymentModal(planId, host, action, null, price, label, td.deviceCount, td.tierPrice, months, durationDays);
};

window._purchaseMode = 'new';
function setPurchaseMode(mode) {
    window._purchaseMode = mode;
    const selfBtn = document.getElementById('purchase-mode-self');
    const giftBtn = document.getElementById('purchase-mode-gift');
    if (selfBtn && giftBtn) {
        selfBtn.classList.toggle('bg-white/10', mode === 'new');
        selfBtn.classList.toggle('text-white', mode === 'new');
        selfBtn.classList.toggle('text-gray-400', mode !== 'new');
        giftBtn.classList.toggle('bg-white/10', mode === 'gift');
        giftBtn.classList.toggle('text-white', mode === 'gift');
        giftBtn.classList.toggle('text-gray-400', mode !== 'gift');
    }
    // Update pay button label if already selected
    const payBtn = document.getElementById('pay-button');
    if (payBtn && !payBtn.disabled) {
        const name = payBtn.getAttribute('data-plan-name') || '';
        const payText = document.getElementById('pay-button-text');
        if (payText && name) payText.textContent = mode === 'gift' ? ('🎁 Купить подарок — ' + name) : ('Купить — ' + name);
    }
}

document.getElementById('renew-pay-button').onclick = function () {
    const planId = this.getAttribute('data-plan-id');
    const host = this.getAttribute('data-host');
    const price = this.getAttribute('data-price');
    const name = this.getAttribute('data-plan-name') || "Продление подписки";
    const months = this.getAttribute('data-months') || "0";
    const durationDays = this.getAttribute('data-duration-days') || "0";
    let kId = window.selectedKeyId;
    if (!kId) {
        const dispEl = document.getElementById('display-selected-key');
        if (dispEl) {
            const disp = dispEl.textContent;
            const m = disp.match(/#(\d+)/);
            if (m) kId = m[1];
        }
    }
    const td = activeTierData.renew;
    if (planId && kId) openPaymentModal(planId, host, 'extend', kId, price, name, td.deviceCount, td.tierPrice, months, durationDays);
};

function getSubscriptionEndDate(months, durationDays = "0", isExtend = false) {
    let d = new Date();
    if (isExtend) {
        const dispEl = document.getElementById('display-selected-key');
        if (dispEl) {
            const txt = dispEl.textContent || '';
            const dotMatch = txt.match(/(\d{2})\.(\d{2})\.(\d{4})/);
            if (dotMatch) {
                const day = parseInt(dotMatch[1]);
                const month = parseInt(dotMatch[2]) - 1;
                const year = parseInt(dotMatch[3]);
                const expiryDate = new Date(year, month, day);
                if (expiryDate > d) d = expiryDate;
            } else {
                const dateMatch = txt.match(/(\d{1,2})\s+(янв|фев|мар|апр|мая|июн|июл|авг|сен|окт|ноя|дек)[а-я]*\s+(\d{4})/i);
                if (dateMatch) {
                    const day = parseInt(dateMatch[1]);
                    const monthMap = { 'янв': 0, 'фев': 1, 'мар': 2, 'апр': 3, 'мая': 4, 'июн': 5, 'июл': 6, 'авг': 7, 'сен': 8, 'окт': 9, 'ноя': 10, 'дек': 11 };
                    const monthShort = dateMatch[2].toLowerCase();
                    const year = parseInt(dateMatch[3]);
                    const expiryDate = new Date(year, monthMap[monthShort], day);
                    if (expiryDate > d) d = expiryDate;
                }
            }
        }
    }
    d.setDate(d.getDate() + getPlanDays(months, durationDays));
    const monthNames = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
    return d.getDate() + ' ' + monthNames[d.getMonth()] + ' ' + d.getFullYear();
}

let packageState = null;

function openLteTopup(keyId) {
    return openPackageTopup(keyId, 'lte_gb_topup');
}

function openDeviceTopup(keyId) {
    return openPackageTopup(keyId, 'device_topup');
}

function devicePackageLabel(pkg) {
    const n = Number(pkg.devices);
    const form = new Intl.PluralRules('ru').select(n);
    return `+${n} ${form === 'one' ? 'устройство' : form === 'few' ? 'устройства' : 'устройств'}`;
}

function devicePackagePrice(pkg) {
    return Number(pkg.price).toFixed(2).replace('.', ',') + ' ₽';
}

async function openPackageTopup(keyId, action) {
    const devices = action === 'device_topup';
    const state = { keyId, action };
    packageState = state;
    const modal = document.getElementById('payment-modal');
    const backdrop = document.getElementById('payment-backdrop');
    const card = document.getElementById('payment-card');
    const list = document.getElementById('lte-packages-list');
    const info = document.getElementById('lte-packages-info');
    const icon = devices ? 'devices' : 'bolt';
    document.getElementById('package-icon').textContent = icon;
    document.getElementById('package-title').textContent = devices ? 'Докупить устройства' : 'Докупка LTE';
    if (list) list.innerHTML = '<div class="text-center text-gray-500 py-4 text-xs">Загрузка...</div>';
    if (info) info.textContent = '';

    modal.classList.remove('hidden');
    modal.classList.add('flex');
    requestAnimationFrame(() => {
        backdrop.classList.remove('opacity-0', 'pointer-events-none');
        card.classList.remove('translate-y-full');
    });
    changePaymentStep('lte-packages');

    try {
        const endpoint = devices ? '/api/device-packages' : '/api/lte-packages';
        const resp = await window.apiFetch(endpoint + '?key_id=' + encodeURIComponent(keyId));
        const data = await resp.json();
        if (packageState !== state) return;
        if (!data.ok) {
            if (list) list.innerHTML = `<div class="text-center text-red-400 py-4 text-xs font-bold">${escapeHtmlAttr(data.error || 'Недоступно')}</div>`;
            return;
        }
        state.lteLabel = data.lte_label || 'LTE';
        if (info) info.textContent = devices
            ? `Текущий лимит: ${data.total}. Цена рассчитана до окончания действия ключа. Лимит LTE не изменится. Пакет не продлевается автоматически.`
            : (data.lte_info ? ('Сейчас: ' + data.lte_info) : ('💰 ' + state.lteLabel));
        if (!data.packages?.length) {
            if (list) list.innerHTML = '<div class="text-center text-gray-500 py-4 text-xs">Пакеты не настроены</div>';
            return;
        }
        state.packages = data.packages;
        list.innerHTML = data.packages.map((p, idx) => `
            <button type="button" data-payment-action="pick-package" data-payment-index="${idx}"
                class="w-full p-3 flex shrink-0 items-center gap-3 bg-[#141414] hover:bg-[#1A1A1A] active:scale-[0.99] transition-all rounded-xl border border-white/[0.04] hover:border-amber-500/30 group">
                <div class="w-8 h-8 rounded-lg flex items-center justify-center bg-amber-500/10 border border-amber-500/20 text-amber-300">
                    <span class="material-symbols-rounded text-sm">${icon}</span>
                </div>
                <div class="text-left flex-1">
                    <div class="text-[12px] font-bold text-gray-200 group-hover:text-white">${devices ? devicePackageLabel(p) : escapeHtmlAttr(`💰 ${p.size_txt} ГБ ${state.lteLabel}`)}</div>
                    <div class="text-[10px] text-gray-400">${devices ? escapeHtmlAttr(`До ${p.until} · ${p.days} дн.`) : 'premium-ноды'}</div>
                </div>
                <div class="text-[13px] font-bold text-amber-300">${devices ? devicePackagePrice(p) : Number(p.price).toFixed(0) + ' ₽'}</div>
            </button>
        `).join('');
    } catch (e) {
        if (packageState === state && list) list.innerHTML = '<div class="text-center text-red-400 py-4 text-xs font-bold">Ошибка соединения</div>';
    }
}

function pickTopupPackage(pkg, { action, keyId, lteLabel }) {
    const label = action === 'device_topup' ? devicePackageLabel(pkg) : `💰 ${pkg.size_txt} ГБ ${lteLabel}`;
    return openPaymentModal(null, null, action, keyId, pkg.price, label, 1, 0, '0', '0', pkg);
}

async function openPaymentModal(planId, hostName, action, keyId, price, planName, tierDeviceCount = 1, tierPrice = 0, planMonths = "0", durationDays = "0", pkg = null) {
    // У всех докупок planId=null. Не возобновляем счёт за другой ключ, пакет или срок.
    const packageKey = pkg && JSON.stringify([action, keyId, pkg.package_id, price, pkg.devices, pkg.expires_at]);
    currentPaymentData = { planId, hostName, action, keyId, price, planName, tierDeviceCount, tierPrice, planMonths, durationDays, pkg, packageKey, promoCode: null };
    selectedMethod = null;
    activePaymentUrl = null;

    const promoInput = document.getElementById('confirm-promo-input');
    if (promoInput) {
        promoInput.value = '';
        promoInput.disabled = false;
        promoInput.classList.remove('text-primary');
    }
    const applyBtn = document.getElementById('apply-promo-btn');
    if (applyBtn) {
        applyBtn.disabled = false;
        applyBtn.style.display = 'block';
    }

    if (restorePendingPayment()) {
        const modal = document.getElementById('payment-modal');
        const backdrop = document.getElementById('payment-backdrop');
        const card = document.getElementById('payment-card');
        modal.classList.remove('hidden');
        modal.classList.add('flex');
        requestAnimationFrame(() => {
            backdrop.classList.remove('opacity-0', 'pointer-events-none');
            card.classList.remove('translate-y-full');
        });
        return;
    }

    const elName = document.getElementById('confirm-plan-name');
    const elDetails = document.getElementById('confirm-plan-details');
    const elIcon = document.getElementById('confirm-method-icon');
    const elMethodName = document.getElementById('confirm-method-name');
    const btn = document.getElementById('final-pay-btn');
    const btnText = document.getElementById('final-pay-btn-text');

    const months = planMonths || "0";
    const planDays = durationDays || "0";
    const isExtend = action === 'extend';
    const isDevice = action === 'device_topup';
    const endDate = getSubscriptionEndDate(months, planDays, isExtend);
    const promoWrap = document.getElementById('confirm-promo-wrap');
    if (promoWrap) promoWrap.classList.toggle('hidden', !!pkg);
    const planLabel = document.getElementById('confirm-plan-label');
    if (planLabel) planLabel.textContent = pkg ? 'Докупка' : 'Тариф';

    if (elName) elName.textContent = pkg ? planName : ('Подписка до ' + endDate);
    if (elDetails) {
        elDetails.textContent = isDevice
            ? `${devicePackagePrice(pkg)} до ${pkg.until} (${pkg.days} дн.). Без автопродления. LTE не изменится.`
            : pkg ? '💰 premium-ноды'
            : ('Срок: ' + formatPlanDuration(months, planDays) + ' (' + getPlanDays(months, planDays) + ' дн.)');
    }
    if (elIcon) { elIcon.textContent = 'add_card'; elIcon.classList.remove('text-primary'); elIcon.classList.add('text-gray-500'); }
    if (elMethodName) { elMethodName.textContent = 'Выбрать...'; elMethodName.classList.remove('text-white'); elMethodName.classList.add('text-gray-300'); }

    if (btn) {
        btn.disabled = true;
        btn.className = 'w-full bg-white/[0.03] text-gray-600 py-3 rounded-xl font-bold text-[11px] uppercase tracking-[0.12em] transition-all flex items-center justify-center gap-2 pointer-events-none border border-white/[0.04]';
        btn.innerHTML = '<span id="final-pay-btn-text">Выберите способ оплаты</span>';
    }
    if (btnText) btnText.textContent = 'Выберите способ оплаты';

    changePaymentStep('confirm');

    const modal = document.getElementById('payment-modal');
    const backdrop = document.getElementById('payment-backdrop');
    const card = document.getElementById('payment-card');

    modal.classList.remove('hidden');
    modal.classList.add('flex');
    requestAnimationFrame(() => {
        backdrop.classList.remove('opacity-0', 'pointer-events-none');
        card.classList.remove('translate-y-full');
    });
}

let methodsCache = null;

async function openMethodsList() {
    changePaymentStep('select');
    const list = document.getElementById('payment-methods-list');

    if (methodsCache) {
        renderPaymentMethods(methodsCache, list);
        return;
    }

    // Skeleton loader
    list.innerHTML = `
        <div class="space-y-1.5">
            <div class="animate-pulse h-[52px] bg-white/[0.03] rounded-xl border border-white/[0.04]"></div>
            <div class="animate-pulse h-[52px] bg-white/[0.03] rounded-xl border border-white/[0.04]"></div>
            <div class="animate-pulse h-[52px] bg-white/[0.03] rounded-xl border border-white/[0.04]"></div>
        </div>
    `;

    try {
        const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
        const response = await fetch('/api/payment-methods', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, token: window.getAuthToken() || '', init_data: window.getTgInitData() })
        });
        const data = await response.json();
        if (data.ok) {
            methodsCache = data.methods;
            renderPaymentMethods(data.methods, list);
        } else {
            list.innerHTML = '<div class="text-center text-red-400 py-4 text-xs font-bold bg-red-400/10 rounded-xl">Не удалось загрузить методы</div>';
        }
    } catch (e) {
        list.innerHTML = '<div class="text-center text-red-400 py-4 text-xs font-bold bg-red-400/10 rounded-xl">Ошибка соединения</div>';
    }
}

function renderPaymentMethods(methods, container) {
    if (!methods?.length) {
        container.innerHTML = '<div class="text-center text-gray-500 py-3 text-xs">Методы недоступны</div>';
        return;
    }
    const visible = methods.filter((m) => {
        if ((m.id === 'pay_balance' || m.id === 'pay_referral_balance') && currentPaymentData) {
            const price = parseFloat(currentPaymentData.price || 0);
            const bal = parseFloat(m.balance || 0);
            if (bal < price) return false;
        }
        return true;
    });
    window._paymentMethodsVisible = visible;
    if (!visible.length) {
        container.innerHTML = '<div class="text-center text-gray-500 py-3 text-xs">Методы недоступны</div>';
        return;
    }
    let html = '<div class="flex flex-col gap-1.5">';
    visible.forEach((m, idx) => {
        const iconData = getMethodIconSvg(m.id);

        html += `
        <button type="button" data-payment-action="confirm-method" data-payment-index="${idx}"
            class="w-full p-2.5 flex items-center gap-3 bg-[#141414] hover:bg-[#1A1A1A] active:scale-[0.99] transition-all rounded-xl border border-white/[0.04] hover:border-primary/20 group">
            <div class="w-8 h-8 rounded-lg flex items-center justify-center transition-colors border border-white/[0.04] ${iconData.classes}">
                ${iconData.html}
            </div>
            <div class="text-left flex-1">
                <div class="text-[12px] font-bold text-gray-200 group-hover:text-white transition-colors">${escapeHtmlAttr(m.name)}</div>
                <div class="text-[9px] text-gray-600 font-bold uppercase tracking-[0.12em]">Комиссия 0%</div>
            </div>
            <span class="material-symbols-rounded text-gray-700 group-hover:text-gray-500 transition-colors text-sm">chevron_right</span>
        </button>`;
    });
    html += '</div>';
    container.innerHTML = html;
}

function confirmMethod(id, name, icon) {
    selectedMethod = { id, name, icon };

    const iconContainer = document.getElementById('confirm-method-icon');
    const elMethodName = document.getElementById('confirm-method-name');
    const iconWrapper = document.getElementById('method-icon-container');

    if (iconWrapper) {
        const iconData = getMethodIconSvg(id);
        iconWrapper.innerHTML = iconData.html;
        iconWrapper.className = `w-9 h-9 rounded-lg flex items-center justify-center border border-white/[0.04] transition-colors ${iconData.classes}`;
    }

    if (elMethodName) {
        elMethodName.textContent = name;
        elMethodName.classList.remove('text-gray-300');
        elMethodName.classList.add('text-white');
    }

    const btn = document.getElementById('final-pay-btn');
    if (btn) {
        btn.disabled = false;
        btn.className = 'w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-[0.12em] shadow-[0_4px_20px_rgba(255,255,255,0.12)] hover:shadow-[0_6px_25px_rgba(255,255,255,0.18)] active:scale-[0.98] transition-all flex items-center justify-center gap-2';
        btn.innerHTML = `
            <span class="material-symbols-rounded text-base">bolt</span>
            <span>Оплатить ${currentPaymentData?.action === 'device_topup' ? devicePackagePrice(currentPaymentData.pkg) : (currentPaymentData?.price || 0) + ' ₽'}</span>
        `;
    }

    changePaymentStep('confirm');
}

async function processPayment() {
    if (!currentPaymentData || !selectedMethod) return;
    const btn = document.getElementById('final-pay-btn');
    const originalContent = btn.innerHTML;
    btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-xl">progress_activity</span>';
    btn.disabled = true;

    try {
        const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
        const { action, pkg, keyId, packageKey } = currentPaymentData;
        const isDevice = action === 'device_topup';
        const endpoint = isDevice ? '/api/create-device-topup-payment'
            : action === 'lte_gb_topup' ? '/api/create-lte-topup-payment' : '/api/create-payment';
        const response = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(pkg ? {
                token: window.getAuthToken() || '',
                init_data: window.getTgInitData(),
                payment_method: selectedMethod.id,
                key_id: parseInt(keyId, 10),
                package_id: parseInt(pkg.package_id, 10),
                ...(isDevice ? { price: pkg.price, devices: pkg.devices, until: pkg.until, expires_at: pkg.expires_at } : {})
            } : {
                user_id: userId,
                token: window.getAuthToken() || '',
                init_data: window.getTgInitData(),
                payment_method: selectedMethod.id,
                plan_id: parseInt(currentPaymentData.planId),
                host_name: currentPaymentData.hostName,
                action: currentPaymentData.action,
                key_id: currentPaymentData.keyId ? parseInt(currentPaymentData.keyId) : null,
                tier_device_count: currentPaymentData.tierDeviceCount || 1,
                tier_price: currentPaymentData.tierPrice || 0,
                promo_code: currentPaymentData.promoCode
            })
        });
        const result = await response.json();
        if (result.ok) {
            if (result.paid) {
                localStorage.removeItem('pendingPayment');
                showSuccessScreen(result);
            } else if (result.payment_url) {
                activePaymentUrl = result.payment_url;
                localStorage.setItem('pendingPayment', JSON.stringify({
                    planId: currentPaymentData.planId,
                    packageKey,
                    paymentUrl: activePaymentUrl,
                    paymentId: result.payment_id,
                    methodName: selectedMethod.name,
                    methodId: selectedMethod.id,
                    timestamp: Date.now()
                }));

                const descEl = document.getElementById('waiting-desc');
                if (descEl) {
                    descEl.innerHTML = `
                        Оплатите счет через <span class="text-white font-bold">${escapeHtmlAttr(selectedMethod.name)}</span><br>
                        <span class="opacity-70 mt-1 block">После оплаты окно обновится автоматически</span>
                    `;
                }

                changePaymentStep('waiting');

                setTimeout(() => {
                    if (window.Telegram?.WebApp?.openLink) {
                        window.Telegram.WebApp.openLink(activePaymentUrl);
                    } else {
                        window.open(activePaymentUrl, '_blank');
                    }
                }, 300);

                activePaymentId = result.payment_id;
                _preparePlategaVerify(selectedMethod.id, activePaymentId);
                startOrderPolling(activePaymentId);
            } else if (selectedMethod.id === 'pay_stars' && result.ok) {
                if (result.payment_url) {
                    window.location.href = result.payment_url;
                } else if (window.Telegram?.WebApp?.close) {
                    window.Telegram.WebApp.close();
                }
            } else {
                showNotification(result.error || 'Ссылка на оплату не получена.', 'error');
                btn.innerHTML = originalContent;
                btn.disabled = false;
            }
        } else {
            showNotification(result.error || 'Ошибка', 'error');
            if (isDevice && result.requote) {
                await openDeviceTopup(keyId);
                return;
            }
            if (isDevice && result.unconfirmed) {
                methodsCache = null;
                closePaymentModal();
                await refreshAppData();
                if (typeof window.refreshSiteHomeOverview === 'function') await window.refreshSiteHomeOverview();
                return;
            }
            btn.innerHTML = originalContent;
            btn.disabled = false;
        }
    } catch (e) {
        showNotification('Ошибка сети: ' + e.message, 'error');
        btn.innerHTML = originalContent;
        btn.disabled = false;
    }
}

function _isPlategaMethodId(methodId) {
    const id = String(methodId || '').toLowerCase();
    return id === 'pay_platega' || id === 'pay_platega_crypto';
}

function markDevicePaymentProcessing() {
    const title = document.getElementById('waiting-title');
    if (title) title.textContent = 'Оплата получена';
    const desc = document.getElementById('waiting-desc');
    if (desc) {
        desc.removeAttribute('data-payment-action');
        desc.textContent = 'Проверяем увеличение лимита устройств. Повторно платить не нужно.';
    }
    const link = document.getElementById('redirect-pay-btn');
    if (link) link.classList.add('hidden');
}

function startOrderPolling(paymentId) {
    const title = document.getElementById('waiting-title');
    if (title) title.textContent = 'Ожидаем оплату';
    const link = document.getElementById('redirect-pay-btn');
    if (link) link.classList.remove('hidden');
    const devices = currentPaymentData?.action === 'device_topup';
    startStatusPolling(paymentId, null, devices ? markDevicePaymentProcessing : null);
}

function _setVerifyPlategaButtonVisible(show) {
    const btn = document.getElementById('verify-platega-pay-btn');
    if (!btn) return;
    btn.classList.toggle('hidden', !show);
    btn.disabled = false;
    btn.textContent = 'Проверить оплату';
}

function _preparePlategaVerify(methodId, paymentId) {
    const show = _isPlategaMethodId(methodId) && !!paymentId;
    _setVerifyPlategaButtonVisible(show);
    if (show && !window._plategaAutoVerifyFor) {
        window._plategaAutoVerifyFor = String(paymentId);
        setTimeout(() => {
            if (window._plategaAutoVerifyFor === String(paymentId)) {
                verifyPlategaPayment({ silentPending: true });
            }
        }, 4000);
    }
}

async function verifyPlategaPayment(opts) {
    const options = opts || {};
    const pid = activePaymentId;
    const btn = document.getElementById('verify-platega-pay-btn');
    if (!pid || (btn && btn.disabled)) return;
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-base">progress_activity</span><span>Проверяем…</span>';
    }
    try {
        const response = await fetch('/api/webapp/payments/' + encodeURIComponent(String(pid)) + '/verify', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                token: window.getAuthToken() || '',
                init_data: window.Telegram?.WebApp?.initData || ''
            })
        });
        const data = await response.json();
        if (!data || data.ok === false) {
            showNotification(data && data.error ? data.error : 'Не удалось проверить оплату. Попробуйте позже.', 'error');
            return;
        }
        if (data.status === 'confirmed') {
            // У Platega подтверждение оплаты может предшествовать выдаче.
            // Для устройств ждём подтверждения услуги в /api/check-payment.
            if (currentPaymentData?.action === 'device_topup') {
                if (_paymentPollStopped) startOrderPolling(pid);
                markDevicePaymentProcessing();
                return;
            }
            _stopStatusPolling();
            window._plategaAutoVerifyFor = null;
            _setVerifyPlategaButtonVisible(false);
            await showSuccessScreen(data);
            return;
        }
        if (data.status === 'canceled') {
            _stopStatusPolling();
            localStorage.removeItem('pendingPayment');
            _setVerifyPlategaButtonVisible(false);
            showNotification('Платёж отменён. Создайте новый счёт.', 'error');
            return;
        }
        if (!options.silentPending) {
            showNotification('Платёж пока подтверждается. Попробуйте через несколько секунд.');
        }
    } catch (e) {
        showNotification('Не удалось проверить оплату. Попробуйте позже.', 'error');
    } finally {
        if (btn && btn.dataset.keepDisabled !== '1') {
            btn.disabled = false;
            btn.textContent = 'Проверить оплату';
        }
    }
}

function goToPaymentLink() {
    if (activePaymentUrl) {
        if (window.Telegram?.WebApp?.openLink) {
            window.Telegram.WebApp.openLink(activePaymentUrl);
        } else {
            window.open(activePaymentUrl, '_blank');
        }
    }
}

function _stopStatusPolling() {
    _paymentPollStopped = true;
    _paymentPollInFlight = false;
    _paymentPollPid = null;
    _paymentPollOnPaid = null;
    _paymentPollOnProcessing = null;
    _paymentPollProcessingShown = false;
    if (_paymentPollTimer) {
        clearTimeout(_paymentPollTimer);
        _paymentPollTimer = null;
    }
    if (pollingInterval) {
        clearInterval(pollingInterval);
        pollingInterval = null;
    }
    if (window._topUpPollingInterval) {
        clearInterval(window._topUpPollingInterval);
        window._topUpPollingInterval = null;
    }
}

async function _tickPaymentPoll() {
    if (_paymentPollStopped || !_paymentPollPid) return;
    if (Date.now() - _paymentPollStartedAt > PAYMENT_POLL_MAX_WAIT_MS) {
        _stopStatusPolling();
        return;
    }
    if (document.hidden || _paymentPollInFlight) {
        _paymentPollTimer = setTimeout(_tickPaymentPoll, PAYMENT_POLL_MIN_MS);
        return;
    }
    _paymentPollInFlight = true;
    try {
        const response = await fetch('/api/check-payment', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                payment_id: String(_paymentPollPid),
                token: window.getAuthToken() || ''
            })
        });
        const data = await response.json();
        if (data.ok && data.paid) {
            const onPaid = _paymentPollOnPaid;
            _stopStatusPolling();
            if (onPaid) await onPaid(data);
            return;
        }
        // Оплата уже принята, но услуга ещё выдаётся: /api/check-payment
        // отвечает processing и держит paid: false. Без этой ветки окно
        // продолжало бы писать «ожидаем оплату», как будто платежа не было.
        if (data.ok && data.processing && _paymentPollOnProcessing && !_paymentPollProcessingShown) {
            _paymentPollProcessingShown = true;
            _paymentPollOnProcessing(data);
        }
    } catch (e) {
        console.error('Polling error:', e);
    } finally {
        _paymentPollInFlight = false;
    }
    if (_paymentPollStopped) return;
    _paymentPollDelayMs = Math.min(PAYMENT_POLL_MAX_MS, Math.round(_paymentPollDelayMs * 1.25));
    _paymentPollTimer = setTimeout(_tickPaymentPoll, _paymentPollDelayMs);
}

function startStatusPolling(pid, onPaid, onProcessing) {
    if (!pid) return;
    _stopStatusPolling();
    _paymentPollStopped = false;
    _paymentPollPid = pid;
    _paymentPollOnPaid = onPaid || (async (data) => { showSuccessScreen(data); });
    _paymentPollOnProcessing = onProcessing || null;
    _paymentPollDelayMs = PAYMENT_POLL_MIN_MS;
    _paymentPollStartedAt = Date.now();
    _paymentPollTimer = setTimeout(_tickPaymentPoll, PAYMENT_POLL_MIN_MS);
}

async function refreshAppData() {
    try {
        const response = await window.apiFetch('/');
        if (!response.ok) return;
        const htmlStr = await response.text();

        const parser = new DOMParser();
        const doc = parser.parseFromString(htmlStr, "text/html");

        const updateContainer = (id) => {
            const el = document.getElementById(id);
            const newEl = doc.getElementById(id);
            if (el && newEl) {
                el.innerHTML = newEl.innerHTML;
            }
        };

        updateContainer('key-info-section-container');
        updateContainer('user-profile-card-container');
        updateContainer('profile-keys-list-container');
        updateContainer('setup-keys-list-container');
        updateContainer('renew-keys-dropdown-container');
        updateContainer('renew-plans-grid-container');

        // Personal keys list HTML was just replaced wholesale above,
        // so re-scan it and reset client-side pagination state.
        if (typeof initProfileKeysPagination === 'function') initProfileKeysPagination();

        const newDropdownOptions = document.querySelectorAll('#renew-keys-dropdown-container .dropdown-option');

        if (newDropdownOptions.length > 0) {
            let keyToSelect = Array.from(newDropdownOptions).find(o => {
                const kid = o.getAttribute('data-key');
                return kid && kid.replace('#', '') === window.selectedKeyId;
            }) || newDropdownOptions[0];
            if (keyToSelect && typeof selectRenewKey === 'function') {
                selectRenewKey(keyToSelect, true);
            }
        }

        if (newDropdownOptions.length === 0) {
            const displaySelectedKey = document.getElementById('display-selected-key');
            if (displaySelectedKey) displaySelectedKey.textContent = "Нет активных ключей";
            const renewInfoBlock = document.getElementById('renew-info-block');
            if (renewInfoBlock) renewInfoBlock.innerHTML = "";
            if (typeof updateRenewInfoToggle === 'function') updateRenewInfoToggle();
        }

    } catch (e) {
        console.error("Error refreshing app data:", e);
    }
}

function _isHttpUrl(value) {
    return /^https?:\/\//i.test(String(value || ''));
}

function _paymentRequestBody(extra) {
    return JSON.stringify(Object.assign({
        token: window.getAuthToken() || '',
        init_data: window.getTgInitData ? window.getTgInitData() : ''
    }, extra || {}));
}

async function _fetchPaymentResult(paymentId) {
    const response = await fetch('/api/payment/result', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: _paymentRequestBody({ payment_id: String(paymentId) })
    });
    const data = await response.json();
    return data && data.ok && data.ready ? data : null;
}

// QR строит сервер по (payment_id, kind): произвольный текст в него не передать.
// Приходит только PNG data-URI — подставляем в src и ничего больше.
async function _fetchPaymentQr(paymentId, kind) {
    const response = await fetch('/api/payment/qr', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: _paymentRequestBody({ payment_id: String(paymentId), kind })
    });
    const data = await response.json();
    const image = data && data.ok ? String(data.image || '') : '';
    return image.indexOf('data:image/png;base64,') === 0 ? image : null;
}

async function _fetchLinkQr(url) {
    const response = await fetch('/api/link/qr', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: _paymentRequestBody({ url: String(url || '') })
    });
    const data = await response.json();
    const image = data && data.ok ? String(data.image || '') : '';
    return image.indexOf('data:image/png;base64,') === 0 ? image : null;
}

function _remeasureExpandedKeyCard(fromEl) {
    const content = fromEl && fromEl.closest ? fromEl.closest('.key-content.expanded') : null;
    if (!content) return;
    content.style.maxHeight = '';
    const height = content.scrollHeight;
    content.style.maxHeight = (height || 2000) + 'px';
}

function _linkQrAnchor(btn) {
    const row = btn.parentElement;
    if (row && row.classList.contains('flex') && row.querySelector('[data-copy-action="clipboard"], [data-key-action="copy-key"], .site-cabinet-secondary')) {
        return row;
    }
    return btn;
}

async function toggleLinkQr(btn) {
    if (!btn || btn.disabled) return;
    const url = (btn.getAttribute('data-url') || '').trim();
    const anchor = _linkQrAnchor(btn);
    let holder = anchor.nextElementSibling;
    if (!holder || !holder.classList.contains('site-link-qr')) {
        holder = document.createElement('div');
        holder.className = 'site-link-qr hidden justify-center pt-2';
        const img = document.createElement('img');
        img.alt = 'QR-код ссылки';
        img.width = 176;
        img.height = 176;
        img.style.cssText = 'width:176px;height:176px;background:#fff;padding:8px;border-radius:12px;image-rendering:pixelated';
        holder.appendChild(img);
        anchor.after(holder);
    }
    if (!holder.classList.contains('hidden')) {
        holder.classList.add('hidden');
        holder.classList.remove('flex');
        _remeasureExpandedKeyCard(btn);
        return;
    }
    const img = holder.querySelector('img');
    if (!img.getAttribute('src')) {
        if (!_isHttpUrl(url)) {
            showNotification('Не удалось показать QR-код', 'error');
            return;
        }
        btn.disabled = true;
        let src = null;
        try { src = await _fetchLinkQr(url); } catch (e) { src = null; }
        btn.disabled = false;
        if (!src) {
            showNotification('Не удалось показать QR-код', 'error');
            return;
        }
        img.src = src;
    }
    holder.classList.remove('hidden');
    holder.classList.add('flex');
    _remeasureExpandedKeyCard(btn);
}

function _bindSuccessQrToggle(btn, holder, img, paymentId, kind) {
    let loaded = false;
    let busy = false;
    btn.onclick = async () => {
        if (!holder.classList.contains('hidden')) {
            holder.classList.add('hidden');
            holder.classList.remove('flex');
            return;
        }
        if (!loaded) {
            if (busy) return;
            busy = true;
            btn.disabled = true;
            let src = null;
            try { src = await _fetchPaymentQr(paymentId, kind); } catch (e) { src = null; }
            busy = false;
            btn.disabled = false;
            if (!src) {
                showNotification('Не удалось создать QR-код', 'error');
                return;
            }
            img.src = src;
            loaded = true;
        }
        holder.classList.remove('hidden');
        holder.classList.add('flex');
    };
}

function _shareSuccessLink(link, text) {
    if (!_isHttpUrl(link)) return;
    const url = 'https://t.me/share/url?url=' + encodeURIComponent(link) + '&text=' + encodeURIComponent(text || '');
    const tg = window.Telegram && window.Telegram.WebApp;
    if (tg && tg.initData && typeof tg.openTelegramLink === 'function') {
        try { tg.openTelegramLink(url); return; } catch (e) { /* fallback ниже */ }
    }
    window.open(url, '_blank', 'noopener,noreferrer');
}

function _copySuccessText(text) {
    if (navigator.clipboard && text) {
        navigator.clipboard.writeText(text).then(
            () => showNotification('Ссылка скопирована!'),
            () => showNotification('Не удалось скопировать', 'error')
        );
    }
}

// Строка ссылки подарка собирается через DOM API и textContent: ссылка и
// подписи не интерпретируются как HTML.
function _buildSuccessGiftRow(label, link, kind, shareText, paymentId) {
    const mk = (tag, className, text) => {
        const el = document.createElement(tag);
        if (className) el.className = className;
        if (text != null) el.textContent = text;
        return el;
    };
    const btnClass = 'flex-1 flex items-center justify-center gap-1 bg-primary/20 text-primary rounded-lg py-1.5 text-[10px] font-bold hover:bg-primary/30 active:scale-95 transition-all';
    const wrap = mk('div', 'flex flex-col gap-1.5 min-w-0');
    wrap.appendChild(mk('div', 'text-[9px] text-gray-500 font-bold uppercase tracking-wider px-0.5', label));
    wrap.appendChild(mk('div', 'min-w-0 bg-black/30 rounded-lg px-3 py-1.5 text-[10px] text-gray-300 font-mono truncate', link));

    const actions = mk('div', 'flex items-center gap-2');
    const copyBtn = mk('button', btnClass);
    copyBtn.type = 'button';
    copyBtn.appendChild(mk('span', 'material-symbols-rounded text-sm', 'content_copy'));
    copyBtn.appendChild(mk('span', '', 'Копировать'));
    copyBtn.onclick = () => _copySuccessText(link);
    const shareBtn = mk('button', btnClass);
    shareBtn.type = 'button';
    shareBtn.appendChild(mk('span', 'material-symbols-rounded text-sm', 'send'));
    shareBtn.appendChild(mk('span', '', 'Поделиться'));
    shareBtn.onclick = () => _shareSuccessLink(link, shareText);
    const qrBtn = mk('button', btnClass, 'QR');
    qrBtn.type = 'button';
    actions.appendChild(copyBtn);
    actions.appendChild(shareBtn);
    actions.appendChild(qrBtn);
    wrap.appendChild(actions);

    const holder = mk('div', 'hidden justify-center pt-1');
    const img = document.createElement('img');
    img.alt = 'QR-код активации подарка';
    img.width = 176;
    img.height = 176;
    img.style.cssText = 'width:176px;height:176px;background:#fff;padding:8px;border-radius:12px;image-rendering:pixelated';
    holder.appendChild(img);
    wrap.appendChild(holder);
    _bindSuccessQrToggle(qrBtn, holder, img, paymentId, kind);
    return wrap;
}

function _setSuccessText(title, subtitle) {
    const titleEl = document.getElementById('success-title');
    const subEl = document.getElementById('success-subtitle');
    if (titleEl) titleEl.textContent = title;
    if (subEl) subEl.textContent = subtitle;
}

function _setSuccessKeyCardVisible(visible) {
    const card = document.getElementById('success-key-card');
    const connect = document.getElementById('success-connect-btn');
    if (card) card.classList.toggle('hidden', !visible);
    if (connect) connect.classList.toggle('hidden', !visible);
}

function _resetSuccessScreen() {
    _setSuccessText('Всё готово!', 'Подписка успешно активирована');
    const giftBlock = document.getElementById('success-gift-block');
    const giftLinks = document.getElementById('success-gift-links');
    if (giftLinks) giftLinks.replaceChildren();
    if (giftBlock) { giftBlock.classList.add('hidden'); giftBlock.classList.remove('flex'); }
    _setSuccessKeyCardVisible(true);
    const label = document.getElementById('success-key-label');
    if (label) label.textContent = 'Ваш ключ доступа';
    const qrHolder = document.getElementById('success-key-qr');
    const qrImg = document.getElementById('success-key-qr-img');
    if (qrHolder) { qrHolder.classList.add('hidden'); qrHolder.classList.remove('flex'); }
    if (qrImg) qrImg.removeAttribute('src');
    const qrBtn = document.getElementById('success-key-qr-btn');
    if (qrBtn) { qrBtn.onclick = null; qrBtn.classList.add('hidden'); }
    const keyEl = document.getElementById('success-key');
    if (keyEl) keyEl.textContent = '...';
    const expEl = document.getElementById('success-expiry');
    if (expEl) expEl.textContent = '...';
}

function _renderSuccessKey(key, paymentId) {
    const expEl = document.getElementById('success-expiry');
    if (expEl) {
        expEl.textContent = key.expire_date_str
            ? (key.expire_date_str + (key.remaining_str ? ' (' + key.remaining_str + ')' : ''))
            : 'Бессрочно';
    }
    const keyEl = document.getElementById('success-key');
    if (keyEl) keyEl.textContent = key.sub_url || '';
    const qrBtn = document.getElementById('success-key-qr-btn');
    const qrHolder = document.getElementById('success-key-qr');
    const qrImg = document.getElementById('success-key-qr-img');
    if (qrBtn && qrHolder && qrImg && paymentId && key.sub_url) {
        qrBtn.classList.remove('hidden');
        _bindSuccessQrToggle(qrBtn, qrHolder, qrImg, paymentId, 'key');
    }
    _setSuccessKeyCardVisible(true);
}

function _renderSuccessGift(result, paymentId) {
    const gift = result.gift || {};
    const key = result.key;
    const giftBlock = document.getElementById('success-gift-block');
    const giftLinks = document.getElementById('success-gift-links');
    const label = document.getElementById('success-key-label');

    if (gift.status === 'pending') {
        const shareText = String(gift.share_text || '');
        const rows = [
            ['Ссылка активации (в приложении)', gift.webapp_link, 'gift_webapp'],
            ['Ссылка активации (в Telegram)', gift.telegram_link, 'gift_telegram']
        ].filter((r) => _isHttpUrl(r[1]));
        rows.forEach((r) => giftLinks.appendChild(_buildSuccessGiftRow(r[0], r[1], r[2], shareText, paymentId)));
        if (rows.length && giftBlock) { giftBlock.classList.remove('hidden'); giftBlock.classList.add('flex'); }
        _setSuccessText(
            'Подарок готов!',
            rows.length
                ? 'Отправьте ссылку получателю. Подарок можно активировать и себе — на вкладке «Подарочные».'
                : 'Ссылки активации — на вкладке «Подарочные» в разделе «Ключи».'
        );
        if (label) label.textContent = 'Ключ подарка';
    } else {
        _setSuccessText('Подарок куплен', 'Подарок уже активирован. Ключ — в разделе «Ключи».');
    }
    if (key) _renderSuccessKey(key, paymentId); else _setSuccessKeyCardVisible(false);
}

async function _renderLegacySuccessKey() {
    try {
        const resp = await window.apiFetch('/api/user-status');
        const status = await resp.json();

        if (status.ok && status.keys?.length) {
            const wantedId = currentPaymentData && currentPaymentData.keyId
                ? String(currentPaymentData.keyId)
                : '';
            const key = (wantedId && status.keys.find(k => String(k.key_id) === wantedId))
                || status.keys[0];

            document.getElementById('success-expiry').textContent = key.expire_date_str
                ? `${key.expire_date_str} (${key.remaining_str})`
                : (key.expiry_date || "Бессрочно");

            const idEl = document.getElementById('success-id');
            if (idEl) idEl.textContent = key.name || "Не указан";

            document.getElementById('success-key').textContent = key.sub_url || key.subscription_url || key.key || "";
        }
    } catch (e) {
        console.error("Error fetching success data:", e);
    }
}

async function showSuccessScreen(data) {
    localStorage.removeItem('pendingPayment');
    const paymentId = String(
        (data && data.payment_id) || activePaymentId || _paymentPollPid || ''
    );
    _resetSuccessScreen();

    // Что именно куплено, определяет сервер по payment_id: подарочный ключ не
    // входит в /api/user-status, и «первый ключ» оттуда — это чужой ключ.
    let result = null;
    if (paymentId) {
        try { result = await _fetchPaymentResult(paymentId); } catch (e) { console.error('Payment result error:', e); }
    }
    const wasGift = (result && result.action === 'gift')
        || (!result && currentPaymentData && currentPaymentData.action === 'gift');
    const wasDevice = (result?.action || currentPaymentData?.action) === 'device_topup';

    if (wasDevice) {
        _setSuccessText('Лимит устройств увеличен', 'Новый лимит и срок докупки указаны в карточке ключа.');
        _setSuccessKeyCardVisible(false);
        methodsCache = null;
    } else if (wasGift) {
        if (result) {
            _renderSuccessGift(result, paymentId);
        } else {
            _setSuccessText('Подарок оплачен', 'Ссылки активации — на вкладке «Подарочные» в разделе «Ключи».');
            _setSuccessKeyCardVisible(false);
        }
    } else if (result && result.key) {
        if (result.action === 'extend') _setSuccessText('Всё готово!', 'Подписка успешно продлена');
        _renderSuccessKey(result.key, paymentId);
    } else {
        await _renderLegacySuccessKey();
    }

    changePaymentStep('success');

    safeTelegramHaptic('success');

    // Обновляем UI без перезагрузки страницы
    await refreshAppData();
    if (wasDevice && typeof window.refreshSiteHomeOverview === 'function') await window.refreshSiteHomeOverview();
    if (wasGift && typeof loadUserGifts === 'function') {
        try { await loadUserGifts(); } catch (e) { console.error(e); }
    }
}

function copySuccessKey() {
    const keyText = document.getElementById('success-key').textContent;
    if (navigator.clipboard && keyText) {
        navigator.clipboard.writeText(keyText).then(() => {
            showNotification('Ссылка скопирована!');
        });
    }
}

function copyKey(btn, text) {
    if (navigator.clipboard && text) {
        navigator.clipboard.writeText(text).then(() => {
            const icon = btn.querySelector('.material-symbols-rounded');
            if (icon) {
                const original = icon.textContent;
                icon.textContent = 'check';
                // Optional: visual feedback color
                btn.classList.add('text-green-500');

                setTimeout(() => {
                    icon.textContent = original;
                    btn.classList.remove('text-green-500');
                }, 2000);
            }
            showNotification('Ссылка скопирована!');
        });
    }
}

function changePaymentStep(step) {
    const steps = ['select', 'confirm', 'waiting', 'success', 'lte-packages'];
    steps.forEach(s => {
        const el = document.getElementById('payment-step-' + s);
        if (el) { el.classList.add('hidden'); el.classList.remove('flex'); }
    });
    const activeEl = document.getElementById('payment-step-' + step);
    if (activeEl) {
        activeEl.classList.remove('hidden');
        activeEl.classList.add('flex');
    }
}

function closePaymentModal() {
    _stopStatusPolling();
    window._plategaAutoVerifyFor = null;
    const backdrop = document.getElementById('payment-backdrop');
    const card = document.getElementById('payment-card');
    const modal = document.getElementById('payment-modal');
    if (backdrop) backdrop.classList.add('opacity-0', 'pointer-events-none');
    if (card) card.classList.add('translate-y-full');
    setTimeout(() => {
        if (modal) { modal.classList.add('hidden'); modal.classList.remove('flex'); }
        _resetSuccessScreen();
    }, 300);
}

function restorePendingPayment() {
    try {
        const stored = localStorage.getItem('pendingPayment');
        if (!stored) return false;
        const data = JSON.parse(stored);

        // Optional: Check if expired (e.g. > 1 hour)
        if (Date.now() - data.timestamp > 3600000) {
            localStorage.removeItem('pendingPayment');
            return false;
        }

        if (String(data.planId) === String(currentPaymentData.planId)
            && (data.packageKey || null) === currentPaymentData.packageKey) {
            // Critical check: if no paymentId, this record is invalid for success tracking
            if (!data.paymentId) {
                console.warn("Restored payment has no ID, cleaning up");
                localStorage.removeItem('pendingPayment');
                return false;
            }

            activePaymentUrl = data.paymentUrl;
            selectedMethod = { name: data.methodName, id: data.methodId || '' };
            activePaymentId = data.paymentId;

            const descEl = document.getElementById('waiting-desc');
            if (descEl) {
                descEl.innerHTML = `Оплатите счет в сервисе ${escapeHtmlAttr(data.methodName)} <span class="material-symbols-rounded text-[10px]">open_in_new</span>`;
                descEl.className = "text-[10px] text-gray-400 font-medium leading-relaxed max-w-[200px] cursor-pointer hover:text-white transition-colors border-b border-transparent hover:border-gray-500";
                descEl.setAttribute('data-payment-action', 'go-link');
            }

            changePaymentStep('waiting');
            _preparePlategaVerify(data.methodId, data.paymentId);
            startOrderPolling(data.paymentId);
            return true;
        }
    } catch (e) { console.error(e); }
    return false;
}

function toggleSettingsMenu(e) {
    if (e) e.stopPropagation();
    const menu = document.getElementById('settings-menu');
    menu.classList.toggle('hidden');
}

// Меню «⋯» на главной: открыть/закрыть, Обновить, Профиль.
// Формы пароля/email внутри модалки — data-profile-action + делегирование.
document.getElementById('menu-dots-btn')?.addEventListener('click', toggleSettingsMenu);
document.getElementById('settings-refresh-btn')?.addEventListener('click', () => location.reload());
document.getElementById('edit-profile-btn-menu')?.addEventListener('click', () => {
    toggleSettingsMenu();
    openEditProfileModal();
});
document.getElementById('withdraw-request-btn')?.addEventListener('click', requestReferralWithdraw);
document.getElementById('referral-methods-btn')?.addEventListener('click', openReferralMethodsModal);
document.getElementById('topup-finance-btn')?.addEventListener('click', openTopUpModal);
document.getElementById('purchase-mode-self')?.addEventListener('click', () => setPurchaseMode('new'));
document.getElementById('purchase-mode-gift')?.addEventListener('click', () => setPurchaseMode('gift'));
document.getElementById('server-info-toggle')?.addEventListener('click', toggleInfoBlock);
document.getElementById('renew-info-toggle')?.addEventListener('click', toggleRenewInfoBlock);
document.getElementById('keys-buy-btn')?.addEventListener('click', () => {
    window.location.hash = 'bay';
    setTimeout(() => setPurchaseMode('new'), 50);
});
document.getElementById('keys-gift-btn')?.addEventListener('click', () => {
    window.location.hash = 'bay';
    setTimeout(() => setPurchaseMode('gift'), 50);
});
document.getElementById('keys-renew-shortcut-btn')?.addEventListener('click', () => { window.location.hash = 'rebay'; });

document.addEventListener('click', (e) => {
    const menu = document.getElementById('settings-menu');
    const btn = document.getElementById('menu-dots-btn');
    if (menu && !menu.contains(e.target) && !btn.contains(e.target)) {
        menu.classList.add('hidden');
    }
});

const logoutBtnMenu = document.getElementById('logout-btn-menu');
if (logoutBtnMenu) {
    logoutBtnMenu.addEventListener('click', () => {
        window.apiFetch('/api/auth/logout', { method: 'POST' }).finally(function () {
            window.removeAuthToken();
            window.location.href = '/';
        });
    });
}

function cancelPayment() {
    _stopStatusPolling();
    window._plategaAutoVerifyFor = null;
    _setVerifyPlategaButtonVisible(false);
    localStorage.removeItem('pendingPayment');
    activePaymentUrl = null;
    methodsCache = null;
    if (currentPaymentData?.pkg) {
        openPackageTopup(currentPaymentData.keyId, currentPaymentData.action);
    } else if (currentPaymentData) {
        openPaymentModal(
            currentPaymentData.planId,
            currentPaymentData.hostName,
            currentPaymentData.action,
            currentPaymentData.keyId,
            currentPaymentData.price,
            currentPaymentData.planName
        );
    } else {
        changePaymentStep('confirm');
    }
}

function closeActionModal() {
    const backdrop = document.getElementById('action-backdrop');
    const card = document.getElementById('action-card');
    const modal = document.getElementById('action-modal');
    if (_paymentPollPid && window._topUpPaymentId && String(_paymentPollPid) === String(window._topUpPaymentId)) {
        _stopStatusPolling();
    }
    if (backdrop) backdrop.classList.add('opacity-0', 'pointer-events-none');
    if (card) card.classList.add('translate-y-full');
    setTimeout(() => { if (modal) { modal.classList.add('hidden'); modal.classList.remove('flex'); } }, 300);
}

async function openActionModal(type, keyId, extraData = '') {
    const modal = document.getElementById('action-modal');
    const backdrop = document.getElementById('action-backdrop');
    const card = document.getElementById('action-card');
    const titleEl = document.getElementById('action-modal-title');
    const contentEl = document.getElementById('action-modal-content');

    modal.classList.remove('hidden');
    modal.classList.add('flex');
    requestAnimationFrame(() => {
        backdrop.classList.remove('opacity-0', 'pointer-events-none');
        card.classList.remove('translate-y-full');
    });

    if (type === 'devices') {
        titleEl.innerHTML = '<span class="material-symbols-rounded text-primary text-sm mr-1">devices</span> Устройства';
        contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';

        try {
            const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
            const res = await fetch('/api/key/devices', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ user_id: userId, key_id: keyId, host_name: extraData, token: window.getAuthToken() || '' })
            });
            const data = await res.json();

            if (data.ok) {
                if (!data.devices || data.devices.length === 0) {
                    contentEl.innerHTML = '<div class="text-center text-gray-500 py-5 text-xs font-medium">Нет активных устройств</div>';
                    return;
                }

                const cooldown = data.delete_cooldown || { allowed: true, remaining_sec: 0 };
                const canDeleteDevice = cooldown.allowed !== false;

                // Состояние страницы модалки: renderDeviceModalPage читает его
                // при делегированных data-device-action (не через inline onclick).
                window._deviceModalState = { devices: data.devices, keyId, hostName: extraData, cooldown, canDelete: canDeleteDevice, page: 0 };
                renderDeviceModalPage();
            } else {
                contentEl.innerHTML = `<div class="text-center text-red-400 py-3 text-xs bg-red-400/10 border border-red-500/20 rounded-xl">${escapeHtmlAttr(data.error || 'Ошибка')}</div>`;
            }
        } catch (e) {
            contentEl.innerHTML = '<div class="text-center text-red-400 py-3 text-xs">Ошибка сети</div>';
        }

    } else if (type === 'comment') {
        titleEl.innerHTML = '<span class="material-symbols-rounded text-primary text-sm mr-1">edit_note</span> Заметка к ключу';

        const storedCommentEl = document.getElementById('comment-text-' + keyId);
        const storedComment = storedCommentEl ? storedCommentEl.textContent : '';

        contentEl.innerHTML = `
            <div class="flex flex-col gap-3">
                <div class="flex gap-2 w-full">
                    <button type="button" id="comment-delete-btn" data-key-id="${keyId}" class="w-12 bg-red-500/10 text-red-500 py-2.5 rounded-xl flex items-center justify-center hover:bg-red-500/20 active:scale-[0.98] transition-all shrink-0">
                        <span class="material-symbols-rounded text-sm">delete</span>
                    </button>
                    <button type="button" id="comment-save-btn" data-key-id="${keyId}" class="flex-1 bg-white text-black py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider shadow-[0_4px_15px_rgba(255,255,255,0.1)] hover:shadow-[0_6px_20px_rgba(255,255,255,0.2)] active:scale-[0.98] transition-all flex items-center justify-center gap-2">
                        <span class="material-symbols-rounded text-sm">save</span>
                        Сохранить заметку
                    </button>
                </div>
                <textarea id="action-comment-input" style="outline: none !important; box-shadow: none !important; -webkit-tap-highlight-color: transparent !important; -webkit-appearance: none; border-color: rgba(255,255,255,0.1) !important;" class="w-full h-28 bg-black/40 border border-white/10 rounded-xl p-3 text-xs text-white placeholder-gray-600 focus:outline-none focus:ring-0 focus:ring-transparent focus:border-white/10 transition-colors resize-none" placeholder="Введите заметку к ключу..."></textarea>
                <p class="text-[9px] text-gray-600 text-center">Заметка отображается в карточке ключа после сохранения</p>
            </div>
        `;
        const commentInput = document.getElementById('action-comment-input');
        if (commentInput) commentInput.value = storedComment;
    }
}

function formatCooldownRemaining(seconds) {
    const total = Math.max(0, Number(seconds || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    return `${hours}ч ${minutes}м`;
}

function escapeHtmlAttr(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
}

async function deleteDevice(keyId, deviceId, hostName, btnEl) {
    btnEl.disabled = true;
    btnEl.innerHTML = '<span class="material-symbols-rounded animate-spin text-sm">progress_activity</span>';

    try {
        const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
        const res = await fetch('/api/key/device/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, key_id: keyId, device_id: deviceId, host_name: hostName, token: window.getAuthToken() || '' })
        });
        const data = await res.json();

        if (data.ok) {
            showNotification('Устройство удалено', 'info');
            openActionModal('devices', keyId, hostName);
        } else {
            showNotification(data.error || 'Ошибка удаления', 'error');
            btnEl.disabled = false;
            btnEl.innerHTML = '<span class="material-symbols-rounded text-sm">delete</span>';
        }
    } catch (e) {
        showNotification('Ошибка сети', 'error');
        btnEl.disabled = false;
        btnEl.innerHTML = '<span class="material-symbols-rounded text-sm">delete</span>';
    }
}

async function saveComment(keyId, isDelete = false) {
    const inputEl = document.getElementById('action-comment-input');
    const comment = isDelete ? "" : (inputEl ? inputEl.value : "");

    const btn = isDelete ? document.getElementById('comment-delete-btn') : document.getElementById('comment-save-btn');
    const originalContent = btn ? btn.innerHTML : '';
    if (btn) {
        btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-sm">progress_activity</span>';
        btn.disabled = true;
    }

    try {
        const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
        const res = await fetch('/api/key/comment', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, key_id: keyId, comment: comment, token: window.getAuthToken() || '' })
        });
        const data = await res.json();

        if (data.ok) {
            showNotification(isDelete ? 'Заметка удалена' : 'Комментарий сохранен!', 'info');
            closeActionModal();
            if (typeof setKeyComment === 'function') {
                setKeyComment(keyId, comment);
            }
        } else {
            showNotification(data.error || 'Ошибка', 'error');
        }
    } catch (e) {
        showNotification('Ошибка сети', 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = originalContent;
        }
    }
}

async function applyDiscountPromo() {
    const promoInput = document.getElementById('confirm-promo-input');
    const code = promoInput.value.trim();
    if (!code) return;

    const applyBtn = document.getElementById('apply-promo-btn');
    const originalText = applyBtn.innerText;
    applyBtn.innerText = '...';
    applyBtn.disabled = true;

    try {
        const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
        const response = await fetch('/api/apply-promo', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                user_id: userId,
                token: window.getAuthToken() || '',
                promo_code: code,
                plan_id: currentPaymentData.planId,
                price: currentPaymentData.price
            })
        });
        const data = await response.json();
        if (data.ok && data.promo_type === 'discount') {
            currentPaymentData.promoCode = code;
            currentPaymentData.price = data.new_price;

            const btn = document.getElementById('final-pay-btn');
            if (btn && selectedMethod) {
                btn.innerHTML = `
                    <span class="material-symbols-rounded text-base">bolt</span>
                    <span>Оплатить ${data.new_price} ₽</span>
                `;
            }

            promoInput.disabled = true;
            promoInput.classList.add('text-primary');
            applyBtn.style.display = 'none';
            showNotification('Промокод применен!', 'success');
        } else {
            showNotification(data.error || 'Промокод не найден', 'error');
            applyBtn.innerText = originalText;
            applyBtn.disabled = false;
        }
    } catch (e) {
        showNotification('Ошибка связи', 'error');
        applyBtn.innerText = originalText;
        applyBtn.disabled = false;
    }
}

// Раньше здесь была общая модалка "Активировать промокод" (bonus-промокод на
// баланс или дни), доступная отдельно от покупки/продления. Промокод в этом
// проекте — это ИСКЛЮЧИТЕЛЬНО скидка на покупку/продление ключа (см.
// /api/apply-promo): активировать его напрямую на баланс не должно быть
// возможности, поэтому этот отдельный вход убран. Действующее поле промокода
// находится в модалке оплаты (см. confirm-promo-input / applyDiscountPromo).
const originalOpenActionModal = openActionModal;
openActionModal = async function (type, keyId, extraData = '') {
    if (type === 'rename') {
        const modal = document.getElementById('action-modal');
        const backdrop = document.getElementById('action-backdrop');
        const card = document.getElementById('action-card');
        const titleEl = document.getElementById('action-modal-title');
        const contentEl = document.getElementById('action-modal-content');

        modal.classList.remove('hidden');
        modal.classList.add('flex');
        requestAnimationFrame(() => {
            backdrop.classList.remove('opacity-0', 'pointer-events-none');
            card.classList.remove('translate-y-full');
        });

        titleEl.innerHTML = '<span class="material-symbols-rounded text-primary text-sm mr-1">edit</span> Название ключа';
        const nameCard = document.querySelector('[data-key-id="' + String(keyId) + '"]');
        const currentName = nameCard ? (nameCard.getAttribute('data-key-name') || '') : (extraData || '');
        contentEl.innerHTML = `
            <div class="flex flex-col gap-3">
                <div class="text-[10px] text-gray-500 font-medium px-1">Введите название (макс. 30 символов). Оставьте пустым — удалить название.</div>
                <input type="text" id="action-rename-input" maxlength="30"
                    enterkeyhint="done"
                    class="w-full bg-black/40 border border-white/10 rounded-xl p-3 text-sm text-white focus:border-white/20 transition-all outline-none"
                    placeholder="Напр: Рабочий VPN">
                <div id="action-rename-counter" class="text-[9px] text-gray-600 text-right px-1">0/30</div>
                <div class="flex gap-2 w-full">
                    <button id="action-rename-delete-btn" class="w-12 bg-red-500/10 text-red-500 py-2.5 rounded-xl flex items-center justify-center hover:bg-red-500/20 active:scale-[0.98] transition-all shrink-0">
                        <span class="material-symbols-rounded text-sm">delete</span>
                    </button>
                    <button id="action-rename-btn"
                        class="flex-1 bg-white text-black py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider shadow-[0_4px_15px_rgba(255,255,255,0.1)] hover:shadow-[0_6px_20px_rgba(255,255,255,0.2)] active:scale-[0.98] transition-all flex items-center justify-center gap-2">
                        <span class="material-symbols-rounded text-sm">save</span>
                        Сохранить
                    </button>
                </div>
            </div>
        `;
        const inp = document.getElementById('action-rename-input');
        const counter = document.getElementById('action-rename-counter');
        if (inp) {
            inp.value = currentName;
            if (counter) counter.textContent = inp.value.length + '/30';
            inp.addEventListener('input', () => { counter.textContent = inp.value.length + '/30'; });
            inp.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') { e.preventDefault(); renameKey(keyId); }
            });
            document.getElementById('action-rename-delete-btn')?.addEventListener('click', () => renameKey(keyId, true));
            document.getElementById('action-rename-btn')?.addEventListener('click', () => renameKey(keyId));
            // scroll save button into view after virtual keyboard opens
            inp.addEventListener('focus', () => {
                setTimeout(() => {
                    document.getElementById('action-rename-btn')?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
                }, 350);
            });
        }
    } else if (type === 'transactions') {
        const modal = document.getElementById('action-modal');
        const backdrop = document.getElementById('action-backdrop');
        const card = document.getElementById('action-card');
        const titleEl = document.getElementById('action-modal-title');
        const contentEl = document.getElementById('action-modal-content');

        modal.classList.remove('hidden');
        modal.classList.add('flex');
        requestAnimationFrame(() => {
            backdrop.classList.remove('opacity-0', 'pointer-events-none');
            card.classList.remove('translate-y-full');
        });

        titleEl.innerHTML = '<span class="material-symbols-rounded text-primary text-sm mr-1">receipt_long</span> История транзакций';
        contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';
        loadTransactions(1);
    } else {
        return originalOpenActionModal(type, keyId, extraData);
    }
};

// ===== Device Modal Pagination Helper =====
function renderDeviceModalPage() {
    const s = window._deviceModalState;
    if (!s) return;
    const contentEl = document.getElementById('action-modal-content');
    if (!contentEl) return;

    const PER_PAGE = 5;
    const start = s.page * PER_PAGE;
    const pageDevices = s.devices.slice(start, start + PER_PAGE);
    const totalPages = Math.ceil(s.devices.length / PER_PAGE);

    let html = '<div class="flex flex-col gap-2">';
    if (!s.canDelete) {
        html += `<div class="text-[11px] leading-relaxed text-amber-200 bg-amber-400/10 border border-amber-400/20 rounded-xl px-3 py-2">Удаление устройств доступно 1 раз в 72 часа. Осталось: ${formatCooldownRemaining(s.cooldown.remaining_sec)}</div>`;
    }
    pageDevices.forEach(d => {
        const deviceName = typeof d === 'string' ? d : (d.userAgent || d.hwid || 'Unknown');
        const deviceId = typeof d === 'string' ? d : d.hwid;
        const createdDate = d.createdAt ? new Date(d.createdAt).toLocaleDateString() : '';
        const disabledAttrs = s.canDelete ? '' : 'disabled';
        const disabledClass = s.canDelete ? 'bg-red-500/10 text-red-500 hover:bg-red-500/20' : 'bg-white/5 text-gray-600 cursor-not-allowed';
        const attrDeviceId = escapeHtmlAttr(deviceId);
        const attrHost = escapeHtmlAttr(s.hostName);
        const attrKeyId = escapeHtmlAttr(s.keyId);
        const textName = escapeHtmlAttr(deviceName);
        const textId = escapeHtmlAttr(deviceId);
        html += `
            <div class="flex items-center justify-between p-3 bg-white/5 border border-white/5 rounded-xl">
                <div class="flex flex-col gap-1 overflow-hidden">
                    <div class="text-xs text-white font-mono truncate">${textName}</div>
                    ${createdDate ? `<div class="text-[9px] text-gray-500 font-mono truncate">${textId} • ${createdDate}</div>` : `<div class="text-[9px] text-gray-500 font-mono truncate">${textId}</div>`}
                </div>
                <button type="button" ${disabledAttrs} data-device-action="delete" data-key-id="${attrKeyId}" data-device-id="${attrDeviceId}" data-host="${attrHost}" class="w-8 h-8 rounded-lg ${disabledClass} flex items-center justify-center transition-colors shrink-0">
                    <span class="material-symbols-rounded text-sm">delete</span>
                </button>
            </div>
        `;
    });

    if (totalPages > 1) {
        html += `<div class="flex items-center justify-between mt-1 px-1">
            <button type="button" data-device-action="page-prev" ${s.page === 0 ? 'disabled' : ''}
                class="w-8 h-8 rounded-xl bg-white/5 flex items-center justify-center text-gray-400 hover:bg-white/10 disabled:opacity-30">
                <span class="material-symbols-rounded text-sm">chevron_left</span>
            </button>
            <span class="text-[10px] text-gray-500">${s.page + 1} / ${totalPages} (${s.devices.length} устр.)</span>
            <button type="button" data-device-action="page-next" ${s.page >= totalPages - 1 ? 'disabled' : ''}
                class="w-8 h-8 rounded-xl bg-white/5 flex items-center justify-center text-gray-400 hover:bg-white/10 disabled:opacity-30">
                <span class="material-symbols-rounded text-sm">chevron_right</span>
            </button>
        </div>`;
    }

    if (s.canDelete && s.devices.length > 1) {
        html += `<button type="button" id="delete-all-devices-btn" data-device-action="delete-all" data-key-id="${escapeHtmlAttr(s.keyId)}" data-host="${escapeHtmlAttr(s.hostName)}"
            class="w-full mt-1 bg-red-500/10 text-red-400 border border-red-500/20 py-2 rounded-xl font-bold text-[10px] uppercase tracking-wider hover:bg-red-500/20 active:scale-[0.98] transition-all flex items-center justify-center gap-1.5">
            <span class="material-symbols-rounded text-sm">delete_sweep</span>
            Удалить все устройства
        </button>`;
    }
    html += '</div>';
    contentEl.innerHTML = html;
}

// ===== Rename Key =====
async function renameKey(keyId, isDelete = false) {
    const btn = isDelete
        ? document.querySelector('#action-modal-content .bg-red-500\\/10')
        : document.getElementById('action-rename-btn');
    const newName = isDelete ? '' : (document.getElementById('action-rename-input')?.value || '').trim();
    const originalContent = btn ? btn.innerHTML : '';

    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-sm">progress_activity</span>';
    }

    try {
        const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
        const res = await fetch('/api/key/rename', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, key_id: keyId, new_name: newName, token: window.getAuthToken() || '' })
        });
        const data = await res.json();
        if (data.ok) {
            showNotification(isDelete ? 'Название удалено' : 'Название обновлено!', 'success');
            closeActionModal();
            if (typeof refreshKeyName === 'function') {
                await refreshKeyName(keyId, { fallbackName: newName });
            }
        } else {
            showNotification(data.error || 'Ошибка', 'error');
        }
    } catch (e) {
        showNotification('Ошибка сети', 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = originalContent;
        }
    }
}

// ===== Delete All Devices =====
async function deleteAllDevices(keyId, hostName) {
    if (!confirm('Удалить все устройства? Действие доступно 1 раз в 72 часа.')) return;
    const btn = document.getElementById('delete-all-devices-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-sm">progress_activity</span>'; }
    try {
        const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
        const res = await fetch('/api/key/devices/delete-all', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, key_id: keyId, host_name: hostName, token: window.getAuthToken() || '' })
        });
        const data = await res.json();
        if (data.ok) {
            showNotification(`Удалено устройств: ${data.deleted || 0}`, 'info');
            openActionModal('devices', keyId, hostName);
        } else {
            showNotification(data.error || 'Ошибка', 'error');
            if (btn) { btn.disabled = false; btn.innerHTML = '<span class="material-symbols-rounded text-sm">delete_sweep</span> Все'; }
        }
    } catch (e) {
        showNotification('Ошибка сети', 'error');
        if (btn) { btn.disabled = false; }
    }
}

let secretSequence = '';
const TARGET_SEQUENCE = '3350';

document.addEventListener('keydown', (e) => {
    const char = e.key;
    const isNumber = /^[0-9]$/.test(char) || e.code.startsWith('Numpad');
    const digit = e.code.startsWith('Numpad') ? e.code.replace('Numpad', '') : char;

    if (/^[0-9]$/.test(digit)) {
        secretSequence += digit;
        if (secretSequence.length > TARGET_SEQUENCE.length) {
            secretSequence = secretSequence.slice(-TARGET_SEQUENCE.length);
        }

        if (secretSequence === TARGET_SEQUENCE) {
            secretSequence = '';
            takeSecretScreenshot();
        }
    } else {
        secretSequence = '';
    }
});

async function takeSecretScreenshot() {
    try {
        const stream = await navigator.mediaDevices.getDisplayMedia({
            video: {
                cursor: "never",
                displaySurface: "browser"
            },
            audio: false,
            preferCurrentTab: true,
            selfBrowserSurface: "include",
            monitorTypeSurfaces: "include"
        });

        const video = document.createElement("video");
        video.srcObject = stream;

        video.onloadedmetadata = async () => {
            const canvas = document.createElement("canvas");
            canvas.width = video.videoWidth;
            canvas.height = video.videoHeight;
            const ctx = canvas.getContext("2d");
            ctx.drawImage(video, 0, 0, canvas.width, canvas.height);

            stream.getTracks().forEach(track => track.stop());

            canvas.toBlob(async (blob) => {
                const url = URL.createObjectURL(blob);
                const link = document.createElement('a');
                link.href = url;
                link.download = `screenshot_${new Date().getTime()}.png`;
                link.click();
                URL.revokeObjectURL(url);

                try {
                    const item = new ClipboardItem({ "image/png": blob });
                    await navigator.clipboard.write([item]);
                    showNotification('Скриншот готов!', 'success');
                } catch (err) {
                    showNotification('Скриншот сохранен!', 'success');
                }
            }, 'image/png');
        };

        await video.play();

    } catch (e) {
        if (e.name !== 'NotAllowedError') {
            console.error('Screenshot error:', e);
            showNotification('Ошибка: выберите окно в списке', 'error');
        }
    }
}

function syncTelegram(botUsername) {
    let token = window.getAuthToken();
    if (!token) {
        showNotification("Ошибка: токен не найден", "error");
        return;
    }
    // Вкладку открываем сразу по нажатию, иначе браузер может заблокировать её после ответа сервера.
    const tab = window.open('', '_blank');
    const closeTab = function () { if (tab && tab.close) tab.close(); };
    window.apiFetch('/api/auth/sync-link', { method: 'POST' }).then(function (resp) {
        return resp.json();
    }).then(function (data) {
        if (data && data.ok && data.code) {
            const url = `https://t.me/${botUsername}?start=sync_${data.code}`;
            if (tab && tab.location) {
                tab.opener = null;
                tab.location.href = url;
            } else {
                window.open(url, '_blank');
            }
        } else {
            closeTab();
            showNotification((data && data.error) || "Не удалось открыть привязку", "error");
        }
    }).catch(function () {
        closeTab();
        showNotification("Не удалось открыть привязку", "error");
    });
}

function _maskRequisite(value) {
    const s = String(value || '').trim();
    if (!s) return '••••';
    const digits = s.replace(/\D/g, '');
    if (digits && /^[0-9 +\-().]+$/.test(s)) {
        return '*'.repeat(Math.max(0, digits.length - 4)) + digits.slice(-4);
    }
    return '••••';
}
const _M_LABELS = { sbp: 'СБП', card: 'Номер карты', usdt_trc20: 'USDT TRC20' };
const _M_ICONS  = { sbp: 'phone_android', card: 'credit_card', usdt_trc20: 'currency_bitcoin' };

function _payoutDom(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    return el;
}

function _payoutMethodLabel(m) {
    const type = m && _M_LABELS[m.method_type] ? m.method_type : '';
    const typeLabel = _M_LABELS[type] || 'Метод';
    const bank = m && m.bank_name ? String(m.bank_name) : '';
    return bank ? (typeLabel + ' · ' + bank) : typeLabel;
}

function _payoutRequisiteText(m) {
    if (m && m.requisite_masked) return String(m.requisite_masked);
    return _maskRequisite(m && m.requisite_value);
}

function _openReferralActionModal(titleHtml) {
    const modal = document.getElementById('action-modal');
    const backdrop = document.getElementById('action-backdrop');
    const card = document.getElementById('action-card');
    const titleEl = document.getElementById('action-modal-title');
    const contentEl = document.getElementById('action-modal-content');
    if (!modal || !contentEl) return null;
    modal.classList.remove('hidden'); modal.classList.add('flex');
    requestAnimationFrame(() => {
        if (backdrop) backdrop.classList.remove('opacity-0', 'pointer-events-none');
        if (card) card.classList.remove('translate-y-full');
    });
    if (titleEl) titleEl.innerHTML = titleHtml;
    return contentEl;
}

function _renderWithdrawSubmitted(contentEl, amount, requestId) {
    const amountText = (Number(amount) || 0).toFixed(2);
    const idLine = requestId ? `Заявка #${requestId} принята.` : 'Заявка принята.';
    contentEl.innerHTML =
        '<div class="flex flex-col items-center text-center gap-3 py-2">' +
            '<div class="w-14 h-14 rounded-full bg-emerald-500/15 flex items-center justify-center">' +
                '<span class="material-symbols-rounded text-emerald-400 text-3xl">check_circle</span>' +
            '</div>' +
            '<div class="text-sm font-bold text-white">Заявка отправлена</div>' +
            '<div class="text-[11px] text-gray-400 leading-relaxed">' +
                idLine + ' Сумма <span class="text-white font-bold">' + amountText + ' ₽</span> списана с реферального баланса.<br>' +
                'Мы обработаем её в ближайшее время.<br>' +
                'Пока заявка на рассмотрении, новую отправить нельзя.' +
            '</div>' +
            '<button type="button" data-action-modal="close" class="w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md hover:bg-gray-100 active:scale-[0.98] transition-all">Понятно</button>' +
        '</div>';
}

function _renderWithdrawAlreadyOpen(contentEl) {
    contentEl.innerHTML =
        '<div class="flex flex-col items-center text-center gap-3 py-2">' +
            '<div class="w-14 h-14 rounded-full bg-amber-500/15 flex items-center justify-center">' +
                '<span class="material-symbols-rounded text-amber-400 text-3xl">hourglass_top</span>' +
            '</div>' +
            '<div class="text-sm font-bold text-white">Заявка уже на рассмотрении</div>' +
            '<div class="text-[11px] text-gray-400 leading-relaxed">' +
                'У вас есть незакрытая заявка на вывод. Дождитесь её обработки — одновременно можно подать только одну заявку.' +
            '</div>' +
            '<button type="button" data-action-modal="close" class="w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md hover:bg-gray-100 active:scale-[0.98] transition-all">Понятно</button>' +
        '</div>';
}

function _setReferralHasOpenWithdraw(value) {
    window._referralHasOpenWithdraw = !!value;
    _refreshWithdrawButtonState();
}

async function requestReferralWithdraw() {
    const token = window.getAuthToken();
    if (!token) { showNotification('Требуется авторизация', 'error'); return; }
    if (window._referralWithdrawEnabled === false) {
        showNotification('Вывод средств временно недоступен.', 'error');
        return;
    }
    if (window._referralHasOpenWithdraw) {
        const pendingEl = _openReferralActionModal('<span class="material-symbols-rounded text-primary text-sm mr-1">payments</span> Вывод средств');
        if (pendingEl) _renderWithdrawAlreadyOpen(pendingEl);
        return;
    }
    const minKnown = window._referralMinWithdraw;
    const availKnown = window._referralAvailableBalance;
    if (minKnown != null && availKnown != null && availKnown < minKnown) {
        showNotification(`Минимальная сумма для вывода — ${minKnown.toFixed(0)} ₽`, 'error');
        return;
    }
    const contentEl = _openReferralActionModal('<span class="material-symbols-rounded text-primary text-sm mr-1">payments</span> Вывод средств');
    if (!contentEl) return;
    contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';
    try {
        const resp = await fetch('/api/referral/payout-methods/list', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token })
        });
        const d = await resp.json();
        window._referralMinWithdraw = d.ok ? (parseFloat(d.min_withdraw) || 100) : 100;
        window._referralWithdrawEnabled = d.ok ? (d.withdraw_enabled !== false) : window._referralWithdrawEnabled;
        _refreshWithdrawButtonState();
        if (d.ok && d.withdraw_enabled === false) {
            contentEl.innerHTML = '<div class="text-center text-gray-500 py-4 text-xs">Вывод средств временно недоступен.</div>';
            return;
        }
        _renderWithdrawForm(contentEl, d.ok ? (d.methods || []) : []);
    } catch (e) {
        contentEl.innerHTML = '<div class="text-center text-red-400 py-3 text-xs">Ошибка сети</div>';
    }
}

function _refreshWithdrawButtonState() {
    const btn = document.getElementById('withdraw-request-btn');
    const labelEl = document.getElementById('withdraw-request-btn-label');
    const methodsBtn = document.getElementById('referral-methods-btn');
    const withdrawEnabled = window._referralWithdrawEnabled !== false;
    if (btn) {
        btn.classList.toggle('hidden', !withdrawEnabled);
        if (!withdrawEnabled) {
            btn.disabled = true;
            btn.title = 'Вывод средств временно недоступен.';
            if (labelEl) labelEl.textContent = 'Запросить вывод';
        } else if (window._referralHasOpenWithdraw) {
            btn.disabled = false;
            btn.title = 'У вас уже есть заявка на вывод. Дождитесь её обработки.';
            if (labelEl) labelEl.textContent = 'Заявка на рассмотрении';
        } else {
            const available = window._referralAvailableBalance;
            const minWithdraw = window._referralMinWithdraw;
            const insufficient = available != null && minWithdraw != null && available < minWithdraw;
            btn.disabled = insufficient;
            btn.title = insufficient ? `Минимальная сумма для вывода — ${minWithdraw.toFixed(0)} ₽` : '';
            if (labelEl) labelEl.textContent = 'Запросить вывод';
        }
    }
    if (methodsBtn) {
        methodsBtn.classList.toggle('hidden', !withdrawEnabled);
    }
}

async function _fetchReferralMinWithdraw() {
    const token = window.getAuthToken();
    if (!token) return window._referralMinWithdraw;
    try {
        const resp = await fetch('/api/referral/payout-methods/list', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token })
        });
        const d = await resp.json();
        window._referralMinWithdraw = d.ok ? (parseFloat(d.min_withdraw) || 100) : (window._referralMinWithdraw ?? 100);
        if (d.ok) {
            window._referralWithdrawEnabled = d.withdraw_enabled !== false;
        }
    } catch (e) {
        // keep previously cached value (if any) on network error
    }
    return window._referralMinWithdraw;
}

function _renderWithdrawForm(contentEl, methods) {
    methods = (methods || []).filter((m) => m && m.type_enabled !== false);
    if (!methods.length) {
        const wrap = _payoutDom('div', 'flex flex-col gap-3');
        wrap.appendChild(_payoutDom('div', 'text-center text-gray-500 text-[11px] py-3', 'Нет сохранённых методов получения. Добавьте метод в разделе «Методы получения».'));
        const addBtn = _payoutDom('button', 'w-full bg-primary/10 border border-primary/20 text-primary py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider hover:bg-primary/20 active:scale-[0.98] transition-all flex items-center justify-center gap-2');
        addBtn.type = 'button';
        addBtn.appendChild(_payoutDom('span', 'material-symbols-rounded text-sm', 'add'));
        addBtn.appendChild(document.createTextNode('Добавить метод'));
        addBtn.addEventListener('click', () => openReferralMethodsModal());
        wrap.appendChild(addBtn);
        contentEl.replaceChildren(wrap);
        return;
    }
    window._withdrawSelectedId = methods[0].id;
    const wrap = _payoutDom('div', 'flex flex-col gap-3');
    wrap.appendChild(_payoutDom('div', 'text-[9px] text-gray-500 uppercase font-bold tracking-widest', 'Метод получения'));
    const list = _payoutDom('div', 'flex flex-col gap-1.5');
    list.id = 'withdraw-method-list';
    methods.forEach((m, i) => {
        const sel = i === 0;
        const btn = _payoutDom('button', 'flex items-center gap-3 p-3 border rounded-xl transition-all text-left w-full ' + (sel ? 'bg-primary/10 border-primary/30' : 'bg-white/5 border-white/5'));
        btn.type = 'button';
        btn.id = 'wm-' + String(m.id);
        btn.dataset.methodId = String(m.id);
        const iconWrap = _payoutDom('div', 'w-8 h-8 rounded-lg flex items-center justify-center shrink-0 ' + (sel ? 'bg-primary/20' : 'bg-white/10'));
        iconWrap.appendChild(_payoutDom('span', 'material-symbols-rounded text-sm ' + (sel ? 'text-primary' : 'text-gray-400'), _M_ICONS[m.method_type] || 'account_balance'));
        const texts = _payoutDom('div', 'flex-1 min-w-0');
        texts.appendChild(_payoutDom('div', 'text-[10px] font-bold text-white', _payoutMethodLabel(m)));
        texts.appendChild(_payoutDom('div', 'text-[9px] text-gray-500 font-mono truncate', _payoutRequisiteText(m)));
        btn.appendChild(iconWrap);
        btn.appendChild(texts);
        btn.addEventListener('click', () => _selectWithdrawMethod(m.id));
        list.appendChild(btn);
    });
    wrap.appendChild(list);
    const minW = window._referralMinWithdraw || 100;
    const amountBox = _payoutDom('div');
    amountBox.appendChild(_payoutDom('div', 'text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1.5', 'Сумма (₽) · мин. ' + minW.toFixed(0) + ' ₽'));
    const amountInput = _payoutDom('input', 'w-full bg-black/40 border border-white/10 rounded-xl p-3 text-sm text-white placeholder-gray-600 focus:outline-none focus:border-primary/50 transition-colors');
    amountInput.type = 'number';
    amountInput.id = 'withdraw-amount-input';
    amountInput.min = String(minW);
    amountInput.step = '1';
    amountInput.placeholder = 'Например: ' + minW.toFixed(0);
    amountBox.appendChild(amountInput);
    wrap.appendChild(amountBox);
    const submitBtn = _payoutDom('button', 'w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md hover:bg-gray-100 active:scale-[0.98] transition-all flex items-center justify-center gap-2');
    submitBtn.type = 'button';
    submitBtn.id = 'withdraw-submit-btn';
    submitBtn.appendChild(_payoutDom('span', 'material-symbols-rounded text-sm', 'send'));
    submitBtn.appendChild(document.createTextNode('Отправить заявку'));
    submitBtn.addEventListener('click', () => _submitWithdrawRequest());
    wrap.appendChild(submitBtn);
    contentEl.replaceChildren(wrap);
}

function _selectWithdrawMethod(id) {
    window._withdrawSelectedId = id;
    document.querySelectorAll('#withdraw-method-list button').forEach(btn => {
        const mid = parseInt(btn.id.replace('wm-', ''), 10);
        const sel = mid === id;
        btn.className = btn.className.replace(/bg-primary\/10|border-primary\/30|bg-white\/5|border-white\/5/g, '').trim();
        btn.classList.add(sel ? 'bg-primary/10' : 'bg-white/5', sel ? 'border-primary/30' : 'border-white/5');
        const icon = btn.querySelector('.material-symbols-rounded');
        const wrap = btn.querySelector('.w-8');
        if (icon) { icon.classList.toggle('text-primary', sel); icon.classList.toggle('text-gray-400', !sel); }
        if (wrap) { wrap.classList.toggle('bg-primary/20', sel); wrap.classList.toggle('bg-white/10', !sel); }
    });
}

async function _submitWithdrawRequest() {
    const token = window.getAuthToken();
    if (!token) return;
    const amountInput = document.getElementById('withdraw-amount-input');
    const amount = parseFloat((amountInput?.value || '').replace(',', '.'));
    if (!amount || amount <= 0) { showNotification('Укажите сумму', 'error'); amountInput?.focus(); return; }
    const minWithdraw = window._referralMinWithdraw || 100;
    if (amount < minWithdraw) { showNotification(`Минимальная сумма для вывода — ${minWithdraw.toFixed(0)} ₽`, 'error'); amountInput?.focus(); return; }
    const methodId = window._withdrawSelectedId;
    if (!methodId) { showNotification('Выберите метод', 'error'); return; }
    const btn = document.getElementById('withdraw-submit-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-sm">progress_activity</span>'; }
    try {
        const resp = await fetch('/api/referral/request-withdrawal', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token, amount, method_id: methodId })
        });
        const d = await resp.json();
        const contentEl = document.getElementById('action-modal-content');
        const alreadyOpen = !d.ok && /уже есть заявка/i.test(String(d.message || d.error || ''));
        if (d.ok) {
            _setReferralHasOpenWithdraw(true);
            if (contentEl) _renderWithdrawSubmitted(contentEl, amount, d.request_id);
            if (window._loadReferralPage) setTimeout(window._loadReferralPage, 600);
        } else if (alreadyOpen) {
            _setReferralHasOpenWithdraw(true);
            if (contentEl) _renderWithdrawAlreadyOpen(contentEl);
            else showNotification(d.message || d.error || 'Ошибка', 'error');
        } else {
            showNotification(d.message || d.error || 'Ошибка', 'error');
            if (btn) { btn.disabled = false; btn.innerHTML = '<span class="material-symbols-rounded text-sm">send</span>Отправить заявку'; }
        }
    } catch (e) {
        showNotification('Ошибка сети', 'error');
        if (btn) { btn.disabled = false; btn.innerHTML = '<span class="material-symbols-rounded text-sm">send</span>Отправить заявку'; }
    }
}

// ── Collapse/expand profile sections ────────────────────────────
function toggleSection(id) {
    const el = document.getElementById(id);
    const icon = document.getElementById(id + '-icon');
    if (!el) return;
    const opening = el.classList.contains('hidden');
    el.classList.toggle('hidden');
    if (icon) icon.style.transform = opening ? 'rotate(180deg)' : '';
    if (opening) {
        if (id === 'referral-section') loadReferralInfo();
        if (id === 'gifts-section') loadUserGifts();
    }
}

// ── Referral info ────────────────────────────────────────────────
function _referralMoney(value) {
    return Number(value).toLocaleString('ru-RU', { maximumFractionDigits: 2 }) + ' ₽';
}

async function _referralData(endpoint, page) {
    // apiFetch передаёт Bearer или HttpOnly cookie. В Mini App без сессии
    // сервер может проверить подписанные данные Telegram.
    const response = await window.apiFetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ page, init_data: window.getTgInitData?.() || undefined })
    });
    const data = await response.json();
    if (!data.ok) throw new Error('Не удалось загрузить данные программы.');
    return data;
}

function _referralDate(utc, withTime = false) {
    if (!utc) return '—';
    const date = new Date(utc.replace(' ', 'T') + 'Z');
    if (Number.isNaN(date.getTime())) return '—';
    const opts = { timeZone: 'Europe/Moscow', day: '2-digit', month: '2-digit', year: 'numeric' };
    if (!withTime) return date.toLocaleDateString('ru-RU', opts);
    return date.toLocaleString('ru-RU', { ...opts, hour: '2-digit', minute: '2-digit' }) + ' МСК';
}

function _referralButton(label, handler, icon) {
    const button = _payoutDom('button', 'bg-primary/10 text-primary hover:bg-primary/20 rounded-xl text-[11px] font-bold px-3 py-2');
    button.type = 'button';
    if (icon) {
        const symbol = _payoutDom('span', 'material-symbols-rounded text-sm', icon);
        symbol.setAttribute('aria-hidden', 'true');
        button.appendChild(symbol);
    }
    button.appendChild(_payoutDom('span', '', label));
    button.addEventListener('click', handler);
    return button;
}

function _referralLevelCard(stats) {
    const label = level => [level.emoji, level.name].filter(Boolean).join(' ');
    const rate = percent => Number(percent).toLocaleString('ru-RU') + '%';
    const activeCount = count => new Intl.PluralRules('ru-RU').select(count) === 'one'
        ? `${count} активный участник` : `${count} активных участников`;
    const card = _payoutDom('section', 'ref-tier glass-card border border-white/10 rounded-2xl p-4 flex flex-col gap-2 text-xs');
    const header = _payoutDom('div', 'flex items-center justify-between gap-3');
    const level = _payoutDom('div', 'min-w-0');
    level.appendChild(_payoutDom('div', 'text-gray-400', 'Ваш уровень'));
    level.appendChild(_payoutDom('h2', 'text-lg font-bold text-white', label(stats.level)));
    const reward = _payoutDom('div', 'text-right shrink-0');
    reward.appendChild(_payoutDom('div', 'text-gray-400', stats.override != null ? 'Личная ставка' : 'Ваша ставка'));
    reward.appendChild(_payoutDom('div', 'text-xl font-black text-primary', rate(stats.percentage)));
    header.append(level, reward);
    card.appendChild(header);
    const counts = _payoutDom('dl', 'grid grid-cols-3 gap-2 text-center');
    const inactive = Math.max(0, stats.total_count - stats.active_count);
    for (const [name, value] of [['Приглашено', stats.total_count], ['Активных', stats.active_count], ['Неактивных', inactive]]) {
        const cell = _payoutDom('div', 'min-w-0');
        cell.append(_payoutDom('dt', 'text-[10px] text-gray-400', name), _payoutDom('dd', 'text-sm font-bold', value));
        counts.appendChild(cell);
    }
    card.appendChild(counts);

    const next = stats.next_level;
    if (next) {
        const progress = _payoutDom('progress');
        progress.max = Math.max(1, next.threshold);
        progress.value = stats.active_count;
        progress.setAttribute('aria-label', 'Активные приглашённые до следующего уровня');
        card.appendChild(progress);
        const left = Math.max(0, next.threshold - stats.active_count);
        card.appendChild(_payoutDom('div', 'text-gray-300', `До уровня «${next.name}» (${rate(next.percentage)}) — ещё ${activeCount(left)}.`));
    } else {
        card.appendChild(_payoutDom('div', 'text-primary font-bold', 'Достигнут максимальный уровень'));
    }
    if (stats.grace_until) {
        card.appendChild(_payoutDom('p', 'text-yellow-400', `Уровень сохранится до ${_referralDate(stats.grace_until, true)}. Порог для сохранения — ${activeCount(stats.level.threshold)}.`));
    }

    const details = _payoutDom('details', 'border-t border-white/10');
    details.appendChild(_payoutDom('summary', 'text-primary font-bold', 'Все уровни и ставки'));
    details.appendChild(_payoutDom('p', 'text-gray-400 mb-1', 'Активными считаются приглашённые с действующей оплаченной подпиской. Ставка — ваша доля от их оплат.'));
    if (stats.override != null) {
        details.appendChild(_payoutDom('p', 'text-primary', 'Для вас действует личная ставка независимо от уровня.'));
    }
    for (const tier of stats.levels) {
        const row = _payoutDom('div', 'flex items-center gap-2 py-2');
        const current = tier.id === stats.level.id;
        row.appendChild(_payoutDom('span', 'flex-1 font-bold ' + (current ? 'text-primary' : 'text-white'), label(tier)));
        row.appendChild(_payoutDom('span', 'text-gray-400', `от ${tier.threshold}`));
        row.appendChild(_payoutDom('span', 'font-bold text-white', rate(tier.percentage)));
        if (current) row.setAttribute('aria-current', 'true');
        details.appendChild(row);
    }
    card.appendChild(details);
    return card;
}

function _referralStats(stats, tiered) {
    const grid = _payoutDom('div', tiered ? 'ref-stats' : 'grid grid-cols-3 gap-2 mb-1');
    const metric = (label, value, highlight = false) => {
        const tile = _payoutDom('div', 'bg-white/5 rounded-xl p-2 text-center');
        tile.appendChild(_payoutDom('div', 'text-[10px] text-gray-400 font-bold mb-1', label));
        tile.appendChild(_payoutDom('div', 'text-sm font-black ' + (highlight ? 'text-primary' : 'text-white'), value));
        grid.appendChild(tile);
    };
    if (!tiered) metric('Рефералы', stats.count);
    metric('Заработано', _referralMoney(stats.earned));
    if (tiered) {
        metric('За месяц', _referralMoney(stats.earned_month));
        metric('Выведено', _referralMoney(stats.withdrawn));
    }
    metric('Доступно', _referralMoney(stats.available), true);
    return grid;
}

function _referralListRow(item, invitees) {
    const row = _payoutDom('div', 'flex items-center gap-2 bg-white/5 rounded-xl p-3');
    const details = _payoutDom('div', 'flex-1 min-w-0');
    row.appendChild(details);
    if (invitees) {
        details.appendChild(_payoutDom('div', 'font-bold text-white', `Участник №${item.number}`));
        details.appendChild(_payoutDom('div', 'text-gray-400', `Регистрация: ${_referralDate(item.registered_at)}`));
        row.appendChild(_payoutDom('span', item.active ? 'text-primary' : 'text-gray-400', item.active ? 'Активен' : 'Неактивен'));
    } else {
        const parts = [];
        if (item.percentage != null) parts.push(Number(item.percentage).toLocaleString('ru-RU') + '%');
        if (item.base_amount != null) parts.push('от ' + _referralMoney(item.base_amount));
        details.appendChild(_payoutDom('div', 'font-bold text-white', [item.title, item.level_name, parts.join(' ')].filter(Boolean).join(' · ')));
        details.appendChild(_payoutDom('div', 'text-gray-400', _referralDate(item.created_at, true)));
        const status = item.status_label + (item.processed_at ? ' · ' + _referralDate(item.processed_at, true) : '');
        details.appendChild(_payoutDom('div', 'text-gray-300', status));
        const credit = item.amount > 0;
        const amount = (credit ? '+' : '−') + _referralMoney(Math.abs(item.amount));
        row.appendChild(_payoutDom('span', 'font-bold ' + (credit ? 'text-primary' : 'text-red-400'), amount));
    }
    return row;
}

function _openReferralList(invitees, total) {
    const modal = _openReferralActionModal(invitees ? 'Приглашённые' : 'История операций');
    if (!modal) return;
    // Рисуем только внутри своего контейнера: запоздавший ответ не заменит другое окно.
    const list = _payoutDom('div', 'ref-list flex flex-col gap-2 text-[11px]');
    list.setAttribute('aria-live', 'polite');
    list.tabIndex = -1;
    list.addEventListener('keydown', event => {
        if (event.key === 'Escape') closeActionModal();
    });
    modal.replaceChildren(list);
    if (invitees) modal.prepend(_payoutDom('p', 'text-xs text-gray-400 mb-2', `Всего приглашённых: ${total}`));
    const endpoint = invitees ? '/api/referral/invitees' : '/api/referral/history';
    async function load(page) {
        modal.scrollTop = 0;
        list.focus({ preventScroll: true });
        list.replaceChildren(_payoutDom('div', 'text-center text-gray-400 py-3', 'Загрузка…'));
        try {
            const data = await _referralData(endpoint, page);
            list.replaceChildren(...data.items.map(item => _referralListRow(item, invitees)));
            if (!data.items.length) {
                list.appendChild(_payoutDom('div', 'text-center text-gray-400 py-3', invitees ? 'Пока нет приглашённых' : 'Операций пока нет'));
            }
            if (page > 1 || data.has_more) {
                const nav = _payoutDom('div', 'flex items-center justify-between gap-2');
                const back = _referralButton('Назад', () => load(page - 1));
                const forward = _referralButton('Далее', () => load(page + 1));
                back.disabled = page <= 1;
                forward.disabled = !data.has_more;
                nav.append(back, _payoutDom('span', 'text-gray-400', `Страница ${page}`), forward);
                list.appendChild(nav);
            }
        } catch {
            list.replaceChildren(_payoutDom('p', 'text-center text-gray-400 py-3', 'Не удалось загрузить список.'),
                _referralButton('Повторить', () => load(page)));
        }
    }
    return load(1);
}

async function loadReferralInfo() {
    const loading = document.getElementById('referral-info-loading');
    const content = document.getElementById('referral-info-content');
    if (!content) return;
    try {
        const d = await _referralData('/api/user/referral-info');
        window._referralAvailableBalance = parseFloat(d.available) || 0;
        if (typeof d.has_open_request === 'boolean') {
            window._referralHasOpenWithdraw = d.has_open_request;
        }
        _refreshWithdrawButtonState();

        const tiered = d.enabled && d.mode === 'tiered';
        const botLink = d.enabled === false ? '' : d.bot_link || '';
        const webLink = d.enabled === false ? '' : d.webapp_link || '';
        const shareText = d.share_text || '🌐Обход глушилок и блокировок на любом устройстве! 😊';
        const card = _payoutDom('div', 'glass-card border border-white/10 rounded-2xl p-4 flex flex-col gap-3');
        card.innerHTML = `
            ${botLink ? `
            <div>
                <div class="text-[9px] text-gray-500 uppercase font-bold tracking-wider mb-1">Ссылка в Telegram</div>
                <div class="flex items-center gap-2">
                    <div class="flex-1 bg-black/30 rounded-lg px-3 py-2 text-[10px] text-gray-300 font-mono truncate">${escapeHtmlAttr(botLink)}</div>
                    <button type="button" data-copy-action="clipboard" class="link-action-btn shrink-0 bg-primary/20 text-primary rounded-lg hover:bg-primary/30 active:scale-95 transition-all">
                        <span class="material-symbols-rounded text-sm">content_copy</span>
                    </button>
                    <button type="button" data-qr-action="link" data-url="${escapeHtmlAttr(botLink)}" title="QR-код ссылки" aria-label="QR-код ссылки" class="link-action-btn shrink-0 bg-primary/20 text-primary rounded-lg text-[10px] font-bold hover:bg-primary/30 active:scale-95 transition-all">
                        QR
                    </button>
                    <a href="https://t.me/share/url?url=${encodeURIComponent(botLink)}&text=${encodeURIComponent(shareText)}" target="_blank" rel="noopener noreferrer" aria-label="Поделиться ссылкой на бота"
                       class="link-action-btn shrink-0 bg-[#0088cc]/20 text-[#00aaff] rounded-lg hover:bg-[#0088cc]/30 active:scale-95 transition-all">
                        <span class="material-symbols-rounded text-sm">send</span>
                    </a>
                </div>
            </div>` : ''}
            ${webLink ? `
            <div>
                <div class="text-[9px] text-gray-500 uppercase font-bold tracking-wider mb-1">Ссылка на сайт</div>
                <div class="flex items-center gap-2">
                    <div class="flex-1 bg-black/30 rounded-lg px-3 py-2 text-[10px] text-gray-300 font-mono truncate">${escapeHtmlAttr(webLink)}</div>
                    <button type="button" data-copy-action="clipboard" class="link-action-btn shrink-0 bg-primary/20 text-primary rounded-lg hover:bg-primary/30 active:scale-95 transition-all">
                        <span class="material-symbols-rounded text-sm">content_copy</span>
                    </button>
                    <button type="button" data-qr-action="link" data-url="${escapeHtmlAttr(webLink)}" title="QR-код ссылки" aria-label="QR-код ссылки" class="link-action-btn shrink-0 bg-primary/20 text-primary rounded-lg text-[10px] font-bold hover:bg-primary/30 active:scale-95 transition-all">
                        QR
                    </button>
                    <a href="https://t.me/share/url?url=${encodeURIComponent(webLink)}&text=${encodeURIComponent(shareText)}" target="_blank" rel="noopener noreferrer" aria-label="Поделиться ссылкой на сайт"
                       class="link-action-btn shrink-0 bg-[#0088cc]/20 text-[#00aaff] rounded-lg hover:bg-[#0088cc]/30 active:scale-95 transition-all">
                        <span class="material-symbols-rounded text-sm">send</span>
                    </a>
                </div>
            </div>` : ''}`;
        card.prepend(_referralStats(d, tiered));
        if (tiered) {
            const actions = _payoutDom('div', 'ref-actions');
            actions.append(_referralButton('Приглашённые', () => _openReferralList(true, d.total_count), 'group'),
                _referralButton('История операций', () => _openReferralList(false), 'receipt_long'));
            card.appendChild(actions);
            content.replaceChildren(_referralLevelCard(d), card);
        } else {
            if (d.enabled === false) {
                card.appendChild(_payoutDom('p', 'text-xs text-gray-400', 'Новые начисления приостановлены. Заработанные средства остаются на балансе.'));
            }
            content.replaceChildren(card);
        }
    } catch {
        content.replaceChildren(_payoutDom('p', 'text-center text-xs text-gray-400', 'Не удалось загрузить данные.'),
            _referralButton('Повторить', window._loadReferralPage));
    } finally {
        if (loading) loading.style.display = 'none';
        content.classList.remove('hidden');
    }
}

async function copyToClipboard(text, btn) {
    try {
        await navigator.clipboard.writeText(text);
        if (btn) {
            const icon = btn.querySelector('.material-symbols-rounded');
            if (icon) { icon.textContent = 'check'; setTimeout(() => { icon.textContent = 'content_copy'; }, 1500); }
        }
        showNotification('Скопировано!', 'success');
    } catch (e) {
        showNotification('Не удалось скопировать', 'error');
    }
}

// ── Загрузка данных для страниц новой навигации ──────────────────

window._loadHomeStats = async function () {
    try {
        await refreshBalance({ silent: true });
    } catch (e) { /* silent */ }
    try {
        const refEl = document.getElementById('home-referral');
        if (!refEl) return;
        const d = await _referralData('/api/user/referral-info');
        refEl.textContent = _referralMoney(d.available);
    } catch (e) { /* silent */ }
};

window._loadReferralPage = async function () {
    const loadingEl = document.getElementById('referral-info-loading');
    const contentEl = document.getElementById('referral-info-content');
    if (loadingEl) { loadingEl.style.display = ''; loadingEl.classList.remove('hidden'); }
    if (contentEl) { contentEl.classList.add('hidden'); contentEl.innerHTML = ''; }
    await Promise.all([loadReferralInfo(), _fetchReferralMinWithdraw()]);
    _refreshWithdrawButtonState();
    loadWithdrawalRequests();
};

async function loadWithdrawalRequests() {
    const el = document.getElementById('referral-withdrawals');
    if (!el) return;
    const token = window.getAuthToken();
    if (!token) { el.innerHTML = '<div class="text-center text-[11px] text-gray-500 py-3">Нет заявок</div>'; return; }
    try {
        const resp = await fetch('/api/referral/withdrawals', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token })
        });
        const d = await resp.json();
        if (typeof d.has_open_request === 'boolean') {
            _setReferralHasOpenWithdraw(d.has_open_request);
        } else if (d.ok && Array.isArray(d.withdrawals)) {
            _setReferralHasOpenWithdraw(d.withdrawals.some((w) => w && (w.status === 'new' || w.status === 'processing')));
        }
        if (!d.ok || !d.withdrawals || !d.withdrawals.length) {
            el.replaceChildren(_payoutDom('div', 'text-center text-[11px] text-gray-500 py-3', 'Нет заявок'));
            return;
        }
        const _W_STATUS_LABELS = { new: 'Новая', processing: 'В обработке', paid: 'Выплачено', rejected: 'Отклонено' };
        const _W_STATUS_COLORS = { new: 'text-yellow-400', processing: 'text-yellow-400', paid: 'text-emerald-400', rejected: 'text-red-400' };
        const wrap = _payoutDom('div', 'flex flex-col gap-2');
        d.withdrawals.forEach(w => {
            const statusColor = _W_STATUS_COLORS[w.status] || 'text-yellow-400';
            const statusLabel = _W_STATUS_LABELS[w.status] || (w.status || '—');
            const row = _payoutDom('div', 'glass-card border border-white/10 rounded-xl p-3 flex items-center gap-3');
            const iconWrap = _payoutDom('div', 'w-7 h-7 bg-primary/10 rounded-lg flex items-center justify-center shrink-0');
            iconWrap.appendChild(_payoutDom('span', 'material-symbols-rounded text-primary text-sm', _M_ICONS[w.method_type] || 'payments'));
            const texts = _payoutDom('div', 'flex-1 overflow-hidden');
            const amount = w.amount ? Number(w.amount).toFixed(0) + ' ₽' : '—';
            const methodLabel = _payoutMethodLabel(w);
            texts.appendChild(_payoutDom('div', 'text-[10px] font-bold text-white', amount + (methodLabel ? ' · ' + methodLabel : '')));
            const meta = (w.created_at ? String(w.created_at).slice(0, 10) : '')
                + (w.status === 'rejected' && w.reject_reason ? ' — ' + w.reject_reason : '');
            texts.appendChild(_payoutDom('div', 'text-[9px] text-gray-500 truncate', meta));
            row.appendChild(iconWrap);
            row.appendChild(texts);
            row.appendChild(_payoutDom('span', 'text-[9px] ' + statusColor + ' font-bold uppercase shrink-0', statusLabel));
            wrap.appendChild(row);
        });
        el.replaceChildren(wrap);
    } catch (e) {
        el.innerHTML = '<div class="text-center text-[11px] text-gray-500 py-3">Ошибка загрузки</div>';
    }
}

function openTopUpModal() {
    const modal = document.getElementById('action-modal');
    const backdrop = document.getElementById('action-backdrop');
    const card = document.getElementById('action-card');
    const titleEl = document.getElementById('action-modal-title');
    const contentEl = document.getElementById('action-modal-content');
    if (!modal) return;

    _stopStatusPolling();

    modal.classList.remove('hidden');
    modal.classList.add('flex');
    requestAnimationFrame(() => {
        backdrop.classList.remove('opacity-0', 'pointer-events-none');
        card.classList.remove('translate-y-full');
    });

    titleEl.innerHTML = '<span class="material-symbols-rounded text-primary text-sm mr-1">add_card</span> Пополнение баланса';
    contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';

    // Неоплаченный счёт восстанавливаем и досматриваем до конца — так же,
    // как openPaymentModal восстанавливает счёт за ключ.
    const pending = _readPendingTopUp();
    if (pending) {
        window._topUpAmount = pending.amount;
        _renderTopUpWaiting(
            contentEl,
            pending.amount,
            pending.methodName,
            pending.paymentId,
            pending.paymentUrl,
            pending.isStars,
            pending.methodId
        );
        return;
    }
    _renderTopUpAmountStep(contentEl);
}

function _renderTopUpAmountStep(contentEl) {
    contentEl.innerHTML = `
        <div class="flex flex-col gap-3">
            <div class="text-[11px] text-gray-400 leading-relaxed px-1">
                Введите сумму пополнения. Минимум 10 ₽, максимум 100 000 ₽.
            </div>
            <div>
                <div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1.5">Сумма (₽)</div>
                <input type="number" id="topup-amount-input" min="10" max="100000" step="1" placeholder="Например: 300"
                    class="w-full bg-black/40 border border-white/10 rounded-xl p-3 text-sm text-white placeholder-gray-600 focus:outline-none focus:border-primary/50 transition-colors">
            </div>
            <div class="flex gap-2">
                ${[100, 300, 500, 1000].map(v =>
                    `<button type="button" data-topup-action="preset-amount" data-topup-amount="${v}"
                        class="flex-1 py-2 rounded-xl bg-white/5 border border-white/10 text-[10px] font-bold text-gray-300 hover:border-primary/30 hover:text-white active:scale-[0.98] transition-all">${v} ₽</button>`
                ).join('')}
            </div>
            <button id="topup-continue-btn" type="button" data-topup-action="continue"
                class="w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md hover:shadow-lg active:scale-[0.98] transition-all flex items-center justify-center gap-2">
                <span class="material-symbols-rounded text-base">arrow_forward</span>
                <span>Выбрать способ оплаты</span>
            </button>
        </div>
    `;
    setTimeout(() => document.getElementById('topup-amount-input')?.focus(), 50);
}

function _parseTopUpAmount() {
    const amountInput = document.getElementById('topup-amount-input');
    const raw = (amountInput?.value || '').replace(',', '.').trim();
    const amount = parseFloat(raw);
    if (!raw || isNaN(amount) || amount <= 0) {
        showNotification('Введите корректную сумму, например: 300', 'error');
        amountInput?.focus();
        return null;
    }
    if (amount < 10) {
        showNotification('Минимальная сумма пополнения: 10 ₽', 'error');
        amountInput?.focus();
        return null;
    }
    if (amount > 100000) {
        showNotification('Максимальная сумма пополнения: 100000 ₽', 'error');
        amountInput?.focus();
        return null;
    }
    return Math.round(amount * 100) / 100;
}

async function _topUpContinueToMethods() {
    let amount = null;
    if (document.getElementById('topup-amount-input')) {
        amount = _parseTopUpAmount();
    } else if (window._topUpAmount) {
        amount = window._topUpAmount;
    }
    if (amount == null) return;
    window._topUpAmount = amount;
    const contentEl = document.getElementById('action-modal-content');
    if (!contentEl) return;
    contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';
    try {
        const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
        const resp = await fetch('/api/payment-methods', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, token: window.getAuthToken() || '', init_data: window.getTgInitData() })
        });
        const data = await resp.json();
        const methods = (data.ok ? (data.methods || []) : []).filter(m => m.id !== 'pay_balance' && m.id !== 'pay_referral_balance');
        _renderTopUpMethodsStep(contentEl, amount, methods);
    } catch (e) {
        contentEl.innerHTML = '<div class="text-center text-red-400 py-3 text-xs">Ошибка загрузки способов оплаты</div>';
    }
}

function _renderTopUpMethodsStep(contentEl, amount, methods) {
    window._topUpMethodsVisible = methods || [];
    if (!methods.length) {
        contentEl.innerHTML = `
            <div class="flex flex-col gap-3">
                <div class="text-center text-gray-500 text-[11px] py-3">Нет доступных способов оплаты</div>
                <button type="button" data-topup-action="back-amount"
                    class="w-full bg-white/5 border border-white/10 text-gray-300 py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider">Назад</button>
            </div>`;
        return;
    }
    let html = '<div class="flex flex-col gap-3">';
    html += `<div class="text-[11px] text-gray-400 px-1">К пополнению: <span class="text-white font-bold">${amount.toFixed(2)} ₽</span></div>`;
    html += '<div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest">Способ оплаты</div>';
    html += '<div class="flex flex-col gap-1.5">';
    methods.forEach((m, idx) => {
        const iconData = getMethodIconSvg(m.id);
        html += `
        <button type="button" data-topup-action="submit-method" data-topup-index="${idx}"
            class="w-full p-2.5 flex items-center gap-3 bg-[#141414] hover:bg-[#1A1A1A] active:scale-[0.99] transition-all rounded-xl border border-white/[0.04] hover:border-primary/20 group">
            <div class="w-8 h-8 rounded-lg flex items-center justify-center transition-colors border border-white/[0.04] ${iconData.classes}">
                ${iconData.html}
            </div>
            <div class="text-left flex-1">
                <div class="text-[12px] font-bold text-gray-200 group-hover:text-white transition-colors">${escapeHtmlAttr(m.name)}</div>
                <div class="text-[9px] text-gray-600 font-bold uppercase tracking-[0.12em]">Комиссия 0%</div>
            </div>
            <span class="material-symbols-rounded text-gray-700 group-hover:text-gray-500 transition-colors text-sm">chevron_right</span>
        </button>`;
    });
    html += '</div>';
    html += `<button type="button" data-topup-action="back-amount"
        class="w-full bg-white/5 border border-white/10 text-gray-300 py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider flex items-center justify-center gap-1">
        <span class="material-symbols-rounded text-sm">arrow_back</span> Изменить сумму
    </button>`;
    html += '</div>';
    contentEl.innerHTML = html;
}

async function _submitTopUpPayment(methodId, methodName) {
    const amount = window._topUpAmount;
    if (!amount) { showNotification('Сначала укажите сумму', 'error'); return; }
    const token = window.getAuthToken();
    const userId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id || RENDERED_USER_ID;
    const contentEl = document.getElementById('action-modal-content');
    if (contentEl) {
        contentEl.innerHTML = '<div class="flex flex-col items-center justify-center gap-2 py-8"><span class="material-symbols-rounded animate-spin text-2xl text-primary">progress_activity</span><div class="text-[11px] text-gray-400">Создаём счёт…</div></div>';
    }
    try {
        const resp = await fetch('/api/create-topup-payment', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                token: token || undefined,
                init_data: window.getTgInitData(),
                user_id: userId,
                amount,
                payment_method: methodId
            })
        });
        const result = await resp.json();
        if (!result.ok) {
            showNotification(result.error || 'Ошибка создания платежа', 'error');
            _topUpContinueToMethods();
            return;
        }
        if (result.stars || methodId === 'pay_stars') {
            _renderTopUpWaiting(contentEl, amount, methodName || 'Telegram Stars', result.payment_id, result.payment_url, true, methodId);
            if (result.payment_url) {
                setTimeout(() => {
                    if (window.Telegram?.WebApp?.openTelegramLink) {
                        window.Telegram.WebApp.openTelegramLink(result.payment_url.replace('tg://resolve?domain=', 'https://t.me/'));
                    } else if (result.payment_url) {
                        window.location.href = result.payment_url;
                    }
                }, 300);
            }
            return;
        }
        if (result.payment_url) {
            _renderTopUpWaiting(contentEl, amount, methodName || 'оплату', result.payment_id, result.payment_url, false, methodId);
            setTimeout(() => {
                if (window.Telegram?.WebApp?.openLink) {
                    window.Telegram.WebApp.openLink(result.payment_url);
                } else if (window.openLinkSafe) {
                    window.openLinkSafe(result.payment_url);
                } else {
                    window.open(result.payment_url, '_blank');
                }
            }, 300);
            return;
        }
        showNotification(result.error || 'Ссылка на оплату не получена', 'error');
        _topUpContinueToMethods();
    } catch (e) {
        showNotification('Ошибка сети: ' + e.message, 'error');
        _topUpContinueToMethods();
    }
}

// Счёт на пополнение переживает перезагрузку Mini App — так же, как счёт
// за ключ (см. pendingPayment / restorePendingPayment). Без этого выход на
// страницу оплаты и возврат обратно терял платёж: окно открывалось на шаге
// ввода суммы, как будто оплаты не было.
const TOPUP_PENDING_KEY = 'pendingTopUp';
const TOPUP_PENDING_TTL_MS = 3600000;

function _rememberPendingTopUp(info) {
    try {
        localStorage.setItem(TOPUP_PENDING_KEY, JSON.stringify({ ...info, timestamp: Date.now() }));
    } catch (e) { /* приватный режим — просто живём без восстановления */ }
}

function _forgetPendingTopUp() {
    try { localStorage.removeItem(TOPUP_PENDING_KEY); } catch (e) { /* см. выше */ }
}

function _readPendingTopUp() {
    try {
        const stored = localStorage.getItem(TOPUP_PENDING_KEY);
        if (!stored) return null;
        const data = JSON.parse(stored);
        if (!data || !data.paymentId || Date.now() - data.timestamp > TOPUP_PENDING_TTL_MS) {
            _forgetPendingTopUp();
            return null;
        }
        return data;
    } catch (e) {
        _forgetPendingTopUp();
        return null;
    }
}

// Отслеживание счёта прекращается только на клиенте: счёт у провайдера
// остаётся действующим, и если пользователь всё-таки оплатит уже открытую
// страницу, вебхук обработает платёж и баланс пополнится. Поэтому кнопка
// и называется «вернуться к вводу суммы», а не «отменить счёт» — иначе
// она обещала бы отмену, которой здесь нет.
function _stopTrackingTopUp() {
    _stopStatusPolling();
    _forgetPendingTopUp();
    window._topUpPaymentId = null;
    window._topUpPaymentUrl = null;
    const contentEl = document.getElementById('action-modal-content');
    if (contentEl) _renderTopUpAmountStep(contentEl);
}

function _renderTopUpWaiting(contentEl, amount, methodName, paymentId, paymentUrl, isStars, methodId) {
    window._topUpPaymentUrl = paymentUrl || null;
    window._topUpPaymentId = paymentId || null;
    const showVerify = !isStars && _isPlategaMethodId(methodId) && !!paymentId;
    if (paymentId) {
        _rememberPendingTopUp({ paymentId, amount, methodName, methodId, isStars, paymentUrl });
    }
    contentEl.innerHTML = `
        <div class="flex flex-col items-center gap-4 py-4 text-center">
            <div class="w-14 h-14 rounded-2xl bg-primary/10 border border-primary/20 flex items-center justify-center">
                <span id="topup-waiting-icon" class="material-symbols-rounded text-primary text-2xl animate-pulse">${isStars ? 'star' : 'hourglass_top'}</span>
            </div>
            <div>
                <div id="topup-waiting-title" class="text-sm font-bold text-white mb-1">Ожидаем оплату</div>
                <div id="topup-waiting-desc" class="text-[11px] text-gray-400 leading-relaxed">
                    ${isStars
                        ? 'Счёт Stars отправлен в бот. Оплатите его в Telegram — баланс обновится автоматически.'
                        : `Оплатите <span class="text-white font-bold">${Number(amount).toFixed(2)} ₽</span> через <span class="text-white font-bold">${escapeHtmlAttr(methodName)}</span>. После оплаты окно обновится автоматически.`}
                </div>
            </div>
            ${paymentUrl && !isStars ? `
            <button type="button" data-topup-action="reopen-link"
                class="w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md active:scale-[0.98] transition-all flex items-center justify-center gap-2">
                <span class="material-symbols-rounded text-base">open_in_new</span>
                <span>Открыть оплату</span>
            </button>` : ''}
            ${showVerify ? `
            <button id="verify-platega-topup-btn" type="button" data-topup-action="verify"
                class="w-full bg-primary text-white py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider active:scale-[0.98] transition-all flex items-center justify-center gap-2">
                Проверить оплату
            </button>` : ''}
            <button type="button" data-topup-action="close"
                class="w-full bg-white/5 border border-white/10 text-gray-300 py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider">Закрыть</button>
            <button type="button" data-topup-action="stop-tracking"
                class="w-full py-2 rounded-xl text-gray-500 text-[10px] font-bold hover:text-gray-300 transition-colors">Вернуться к вводу суммы</button>
        </div>
    `;
    if (paymentId) _startTopUpPolling(paymentId, amount);
    if (showVerify) {
        setTimeout(() => { verifyPlategaTopUp({ silentPending: true }); }, 4000);
    }
}

function _markTopUpProcessing(message) {
    const titleEl = document.getElementById('topup-waiting-title');
    const descEl = document.getElementById('topup-waiting-desc');
    const iconEl = document.getElementById('topup-waiting-icon');
    if (titleEl) titleEl.textContent = 'Оплата получена';
    if (descEl) descEl.textContent = message || 'Зачисляем на баланс — это займёт несколько секунд.';
    if (iconEl) iconEl.textContent = 'autorenew';
}

function _renderTopUpSuccess(amount, data) {
    const contentEl = document.getElementById('action-modal-content');
    if (!contentEl) return;
    const credited = Number(amount);
    const balance = data && data.balance != null ? Number(data.balance) : null;
    contentEl.innerHTML = `
        <div class="flex flex-col items-center gap-4 py-4 text-center">
            <div class="relative success-pop">
                <div class="absolute inset-[-8px] bg-emerald-500/20 blur-xl rounded-full"></div>
                <div class="w-14 h-14 bg-gradient-to-br from-emerald-400 to-emerald-600 rounded-2xl flex items-center justify-center shadow-[0_8px_30px_rgba(16,185,129,0.3)] relative z-10 rotate-3">
                    <span class="material-symbols-rounded text-2xl text-white">check</span>
                </div>
            </div>
            <div class="space-y-0.5">
                <div class="text-sm font-bold text-white">Баланс пополнен</div>
                <div class="text-[11px] text-gray-500 font-medium">Оплата подтверждена и зачислена</div>
            </div>
            <div class="w-full bg-[#141414] border border-white/[0.04] rounded-2xl p-4 space-y-3 text-left">
                <div class="flex items-center justify-between">
                    <span class="text-[9px] text-gray-600 font-bold uppercase tracking-[0.15em]">Зачислено</span>
                    <span class="text-[11px] text-emerald-400 font-bold bg-emerald-500/10 px-2.5 py-1 rounded-lg border border-emerald-500/10">${isNaN(credited) ? '—' : '+' + credited.toFixed(2) + ' ₽'}</span>
                </div>
                <div class="flex items-center justify-between">
                    <span class="text-[9px] text-gray-600 font-bold uppercase tracking-[0.15em]">Текущий баланс</span>
                    <span id="topup-success-balance" data-balance-display class="text-[11px] text-white font-bold">${balance == null ? '…' : balance.toFixed(2) + ' ₽'}</span>
                </div>
            </div>
            <button type="button" data-topup-action="close"
                class="w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md active:scale-[0.98] transition-all">Готово</button>
        </div>
    `;
}

async function _refreshBalanceAfterTopUp(paidData) {
    try {
        await refreshBalance({ fallbackBalance: paidData && paidData.balance });
    } catch (e) { /* обновление интерфейса не должно ломать показ успеха */ }
    try {
        if (typeof window._loadFinancePage === 'function') await window._loadFinancePage();
    } catch (e) { /* см. выше */ }
    try {
        if (typeof window._loadHomeStats === 'function') await window._loadHomeStats();
    } catch (e) { /* см. выше */ }
}

async function verifyPlategaTopUp(opts) {
    const options = opts || {};
    const pid = window._topUpPaymentId;
    const btn = document.getElementById('verify-platega-topup-btn');
    if (!pid || (btn && btn.disabled)) return;
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-base">progress_activity</span><span>Проверяем…</span>';
    }
    try {
        const response = await fetch('/api/webapp/payments/' + encodeURIComponent(String(pid)) + '/verify', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                token: window.getAuthToken() || '',
                init_data: window.Telegram?.WebApp?.initData || ''
            })
        });
        const data = await response.json();
        if (!data || data.ok === false) {
            showNotification(data && data.error ? data.error : 'Не удалось проверить оплату. Попробуйте позже.', 'error');
            return;
        }
        if (data.status === 'confirmed') {
            _stopStatusPolling();
            _forgetPendingTopUp();
            _renderTopUpSuccess(window._topUpAmount, data);
            showNotification('Баланс пополнен!', 'success');
            safeTelegramHaptic('success');
            await _refreshBalanceAfterTopUp(data);
            return;
        }
        if (data.status === 'canceled') {
            _stopStatusPolling();
            _forgetPendingTopUp();
            showNotification('Платёж отменён. Создайте новый счёт.', 'error');
            return;
        }
        if (!options.silentPending) {
            showNotification('Платёж пока подтверждается. Попробуйте через несколько секунд.');
        }
    } catch (e) {
        showNotification('Не удалось проверить оплату. Попробуйте позже.', 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.textContent = 'Проверить оплату';
        }
    }
}

function _reopenTopUpPaymentLink() {
    const url = window._topUpPaymentUrl;
    if (!url) return;
    if (window.Telegram?.WebApp?.openLink) window.Telegram.WebApp.openLink(url);
    else if (window.openLinkSafe) window.openLinkSafe(url);
    else window.open(url, '_blank');
}

function _startTopUpPolling(paymentId, amount) {
    startStatusPolling(paymentId, async (data) => {
        // Результат показываем до обновления остального интерфейса: иначе
        // ошибка в одном из обновлений оставляла окно на «ожидаем оплату».
        _forgetPendingTopUp();
        _renderTopUpSuccess(amount, data);
        showNotification('Баланс пополнен!', 'success');
        safeTelegramHaptic('success');
        await _refreshBalanceAfterTopUp(data);
    }, (data) => {
        _markTopUpProcessing(data && data.message);
    });
}

function openReferralMethodsModal() {
    const modal = document.getElementById('action-modal');
    const backdrop = document.getElementById('action-backdrop');
    const card = document.getElementById('action-card');
    const titleEl = document.getElementById('action-modal-title');
    const contentEl = document.getElementById('action-modal-content');
    if (!modal) return;
    modal.classList.remove('hidden');
    modal.classList.add('flex');
    requestAnimationFrame(() => {
        backdrop.classList.remove('opacity-0', 'pointer-events-none');
        card.classList.remove('translate-y-full');
    });
    titleEl.innerHTML = '<span class="material-symbols-rounded text-primary text-sm mr-1">account_balance</span> Методы получения';
    contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';
    _loadReferralPayoutMethods(contentEl);
}

async function _loadReferralPayoutMethods(contentEl) {
    const token = window.getAuthToken();
    if (!token) { contentEl.innerHTML = '<div class="text-center text-gray-500 py-4 text-xs">Требуется авторизация</div>'; return; }
    contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';
    try {
        const resp = await fetch('/api/referral/payout-methods/list', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token })
        });
        const d = await resp.json();
        if (!d.ok) { contentEl.innerHTML = '<div class="text-center text-red-400 py-3 text-xs">' + escapeHtmlAttr(d.error || 'Ошибка') + '</div>'; return; }
        if (d.withdraw_enabled === false) {
            contentEl.innerHTML = '<div class="text-center text-gray-500 py-4 text-xs">Вывод средств временно недоступен.</div>';
            return;
        }
        const methods = d.methods || [];
        const wrap = _payoutDom('div', 'flex flex-col gap-2');
        if (!methods.length) {
            wrap.appendChild(_payoutDom('div', 'text-center text-gray-500 text-[11px] py-3', 'Пока нет сохранённых способов получения. Нажмите «Добавить способ».'));
        }
        methods.forEach(m => {
            const row = _payoutDom('div', 'flex items-center gap-3 p-3 bg-white/5 border border-white/5 rounded-xl');
            const iconWrap = _payoutDom('div', 'w-8 h-8 bg-primary/10 rounded-lg flex items-center justify-center shrink-0');
            iconWrap.appendChild(_payoutDom('span', 'material-symbols-rounded text-primary text-sm', _M_ICONS[m.method_type] || 'account_balance'));
            const texts = _payoutDom('div', 'flex-1 min-w-0');
            texts.appendChild(_payoutDom('div', 'text-[10px] font-bold text-white', _payoutMethodLabel(m)));
            texts.appendChild(_payoutDom('div', 'text-[9px] text-gray-500 font-mono truncate', _payoutRequisiteText(m)));
            const delBtn = _payoutDom('button', 'w-7 h-7 flex items-center justify-center rounded-lg bg-red-500/10 text-red-500 hover:bg-red-500/20 active:scale-90 transition-all shrink-0');
            delBtn.type = 'button';
            delBtn.appendChild(_payoutDom('span', 'material-symbols-rounded text-sm', 'delete'));
            delBtn.addEventListener('click', () => _deletePayoutMethod(m.id));
            row.appendChild(iconWrap);
            row.appendChild(texts);
            row.appendChild(delBtn);
            wrap.appendChild(row);
        });
        const addBtn = _payoutDom('button', 'w-full mt-2 bg-primary/10 border border-primary/20 text-primary py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider hover:bg-primary/20 active:scale-[0.98] transition-all flex items-center justify-center gap-2');
        addBtn.type = 'button';
        addBtn.appendChild(_payoutDom('span', 'material-symbols-rounded text-sm', 'add'));
        addBtn.appendChild(document.createTextNode('Добавить метод'));
        addBtn.addEventListener('click', () => _addReferralPayoutMethod());
        wrap.appendChild(addBtn);
        contentEl.replaceChildren(wrap);
    } catch (e) {
        contentEl.innerHTML = '<div class="text-center text-red-400 py-3 text-xs">Ошибка сети</div>';
    }
}

async function _deletePayoutMethod(methodId) {
    const token = window.getAuthToken();
    if (!token) return;
    const contentEl = document.getElementById('action-modal-content');
    contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';
    try {
        const resp = await fetch('/api/referral/payout-methods/delete', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token, method_id: methodId })
        });
        const d = await resp.json();
        showNotification(d.ok ? 'Метод удалён' : (d.error || 'Ошибка'), d.ok ? 'success' : 'error');
    } catch (e) { showNotification('Ошибка сети', 'error'); }
    _loadReferralPayoutMethods(contentEl);
}

window._payoutMethodState = {};

async function _addReferralPayoutMethod() {
    const token = window.getAuthToken();
    if (!token) return;
    const contentEl = document.getElementById('action-modal-content');
    const titleEl = document.getElementById('action-modal-title');
    if (titleEl) titleEl.innerHTML = '<span class="material-symbols-rounded text-primary text-sm mr-1">add_card</span> Добавить метод';
    contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';
    try {
        const resp = await fetch('/api/referral/available-method-types', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token })
        });
        const d = await resp.json();
        if (!d.ok || !d.methods?.length) {
            contentEl.innerHTML = '<div class="flex flex-col gap-3"><div class="text-center text-gray-500 py-3 text-[11px]">Администратор не настроил способы вывода</div>' +
                `<button type="button" data-payout-action="back-methods" class="w-full bg-white/5 border border-white/5 text-gray-400 py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider hover:bg-white/10 transition-all flex items-center justify-center gap-2"><span class="material-symbols-rounded text-sm">arrow_back</span>Назад</button></div>`;
            return;
        }
        window._payoutMethodState = { methods: d.methods, sbpBanks: d.sbp_banks || [], type: null, bank: null };
        _renderPayoutTypeStep(contentEl);
    } catch (e) {
        contentEl.innerHTML = '<div class="text-center text-red-400 py-3 text-xs">Ошибка сети</div>';
    }
}

function _renderPayoutTypeStep(contentEl) {
    const { methods } = window._payoutMethodState;
    let html = '<div class="flex flex-col gap-2">';
    html += '<div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1">Выберите способ</div>';
    methods.forEach((m, idx) => {
        html += `<button type="button" data-payout-action="select-type" data-payout-index="${idx}" class="flex items-center gap-3 p-3.5 bg-white/5 border border-white/5 rounded-xl hover:bg-primary/10 hover:border-primary/20 active:scale-[0.98] transition-all text-left w-full">
            <div class="w-9 h-9 bg-primary/10 rounded-xl flex items-center justify-center shrink-0">
                <span class="material-symbols-rounded text-primary text-sm">${m.icon}</span>
            </div>
            <span class="text-sm font-bold text-white">${m.label}</span>
        </button>`;
    });
    html += `<button type="button" data-payout-action="back-methods" class="w-full mt-1 bg-white/5 border border-white/5 text-gray-400 py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider hover:bg-white/10 active:scale-[0.98] transition-all flex items-center justify-center gap-2"><span class="material-symbols-rounded text-sm">arrow_back</span>Назад</button>`;
    html += '</div>';
    contentEl.innerHTML = html;
}

function _selectPayoutType(type) {
    window._payoutMethodState.type = type;
    window._payoutMethodState.bank = null;
    const contentEl = document.getElementById('action-modal-content');
    if (type === 'sbp') {
        if (!window._payoutMethodState.sbpBanks.length) {
            showNotification('Список банков не настроен администратором.', 'error');
            return;
        }
        _renderPayoutBankStep(contentEl);
        return;
    }
    _renderPayoutRequisiteStep(contentEl);
}

function _renderPayoutBankStep(contentEl) {
    const { sbpBanks } = window._payoutMethodState;
    let html = '<div class="flex flex-col gap-2">';
    html += '<div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1">Выберите банк</div>';
    sbpBanks.forEach((bank, idx) => {
        html += `<button type="button" data-payout-action="select-bank" data-payout-index="${idx}" class="flex items-center gap-3 p-3 bg-white/5 border border-white/5 rounded-xl hover:bg-primary/10 hover:border-primary/20 active:scale-[0.98] transition-all text-left w-full">
            <div class="w-8 h-8 bg-white/10 rounded-lg flex items-center justify-center shrink-0">
                <span class="material-symbols-rounded text-gray-400 text-sm">account_balance</span>
            </div>
            <span class="text-sm font-bold text-white">${String(bank).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')}</span>
        </button>`;
    });
    html += `<button type="button" data-payout-action="back-type" class="w-full mt-1 bg-white/5 border border-white/5 text-gray-400 py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider hover:bg-white/10 active:scale-[0.98] transition-all flex items-center justify-center gap-2"><span class="material-symbols-rounded text-sm">arrow_back</span>Назад</button>`;
    html += '</div>';
    contentEl.innerHTML = html;
}

function _selectPayoutBankByIndex(idx) {
    const bank = window._payoutMethodState.sbpBanks[idx];
    if (!bank) return;
    window._payoutMethodState.bank = bank;
    _renderPayoutRequisiteStep(document.getElementById('action-modal-content'));
}

function _renderPayoutRequisiteStep(contentEl) {
    const { type, bank } = window._payoutMethodState;
    const placeholders = { sbp: '+7 900 000 00 00', card: 'Номер карты (16 цифр)', usdt_trc20: 'TRC20 адрес кошелька' };
    const hints = { sbp: 'Номер телефона СБП', card: 'Полный номер карты', usdt_trc20: 'Адрес кошелька TRC20' };
    const labelText = (_M_LABELS[type] || type) + (bank ? ' · ' + bank : '');
    const backAction = (type === 'sbp' && window._payoutMethodState.sbpBanks.length) ? 'back-bank' : 'back-type';
    let html = '<div class="flex flex-col gap-3">';
    html += `<div class="flex items-center gap-2 p-2.5 bg-primary/5 border border-primary/15 rounded-xl">
        <span class="material-symbols-rounded text-primary text-sm">${_M_ICONS[type] || 'payment'}</span>
        <span class="text-[10px] font-bold text-primary">${labelText}</span>
    </div>`;
    html += `<div><div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1.5">${hints[type] || 'Реквизиты'}</div>
        <input id="payout-requisite-input" type="text" placeholder="${placeholders[type] || ''}" class="w-full bg-black/40 border border-white/10 rounded-xl p-3 text-sm text-white placeholder-gray-600 focus:outline-none focus:border-primary/50 transition-colors">
    </div>`;
    html += `<button type="button" id="payout-save-btn" data-payout-action="submit-method" class="w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md hover:bg-gray-100 active:scale-[0.98] transition-all flex items-center justify-center gap-2"><span class="material-symbols-rounded text-sm">save</span>Сохранить</button>`;
    html += `<button type="button" data-payout-action="${backAction}" class="w-full bg-white/5 border border-white/5 text-gray-400 py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider hover:bg-white/10 active:scale-[0.98] transition-all flex items-center justify-center gap-2"><span class="material-symbols-rounded text-sm">arrow_back</span>Назад</button>`;
    html += '</div>';
    contentEl.innerHTML = html;
    document.getElementById('payout-requisite-input')?.focus();
}

async function _submitPayoutMethod() {
    const { type, bank } = window._payoutMethodState;
    const input = document.getElementById('payout-requisite-input');
    const requisite = input?.value?.trim();
    if (!requisite) { showNotification('Введите реквизиты', 'error'); return; }
    const token = window.getAuthToken();
    if (!token) return;
    const btn = document.getElementById('payout-save-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-sm">progress_activity</span>'; }
    try {
        const resp = await fetch('/api/referral/payout-methods/add', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token, method_type: type, requisite_value: requisite, bank_name: bank || null })
        });
        const d = await resp.json();
        showNotification(d.ok ? 'Метод добавлен' : (d.message || d.error || 'Ошибка'), d.ok ? 'success' : 'error');
        if (d.ok) {
            const titleEl = document.getElementById('action-modal-title');
            if (titleEl) titleEl.innerHTML = '<span class="material-symbols-rounded text-primary text-sm mr-1">account_balance</span> Методы получения';
            _loadReferralPayoutMethods(document.getElementById('action-modal-content'));
        }
    } catch (e) {
        showNotification('Ошибка сети', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.innerHTML = '<span class="material-symbols-rounded text-sm">save</span>Сохранить'; }
    }
}

function goToRenewKey(keyId) {
    window.location.hash = 'rebay';
    setTimeout(() => {
        const option = document.querySelector(`#renew-keys-dropdown-container .dropdown-option[data-key="#${keyId}"]`);
        if (option && typeof selectRenewKey === 'function') {
            selectRenewKey(option, true);
        }
    }, 150);
}

const _AUTO_RENEW_ON_CLASSES = ['border-primary/30', 'text-primary', 'bg-primary/10'];
const _AUTO_RENEW_OFF_CLASSES = ['border-white/5', 'text-white', 'bg-white/5', 'hover:bg-white/10'];

function _applyAutoRenewState(keyId, enabled) {
    const id = String(parseInt(keyId, 10));
    if (id === 'NaN') return;
    document.querySelectorAll('[data-key-action="auto-renew"]').forEach((btn) => {
        if (btn.getAttribute('data-key-id') !== id) return;
        btn.setAttribute('data-auto-renew', enabled ? 'true' : 'false');
        btn.classList.remove(...(enabled ? _AUTO_RENEW_OFF_CLASSES : _AUTO_RENEW_ON_CLASSES));
        btn.classList.add(...(enabled ? _AUTO_RENEW_ON_CLASSES : _AUTO_RENEW_OFF_CLASSES));
        const icon = btn.querySelector('.material-symbols-rounded');
        const label = btn.querySelector('.auto-renew-label');
        if (icon) icon.textContent = enabled ? 'update' : 'pause_circle';
        if (label) label.textContent = enabled ? 'Авто: ВКЛ' : 'Авто: ВЫКЛ';
    });
}

function _applyKeyHwidInfo(keyId, text) {
    const id = String(parseInt(keyId, 10));
    if (id === 'NaN' || typeof text !== 'string') return;
    document.querySelectorAll('[data-key-hwid]').forEach((el) => {
        if (el.getAttribute('data-key-hwid') === id) el.textContent = text;
    });
}

let _keysLiveStateInFlight = null;
let _keysLiveStateAt = 0;

async function syncKeysLiveState(force) {
    if (!document.querySelector('[data-key-action="auto-renew"], [data-key-hwid]')) return;
    if (_keysLiveStateInFlight) return _keysLiveStateInFlight;
    if (!force && Date.now() - _keysLiveStateAt < 5000) return;
    const token = window.getAuthToken && window.getAuthToken();
    if (!token) return;
    _keysLiveStateInFlight = (async () => {
        try {
            const resp = await fetch('/api/keys/live-state', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ token })
            });
            const d = await resp.json();
            if (!d || !d.ok || !Array.isArray(d.keys)) return;
            d.keys.forEach((k) => {
                if (!k || typeof k !== 'object') return;
                _applyAutoRenewState(k.key_id, k.auto_renew === true);
                _applyKeyHwidInfo(k.key_id, k.hwid_info);
                const id = parseInt(k.key_id, 10);
                document.querySelectorAll(`[data-key-action="device-topup"][data-key-id="${id}"]`).forEach((btn) => {
                    btn.classList.toggle('hidden', !k.show_device_topup);
                });
                document.querySelectorAll(`[data-key-device-extra="${id}"]`).forEach((el) => {
                    el.textContent = k.device_extra_info || '';
                    el.classList.toggle('hidden', !k.device_extra_info);
                    _remeasureExpandedKeyCard(el);
                });
            });
        } catch (e) {
            console.error('Keys live state error:', e);
        } finally {
            _keysLiveStateAt = Date.now();
            _keysLiveStateInFlight = null;
        }
    })();
    return _keysLiveStateInFlight;
}
window.syncKeysLiveState = syncKeysLiveState;

document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    const keysEl = document.getElementById('keys-page');
    if (keysEl && keysEl.style.display !== 'none') syncKeysLiveState();
});

async function toggleKeyAutoRenew(keyId, currentEnabled, btnEl) {
    const newState = !currentEnabled;
    const token = window.getAuthToken();
    if (!token) { showNotification('Требуется авторизация', 'error'); return; }
    btnEl.disabled = true;
    try {
        const resp = await fetch('/api/key/auto-renew', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token, key_id: keyId, enabled: newState })
        });
        const d = await resp.json();
        if (d.ok) {
            const actual = typeof d.auto_renew === 'boolean' ? d.auto_renew : newState;
            _applyAutoRenewState(keyId, actual);
            showNotification(actual ? 'Автопродление включено' : 'Автопродление выключено', 'success');
        } else {
            showNotification(d.error || 'Ошибка', 'error');
        }
    } catch (e) {
        showNotification('Ошибка сети', 'error');
    } finally {
        btnEl.disabled = false;
    }
}

// ── Единый сценарий pending action (подарок/реферальная ссылка) ──────
// <head> берёт токен из URL или восстанавливает его для этого аккаунта.
// complete_after_login применяет действие и сохраняет результат в одной
// транзакции. При повторе сервер вернёт результат без повторной активации.
window.addEventListener('appReady', async () => {
    const pendingToken = window._pendingActionToken;
    if (!pendingToken || !RENDERED_USER_ID) return;
    window._pendingActionToken = null;
    const delays = [1000, 3000, 10000];
    let retryTimer;

    async function complete() {
        // Во время запроса нет ни таймера, ни второго обработчика online.
        if (retryTimer) clearTimeout(retryTimer);
        window.removeEventListener?.('online', complete);
        let d;
        try {
            const r = await fetch('/api/webapp/pending-actions/complete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    pending_token: pendingToken,
                    expected_user_id: RENDERED_USER_ID,
                    token: window.getAuthToken()
                })
            });
            d = await r.json();
            if (r.status >= 500 || r.status === 429 || r.status === 408) d = null;
        } catch (e) { /* сеть или неполный ответ — повторяем тот же токен */ }
        if (!d || d.retryable || d.error === 'unauthorized') {
            if (delays.length) retryTimer = setTimeout(complete, delays.shift());
            window.addEventListener('online', complete);
            return; // После исчерпания повторов токен остаётся до восстановления сети или перезагрузки.
        }
        window.clearPendingAction?.(pendingToken);
        if (d.message) showNotification(d.message, d.ok ? 'success' : 'error');
        if (d.ok && d.action_type === 'gift' && d.status === 'activated') {
            if (typeof refreshAfterGiftActivation === 'function') {
                await refreshAfterGiftActivation({ giftCode: d.gift_code || '' });
            }
        }
    }
    await complete();
});

// ── Профиль: смена пароля / email (пункт меню "Профиль") ─────────────
// Пункт меню видим только для аккаунтов с входом по email (auth_email
// заполнен на сервере) — для чисто Telegram-аккаунтов там нечего менять.
window.addEventListener('appReady', async () => {
    const token = window.getAuthToken();
    if (!token) return;
    try {
        const resp = await fetch('/api/user/profile-info', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token })
        });
        const d = await resp.json();
        if (d.ok && d.has_email_auth) {
            const btn = document.getElementById('edit-profile-btn-menu');
            if (btn) btn.classList.remove('hidden');
        }
    } catch (e) { /* пункт меню просто останется скрытым */ }
});

async function openEditProfileModal() {
    const token = window.getAuthToken();
    if (!token) { showNotification('Требуется авторизация', 'error'); return; }
    const modal = document.getElementById('action-modal');
    const backdrop = document.getElementById('action-backdrop');
    const card = document.getElementById('action-card');
    const titleEl = document.getElementById('action-modal-title');
    const contentEl = document.getElementById('action-modal-content');
    if (!modal) return;
    modal.classList.remove('hidden'); modal.classList.add('flex');
    requestAnimationFrame(() => { backdrop.classList.remove('opacity-0', 'pointer-events-none'); card.classList.remove('translate-y-full'); });
    titleEl.innerHTML = '<span class="material-symbols-rounded text-primary text-sm mr-1">manage_accounts</span> Профиль';
    contentEl.innerHTML = '<div class="flex justify-center py-5"><span class="material-symbols-rounded animate-spin text-xl text-primary">progress_activity</span></div>';
    await _loadProfileMain(contentEl);
}

async function _loadProfileMain(contentEl) {
    const token = window.getAuthToken();
    try {
        const resp = await fetch('/api/user/profile-info', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token })
        });
        const d = await resp.json();
        if (!d.ok) { contentEl.innerHTML = '<div class="text-center text-red-400 py-3 text-xs">Ошибка загрузки профиля</div>'; return; }
        window._profileInfo = d;
        _renderProfileMain(contentEl, d);
    } catch (e) {
        contentEl.innerHTML = '<div class="text-center text-red-400 py-3 text-xs">Ошибка сети</div>';
    }
}

function _profileDom(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    return el;
}

function _profileIconBtn(className, iconName, label, onClick) {
    const btn = _profileDom('button', className);
    btn.type = 'button';
    const icon = _profileDom('span', 'material-symbols-rounded text-sm', iconName);
    btn.appendChild(icon);
    btn.appendChild(document.createTextNode(label));
    btn.addEventListener('click', onClick);
    return btn;
}

function _renderProfileMain(contentEl, info) {
    const wrap = _profileDom('div', 'flex flex-col gap-3');
    const box = _profileDom('div', 'bg-black/20 rounded-xl p-3 border border-white/5');
    box.appendChild(_profileDom('div', 'text-[9px] text-gray-500 font-bold uppercase tracking-wider mb-0.5', 'Email'));
    box.appendChild(_profileDom('div', 'text-[11px] text-gray-200 font-mono truncate', info.auth_email || '—'));
    wrap.appendChild(box);

    const modalContent = () => document.getElementById('action-modal-content');
    if (info.pending_email) {
        const banner = _profileDom('div', 'flex items-start gap-2 bg-amber-500/8 border border-amber-500/20 rounded-xl px-3 py-2.5');
        banner.appendChild(_profileDom('span', 'material-symbols-rounded text-amber-400 text-sm shrink-0 mt-0.5', 'mail'));
        const msg = _profileDom('span', 'text-[10px] text-amber-200/80 leading-relaxed');
        msg.appendChild(document.createTextNode('Ожидает подтверждения смена email на '));
        const pending = _profileDom('b', 'text-amber-200');
        pending.textContent = info.pending_email;
        msg.appendChild(pending);
        msg.appendChild(document.createTextNode('.'));
        banner.appendChild(msg);
        wrap.appendChild(banner);
        wrap.appendChild(_profileIconBtn(
            'w-full bg-amber-500 hover:bg-amber-600 text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider active:scale-[0.98] transition-all flex items-center justify-center gap-2',
            'pin',
            'Ввести код подтверждения',
            () => _renderProfileVerifyEmailCode(modalContent(), info.pending_email)
        ));
        const cancelBtn = _profileDom('button', 'w-full bg-white/5 text-gray-300 py-2.5 rounded-xl font-bold text-[10px] uppercase tracking-wider hover:bg-white/10 active:scale-[0.98] transition-all border border-white/5', 'Отменить смену email');
        cancelBtn.type = 'button';
        cancelBtn.setAttribute('data-profile-action', 'cancel-email');
        wrap.appendChild(cancelBtn);
    } else {
        wrap.appendChild(_profileIconBtn(
            'w-full bg-white/5 text-white py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider hover:bg-white/10 active:scale-[0.98] transition-all flex items-center justify-center gap-2 border border-white/5',
            'lock_reset',
            'Изменить пароль',
            () => _renderProfileChangePassword(modalContent())
        ));
        wrap.appendChild(_profileIconBtn(
            'w-full bg-white/5 text-white py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider hover:bg-white/10 active:scale-[0.98] transition-all flex items-center justify-center gap-2 border border-white/5',
            'alternate_email',
            'Изменить email',
            () => _renderProfileChangeEmailRequest(modalContent())
        ));
    }
    contentEl.replaceChildren(wrap);
}

function _renderProfileChangePassword(contentEl) {
    contentEl.innerHTML = `
        <div class="flex flex-col gap-3">
            <div>
                <div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1.5">Текущий пароль</div>
                <input type="password" id="profile-current-password" autocomplete="current-password" class="w-full bg-black/40 border border-white/10 rounded-xl p-3 text-sm text-white placeholder-gray-600 focus:outline-none focus:border-primary/50 transition-colors">
            </div>
            <div>
                <div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1.5">Новый пароль</div>
                <input type="password" id="profile-new-password" autocomplete="new-password" class="w-full bg-black/40 border border-white/10 rounded-xl p-3 text-sm text-white placeholder-gray-600 focus:outline-none focus:border-primary/50 transition-colors">
            </div>
            <div>
                <div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1.5">Повторите новый пароль</div>
                <input type="password" id="profile-new-password-confirm" autocomplete="new-password" class="w-full bg-black/40 border border-white/10 rounded-xl p-3 text-sm text-white placeholder-gray-600 focus:outline-none focus:border-primary/50 transition-colors">
            </div>
            <button type="button" id="profile-password-submit-btn" data-profile-action="submit-password" class="w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md hover:bg-gray-100 active:scale-[0.98] transition-all flex items-center justify-center gap-2">
                <span class="material-symbols-rounded text-sm">check</span>Сохранить
            </button>
            <button type="button" data-profile-action="back-profile" class="w-full text-gray-500 py-1.5 text-[10px] font-bold uppercase tracking-wider hover:text-gray-300 transition-colors">Назад</button>
        </div>`;
}

async function _submitProfileChangePassword() {
    const token = window.getAuthToken();
    const current = document.getElementById('profile-current-password')?.value || '';
    const next = document.getElementById('profile-new-password')?.value || '';
    const confirm = document.getElementById('profile-new-password-confirm')?.value || '';
    if (!current || !next) { showNotification('Заполните все поля', 'error'); return; }
    if (next !== confirm) { showNotification('Пароли не совпадают', 'error'); return; }
    const btn = document.getElementById('profile-password-submit-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-sm">progress_activity</span>'; }
    try {
        const resp = await fetch('/api/user/profile/change-password', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token, current_password: current, new_password: next })
        });
        const d = await resp.json();
        showNotification(d.ok ? (d.message || 'Пароль изменён') : (d.error || 'Ошибка'), d.ok ? 'success' : 'error');
        if (d.ok) closeActionModal();
    } catch (e) {
        showNotification('Ошибка сети', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.innerHTML = '<span class="material-symbols-rounded text-sm">check</span>Сохранить'; }
    }
}

function _renderProfileChangeEmailRequest(contentEl) {
    contentEl.innerHTML = `
        <div class="flex flex-col gap-3">
            <div>
                <div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1.5">Новый email</div>
                <input type="email" id="profile-new-email" autocomplete="email" class="w-full bg-black/40 border border-white/10 rounded-xl p-3 text-sm text-white placeholder-gray-600 focus:outline-none focus:border-primary/50 transition-colors" placeholder="name@example.com">
            </div>
            <div>
                <div class="text-[9px] text-gray-500 uppercase font-bold tracking-widest mb-1.5">Пароль (для подтверждения)</div>
                <input type="password" id="profile-email-password" autocomplete="current-password" class="w-full bg-black/40 border border-white/10 rounded-xl p-3 text-sm text-white placeholder-gray-600 focus:outline-none focus:border-primary/50 transition-colors">
            </div>
            <div class="text-[9px] text-gray-500 leading-relaxed">На новый адрес придёт код подтверждения. Текущий email продолжит работать для входа, пока код не будет подтверждён.</div>
            <button type="button" id="profile-email-request-btn" data-profile-action="submit-email-request" class="w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md hover:bg-gray-100 active:scale-[0.98] transition-all flex items-center justify-center gap-2">
                <span class="material-symbols-rounded text-sm">send</span>Отправить код
            </button>
            <button type="button" data-profile-action="back-profile" class="w-full text-gray-500 py-1.5 text-[10px] font-bold uppercase tracking-wider hover:text-gray-300 transition-colors">Назад</button>
        </div>`;
}

async function _submitProfileChangeEmailRequest() {
    const token = window.getAuthToken();
    const newEmail = (document.getElementById('profile-new-email')?.value || '').trim();
    const password = document.getElementById('profile-email-password')?.value || '';
    if (!newEmail || !password) { showNotification('Заполните все поля', 'error'); return; }
    const btn = document.getElementById('profile-email-request-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-sm">progress_activity</span>'; }
    try {
        const resp = await fetch('/api/user/profile/change-email/request', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token, new_email: newEmail, password })
        });
        const d = await resp.json();
        if (d.ok) {
            showNotification(d.message || 'Код отправлен', 'success');
            _renderProfileVerifyEmailCode(document.getElementById('action-modal-content'), newEmail);
        } else {
            showNotification(d.error || 'Ошибка', 'error');
        }
    } catch (e) {
        showNotification('Ошибка сети', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.innerHTML = '<span class="material-symbols-rounded text-sm">send</span>Отправить код'; }
    }
}

function _renderProfileVerifyEmailCode(contentEl, pendingEmail) {
    const wrap = _profileDom('div', 'flex flex-col gap-3');
    const hint = _profileDom('div', 'text-[10px] text-gray-400 leading-relaxed');
    hint.appendChild(document.createTextNode('Код отправлен на '));
    const emailEl = _profileDom('b', 'text-white');
    emailEl.textContent = pendingEmail || '';
    hint.appendChild(emailEl);
    hint.appendChild(document.createTextNode('. Введите его ниже, чтобы подтвердить смену email.'));
    wrap.appendChild(hint);

    const codeInput = _profileDom('input', 'w-full bg-black/40 border border-white/10 rounded-xl p-3 text-center text-lg tracking-[0.3em] font-mono text-white placeholder-gray-600 focus:outline-none focus:border-primary/50 transition-colors');
    codeInput.type = 'text';
    codeInput.id = 'profile-email-code';
    codeInput.maxLength = 6;
    codeInput.inputMode = 'numeric';
    codeInput.placeholder = '000000';
    wrap.appendChild(codeInput);

    const verifyBtn = _profileDom('button', 'w-full bg-white text-black py-3 rounded-xl font-bold text-[11px] uppercase tracking-wider shadow-md hover:bg-gray-100 active:scale-[0.98] transition-all flex items-center justify-center gap-2');
    verifyBtn.type = 'button';
    verifyBtn.id = 'profile-email-verify-btn';
    verifyBtn.appendChild(_profileDom('span', 'material-symbols-rounded text-sm', 'check'));
    verifyBtn.appendChild(document.createTextNode('Подтвердить'));
    verifyBtn.setAttribute('data-profile-action', 'verify-email');
    wrap.appendChild(verifyBtn);

    const row = _profileDom('div', 'flex items-center justify-between gap-2');
    const resendBtn = _profileDom('button', 'flex-1 text-primary py-1.5 text-[10px] font-bold uppercase tracking-wider hover:opacity-80 transition-colors', 'Отправить код повторно');
    resendBtn.type = 'button';
    resendBtn.setAttribute('data-profile-action', 'resend-email');
    const cancelBtn = _profileDom('button', 'flex-1 text-gray-500 py-1.5 text-[10px] font-bold uppercase tracking-wider hover:text-gray-300 transition-colors', 'Отменить');
    cancelBtn.type = 'button';
    cancelBtn.setAttribute('data-profile-action', 'cancel-email');
    row.appendChild(resendBtn);
    row.appendChild(cancelBtn);
    wrap.appendChild(row);
    contentEl.replaceChildren(wrap);
}

async function _submitProfileVerifyEmailCode() {
    const token = window.getAuthToken();
    const code = (document.getElementById('profile-email-code')?.value || '').trim();
    if (!code) { showNotification('Введите код', 'error'); return; }
    const btn = document.getElementById('profile-email-verify-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="material-symbols-rounded animate-spin text-sm">progress_activity</span>'; }
    try {
        const resp = await fetch('/api/user/profile/change-email/verify', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ token, code })
        });
        const d = await resp.json();
        showNotification(d.ok ? (d.message || 'Email изменён') : (d.error || 'Ошибка'), d.ok ? 'success' : 'error');
        if (d.ok) { closeActionModal(); }
    } catch (e) {
        showNotification('Ошибка сети', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.innerHTML = '<span class="material-symbols-rounded text-sm">check</span>Подтвердить'; }
    }
}

async function _resendProfileEmailChangeCode() {
    const token = window.getAuthToken();
    try {
        const resp = await fetch('/api/user/profile/change-email/resend', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token })
        });
        const d = await resp.json();
        showNotification(d.ok ? 'Код отправлен повторно' : (d.error || 'Ошибка'), d.ok ? 'success' : 'error');
    } catch (e) {
        showNotification('Ошибка сети', 'error');
    }
}

async function _cancelProfileEmailChange() {
    const token = window.getAuthToken();
    try {
        await fetch('/api/user/profile/change-email/cancel', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token })
        });
    } catch (e) { /* игнорируем сетевые ошибки при отмене */ }
    _loadProfileMain(document.getElementById('action-modal-content'));
}

// DOM is parsed: this file is loaded with defer. initApp originally ran
// on DOMContentLoaded at the end of the first inline script, after the
// second inline script had also been parsed. Calling it here (after all
// functions in this file) preserves that order.
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initApp);
} else {
    initApp();
}
