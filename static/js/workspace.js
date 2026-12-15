// Theme (System/Light/Dark, stored per device), navbar offset and
// keyboard access for collapsible settings sections.
const systemTheme = matchMedia('(prefers-color-scheme: dark)');
function applyTheme() {
    const mode = localStorage.getItem('proxyweb.theme') || 'system';
    const dark = mode === 'dark' || (mode === 'system' && systemTheme.matches);
    document.documentElement.dataset.bsTheme = dark ? 'dark' : 'light';
    window.sqlEditor?.setOption('theme', dark ? 'material-darker' : 'default');
}
applyTheme();
systemTheme.addEventListener('change', applyTheme);
document.addEventListener('DOMContentLoaded', () => {
    const theme = document.getElementById('theme');
    if (theme) {
        theme.value = localStorage.getItem('proxyweb.theme') || 'system';
        theme.onchange = () => {
            localStorage.setItem('proxyweb.theme', theme.value);
            applyTheme();
        };
    }
    const nav = document.querySelector('.navbar.fixed-top');
    if (nav) new ResizeObserver(() => {
        document.documentElement.style.setProperty('--navbar-offset', nav.offsetHeight + 'px');
    }).observe(nav);
    for (const header of document.querySelectorAll('.ui-editor-section-header.collapsible')) {
        header.tabIndex = 0;
        header.setAttribute('role','button');
        const sync = () => header.setAttribute('aria-expanded', !header.classList.contains('collapsed'));
        sync();
        header.addEventListener('click', sync);
        header.onkeydown = event => {
            if (['Enter',' '].includes(event.key)) { event.preventDefault(); header.click(); }
        };
    }
});
