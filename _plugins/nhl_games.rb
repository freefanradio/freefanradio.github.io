# Upcoming games of the Canadian NHL teams, read from the NHL's public schedule at each build
# (site.data["nhl_games"][slug], shown by _includes/upcoming-games.html).
# Nothing to maintain: moved games and new seasons follow by themselves. If the NHL doesn't answer,
# the last schedule read is used; without one, the pages simply don't list the games.
# Toronto isn't here: its games are split between two stations, see _data/radio_games.yml.
require "json"
require "net/http"
require "time"

module FreeFanRadio
  class NhlGames < Jekyll::Generator
    safe true
    priority :high

    URL = ENV["NHL_API"] || "https://api-web.nhle.com/v1/club-schedule-season/%s/now"
    TEAMS = {
      "montreal-canadiens" => ["MTL", "ET"], "ottawa-senators" => ["OTT", "ET"], "winnipeg-jets" => ["WPG", "CT"],
      "calgary-flames" => ["CGY", "MT"], "edmonton-oilers" => ["EDM", "MT"], "vancouver-canucks" => ["VAN", "PT"]
    }.freeze
    FINISHED = 4 * 3600 # same as in radio-games.js

    def generate(site)
      cache = Jekyll::Cache.new("FreeFanRadio::NhlGames")
      site.data["nhl_games"] = {}
      TEAMS.each do |slug, (code, zone)|
        games = read(cache, code)
        next if games.nil?
        list = upcoming(games, code, zone, site.time)
        site.data["nhl_games"][slug] = { "zone" => zone, "games" => list } if list.any?
      rescue StandardError => e
        Jekyll.logger.warn "NHL games:", "#{code} skipped (#{e.class}: #{e.message})"
      end
      Jekyll.logger.info "NHL games:", "schedule read for #{site.data["nhl_games"].size} of #{TEAMS.size} teams"
    end

    private

    # The schedule is asked again after 30 minutes (a local preview rebuilds often)
    def read(cache, code)
      saved = cache.key?(code) ? cache[code] : nil
      return saved["games"] if saved && Time.now.to_i - saved["at"] < 1800
      games = fetch(URI(format(URL, code)))
      cache[code] = { "at" => Time.now.to_i, "games" => games }
      games
    rescue StandardError => e
      Jekyll.logger.warn "NHL games:", "#{code} not read (#{e.class}: #{e.message})"
      saved && saved["games"]
    end

    def fetch(uri, redirects = 3)
      res = Net::HTTP.start(uri.host, uri.port, use_ssl: uri.scheme == "https", open_timeout: 5, read_timeout: 10) { |http| http.get(uri.request_uri) }
      return fetch(URI.join(uri, res["location"]), redirects - 1) if res.is_a?(Net::HTTPRedirection) && redirects.positive?
      raise "HTTP #{res.code}" unless res.is_a?(Net::HTTPSuccess)
      JSON.parse(res.body).fetch("games").map do |g|
        g.slice("gameType", "gameDate", "startTimeUTC", "gameScheduleState", "neutralSite", "venueUTCOffset", "easternUTCOffset")
         .merge("home" => side(g["homeTeam"]), "away" => side(g["awayTeam"]))
      end
    end

    def side(team)
      city = team.dig("placeName", "default").to_s.sub("Montréal", "Montreal")
      nick = team.fetch("commonName")
      { "code" => team["abbrev"], "name" => "#{city} #{nick["default"]}",
        "fr" => "#{nick["fr"] || nick["default"]} #{team.dig("placeNameWithPreposition", "fr")}".strip }
    end

    # Regular season and playoffs, in the team's local time
    def upcoming(games, code, zone, now)
      home_games = games.select { |g| g["home"]["code"] == code && !g["neutralSite"] }
      games.select { |g| [2, 3].include?(g["gameType"]) && g["gameScheduleState"] == "OK" }.filter_map do |g|
        start = Time.parse(g["startTimeUTC"])
        next if start + FINISHED < now
        near = home_games.min_by { |h| (Time.parse(h["startTimeUTC"]) - start).abs }
        offset = zone == "ET" ? g["easternUTCOffset"] : near && near["venueUTCOffset"]
        next unless offset
        home = g["home"]["code"] == code
        other = home ? g["away"] : g["home"]
        { "start" => start.getlocal(offset).iso8601, "home" => home, "name" => other["name"], "fr" => other["fr"] }
      end.sort_by { |g| Time.parse(g["start"]) }
    end
  end
end
