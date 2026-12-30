/* Team page: which station has tonight's game (only teams in _data/radio_games.yml).
 *
 * Reads the list printed by _includes/radio-games.html, removes games that are over,
 * and fills [data-radio-next] at the top of the page with the current or next game
 * and a Play button for its station. Works by date, so no publish is needed each day.
 */
(function () {
    'use strict';

    const HOUR = 3600 * 1000;
    const GAME_LENGTH = 4 * HOUR; // same as in radio-games.html
    const SOON = 5;               // rows shown above "All remaining games"
    const TZ = 'America/Toronto'; // the list is in Eastern time, wherever the listener is
    const $ = (sel, root) => (root || document).querySelector(sel);
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const day = (ms) => new Date(ms).toLocaleDateString('en-CA', { timeZone: TZ });
    const hour = (ms) => Number(new Date(ms).toLocaleTimeString('en-GB', { timeZone: TZ, hour: '2-digit' }).slice(0, 2));

    const PLAY = '<svg class="i-play" width="30" height="30" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M7 4.5v15l13-7.5z"/></svg>' +
        '<svg class="i-pause" width="28" height="28" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M6 4h4v16H6zM14 4h4v16h-4z"/></svg>';

    // Remove the games that are over and keep the short list full; returns the rows left
    function tidy(list) {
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
