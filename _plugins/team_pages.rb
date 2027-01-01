# Generates one page per team in _data/teams.yml at /teams/<slug>/.
# First it sorts each team's stations for the whole site: blocked ones move to `blocked_stations`
# (not offered in Canada), then stations heard with the team's game come before the others.
# `us_stations` = the blocked ones that may still work in the United States: visitors there get them last
# (see "Country" in assets/js/main.js). Canadian stations are left out: theirs are blocks made for everyone.
module FreeFanRadio
  class TeamPageGenerator < Jekyll::Generator
    safe true
    priority :high

    PROVINCES = %w(ON QC BC AB SK MB NB NS PE NL YT NT NU)

    def generate(site)
      docs = site.collections["stations"].docs.map { |d| [d.data["station_id"], d.data] }.to_h
      (site.data["teams"] || []).each do |team|
        blocked, offered = (team["stations"] || []).partition { |s| s["blocked"] }
        heard, others = offered.partition { |s| s["heard"] }
        team["blocked_stations"] = blocked
        team["stations"] = heard + others
        team["us_stations"] = blocked.select do |s|
          d = s["id"] && docs[s["id"]]
          d && d["stream_url"] && !d["down"] && !PROVINCES.include?(d["location"].to_s.split(", ").last)
        end
        page = Jekyll::PageWithoutAFile.new(site, site.source, "teams/#{team['slug']}", "index.html")
        page.content = ""
        page.data.merge!(
          "layout" => "team",
          "team" => team,
          "title" => "#{team['name']} Radio in Canada",
          "description" => "How to listen to #{team['name']} games on the radio in Canada: stations, live streams#{team['stations'].any? { |s| s['lang'] == 'fr' } ? ', French broadcast' : ''} and tips."
        )
        if (site.data["radio_games"] || {})[team["slug"]]
          short = (team["aka"] || []).first || team["name"]
          page.data["description"] = "Which radio station has the #{short} game tonight? See the station for every game and listen live, free, from anywhere in Canada."
        end
        if team["about"]
          page.data["description"] = "What radio station is the #{team["name"].split.last} game on tonight? #{team["about"].split(/(?<=\.) /).first} Listen live, free."
        end
        page.data["alternates"] = { "en" => "/teams/#{team["slug"]}/", "fr" => team["fr_page"] } if team["fr_page"]
        site.pages << page
      end
    end
  end
end
