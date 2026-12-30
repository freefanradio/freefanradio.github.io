# Pages kept out of Google (noindex, and left out of sitemap.xml). They still work on the site.
#   - US station pages: one repeated sentence each. Add `search: true` to a station to keep it in Google.
#   - US teams with no station to play and nothing else to say (no note).
# A team that gets a station back (Pi checker) returns by itself at the next publish.
module FreeFanRadio
  class SearchVisibility < Jekyll::Generator
    safe true
    priority :low # after pi_updates.rb and team_pages.rb

    PROVINCES = %w(ON QC AB BC MB SK NS NB NL PE YT NT NU).freeze

    def generate(site)
      stations = site.collections["stations"].docs.reject { |d| d.data["search"] || canadian?(d) }
      teams = site.pages.select { |p| (t = p.data["team"]) && t["note"].nil? && (t["stations"] || []).none? { |s| s["id"] } }
      (stations + teams).each { |p| p.data["search_hidden"] = true }
      Jekyll.logger.info "Search:", "#{stations.size} stations and #{teams.size} teams kept out of Google"
    end

    private

    def canadian?(doc)
      PROVINCES.include?(doc.data["location"].to_s.split(", ").last)
    end
  end
end
