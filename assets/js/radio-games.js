/* Team page: which station has tonight's game (only teams in _data/radio_games.yml).
 *
 * Reads the list printed by _includes/radio-games.html, removes games that are over,
 * and fills [data-radio-next] at the top of the page with the current or next game
 * and a Play button for its station. Game times are printed in the team's time zone and shown in the
 * visitor's own when it's different. Works by date, so no publish is needed each day.
 */
(function () {
    'use strict';

    const HOUR = 3600 * 1000;
    const GAME_LENGTH = 4 * HOUR; // same as in radio-games.html
    const SOON = 5;               // rows shown above "All remaining games"
    const $ = (sel, root) => (root || document).querySelector(sel);
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const day = (ms) => new Date(ms).toLocaleDateString('en-CA');
    const hour = (ms) => new Date(ms).getHours();

    // "Sat, Jan 9 · 7 pm ET" becomes "Sat, Jan 9 · 4 pm (your time)" when the visitor's clock isn't the team's.
    // The ones that are the same keep the printed text.
    function localTimes(list) {
        list.querySelectorAll('li[data-start]:not([data-local])').forEach(li => {
            li.dataset.local = '1';
            const zone = /([+-])(\d\d):?(\d\d)$/.exec(li.dataset.start);
            const sub = $('.row-sub', li);
            const d = new Date(li.dataset.start);
            if (!zone || !sub || isNaN(d)) return;
            const printed = (zone[1] === '-' ? 1 : -1) * (Number(zone[2]) * 60 + Number(zone[3]));
            if (printed === d.getTimezoneOffset()) return;
            const parts = sub.textContent.split(' · '); // date, time, and "à Montréal" on the French page
            const fr = !!li.closest('[lang="fr"]');
            const min = d.getMinutes();
            if (fr) {
                parts[0] = d.toLocaleDateString('fr-CA', { weekday: 'long', day: 'numeric', month: 'long' });
                parts[1] = d.getHours() + ' h' + (min ? ' ' + String(min).padStart(2, '0') : '') + ' (votre heure)';
            } else {
                parts[0] = d.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' });
                parts[1] = (d.getHours() % 12 || 12) + (min ? ':' + String(min).padStart(2, '0') : '') + (d.getHours() < 12 ? ' am' : ' pm') + ' (your time)';
            }
            sub.textContent = parts.join(' · ');
        });
    }

    const PLAY = '<svg class="i-play" width="30" height="30" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M7 4.5v15l13-7.5z"/></svg>' +
        '<svg class="i-pause" width="28" height="28" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M6 4h4v16H6zM14 4h4v16h-4z"/></svg>';

    // Remove the games that are over and keep the short list full; returns the rows left
    function tidy(list) {
        localTimes(list);
        const now = Date.now();
        const rows = Array.from(list.querySelectorAll('li[data-start]')).filter(li => {
            const over = Date.parse(li.dataset.start) + GAME_LENGTH <= now;
            if (over) li.remove();
            return !over;
        });
        list.hidden = !rows.length;
        const soon = $('[data-radio-soon]', list);
        while (soon.children.length < SOON && rows[soon.children.length]) soon.appendChild(rows[soon.children.length]);
        const more = $('.more-games', list);
        if (more && !more.querySelector('li')) more.hidden = true;
        return rows;
    }

    function render() {
        const upcoming = $('[data-upcoming]'); // Canadian NHL teams, see _includes/upcoming-games.html
        if (upcoming) tidy(upcoming);
        const list = $('[data-radio-games]');
        const top = $('[data-radio-next]');
        if (!list || !top) return;
        const now = Date.now();
        const rows = tidy(list);
        if (!rows.length) { top.hidden = true; return; }

        const li = rows[0];
        const start = Date.parse(li.dataset.start);
        const today = day(start) === day(now);
        const label = start <= now ? 'On now' : (today ? (hour(start) >= 17 ? 'Tonight' : 'Today') : 'Next game');
        const key = li.dataset.start + label;
        if (top.dataset.key === key) return; // nothing changed: keep focus and playing state
        top.dataset.key = key;

        const station = $('.radio-badge', li).textContent;
        const game = list.dataset.teamShort + ' ' + $('.row-title', li).textContent;
        top.innerHTML = '<div class="game-card"><div class="game-top"><span class="game-badge">' + esc(label) + '</span>' +
            '<span class="muted small">' + esc($('.row-sub', li).textContent) + '</span></div>' +
            '<div class="game-body"><div class="game-lines"><div class="game-line"><span>' + esc(game) + '</span></div>' +
            '<span class="game-sub">On <strong>' + esc(station) + '</strong></span></div>' +
            '<button type="button" class="play-circle play-station-btn" data-station-id="' + esc(li.dataset.station) + '" data-team="' + esc(list.dataset.radioGames) +
            '" aria-label="Play ' + esc(station) + '">' + PLAY + '</button></div></div>';
        top.hidden = false;
        if (window.radioPlayer && window.radioPlayer.renderButtons) window.radioPlayer.renderButtons();
    }

    document.addEventListener('ffr:page', render);
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') render(); });
    setInterval(render, 60 * 1000);
    render();
})();
