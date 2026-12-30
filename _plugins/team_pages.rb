# Generates one page per team in _data/teams.yml at /teams/<slug>/.
# First it sorts each team's stations for the whole site: blocked ones move to `blocked_stations`
# (never offered), then stations heard with the team's game come before the others.
module FreeFanRadio
  class TeamPageGenerator < Jekyll::Generator
    safe true
    priority :high

    def generate(site)
      (site.data["teams"] || []).each do |team|
        blocked, offered = (team["stations"] || []).partition { |s| s["blocked"] }
        heard, others = offered.partition { |s| s["heard"] }
        team["blocked_stations"] = blocked
        team["stations"] = heard + others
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
