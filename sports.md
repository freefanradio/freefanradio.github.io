---
layout: page
title: "Sports Radio Stations"
description: "Every sports radio station you can stream on FreeFanRadio.ca, A to Z, in English and French, with one-tap live play."
permalink: /sports/
---
{%- assign stations = site.stations | where_exp: "s", "s.hidden != true" | sort: "title" -%}
<div data-station-search>
    <label class="search-box">
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg>
        <span class="visually-hidden">Search stations</span>
        <input type="search" data-station-input placeholder="Station, city or frequency" autocomplete="off" enterkeyhint="search">
    </label>
    <div class="chips league-chips" role="group" aria-label="Filter by language">
        <button type="button" class="chip" data-lang-filter="" aria-pressed="true">All</button>
        <button type="button" class="chip" data-lang-filter="en" aria-pressed="false">English</button>
        <button type="button" class="chip" data-lang-filter="fr" aria-pressed="false">Français</button>
    </div>
    <ul class="row-list station-list" data-fav-sort>
        {%- for s in stations %}
        <li class="station-row" data-search="{{ s.title | downcase }} {{ s.location | downcase }} {{ s.frequency | downcase }}" data-lang="{% if s.lang == 'fr' %}fr{% else %}en{% endif %}" data-stations="{{ s.station_id }}">
            <button type="button" class="row-main station-play play-station-btn" data-station-id="{{ s.station_id }}" aria-label="Play {{ s.title }}">
                <span class="row-title"><span class="eq" aria-hidden="true"><i></i><i></i><i></i></span>{{ s.title }}{% if s.lang == 'fr' %} <span class="badge badge-muted">FR</span>{% endif %}</span>
                <span class="row-sub" data-station-sub="{{ s.station_id }}">{{ s.location }} · {{ s.genre }}</span>
            </button>
            {%- include star-button.html id=s.station_id name=s.title %}
        </li>
        {%- endfor %}
    </ul>
    <p class="muted" data-search-empty hidden>No station found. Try a city or a frequency.</p>
</div>

<p class="muted small section">Station pages:
{%- for s in stations %} <a href="{{ s.url | relative_url }}">{{ s.title }}</a>{% unless forloop.last %} ·{% endunless %}{% endfor %}</p>
