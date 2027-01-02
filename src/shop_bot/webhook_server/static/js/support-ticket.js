(() => {
    const ticket = document.getElementById('ticket-root');
    if (ticket.clientWidth <= 820) {
        ticket.querySelectorAll('aside details').forEach(item => { item.open = false; });
    }
    document.getElementById('sp-owner')?.addEventListener('click', event => {
        if (typeof window.openUserDetails !== 'function' || event.ctrlKey || event.metaKey || event.shiftKey) return;
        event.preventDefault();
        window.openUserDetails(event.currentTarget.dataset.userId);
    });
    document.getElementById('sp-copy')?.addEventListener('click', async () => {
        const id = document.getElementById('sp-provider-id');
        try {
            await navigator.clipboard.writeText(id.textContent);
            window.showToast('success', 'ID платежа скопирован');
        } catch {
            const selection = window.getSelection();
            selection.selectAllChildren(id);
            window.showToast('warning', 'Скопируйте выделенный ID вручную');
        }
    });
})();
