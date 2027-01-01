# Version numbers that let an open or installed app update itself (see "App updates" in assets/js/main.js).
#   code: changes when the scripts, the styles or the page frame change. The app reloads when nothing is playing.
#   data: changes when the stations or teams change (teams.yml, radio_games.yml, _stations, Pi checker). The app swaps the list, no reload.
require "digest"
require "json"

module FreeFanRadio
  class AppVersion < Jekyll::Generator
    safe true
    priority :lowest # after pi_updates.rb and team_pages.rb

    CODE = ["assets/js/*.js", "assets/css/*", "_layouts/default.html", "_includes/stations-data.html", "_includes/app-*.html"]
    STATION = %w(station_id title stream_url frequency location lang genre)
    TEAM = %w(slug name league abbr tsdb espn_id city)

    def generate(site)
      files = CODE.flat_map { |glob| Dir.glob(File.join(site.source, glob)) }.sort
      code = files.map { |f| File.read(f, encoding: "utf-8") } << site.config["navigation"].to_json
      stations = site.collections["stations"].docs.map { |d| STATION.map { |k| d.data[k] } << d.url }.sort_by { |s| s.first.to_s }
      teams = (site.data["teams"] || []).map do |t|
        TEAM.map { |k| t[k] } << (t["stations"] || []).select { |s| s["id"] }.map { |s| [s["id"], s["lang"]] } <<
          (t["us_stations"] || []).map { |s| s["id"] } << (site.data["radio_games"] || {})[t["slug"]]
      end
      site.data["app_version"] = { "code" => short(code), "data" => short([stations, teams]) }
    end

    private

    def short(value)
      Digest::SHA256.hexdigest(value.to_json)[0, 10]
    end
  end
end
