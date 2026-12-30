---
layout: page
title: "NFL Radio in Canada: Listen to Games Live"
description: "Listen to NFL games live on the radio from anywhere in Canada. See this week's games, pick a station and press play. Free, no sign-up."
permalink: /nfl/
---

{% comment %} This week's games, filled in by scores.js. Stays hidden when there are none. {% endcomment %}
<section class="section" data-week-games="NFL" hidden>
    <h2>This week's NFL games on the radio</h2>
    <div class="score-cards week-cards" data-week-cards></div>
    <button type="button" class="chip week-more" data-week-more hidden></button>
</section>

## NFL radio stations by team

{% include team-list.html league="NFL" heard_first=true %}

## Good to know

### Why do I hear another show during the game?
NFL games aren't always allowed on a station's online stream, so it may play something else. Try the team's other station, or a station of the team they're playing.

### Can I hear the Bills on Canadian radio?
Yes. The Bills Radio Network has stations in Toronto, Montreal and Ottawa. If the online stream switches to another show, the AM signal still carries the game. See the [Bills page](/teams/buffalo-bills/).

### Looking for the CFL or college football?
Those teams are on the [football page](/football/).
