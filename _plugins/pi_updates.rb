# Applies the Raspberry Pi checker's station updates when the site is built.
#
# The Pi writes pi_updates.json on the `pi-data` branch; the GitHub workflow copies it to .pi_updates.json before
# the build. Without that file (on a computer, for example) nothing changes. Anything unexpected in it is skipped, so
# it can never stop the site from building.
#
# For each station of a team, the most recent date wins between teams.yml and the Pi. To keep the Pi away from a
# station, add `pin: true` to its line in teams.yml. Canadian stations are never blocked or hidden by the Pi.
require "json"
require "date"

module FreeFanRadio
  class PiUpdates < Jekyll::Generator
    safe true
    priority :highest # before team_pages.rb

    FILE = ".pi_updates.json"
    DAY = /\A20\d\d-\d\d-\d\d\z/
    ID = /\A[a-z0-9]{4,14}\z/
    CANADA = /, (ON|QC|BC|AB|SK|MB|NB|NS|PE|NL|YT|NT|NU)\z/

    def generate(site)
      path = File.join(site.source, FILE)
      return unless File.file?(path)
      updates = JSON.parse(File.read(path, encoding: "utf-8"))
      raise "unknown version" unless updates["version"] == 1
      @site = site
      @stations = site.collections["stations"].docs.to_h { |d| [d.data["station_id"], d] }
      added = add_stations(updates["stations"])
      links = apply_links(updates["links"])
      down = hide_down(updates["down"])
      Jekyll.logger.info "Pi updates:", "#{added} stations added, #{links} links, #{down} hidden"
    rescue StandardError => e
      Jekyll.logger.warn "Pi updates:", "ignored (#{e.class}: #{e.message[0, 120]})"
    end

    private

    def add_stations(list)
      Array(list).count do |s|
        next false unless s.is_a?(Hash) && s["id"].to_s.match?(ID) && !@stations[s["id"]]
        next false unless s["title"].to_s.match?(/\A[A-Za-z0-9 .&'-]{4,50}\z/)
        next false unless s["frequency"].to_s.match?(/\A\d{2,4}(\.\d)? (AM|FM)\z/)
        next false unless s["location"].to_s.match?(/\A[A-Za-z .,'-]{0,50}\z/)
        next false unless s["stream"].to_s.match?(%r{\Ahttps://[A-Za-z0-9.-]+(:\d+)?/[A-Za-z0-9_./-]*(\?[A-Za-z0-9_=&.-]*)?\z})
        create(s)
        true
      end
    end

    def create(s)
      collection = @site.collections["stations"]
      name = s["title"].downcase.gsub(".", "").gsub(/[^a-z0-9]+/, "-").gsub(/\A-|-\z/, "")
      doc = Jekyll::Document.new(File.join(collection.directory, "#{name}.md"), :site => @site, :collection => collection)
      doc.data.merge!(@site.frontmatter_defaults.all(doc.relative_path, :stations))
      doc.data.merge!(
        "layout" => "station", "hidden" => false, "slug" => name, "station_id" => s["id"], "title" => s["title"],
        "frequency" => s["frequency"], "location" => s["location"], "genre" => "Local radio / Sports",
        "category" => "sports", "stream_url" => s["stream"], "teams" => []
      )
      collection.docs << doc
      @stations[s["id"]] = doc
    end

    def apply_links(links)
      teams = (@site.data["teams"] || []).to_h { |t| [t["slug"], t] }
      count = 0
      (links || {}).each do |slug, stations|
        team = teams[slug] or next
        stations.each do |id, state|
          doc = @stations[id] or next
          key, day = state.first
          next unless %w(heard blocked off).include?(key) && day.to_s.match?(DAY)
          next if key != "heard" && doc.data["location"].to_s.match?(CANADA)
          entry = (team["stations"] ||= []).find { |e| e["id"] == id }
          next if entry && entry["pin"]
          unless entry
            next unless key == "heard"
            team["stations"] << (entry = { "id" => id })
          end
          day = Date.parse(day)
          mine = [entry["heard"], entry["blocked"]].compact.map { |d| Date.parse(d.to_s) }.max
          next if mine && mine > day
          entry.delete("heard")
          entry.delete("blocked")
          entry[key == "heard" ? "heard" : "blocked"] = day
          count += 1
          describe(doc, team) if key == "heard"
        end
      end
      count
    end

    # A station added by the Pi gets its text from the teams it carries
    def describe(doc, team)
      return if doc.content && !doc.data["pi_teams"]
      (doc.data["pi_teams"] ||= []) << team["name"]
      doc.data["teams"] = doc.data["pi_teams"]
      names = doc.data["pi_teams"].join(" and ")
      doc.data["description"] = "Radio station carrying #{names} games"
      doc.content = "## About #{doc.data['title']}\n\n#{doc.data['title']} carries #{names} games.\n"
    end

    # No answer for several days: not offered anywhere, but still listed in /api/stations.json so the Pi keeps trying
    def hide_down(down)
      ids = (down || {}).select do |id, day|
        doc = @stations[id]
        doc && day.to_s.match?(DAY) && !doc.data["location"].to_s.match?(CANADA)
      end
      if ids.size > @stations.size / 5
        Jekyll.logger.warn "Pi updates:", "#{ids.size} stations down looks wrong, none hidden"
        return 0
      end
      ids.each do |id, day|
        @stations[id].data.merge!("hidden" => true, "down" => day)
        (@site.data["teams"] || []).each do |t|
          (t["stations"] || []).each { |e| e["blocked"] ||= Date.parse(day) if e["id"] == id && !e["pin"] }
        end
      end
      ids.size
    end
  end
end
