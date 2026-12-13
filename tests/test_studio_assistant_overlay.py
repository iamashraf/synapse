from synapse.studio.activeset import builtin_activeset
from synapse.studio.assistant.overlay import draft_names, overlay_activeset
from synapse.studio.blocks.common import dump, version_sha
from synapse.studio.blocks.tool import builtin_tooldefs

BASE = builtin_activeset()


def body(name="my_tool", **over):
    return {**dump(builtin_tooldefs()["list_cards"]), "name": name, **over}


def test_draft_tool_appears_in_overlay_marked_draft():
    b = body()
    lk, td = overlay_activeset(BASE, {("tool", "my_tool"): b}).tools["my_tool"]
    assert (lk.name, lk.version, lk.sha256) == ("my_tool", "draft", version_sha(b)) and td.name == "my_tool"


def test_overlay_does_not_mutate_base():
    overlay_activeset(BASE, {("tool", "my_tool"): body()})
    assert "my_tool" not in BASE.tools


def test_invalid_draft_body_is_skipped():
    assert "bad" not in overlay_activeset(BASE, {("tool", "bad"): {"name": "bad"}}).tools


def test_draft_shadows_live_object_of_same_name():
    b = body("list_cards", title="Shadow")
    lk, td = overlay_activeset(BASE, {("tool", "list_cards"): b}).tools["list_cards"]
    assert lk.version == "draft" and td.title == "Shadow"
    assert BASE.tools["list_cards"][0].version == "v000"


def test_draft_names_lists_only_draft_entries():
    ov = overlay_activeset(BASE, {("tool", "my_tool"): body()})
    assert draft_names(BASE, ov) == frozenset({("tool", "my_tool")})
