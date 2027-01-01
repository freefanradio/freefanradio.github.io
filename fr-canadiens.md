---
layout: default
html_lang: fr
lang: fr
title: "Canadiens à la radio en direct : 98.5 et TSN 690"
description: "À quel poste est le match des Canadiens ce soir ? Écoutez tous les matchs en direct au 98.5 FM en français ou à TSN 690 en anglais. Gratuit, sans inscription."
permalink: /fr/canadiens/
alternates:
  en: /teams/montreal-canadiens/
  fr: /fr/canadiens/
---
{%- assign team = site.data.teams | where: "slug", "montreal-canadiens" | first %}
<article class="team-page" lang="fr">
    <header class="page-header">
        <span class="eyebrow">LNH · Montréal</span>
        <h1>Les Canadiens à la radio en direct</h1>
        <p class="page-description">Écoutez les matchs des Canadiens de Montréal gratuitement, où que vous soyez.</p>
    </header>

    <section class="section">
        <h2 class="section-title">Écouter en direct</h2>
        <div class="stations-grid">
            {%- assign fr_first = team.stations | where: "lang", "fr" %}
            {%- assign stations = fr_first | concat: team.stations | uniq %}
            {%- for s in stations %}
            {%- assign st = site.stations | where: "station_id", s.id | first %}
            {%- if s.id and st %}
            <div class="station-card">
                <div class="station-card-top">
                    <h3 class="station-card-name"><a href="{{ st.url | relative_url }}">{{ st.title }}</a></h3>
                    <span class="badge badge-muted">{% if s.lang == "fr" %}Français{% else %}Anglais{% endif %}</span>
                </div>
                <button type="button" class="btn btn-primary btn-lg btn-block play-station-btn" data-station-id="{{ s.id }}" data-team="{{ team.slug }}">
                    <svg class="i-play" width="22" height="22" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M7 4.5v15l13-7.5z"/></svg>
                    <span>Écouter en direct</span>
                </button>
            </div>
            {%- endif %}
            {%- endfor %}
        </div>
    </section>

    <section class="section">
        <h2 class="section-title">À quel poste est le match des Canadiens ce soir ?</h2>
        <p>Tous les matchs des Canadiens sont à la radio : en français au 98.5 FM Montréal et en anglais à TSN 690.</p>
    </section>

    {% include upcoming-games.html team=team lang="fr" %}

    <p class="note section">Le poste diffuse une autre émission pendant le match ? Certains matchs ne peuvent pas toujours être offerts en ligne. Essayez l'autre poste.</p>
    <p class="section"><a class="chip" href="{{ '/teams/montreal-canadiens/' | relative_url }}" hreflang="en" lang="en">English version</a></p>
</article>
