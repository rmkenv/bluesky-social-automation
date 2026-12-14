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
