(() => {
    const header = document.querySelector('.fr-mast');
    const menu = header.querySelector('.fr-nav');
    const trigger = header.querySelector('.fr-menu-button');
    const compact = matchMedia('(max-width: 1180px)');

    function closeGroups() {
        for (const group of menu.querySelectorAll('.fr-group[open]')) {
            group.open = false;
        }
    }

    function setMenu(open) {
        menu.classList.toggle('is-open', open);
        trigger.setAttribute('aria-expanded', String(open));
        trigger.setAttribute('aria-label', open ? 'Fermer le menu' : 'Ouvrir le menu');
        if (!open) closeGroups();
    }

    header.dataset.enhanced = 'true';
    trigger.addEventListener('click', () => setMenu(!menu.classList.contains('is-open')));
    compact.addEventListener('change', () => setMenu(false));

    document.addEventListener('click', event => {
        if (!header.contains(event.target)) setMenu(false);
    });
    header.addEventListener('focusout', event => {
        if (event.relatedTarget && !header.contains(event.relatedTarget)) setMenu(false);
    });
    header.addEventListener('keydown', event => {
        if (event.key !== 'Escape') return;
        const group = menu.querySelector('.fr-group[open]');
        if (group) {
            group.open = false;
            group.querySelector('summary').focus();
        } else if (menu.classList.contains('is-open')) {
            setMenu(false);
            trigger.focus();
        }
    });
})();
