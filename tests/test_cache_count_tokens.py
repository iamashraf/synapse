from scripts.cache_count_tokens import sites
from synapse.control.observers import OBSERVERS
from synapse.prompts.registry import system_prompt


def test_observer_sites_count_the_active_prompt_version():
    got = {s[0]: s[2] for s in sites() if s[0].startswith("observer/")}
    assert got and all(got[f"observer/{o}"] == system_prompt(o).text for o in OBSERVERS)
