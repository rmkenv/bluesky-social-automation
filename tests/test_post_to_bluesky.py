import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import post_to_bluesky as p  # noqa: E402


def test_sanitize_keeps_tags_that_old_substring_check_rejected():
    assert p.sanitize_tag("RenewableEnergy") == "RenewableEnergy"   # contains "new"
    assert p.sanitize_tag("GreenhouseGases") == "GreenhouseGases"   # contains "use"
    assert p.sanitize_tag("Snowfall") == "Snowfall"                 # contains "now"


def test_sanitize_cleans_model_output():
    assert p.sanitize_tag(" #climate action ") == "ClimateAction"
    assert p.sanitize_tag('"NetZero"') == "NetZero"
    assert p.sanitize_tag("IPCC") == "IPCC"
    assert p.sanitize_tag("ClimateNews") is None
    assert p.sanitize_tag("2026") is None
    assert p.sanitize_tag("") is None


def test_finalize_always_three_unique():
    assert len(p.finalize_tags([])) == 3
    tags = p.finalize_tags(["NetZero", "netzero", "News"])
    assert tags[0] == "NetZero" and len(tags) == 3 and len({t.lower() for t in tags}) == 3


def test_basic_hashtags_prefers_phrases():
    tags = p.basic_hashtags("Sea level rise threatens coast as fossil fuel use grows", "")
    assert tags[:2] == ["SeaLevelRise", "FossilFuels"]


def test_build_post_facets_and_length():
    title = "Émissions — très long titre 🌍 " * 20
    link = "https://example.com/a"
    tb = p.build_post(title, link, ["NetZero", "Heatwave", "ClimateAction"])
    text, facets = tb.build_text(), tb.build_facets()
    assert len(text) <= p.MAX_GRAPHEMES
    raw = text.encode("utf-8")
    spans = [raw[f.index.byte_start:f.index.byte_end].decode() for f in facets]
    assert spans == ["Read more", "#NetZero", "#Heatwave", "#ClimateAction"]
    assert facets[0].features[0].uri == link


def test_prune_keeps_recent_and_undated():
    now = datetime.now(timezone.utc)
    data = {
        "old": {"date_posted": (now - timedelta(days=400)).isoformat()},
        "new": {"date_posted": now.isoformat()},
        "naive": {"date_posted": "2099-01-01T00:00:00"},
        "bad": {"date_posted": "?"},
    }
    assert set(p.prune_posted_entries(data, 120)) == {"new", "naive", "bad"}


def test_prune_never_drops_links_still_in_feed():
    old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    data = {"infeed": {"date_posted": old}, "gone": {"date_posted": old}}
    assert set(p.prune_posted_entries(data, 120, keep_keys={"infeed"})) == {"infeed"}


# --- LLM providers -----------------------------------------------------------

class FakeResponse:
    def __init__(self, status=200, content="CoralReefs,OceanHeat,MarineLife"):
        self.status_code, self.ok, self.text = status, status < 400, "model not found"
        self._content = content

    def json(self):
        return {"message": {"role": "assistant", "content": self._content}}


