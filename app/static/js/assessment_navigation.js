(() => {
    function revealReference(hash) {
        if (!hash) return false;
        let identifier;
        try {
            identifier = decodeURIComponent(hash.slice(1));
        } catch (error) {
            return false;
        }
        const target = document.getElementById(identifier);
        if (!target?.hasAttribute('data-assessment-target')) return false;

        for (let parent = target.parentElement; parent; parent = parent.parentElement) {
            if (parent.tagName === 'DETAILS') parent.open = true;
        }
        window.requestAnimationFrame(() => {
            target.scrollIntoView({block: 'start'});
            target.focus({preventScroll: true});
        });
        return true;
    }

    document.addEventListener('click', event => {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        const link = event.target.closest('a[data-assessment-reference]');
        if (!link || !revealReference(link.hash)) return;
        event.preventDefault();
        if (window.location.hash !== link.hash) {
            window.history.pushState(null, '', link.hash);
        }
    });
    window.addEventListener('hashchange', () => revealReference(window.location.hash));
    revealReference(window.location.hash);
})();
