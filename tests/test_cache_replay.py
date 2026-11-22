import json

from scripts import cache_replay as cr


def test_ratio_per_site_and_overall(tmp_path):
    f = tmp_path / "u.jsonl"
    rows = [{"site": "voice", "input_tokens": 100, "cache_creation_input_tokens": 900, "cache_read_input_tokens": 0},
            {"site": "voice", "input_tokens": 100, "cache_read_input_tokens": 900},
            {"site": "obs", "input_tokens": 300}]
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    agg = cr.aggregate(cr.read_usage(str(f)))
    assert agg["voice"]["calls"] == 2 and cr.ratio(agg["voice"]) == 900 / 2000
    assert cr.ratio(agg["obs"]) == 0 and cr.ratio(agg["ALL"]) == 900 / 2300


def test_ledger_mode(tmp_path):
    f = tmp_path / "l.jsonl"
    f.write_text(json.dumps({"event": "usage_summary", "agents": {"voice": {"requests": 3, "input": 10, "cache_read": 30,
                 "cache_creation": 10}}}) + "\n")
    assert cr.ratio(cr.aggregate(cr.read_ledger(str(f)))["voice"]) == 0.6


def test_sim_min_length_and_ttl():
    c = cr.SimCache()
    req = lambda n: {"site": "s", "model": "claude-haiku-5-5", "prefix_id": "p", "prefix_tokens": n, "tail_tokens": 10}
    assert c.send(0, req(511))["cache_creation_input_tokens"] == 0  # under the minimum: never cached
    assert c.send(1, req(512))["cache_creation_input_tokens"] == 512
    assert c.send(100, req(512))["cache_read_input_tokens"] == 512
    assert c.send(400, req(512))["cache_read_input_tokens"] == 512  # the hit at 100 refreshed it to 400
    assert c.send(701, req(512))["cache_creation_input_tokens"] == 512  # 301 s idle: expired


def test_sim_observers_never_hit():
    agg = cr.aggregate(cr.simulate())
    assert agg["observer"]["read"] == 0 and agg["voice"]["read"] > 0
