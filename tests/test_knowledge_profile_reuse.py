"""A non-default retrieval profile keeps its embedder and vector cache across rebuilds: a document change embeds only new passages."""
from knowledge_fakes import FakeEmbedder, count_words, write

from synapse.knowledge import search
from synapse.knowledge.app import _build_index
from synapse.memory import embed


def test_profile_rebuild_reuses_the_embedder_and_embeds_only_new_passages(tmp_path, monkeypatch):
    built: list[str] = []
    seen: list[str] = []

    class Model(FakeEmbedder):
        count_tokens = staticmethod(count_words)

        def __init__(self, model_dir=None):
            built.append(str(model_dir))
            self.dim = 8

        def embed(self, texts, *, query=False):
            if not query:
                seen.extend(texts)
            return super().embed(texts, query=query)

    monkeypatch.setattr(embed, "BgeEmbedder", Model)
    monkeypatch.setattr(embed, "TokenCounter", Model)
    monkeypatch.setattr(embed, "model_dir", lambda: tmp_path)
    monkeypatch.setattr(embed, "model_id", lambda d: "m")
    monkeypatch.setattr(search, "needs_embedder", lambda: True)
    bank = tmp_path / "bank"
    bank.mkdir()
    write(bank, "a", "public", "# A\nThe monthly fee is five pounds.")
    monkeypatch.setenv("KNOWLEDGE_DOCS", str(bank))
    monkeypatch.setenv("KNOWLEDGE_DB", str(tmp_path / "data" / "answers.db"))
    monkeypatch.delenv("KNOWLEDGE_BACKEND", raising=False)
    for k in ("KNOWLEDGE_DRAFTS", "KNOWLEDGE_APPROVED", "KNOWLEDGE_WITHDRAWN"):
        monkeypatch.delenv(k, raising=False)
    *_, rebuild, for_profile = _build_index()
    profile = (50, 5, "other")
    for_profile(profile)
    first = len(built)
    write(bank, "b", "public", "# B\nThe wire fee is forty pounds.")
    seen.clear()
    for_profile(profile)
    assert len(built) == first and seen == ["B\nThe wire fee is forty pounds."]
