(() => {
    const home = document.querySelector('[data-home-page]');
    if (!home) return;

    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    const pointer = window.matchMedia('(hover: hover) and (pointer: fine)');
    const hero = home.querySelector('.hero');
    const toggle = home.querySelector('#motion-toggle');
    const preferenceKey = 'funrow-preview-motion';
    let preference = '';
    try {
        preference = localStorage.getItem(preferenceKey);
    } catch {
        // The control still works for this visit if storage is unavailable.
    }

    function applyMotion() {
        const enabled = !reduced.matches && preference !== 'off';
        document.documentElement.dataset.motion = enabled ? 'on' : 'off';
        toggle.hidden = reduced.matches;
        toggle.setAttribute('aria-pressed', String(enabled));
        toggle.title = enabled ? 'Mettre les animations en pause' : 'Activer les animations';
    }
    toggle.addEventListener('click', () => {
        preference = document.documentElement.dataset.motion === 'on' ? 'off' : 'on';
        try {
            localStorage.setItem(preferenceKey, preference);
        } catch {
            // Keep the in-memory preference.
        }
        applyMotion();
    });
    reduced.addEventListener('change', applyMotion);
    applyMotion();

    hero.addEventListener('pointermove', event => {
        if (!pointer.matches || document.documentElement.dataset.motion !== 'on') return;
        const box = hero.getBoundingClientRect();
        hero.style.setProperty('--pan-x', ((event.clientX - box.left) / box.width - .5) * 12 + 'px');
        hero.style.setProperty('--pan-y', ((event.clientY - box.top) / box.height - .5) * 9 + 'px');
    });
    hero.addEventListener('pointerleave', () => {
        hero.style.removeProperty('--pan-x');
        hero.style.removeProperty('--pan-y');
    });
    if ('IntersectionObserver' in window) {
        const scenes = new IntersectionObserver(entries => {
            entries.forEach(entry => entry.target.classList.toggle('art-visible', entry.isIntersecting));
        });
        home.querySelectorAll('.art-scene, .club').forEach(scene => scenes.observe(scene));
        const week = home.querySelector('#programme');
        const heroObserver = new IntersectionObserver(() => {
            hero.dataset.inView = String(week.getBoundingClientRect().top > 0);
        }, { rootMargin: '-1px 0px -99% 0px' });
        heroObserver.observe(week);
    }

    const rail = home.querySelector('#rail');
    const cards = Array.from(rail.querySelectorAll('.deck-card'));
    const previous = home.querySelector('#rail-prev');
    const next = home.querySelector('#rail-next');

    function updateArrows() {
        previous.disabled = rail.scrollLeft < 2;
        next.disabled = rail.scrollLeft >= rail.scrollWidth - rail.clientWidth - 2;
    }
    function scrollCards(direction) {
        const spacing = parseFloat(getComputedStyle(rail).columnGap) || 0;
        rail.scrollBy({
            left: direction * (cards[0].getBoundingClientRect().width + spacing),
            behavior: reduced.matches || document.documentElement.dataset.motion === 'off' ? 'instant' : 'smooth'
        });
    }
    if (cards.length) {
        home.querySelector('.gallery-head .fr-home-controls').hidden = false;
        previous.addEventListener('click', () => scrollCards(-1));
        next.addEventListener('click', () => scrollCards(1));
        rail.addEventListener('scroll', updateArrows, { passive: true });
        window.addEventListener('resize', updateArrows);
        rail.addEventListener('keydown', event => {
            if (event.target !== rail || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
            event.preventDefault();
            if (event.key === 'Home' || event.key === 'End') {
                rail.scrollLeft = event.key === 'Home' ? 0 : rail.scrollWidth;
            } else {
                scrollCards(event.key === 'ArrowRight' ? 1 : -1);
            }
        });
        updateArrows();
    }

    const viewer = home.querySelector('.viewer');
    if (typeof viewer.showModal !== 'function') return;
    const image = viewer.querySelector('#viewer-img');
    const title = viewer.querySelector('#viewer-name');
    const position = viewer.querySelector('#viewer-position');
    const link = viewer.querySelector('#viewer-link');
    let index = 0;
    function display(cardIndex) {
        index = (cardIndex + cards.length) % cards.length;
        const card = cards[index];
        const source = card.querySelector('img');
        image.src = source.currentSrc || source.src;
        image.alt = source.alt;
        title.textContent = source.alt;
        link.href = card.querySelector('.deck-art').href;
        position.textContent = (index + 1) + ' / ' + cards.length;
    }
    cards.forEach((card, cardIndex) => {
        const button = card.querySelector('.gallery-open');
        button.hidden = false;
        button.addEventListener('click', () => {
            display(cardIndex);
            viewer.showModal();
        });
    });
    viewer.querySelector('.viewer-close').addEventListener('click', () => viewer.close());
    viewer.querySelector('#viewer-prev').addEventListener('click', () => display(index - 1));
    viewer.querySelector('#viewer-next').addEventListener('click', () => display(index + 1));
    viewer.addEventListener('keydown', event => {
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        event.preventDefault();
        display(index + (event.key === 'ArrowRight' ? 1 : -1));
    });
})();