def set_env(monkeypatch, **values):
    for name in ("GEMINI_API_KEY", "GEMINI_MODEL", "OLLAMA_API_KEY", "OLLAMA_MODEL", "LLM_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def fake_gemini(monkeypatch, call):
    monkeypatch.setitem(p.LLM_PROVIDERS, "gemini", p.LLM_PROVIDERS["gemini"][:4] + (call,))


def test_ollama_request_and_tags(monkeypatch):
    # Unset GitHub variables reach the script as empty strings.
    set_env(monkeypatch, OLLAMA_API_KEY="k", OLLAMA_MODEL="", LLM_PROVIDER="", GEMINI_API_KEY="")
    calls = []
    monkeypatch.setattr(p.requests, "post", lambda url, **kw: calls.append((url, kw)) or FakeResponse())
    assert p.generate_hashtags("Reef bleaching", "") == ["CoralReefs", "OceanHeat", "MarineLife"]
    url, kw = calls[0]
    assert url == "https://ollama.com/api/chat"
    assert kw["headers"]["Authorization"] == "Bearer k"
    assert kw["json"]["model"] == "gpt-oss:20b" and kw["json"]["stream"] is False


def test_provider_order(monkeypatch):
    set_env(monkeypatch)
    assert p.provider_order() == ["gemini", "ollama"]
    monkeypatch.setenv("LLM_PROVIDER", " Ollama ")
    assert p.provider_order() == ["ollama", "gemini"]
    monkeypatch.setenv("LLM_PROVIDER", "nope")
    assert p.provider_order() == ["gemini", "ollama"]


def test_ollama_backs_up_gemini(monkeypatch):
    set_env(monkeypatch, GEMINI_API_KEY="g", OLLAMA_API_KEY="k")

    def fail(*args):
        raise RuntimeError("quota")

    fake_gemini(monkeypatch, fail)
    monkeypatch.setattr(p.requests, "post", lambda url, **kw: FakeResponse())
    assert p.llm_hashtags("t", "d") == ["CoralReefs", "OceanHeat", "MarineLife"]


def test_gemini_backs_up_ollama(monkeypatch):
    set_env(monkeypatch, GEMINI_API_KEY="g", OLLAMA_API_KEY="k", LLM_PROVIDER="ollama")
    fake_gemini(monkeypatch, lambda *args: "NetZero")
    monkeypatch.setattr(p.requests, "post", lambda url, **kw: FakeResponse(status=404))
    assert p.llm_hashtags("t", "d") == ["NetZero"]


def test_keyword_fallback_when_llms_fail_or_have_no_key(monkeypatch):
    set_env(monkeypatch)
    assert p.llm_hashtags("t", "d") is None
    monkeypatch.setenv("OLLAMA_API_KEY", "k")
    monkeypatch.setattr(p.requests, "post", lambda url, **kw: FakeResponse(content=""))
    assert p.generate_hashtags("Methane leak", "")[0] == "Methane"


# --- Feeds -------------------------------------------------------------------

def test_energy_filter_on_real_headlines():
    feed = {"filter": p.ENERGY_FILTER}
    for title in ("Why building energy strategies fail when electricity monitoring stops at the main meter",
                  "Meta gets 7 Louisiana gas plants approved for data centers",
                  "New York court allows state to accelerate high-GWP refrigerant phase-out"):
        assert p.matches_filter(feed, {"title": title}), title
    for title in ("Krispy Kreme shrinks the store, keeps the glaze waterfall",
                  "Tucson USD to close 3 schools in 2028-29",
                  "Employers scale food pantry budgets to meet rising attendance"):
        assert not p.matches_filter(feed, {"title": title}), title
    assert p.matches_filter({}, {"title": "Anything"})


def test_energy_hashtags():
    assert p.basic_hashtags("Untagged story", "", p.ENERGY_MANAGEMENT_HASHTAGS) == [
        "EnergyManagement", "EnergyEfficiency", "Facilities"]
    assert p.basic_hashtags("Washington State passes heat pump-forward commercial energy code", "",
                            p.ENERGY_HASHTAGS)[:2] == ["EnergyCodes", "HeatPumps"]
    for tags in (p.CLIMATE_HASHTAGS, p.ENERGY_HASHTAGS, p.ENERGY_MANAGEMENT_HASHTAGS):
        assert [p.sanitize_tag(t) for t in tags] == tags


def test_main_filters_and_skips_duplicate_headlines(monkeypatch, capsys):
    set_env(monkeypatch)
    monkeypatch.setenv("DRY_RUN", "1")
    monkeypatch.delenv("MAX_POSTS_PER_RUN", raising=False)
    monkeypatch.setattr(p, "load_posted_entries", lambda: {
        "x": {"title": "Already posted energy story", "date_posted": datetime.now(timezone.utc).isoformat()}})
    titles = ["Grid Energy Deal", "Already Posted Energy Story", "Donut shop opens"]

    def fake_feed(url):
        return p.feedparser.FeedParserDict(entries=[{"title": t, "link": f"{url}{i}"} for i, t in enumerate(titles)])

    monkeypatch.setattr(p, "fetch_feed", fake_feed)
    monkeypatch.setattr(p, "FEEDS", [
        {"url": "https://a.test/", "topic": "energy", "hashtags": p.ENERGY_HASHTAGS, "filter": p.ENERGY_FILTER},
        {"url": "https://b.test/", "topic": "energy", "hashtags": p.ENERGY_HASHTAGS, "filter": p.ENERGY_FILTER}])
    assert p.main() == 0
    out = capsys.readouterr().out
    assert out.count("> Grid Energy Deal") == 1
    assert "> Already" not in out and "> Donut" not in out


# --- Random timing -----------------------------------------------------------

def test_random_offsets_stay_in_window():
    offsets = p.random_offsets(50, 45)
    assert offsets == sorted(offsets) and len(set(offsets)) > 1
    assert 0 <= offsets[0] and offsets[-1] <= 45 * 60
    assert p.random_offsets(2, 0) == [0, 0]
    assert p.random_offsets(0, 45) == []


def test_live_run_waits_for_each_random_time(monkeypatch):
    import atproto

    class FakeClient:
        def login(self, *args):
            pass

        def send_post(self, **kwargs):
            sent.append(clock[0])
            return type("Response", (), {"uri": "at://x"})()

    clock, sent = [0.0], []
    set_env(monkeypatch, BLUESKY_HANDLE="h", BLUESKY_PASSWORD="x", POST_WINDOW_MINUTES="45")
    for name in ("DRY_RUN", "MAX_POSTS_PER_RUN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(atproto, "Client", FakeClient)
    monkeypatch.setattr(p, "load_posted_entries", dict)
    monkeypatch.setattr(p, "save_posted_entries", lambda posted: None)
    monkeypatch.setattr(p, "build_link_card", lambda *args: None)
    monkeypatch.setattr(p, "random_offsets", lambda n, window: [600, 1500][:n] if window == 45 else None)
    monkeypatch.setattr(p.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(p.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(p, "FEEDS", [{"url": "https://a.test/", "topic": "energy", "hashtags": p.ENERGY_HASHTAGS}])
    monkeypatch.setattr(p, "fetch_feed", lambda url: p.feedparser.FeedParserDict(
        entries=[{"title": f"Story {i}", "link": f"{url}{i}"} for i in range(4)]))
    assert p.main() == 0
    assert sent == [600, 1500]


# --- Topic balance -----------------------------------------------------------

def test_alternate_topics():
    climate, energy = {"topic": "climate"}, {"topic": "energy"}
    waiting = [(5, "c5", "", climate), (1, "e1", "", energy), (3, "e3", "", energy),
               (2, "e2", "", energy), (6, "c6", "", climate)]

    def order(previous=None):
        return [c[1] for c in p.alternate_topics(waiting, previous)]

    assert order() == ["e1", "c5", "e2", "c6", "e3"]
    assert order("energy") == ["c5", "e1", "c6", "e2", "e3"]
    assert p.alternate_topics([]) == []


def test_last_topic():
    assert p.last_topic({}) is None
    old = {"date_posted": "2026-12-24T18:00:00+00:00"}
    new = {"date_posted": "2026-12-24T19:00:00+00:00", "topic": "energy"}
    assert p.last_topic({"a": old}) is None
    assert p.last_topic({"b": new, "a": old}) == "energy"


def test_every_feed_has_a_topic():
    assert {f["topic"] for f in p.FEEDS} == {"climate", "energy", "energy_management"}


def test_quiet_topic_is_not_crowded_out():
    climate, energy, em = {"topic": "climate"}, {"topic": "energy"}, {"topic": "energy_management"}
    waiting = [(1, "c1", "", climate), (2, "e2", "", energy), (3, "c3", "", climate),
               (4, "e4", "", energy), (9, "m9", "", em)]
    last = {"climate": "2026-12-31T05:00", "energy": "2026-12-31T06:00", "energy_management": "2026-12-20T00:00"}
    # Energy management went longest without a post, so it goes first even though its story is newest.
    assert [c[1] for c in p.alternate_topics(waiting, "energy", last)] == ["m9", "c1", "e2", "c3", "e4"]


def test_topic_last_posted():
    posted = {"a": {"topic": "energy", "date_posted": "2026-12-01"},
              "b": {"topic": "energy", "date_posted": "2026-12-05"}, "c": {"date_posted": "2026-12-09"}}
    assert p.topic_last_posted(posted) == {"energy": "2026-12-05"}


# --- Delta T issues ----------------------------------------------------------

def test_newsletter_subject_drops_suffix():
    assert p.newsletter_subject("APS rate hike approved | Delta T") == "APS rate hike approved"
    assert p.newsletter_subject("Grid news") == "Grid news"


def test_newsletter_post_links_issue_and_subscribe_page():
    tb = p.build_newsletter_post("Arizona commissioner asks to reopen APS rate hike | Delta T",
                                 "https://buttondown.com/deltaT/archive/x")
    text, facets = tb.build_text(), tb.build_facets()
    assert text.startswith("New in Delta T: Arizona commissioner asks to reopen APS rate hike\n")
    assert len(text) <= p.MAX_GRAPHEMES
    raw = text.encode("utf-8")
    spans = [raw[f.index.byte_start:f.index.byte_end].decode() for f in facets]
    assert spans == ["Read the issue", "Subscribe free", "#EnergyManagement", "#EnergyManagers", "#DeltaT"]
    assert facets[1].features[0].uri == p.NEWSLETTER["subscribe_url"]


def test_main_posts_newest_fresh_issue_first_and_outside_cap(monkeypatch, capsys):
    set_env(monkeypatch, MAX_POSTS_PER_RUN="1")
    monkeypatch.setenv("DRY_RUN", "1")
    monkeypatch.setattr(p, "load_posted_entries", dict)
    now = datetime.now(timezone.utc)

    def stamp(days):
        return (now - timedelta(days=days)).timetuple()

    def fake_feed(url):
        if url == p.NEWSLETTER["url"]:
            entries = [{"title": "Older issue | Delta T", "link": "https://nl/1", "published_parsed": stamp(2)},
                       {"title": "Newest issue | Delta T", "link": "https://nl/2", "published_parsed": stamp(1)},
                       {"title": "Stale issue | Delta T", "link": "https://nl/0", "published_parsed": stamp(9)}]
        else:
            entries = [{"title": f"Energy story {i}", "link": f"{url}{i}"} for i in range(3)]
        return p.feedparser.FeedParserDict(entries=entries)

    monkeypatch.setattr(p, "fetch_feed", fake_feed)
    monkeypatch.setattr(p, "FEEDS", [{"url": "https://a.test/", "topic": "energy", "hashtags": p.ENERGY_HASHTAGS}])
    assert p.main() == 0
    out = capsys.readouterr().out
    assert out.index("> Newest issue") < out.index("> Energy story")
    assert "New in Delta T: Newest issue" in out
    assert "> Older issue" not in out and "> Stale issue" not in out
    assert out.count("> Energy story") == 1


def test_newsletter_feed_failure_does_not_stop_news(monkeypatch, capsys):
    set_env(monkeypatch)
    monkeypatch.setenv("DRY_RUN", "1")
    monkeypatch.setattr(p, "load_posted_entries", dict)

    def fake_feed(url):
        if url == p.NEWSLETTER["url"]:
            raise RuntimeError("down")
        return p.feedparser.FeedParserDict(entries=[{"title": "Energy story", "link": f"{url}0"}])

    monkeypatch.setattr(p, "fetch_feed", fake_feed)
    monkeypatch.setattr(p, "FEEDS", [{"url": "https://a.test/", "topic": "energy", "hashtags": p.ENERGY_HASHTAGS}])
    assert p.main() == 0
    assert "> Energy story" in capsys.readouterr().out


# --- Guardian API ------------------------------------------------------------

GUARDIAN = {"url": "https://g.test/rss", "guardian_tag": "environment/climate-crisis"}


def test_guardian_api_used_with_key(monkeypatch):
    monkeypatch.setenv("GUARDIAN_API_KEY", "secret")
    calls = []

    class Resp:
        ok = True

        def json(self):
            return {"response": {"results": [{
                "webTitle": "Reef loss", "webUrl": "https://www.theguardian.com/a",
                "webPublicationDate": "2026-12-24T10:30:00Z", "fields": {"trailText": "<p>Seas warm</p>"}}]}}

    monkeypatch.setattr(p.requests, "get", lambda url, **kw: calls.append((url, kw)) or Resp())
    entry = p.fetch_source(GUARDIAN).entries[0]
    assert calls[0][0] == p.GUARDIAN_API_URL
    assert calls[0][1]["params"]["tag"] == "environment/climate-crisis"
    assert (entry.get("title"), entry.get("link")) == ("Reef loss", "https://www.theguardian.com/a")
    assert p.strip_html(p.entry_summary(entry)) == "Seas warm"
    assert p.entry_published(entry) == datetime(2026, 12, 24, 10, 30, tzinfo=timezone.utc)


def test_guardian_uses_rss_without_key(monkeypatch):
    monkeypatch.setenv("GUARDIAN_API_KEY", "")
    monkeypatch.setattr(p, "fetch_feed", lambda url: url)
    assert p.fetch_source(GUARDIAN) == "https://g.test/rss"


def test_guardian_errors_never_show_the_key(monkeypatch):
    def fail(url, **kw):
        raise p.requests.ConnectionError(f"{url}?api-key=secret")

    monkeypatch.setattr(p.requests, "get", fail)
    try:
        p.fetch_guardian("t", "secret")
        raise AssertionError("expected an error")
    except RuntimeError as e:
        assert "secret" not in str(e)
