/* FreeFanRadio scores.
 *
 * Sources (fetched from the browser, no server needed):
 *   NHL, NFL, NBA, MLB, MLS, NCAAF, NCAAB  ESPN public scoreboard + team schedule (unofficial, undocumented)
 *   CFL                 TheSportsDB free API (key "123"), because ESPN's CFL feed is stale
 *
 * Scores are a bonus: every failure is silent and the score areas stay hidden.
 * Feeds refresh about once a minute only while a relevant game is live or about
 * to start, and only while the page is visible or the radio is playing (lock
 * screen / car); otherwise every 10 minutes at most.
 *
 * Hooks: main.js fires `ffr:page` after each page render and `ffr:player`
 * after each player update; this file listens and fills:
 *   [data-scores]         home "Scores": today's games that have a station on the site, one league at a time
 *   [data-week-games]     league page (/nfl/): this week's games, with the same cards as Home
 *   [data-station-sub]    station rows: "● Game on: X at Y" while the station carries a live game
 *   [data-team-games]     team page next/live/last game
 *   [data-player-score]   score panel in the full-screen player
 *   [data-player-status]  mini-player line, when the current team is live
 */
(function () {
    'use strict';

    const ESPN = 'https://site.api.espn.com/apis/site/v2/sports/';
    const ESPN_PATH = { NHL: 'hockey/nhl', NFL: 'football/nfl', NBA: 'basketball/nba', MLB: 'baseball/mlb', MLS: 'soccer/usa.1', NCAAF: 'football/college-football', NCAAB: 'basketball/mens-college-basketball' };
    // College scoreboards only list ranked teams unless a group (all of Division I) is asked for
    const ESPN_QUERY = { NCAAF: '?groups=80&limit=300', NCAAB: '?groups=50&limit=400' };
    const TSDB = 'https://www.thesportsdb.com/api/v1/json/123/';
    const TSDB_CFL = '4405';
    const POLL_EVERY = 60 * 1000;
    const LIVE_TTL = 45 * 1000; // shorter than POLL_EVERY so each poll gets fresh data
    const SLOW_TTL = 10 * 60 * 1000;
    const SCHEDULE_TTL = 30 * 60 * 1000;

    const teams = () => window.FFR_TEAMS || {};
    const team = (slug) => (slug && teams()[slug]) || null;
    const $ = (sel, root) => (root || document).querySelector(sel);
    const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

    // "Your teams" = teams with a starred station (favorites are stations, see main.js)
    const myTeams = () => (window.FFR && window.FFR.favTeams ? window.FFR.favTeams() : []);
    const favStations = () => (window.FFR && window.FFR.favStations ? window.FFR.favStations() : []);

    // ---------- Fetch with cache + in-flight de-duplication ----------
    const cache = new Map();
    function getJSON(url, ttl) {
        const hit = cache.get(url);
        const now = Date.now();
        if (hit && (hit.promise && !hit.done || now - hit.at < ttl)) return hit.promise;
        const entry = { at: now, done: false };
        entry.promise = fetch(url)
            .then(r => (r.ok ? r.json() : null))
            .catch(() => null)
            .then(data => { entry.done = true; entry.at = Date.now(); return data; });
        cache.set(url, entry);
        return entry.promise;
    }

    // ---------- Normalized game ----------
    // { id, start: Date, state: 'pre'|'in'|'post', detail, us: {abbr, name, score}, them: {...}, home: bool, league }
    const isoDay = (d) => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
    const isToday = (d) => isoDay(d) === isoDay(new Date());

    function espnScore(c) {
        if (c.score == null) return null;
        if (typeof c.score === 'object') return c.score.displayValue != null ? c.score.displayValue : c.score.value;
        return c.score;
    }

    function fromEspn(ev, t) {
        const comp = ev.competitions && ev.competitions[0];
        if (!comp) return null;
        const status = comp.status || ev.status || {};
        const type = status.type || {};
        const sides = comp.competitors || [];
        const us = sides.find(c => c.team && (t.espn_id ? String(c.team.id) === String(t.espn_id) : c.team.abbreviation === t.abbr));
        const them = sides.find(c => c !== us);
        if (!us || !them) return null;
        let detail = type.shortDetail || type.detail || '';
        if (type.state === 'in') detail = detail.replace(/\s*-\s*/, ' ');
        if (type.state === 'post') detail = /OT|SO/.test(detail) ? detail : 'Final';
        return {
            id: ev.id,
            start: new Date(ev.date),
            state: type.state || 'pre',
            detail,
            home: us.homeAway === 'home',
            league: t.league,
            us: { abbr: t.abbr, name: (us.team.shortDisplayName || us.team.name || t.name), score: espnScore(us) },
            them: { abbr: them.team.abbreviation, name: (them.team.shortDisplayName || them.team.name || them.team.abbreviation), score: espnScore(them) }
        };
    }

    const CFL_DONE = /^(FT|AOT|AET|Match Finished|Final)/i;
    function cflByTsdbId(id) {
        return Object.values(teams()).find(x => String(x.tsdb) === String(id)) || null;
    }
    function fromTsdb(ev, t) {
        if (!ev) return null;
        const homeIsUs = String(ev.idHomeTeam) === String(t.tsdb);
        if (!homeIsUs && String(ev.idAwayTeam) !== String(t.tsdb)) return null;
        const start = new Date((ev.strTimestamp || (ev.dateEvent + 'T' + (ev.strTime || '00:00:00'))) + (/(Z|[+-]\d\d:?\d\d)$/.test(ev.strTimestamp || '') ? '' : 'Z'));
        const status = ev.strStatus || '';
        let state = 'pre';
        if (CFL_DONE.test(status)) state = 'post';
        else if (status && !/^(NS|Not Started|TBD|Postponed)$/i.test(status) && start <= new Date()) state = 'in';
        const otherId = homeIsUs ? ev.idAwayTeam : ev.idHomeTeam;
        const other = cflByTsdbId(otherId);
        const otherName = homeIsUs ? ev.strAwayTeam : ev.strHomeTeam;
        return {
            id: ev.idEvent,
            start,
            state,
            detail: state === 'post' ? 'Final' : (state === 'in' ? status : ''),
            home: homeIsUs,
            league: 'CFL',
            us: { abbr: t.abbr, name: t.name.split(' ').slice(-1)[0], score: homeIsUs ? ev.intHomeScore : ev.intAwayScore },
            them: { abbr: other ? other.abbr : (otherName || '').slice(0, 3).toUpperCase(), name: other ? other.name.split(' ').slice(-1)[0] : otherName, score: homeIsUs ? ev.intAwayScore : ev.intHomeScore }
        };
    }

    // ---------- Providers ----------
    function liveTtl(games) {
        const soon = Date.now() + 20 * 60 * 1000;
        return games.some(g => g && (g.state === 'in' || (g.state === 'pre' && g.start.getTime() < soon))) ? LIVE_TTL : SLOW_TTL;
    }
    let lastTodayTtl = SLOW_TTL;

    const isCollege = (league) => !!ESPN_QUERY[league];
    async function schedule(t) {
        return getJSON(ESPN + ESPN_PATH[t.league] + '/teams/' + (t.espn_id || t.abbr.toLowerCase()) + '/schedule', SCHEDULE_TTL);
    }
    // College: one request for today's games only, however many schools we carry.
    // Basketball has up to 144 games a day, so refresh it every second minute.
    // ESPN's days follow Eastern time. Late games end after midnight, so look 6 hours back too.
    const espnDay = (ms) => new Date(ms).toLocaleDateString('en-CA', { timeZone: 'America/New_York' }).replace(/-/g, '');
    async function scoreboard(league) {
        const url = ESPN + ESPN_PATH[league] + '/scoreboard' + (ESPN_QUERY[league] || '');
        if (!isCollege(league)) return getJSON(url, lastTodayTtl);
        const ttl = league === 'NCAAB' ? Math.max(lastTodayTtl, 110 * 1000) : lastTodayTtl;
        const now = Date.now();
        const days = Array.from(new Set([espnDay(now - 6 * 3600 * 1000), espnDay(now)]));
        const lists = await Promise.all(days.map(d => getJSON(url + '&dates=' + d, ttl)));
        return { events: lists.flatMap(j => (j && j.events) || []) };
    }

    // Today's game for a team (live, upcoming today, or finished today)
    async function todayGame(t) {
        if (!t || !t.abbr) return null;
        if (t.league === 'CFL') {
            if (!t.tsdb) return null;
            // TheSportsDB dates are UTC: evening games fall on the next UTC day
            const now = new Date();
            const days = [now, new Date(now.getTime() + 86400000)].map(d => d.toISOString().slice(0, 10));
            const lists = await Promise.all(days.map(d => getJSON(TSDB + 'eventsday.php?d=' + d + '&l=' + TSDB_CFL, lastTodayTtl)));
            const events = lists.flatMap(j => (j && j.events) || []);
            const games = events.map(ev => fromTsdb(ev, t)).filter(Boolean);
            return games.find(g => g.state === 'in') || games.find(g => isToday(g.start)) || null;
        }
        const path = ESPN_PATH[t.league];
        if (!path) return null;
        const j = await scoreboard(t.league);
        const games = ((j && j.events) || []).map(ev => fromEspn(ev, t)).filter(Boolean);
        return games.find(g => g.state === 'in') || games.find(g => isToday(g.start)) || null;
    }

    // Next and last game for a team page
    async function nextAndLast(t) {
        if (!t || !t.abbr) return { next: null, last: null };
        const now = Date.now();
        if (t.league === 'CFL') {
            if (!t.tsdb) return { next: null, last: null };
            const [n, l] = await Promise.all([
                getJSON(TSDB + 'eventsnext.php?id=' + t.tsdb, SCHEDULE_TTL),
                getJSON(TSDB + 'eventslast.php?id=' + t.tsdb, SCHEDULE_TTL)
            ]);
            return {
                next: fromTsdb(((n && n.events) || [])[0], t),
                last: fromTsdb(((l && l.results) || [])[0], t)
            };
        }
        const path = ESPN_PATH[t.league];
        if (!path) return { next: null, last: null };
        const j = await schedule(t);
        const games = ((j && j.events) || []).map(ev => fromEspn(ev, t)).filter(Boolean).sort((a, b) => a.start - b.start);
        return {
            next: games.find(g => g.state !== 'post' && g.start.getTime() > now - 6 * 3600 * 1000) || null,
            last: games.filter(g => g.state === 'post').pop() || null
        };
    }

    // ---------- Formatting ----------
    function when(d) {
        const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
        if (isToday(d)) return time;
        const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1);
        if (isoDay(d) === isoDay(tomorrow)) return 'Tomorrow ' + time;
        return d.toLocaleDateString([], { weekday: 'short' }) + ' ' + time;
    }
    const hasScore = (g) => g.state !== 'pre' && g.us.score != null && g.us.score !== '' && g.them.score != null && g.them.score !== '';
    function scoreLine(g) {
        if (g.state === 'pre') return (g.home ? 'vs ' : 'at ') + g.them.abbr + ' · ' + when(g.start);
        const s = hasScore(g) ? g.us.abbr + ' ' + g.us.score + ' – ' + g.them.score + ' ' + g.them.abbr : g.us.abbr + ' vs ' + g.them.abbr;
        return s + (g.detail ? ' · ' + g.detail : '');
    }
    function badge(g) {
        if (g.state === 'in') return '<span class="game-badge is-live">Live' + (g.detail ? ' · ' + esc(g.detail) : '') + '</span>';
        if (g.state === 'post') return '<span class="game-badge">Final</span>';
        return '<span class="game-badge">' + esc(when(g.start)) + '</span>';
    }

    const ICON_PLAY = '<svg class="i-play" width="30" height="30" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M7 4.5v15l13-7.5z"/></svg>';
    const ICON_PAUSE = '<svg class="i-pause" width="28" height="28" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M6 4h4v16H6zM14 4h4v16h-4z"/></svg>';
    const stationName = (id) => (window.FFR_STATIONS && window.FFR_STATIONS[id] && window.FFR_STATIONS[id].name) || '';

    function matchup(g) {
        const mid = g.state === 'pre'
            ? '<span class="matchup-time">' + esc(when(g.start)) + '</span><span class="muted small">' + (g.home ? 'Home' : 'Away') + '</span>'
            : '<span class="matchup-time">' + esc(g.state === 'in' ? g.detail || 'Live' : 'Final') + '</span>';
        const side = (s, dim) => '<div class="matchup-team' + (dim ? ' dim' : '') + '"><span class="' + (hasScore(g) ? 'small' : 'matchup-abbr') + '">' + esc(s.abbr) + '</span>' +
            (hasScore(g) ? '<span class="matchup-score">' + esc(s.score) + '</span>' : '') + '</div>';
        return '<div class="matchup">' + side(g.us, false) + '<div class="matchup-mid">' + mid + '</div>' + side(g.them, true) + '</div>';
    }

    // ---------- Renderers ----------
    let renderToken = 0;

    // ---------- Scores: all games today, every league with a station ----------
    // Game: { id, league, start, state, detail, away: side, home: side, slugs: [team slugs we carry] }
    // side: { abbr, name, score, slug }
    function teamIndex(league) {
        const byAbbr = {}, byEspn = {}, byTsdb = {};
        Object.values(teams()).forEach(t => {
            if (t.league !== league || !(t.stations || []).length) return;
            // With an ESPN id, match on that alone: abbreviations repeat among 350 colleges
            if (t.espn_id) byEspn[String(t.espn_id)] = t;
            else if (t.abbr) byAbbr[t.abbr] = t;
            if (t.tsdb) byTsdb[String(t.tsdb)] = t;
        });
        return { byAbbr, byEspn, byTsdb };
    }

    function espnGame(ev, league, idx) {
        const comp = ev.competitions && ev.competitions[0];
        if (!comp) return null;
        const type = ((comp.status || ev.status || {}).type) || {};
        const sides = comp.competitors || [];
        const side = (c) => {
            if (!c || !c.team) return null;
            const t = idx.byEspn[String(c.team.id)] || idx.byAbbr[c.team.abbreviation] || null;
            return { abbr: c.team.abbreviation, name: c.team.shortDisplayName || c.team.name || c.team.abbreviation, score: espnScore(c), slug: t ? t.slug : null };
        };
        const away = side(sides.find(c => c.homeAway === 'away')), home = side(sides.find(c => c.homeAway === 'home'));
        if (!away || !home) return null;
        let detail = type.shortDetail || type.detail || '';
        if (type.state === 'in') detail = detail.replace(/\s*-\s*/, ' ');
        if (type.state === 'post') detail = /OT|SO/.test(detail) ? detail : 'Final';
        return { id: league + ev.id, league, start: new Date(ev.date), state: type.state || 'pre', detail, away, home, slugs: [away.slug, home.slug].filter(Boolean) };
    }

    function tsdbGame(ev, idx) {
        const start = new Date((ev.strTimestamp || (ev.dateEvent + 'T' + (ev.strTime || '00:00:00'))) + (/(Z|[+-]\d\d:?\d\d)$/.test(ev.strTimestamp || '') ? '' : 'Z'));
        const status = ev.strStatus || '';
        let state = 'pre';
        if (CFL_DONE.test(status)) state = 'post';
        else if (status && !/^(NS|Not Started|TBD|Postponed)$/i.test(status) && start <= new Date()) state = 'in';
        const side = (id, name, score) => {
            const t = idx.byTsdb[String(id)] || cflByTsdbId(id);
            return { abbr: t ? t.abbr : (name || '').slice(0, 3).toUpperCase(), name: t ? t.name.split(' ').slice(-1)[0] : name, score, slug: t && (t.stations || []).length ? t.slug : null };
        };
        const away = side(ev.idAwayTeam, ev.strAwayTeam, ev.intAwayScore), home = side(ev.idHomeTeam, ev.strHomeTeam, ev.intHomeScore);
        return { id: 'CFL' + ev.idEvent, league: 'CFL', start, state, detail: state === 'post' ? 'Final' : (state === 'in' ? status : ''), away, home, slugs: [away.slug, home.slug].filter(Boolean) };
    }

    // week: keep every game of the feed (the NFL's holds the whole week), not only today's
    async function leagueGames(league, week) {
        const idx = teamIndex(league);
        if (![idx.byAbbr, idx.byEspn, idx.byTsdb].some(m => Object.keys(m).length)) return [];
        let games = [];
        if (league === 'CFL') {
            const now = new Date();
            const days = [now, new Date(now.getTime() + 86400000)].map(d => d.toISOString().slice(0, 10));
            const lists = await Promise.all(days.map(d => getJSON(TSDB + 'eventsday.php?d=' + d + '&l=' + TSDB_CFL, lastTodayTtl)));
            games = lists.flatMap(j => (j && j.events) || []).map(ev => tsdbGame(ev, idx));
        } else if (ESPN_PATH[league]) {
            const j = await scoreboard(league);
            games = ((j && j.events) || []).map(ev => espnGame(ev, league, idx));
        }
        // Only games we can play, live now or on today's calendar (NFL's scoreboard holds the whole week)
        const seen = new Set();
        return games.filter(g => g && g.slugs.length && (week || g.state === 'in' || isToday(g.start)) && !seen.has(g.id) && seen.add(g.id));
    }

    async function todayAllGames() {
        const leagues = Array.from(new Set(Object.values(teams()).filter(t => (t.stations || []).length).map(t => t.league)));
        const lists = await Promise.all(leagues.map(l => leagueGames(l).catch(() => [])));
        return lists.flat();
    }

    // Teams split between stations (_data/radio_games.yml): the one that has this game
    const easternDay = (d) => d.toLocaleDateString('en-CA', { timeZone: 'America/Toronto' });
    const scheduledStation = (slug, g) => {
        const id = ((team(slug) || {}).radio || {})[easternDay(g.start)];
        return id && (team(slug).stations || []).includes(id) ? id : null;
    };

    // The station a game card plays: a starred one among its teams, else your team's,
    // else the Canadian side's, else the home side's
    function gameStations(g) {
        const favs = favStations();
        const mine = myTeams();
        const no = (test) => (test ? 0 : 1);
        const ordered = g.slugs.slice().sort((a, b) => no(mine.includes(a)) - no(mine.includes(b)) ||
            no(team(a).ca) - no(team(b).ca) || no(a === g.home.slug) - no(b === g.home.slug));
        const all = [];
        const scheduled = ordered.map(slug => scheduledStation(slug, g)).filter(Boolean);
        ordered.forEach(slug => (team(slug).stations || []).slice()
            .sort((a, b) => no(scheduled.includes(a)) - no(scheduled.includes(b)))
            .forEach(id => { if (!all.some(x => x.id === id)) all.push({ id, slug }); }));
        // Stations that refuse Canada (shown in the United States only) come after both teams' other stations
        const unsure = (x) => (team(x.slug).us || []).includes(x.id);
        all.sort((a, b) => no(!unsure(a)) - no(!unsure(b)));
        // First starred station, in the order the listener starred them (the one that has the game, if it's starred)
        const starred = favs.filter(id => all.some(x => x.id === id));
        const starredId = starred.find(id => scheduled.includes(id)) || starred[0];
        let primary = all.find(x => x.id === starredId);
        if (!primary) {
            const slug = ordered.find(s => all.some(x => x.slug === s && !unsure(x))) || ordered[0];
            const id = scheduledStation(slug, g) || (window.FFR ? window.FFR.firstStationOf(slug) : all[0] && all[0].id);
            primary = all.find(x => x.id === id) || all[0];
        }
        return { primary, all };
    }

    // ---------- Station tuner: one line on a game card, arrows go to the previous / next station ----------
    // Hidden at first: the card's top right corner names the station. It opens when the game plays,
    // or when the corner is tapped (several stations). A finished game shows nothing until it's played.
    let openGame = null; // game whose tuner was opened from the corner
    const picks = {}; // game id -> station id chosen with the arrows
    const playingIn = (all) => {
        const p = window.radioPlayer;
        if (!p || (p.status !== 'live' && p.status !== 'loading')) return null;
        return all.find(x => x.id === p.stationId && (!p.teamSlug || x.slug === p.teamSlug)) || null;
    };
    // The station a card shows: the one playing, else the one picked with the arrows, else the usual first choice
    function shownStation(g) {
        const { primary, all } = gameStations(g);
        const current = playingIn(all) || all.find(x => x.id === picks[g.id]) || primary;
        return { all, current, index: all.indexOf(current) };
    }

    // A failed stream stays "loading" while it retries, so another station is still one tap away
    const tunerOpen = (g, all) => openGame === g.id || !!playingIn(all);

    // "KLAA 830 · LA +2": the station that will play, and how many others carry the game
    function corner(g, st) {
        const others = st.all.length - 1;
        const text = '<span class="corner-name">' + esc(shortName(st.current.id)) + '</span><span class="corner-more">· ' + esc(codeOf(st.current)) + (others ? ' <b>+' + others + '</b>' : '') + '</span>';
        return others ? '<button type="button" class="game-corner" data-tuner-open="' + esc(g.id) + '" aria-expanded="false" aria-label="' +
            esc('Station: ' + stationName(st.current.id) + ', ' + codeOf(st.current) + '. Choose from ' + st.all.length + ' stations') + '">' + text + '</button>'
            : '<span class="game-corner">' + text + '</span>';
    }

    const plain = (s) => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    // "WGVA 1240 Geneva" -> "WGVA 1240"
    function shortName(id) {
        const name = stationName(id);
        const city = String((window.FFR_STATIONS[id] || {}).location || '').split(',')[0];
        return city && plain(name).endsWith(' ' + plain(city)) ? name.slice(0, name.length - city.length - 1) : name;
    }
    // "WGVA 1240 Geneva" -> "WGVA"; stations without call letters keep their short name
    const callSign = (id) => (stationName(id).match(/^[CKW][A-Z]{2,3}(?= )/) || [shortName(id)])[0];
    const codeOf = (x) => ((team(x.slug) || {}).abbr || '') + (isFr(x.id) ? ' · FR' : '');

    function tuner(g, st) {
        const bars = '<span class="eq" aria-hidden="true"><i></i><i></i><i></i></span>';
        // Only one station: same look, no arrows, and room for its full name
        if (st.all.length === 1) {
            return '<div class="tuner is-single"><div class="tuner-now"><span class="tuner-name">' + bars + '<span>' + esc(stationName(st.current.id)) + '</span></span>' +
                '<small>' + esc(codeOf(st.current)) + '</small></div></div>';
        }
        const arrow = (step) => {
            const x = st.all[st.index + step];
            if (!x) return '<span></span>';
            const next = step > 0;
            const icon = '<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" d="' + (next ? 'M5 12h14M13 6l6 6-6 6' : 'M19 12H5M11 6l-6 6 6 6') + '"/></svg>';
            const text = '<span class="tuner-side"><span>' + esc(callSign(x.id)) + '</span><small>' + esc(codeOf(x)) + '</small></span>';
            return '<button type="button" class="tuner-btn' + (next ? ' is-next' : '') + '" data-tune="' + step + '" data-game="' + esc(g.id) + '" aria-label="' + (next ? 'Next' : 'Previous') + ' station: ' + esc(stationName(x.id) + ', ' + codeOf(x)) + '">' + (next ? text + icon : icon + text) + '</button>';
        };
        return '<div class="tuner" role="group" aria-label="Choose a station">' + arrow(-1) +
            '<div class="tuner-now"><span class="tuner-name">' + bars + '<span>' + esc(shortName(st.current.id)) + '</span></span>' +
            '<small>' + esc(codeOf(st.current)) + ' · ' + (st.index + 1) + ' of ' + st.all.length + '</small></div>' + arrow(1) + '</div>';
    }

    const isFr = (id) => !!(window.FFR && window.FFR.isFr && window.FFR.isFr(id));

    function scoreCard(g) {
        const scored = g.state !== 'pre' && g.away.score != null && g.away.score !== '' && g.home.score != null && g.home.score !== '';
        const a = Number(g.away.score), h = Number(g.home.score);
        // Same colour for both teams; once someone leads, only the trailing side dims
        const dimAway = scored && a < h, dimHome = scored && h < a;
        const line = (side, dim) => '<div class="game-line' + (dim ? ' dim' : '') + '"><span>' + esc(side.name) + '</span>' +
            (scored ? '<span class="score">' + esc(side.score) + '</span>' : '') + '</div>';
        const st = shownStation(g);
        const primary = st.current;
        const link = team(g.slugs[0]);
        const open = !!primary && tunerOpen(g, st.all);
        const foot = open ? tuner(g, st) : '';
        return '<div class="game-card score-card' + (g.state === 'in' ? ' is-live' : '') + '"' +
            (primary ? ' data-tuned="' + esc(g.id) + '" data-station="' + esc(primary.id) + '" data-open="' + open + '"' : '') + '>' +
            '<div class="game-top">' + badge(g) + (primary && !open && g.state !== 'post' ? corner(g, st) : '') + '</div>' +
            '<div class="game-body"><a class="game-lines" href="' + esc(link ? link.page : '/teams/') + '">' +
            line(g.away, dimAway) + line(g.home, dimHome) + '</a>' +
            (primary ? '<button type="button" class="play-circle play-station-btn" data-station-id="' + esc(primary.id) + '" data-team="' + esc(primary.slug) +
                '" aria-label="Play ' + esc(g.away.name + ' at ' + g.home.name + ' on ' + stationName(primary.id)) + '">' + ICON_PLAY + ICON_PAUSE + '</button>' : '') +
            '</div>' + foot + '</div>';
    }

    // Home shows one league at a time: the last one the listener chose, NHL on a first visit.
    // No game there today: the next league with games, without forgetting their choice.
    const LEAGUE_ORDER = ['NHL', 'NFL', 'CFL', 'MLB', 'NBA', 'MLS', 'NCAAF', 'NCAAB'];
    const LEAGUE_KEY = 'ffr_league';
    let scoreLeague = 'NHL';
    try { scoreLeague = localStorage.getItem(LEAGUE_KEY) || 'NHL'; } catch (e) { /* private mode */ }
    let leagueWrap = null; // the Home page the buttons were ordered for
    let leagueOrder = [];  // stays the same while Home is open, so buttons don't jump around
    let lastScoreGames = [];

    // League page: live games first, then by kickoff, finished games last. The first few, then "Show all".
    const WEEK_SHORT = 6;
    let weekWrap = null; // the page "Show all" was tapped on
    function drawWeek(wrap) {
        const rank = { in: 1, pre: 2, post: 3 };
        const games = lastScoreGames.filter(g => g.league === wrap.dataset.weekGames)
            .sort((x, y) => rank[x.state] - rank[y.state] || x.start - y.start);
        const all = weekWrap === wrap || games.length <= WEEK_SHORT + 1;
        drawCards($('[data-week-cards]', wrap), all ? games : games.slice(0, WEEK_SHORT));
        const more = $('[data-week-more]', wrap);
        more.hidden = all;
        more.textContent = 'Show all ' + games.length + ' games';
        wrap.hidden = !games.length;
        if (window.radioPlayer && window.radioPlayer.renderButtons) window.radioPlayer.renderButtons();
    }

    // Redrawing the cards must not lose keyboard focus on a Play button
    function drawCards(box, games) {
        const active = document.activeElement;
        const focused = active && active.classList.contains('play-circle') ? active.closest('[data-tuned]') : null;
        box.innerHTML = games.map(scoreCard).join('');
        const again = focused && $$('[data-tuned]', box).find(el => el.dataset.tuned === focused.dataset.tuned);
        if (again) $('.play-circle', again).focus({ preventScroll: true });
    }

    function drawScores() {
        const week = $('[data-week-games]');
        if (week) drawWeek(week);
        const wrap = $('[data-scores]');
        if (!wrap) return;
        const games = lastScoreGames;
        const mine = myTeams();
        const rank = { in: 1, pre: 2, post: 3 };
        const withGames = new Set(games.map(g => g.league));
        const shownLeague = withGames.has(scoreLeague) ? scoreLeague : LEAGUE_ORDER.find(l => withGames.has(l));
        if (leagueWrap !== wrap || !leagueOrder.length) {
            // Home was just opened: the league shown comes first, then the fixed order
            leagueWrap = wrap;
            leagueOrder = LEAGUE_ORDER.slice().sort((a, b) => (b === shownLeague) - (a === shownLeague));
        }
        const leagues = leagueOrder.filter(l => withGames.has(l));
        // Always shown, even with one league today: the cards don't repeat the league
        const bar = $('[data-score-leagues]', wrap);
        if (bar.dataset.leagues !== leagues.join()) {
            bar.dataset.leagues = leagues.join();
            bar.innerHTML = leagues.map(l =>
                '<button type="button" class="chip chip-sm" data-score-league="' + esc(l) + '">' + esc(l) + '</button>').join('');
        }
        $$('[data-score-league]', bar).forEach(b => b.setAttribute('aria-pressed', String(b.dataset.scoreLeague === shownLeague)));
        // Your teams first, then live, then upcoming; finished games go to the bottom
        const yours = (g) => (g.slugs.some(s => mine.includes(s)) ? 0 : 1);
        const shown = games.filter(g => g.league === shownLeague).sort((x, y) =>
            (x.state === 'post') - (y.state === 'post') || yours(x) - yours(y) ||
            rank[x.state] - rank[y.state] || x.start - y.start);
        drawCards($('[data-score-cards]', wrap), shown);
        $('[data-scores-empty]', wrap).hidden = shown.length > 0;
        if (window.radioPlayer && window.radioPlayer.renderButtons) window.radioPlayer.renderButtons();
    }

    // Station rows (Home favorites, Stations tab): "● Game on: X at Y" while that station carries a live game
    function applyStationSubs() {
        const live = lastScoreGames.filter(g => g.state === 'in');
        $$('[data-station-sub]').forEach(el => {
            if (el.dataset.orig == null) el.dataset.orig = el.textContent;
            const id = el.dataset.stationSub;
            const g = live.find(x => x.slugs.some(slug => (team(slug).stations || []).includes(id)));
            el.classList.toggle('is-live', !!g);
            el.textContent = g ? '● Game on: ' + g.away.name + ' at ' + g.home.name : el.dataset.orig;
            const btn = el.closest('.play-station-btn');
            if (btn && g) btn.dataset.team = g.slugs.find(slug => (team(slug).stations || []).includes(id));
        });
    }

    async function renderScores(token) {
        const week = $('[data-week-games]');
        if (!week && !$('[data-scores]') && !$('[data-station-sub]')) return [];
        const games = week ? await leagueGames(week.dataset.weekGames, true).catch(() => []) : await todayAllGames();
        if (token !== renderToken) return [];
        lastScoreGames = games;
        drawScores();
        applyStationSubs();
        return games;
    }

    document.addEventListener('click', (e) => {
        const chip = e.target.closest('[data-score-league]');
        if (!chip) return;
        if (chip.getAttribute('aria-pressed') === 'true') return;
        scoreLeague = chip.dataset.scoreLeague;
        try { localStorage.setItem(LEAGUE_KEY, scoreLeague); } catch (e) { /* private mode */ }
        drawScores();
        const list = $('[data-scores-scroll]');
        if (list) list.scrollTop = 0;
    });

    document.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-week-more]');
        if (!btn) return;
        weekWrap = btn.closest('[data-week-games]');
        drawScores();
        const next = $$('.play-circle', weekWrap)[WEEK_SHORT];
        if (next) next.focus({ preventScroll: true });
    });

    // Station name in a card's corner: open the tuner without playing (one card at a time)
    document.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-tuner-open]');
        if (!btn) return;
        openGame = btn.dataset.tunerOpen;
        drawScores();
        const arrow = $$('[data-tune]').find(b => b.dataset.game === openGame);
        if (arrow) arrow.focus({ preventScroll: true });
    });

    // Tuner arrows: if this game is playing, switch right away; otherwise only select
    document.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-tune]');
        if (!btn) return;
        const { game, tune } = btn.dataset;
        const g = lastScoreGames.find(x => x.id === game);
        if (!g) return;
        const st = shownStation(g);
        const x = st.all[st.index + Number(tune)];
        if (!x) return;
        const playing = playingIn(st.all);
        picks[g.id] = x.id;
        if (playing) window.radioPlayer.play(x.id, x.slug);
        drawScores();
        // The card was redrawn: keep keyboard focus on the same arrow, or the other one at the end of the list
        const arrows = $$('[data-tune]').filter(b => b.dataset.game === game);
        const again = arrows.find(b => b.dataset.tune === tune) || arrows[0];
        if (again) again.focus({ preventScroll: true });
    });

    // The player started, stopped or changed station (here, mini-player, favorites): show it on the cards too
    function syncTuners() {
        // Once a game opened from its corner is playing, its tuner closes with the player
        const opened = openGame && lastScoreGames.find(x => x.id === openGame);
        if (opened && playingIn(gameStations(opened).all)) openGame = null;
        const stale = $$('[data-tuned]').some(el => {
            const g = lastScoreGames.find(x => x.id === el.dataset.tuned);
            if (!g) return false;
            const st = shownStation(g);
            return st.current.id !== el.dataset.station || String(tunerOpen(g, st.all)) !== el.dataset.open;
        });
        if (stale) drawScores();
    }

    async function renderTeamGames(token) {
        const wrap = $('[data-team-games]');
        if (!wrap) return [];
        const t = team(wrap.dataset.teamGames);
        if (!t) return [];
        const [today, nl] = await Promise.all([todayGame(t).catch(() => null), nextAndLast(t).catch(() => ({}))]);
        if (token !== renderToken) return [];
        const main = today && today.state !== 'post' ? today : nl.next;
        const last = today && today.state === 'post' ? today : nl.last;
        if (!main && !last) { wrap.hidden = true; return []; }
        const label = main ? (main.state === 'in' ? 'Live now' : (isToday(main.start) ? 'Today' : 'Next game')) : '';
        wrap.innerHTML =
            (main ? '<div class="game-card' + (main.state === 'in' ? ' is-live' : '') + '"><span class="eyebrow">' + esc(label) + '</span>' + matchup(main) + '</div>' : '') +
            (last ? '<ul class="row-list"><li><span class="row-main"><span class="row-title">' +
                esc(last.us.name + ' ' + (last.us.score ?? '') + ' · ' + last.them.name + ' ' + (last.them.score ?? '')) +
                '</span><span class="row-sub">Last game · ' + esc(last.start.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })) + '</span></span></li></ul>' : '');
        wrap.hidden = false;
        if (window.radioPlayer && window.radioPlayer.renderButtons) window.radioPlayer.renderButtons();
        return [today, main];
    }

    let playerGame = null;
    async function renderPlayerScore(token) {
        const p = window.radioPlayer;
        const t = p && team(p.teamSlug);
        const g = t ? await todayGame(t).catch(() => null) : null;
        if (token !== renderToken) return [];
        playerGame = g;
        applyPlayerScore();
        return [g];
    }

    // Called after every player render (main.js rewrites the status line each time)
    function applyPlayerScore() {
        const panel = $('[data-player-score]');
        const p = window.radioPlayer;
        const g = playerGame;
        const relevant = g && p && p.stationId && (g.state !== 'post' || isToday(g.start));
        if (panel) {
            panel.hidden = !relevant;
            if (relevant) panel.innerHTML = matchup(g);
        }
        // Live or just finished: show the score line in the app, on the lock screen and in the car
        if (!relevant || g.state === 'pre') return;
        const line = scoreLine(g);
        if (p.status === 'live') $$('[data-player-status]').forEach(el => { el.textContent = line; });
        const ms = 'mediaSession' in navigator ? navigator.mediaSession : null;
        if (ms && ms.metadata && window.MediaMetadata && ms.metadata.artist !== line) {
            // Assign a new object: some phones and car systems ignore edits to the existing one
            const old = ms.metadata;
            try {
                ms.metadata = new MediaMetadata({ title: old.title, artist: line, album: old.album, artwork: Array.from(old.artwork || []) });
            } catch (e) { /* metadata is optional */ }
        }
    }

    // ---------- Update loop ----------
    async function update() {
        const token = ++renderToken;
        try {
            const lists = await Promise.all([renderScores(token), renderTeamGames(token), renderPlayerScore(token)]);
            const games = lists.flat().filter(Boolean);
            lastTodayTtl = liveTtl(games);
        } catch (e) { /* scores are optional */ }
    }

    document.addEventListener('ffr:page', update);
    let checkedSlug = null;
    document.addEventListener('ffr:player', () => {
        const p = window.radioPlayer;
        const slug = p && p.teamSlug;
        if (slug !== checkedSlug) { checkedSlug = slug; playerGame = null; update(); }
        syncTuners();
        applyPlayerScore();
    });
    // Keep refreshing while the page is on screen, or while the radio is playing
    // with the phone locked or in the car (the lock screen and car display show the score).
    const listening = () => !!(window.radioPlayer && (window.radioPlayer.status === 'live' || window.radioPlayer.status === 'loading'));
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') update(); });
    setInterval(() => { if (document.visibilityState === 'visible' || listening()) update(); }, POLL_EVERY);

    update();
})();
