"""Pins that the typed tool registry work must not move: the studio catalogue sha and every committed flow sha."""

import hashlib
from pathlib import Path

import pytest

from synapse.flow import loader

FLOWS = Path(__file__).resolve().parent.parent / "flows"


def test_catalogue_sha_is_pinned():
    from synapse.studio.catalogue import CATALOGUE_SHA
    # re-pinned deliberately (last: the sha now covers frozen block text): search_knowledge carries cite_passages only and check_verification keypad_entry (the seed
    # prompts' frozen text); bundles and studio agents built on an old sha are refused as stale_image until the studio store is reseeded
    assert CATALOGUE_SHA not in ("e69425f617a5b1c8cf2b64240d111247ccbba725cd10240bb88c78bef88bfd03",
                                 "0e89b695187b49c8746cedb28c6223785d6f3c5b41f09c63b74150067599006c",
                                 "21fddd7945abfe8e7d2c6eaec22a7e6da381540f7cd0d6431aa21503d3a11230")
    assert CATALOGUE_SHA == "9c24931ce63396cd2f33412030a5fbfb5a0c8f348fc2a2475f099489123b0f1b"


COMMITTED = {
    ("lost_card_line", "v001"): "0835e72fc58338e9ca0720897ea2d5df1692cae4be39c78f21ad2c723a8df2b2",
    ("lost_card_line", "v002"): "fb43b1f320792e133a03532a816a7b1ded85f83e8f19a7b10977d5ca920d3232",
    ("main_line", "v001"): "20726b420bb2558065d754cc612740ef831b926d76edd3b149df42cd58b24b06",
    ("main_line", "v002"): "44a3cd909ad5bfe2aff32f17262baf66d42a378a7aa82312b6d56c6d890c1c08",
    ("main_line", "v003"): "be54cc845fd3ba7a8e36d72eaa16de95380d8fd18971b6d545b09ddd1c08fd07",
    ("main_line", "v004"): "394f96c5c0947fcc65d2bda029d562829718d6e083f47a4887fa4dea42db5729",
    ("product_line", "v001"): "b0917ec1c8989cdee35001a3d054d61854e8db4a55e651ef47399ab0efeb6c24",
    ("chat_to_call_line", "v001"): "a3e52aff7b01b0b137221640101e3f7b7fb64e1f33ffb786614551f139e1df17",
    ("person_line", "v001"): "576b5e8f35fc1664ca544e7e6b44d1b8571c84e73a5375d2903966dd565b4781",
    ("account_line", "v001"): "bb13e7aef13589724bf735009496465ceac0aa39db16c9f09eaf77977b3f2858",
    ("dispute_line", "v001"): "dce8b2d51871c16dae0032f9ae5fcf9dce19c3a349737f320ddfa550e37606a4",
    ("general_line", "v001"): "6eecfec73a5f9d6bcb840b21a7f453ee36c07090060250ad7da4a2ed105a17d8",
    ("replace_card_line", "v001"): "4e789120c117f050f0100da348d29ca59cdcc908ca95e98640203787ed49e3e1",
}


@pytest.mark.parametrize(("flow", "version"), sorted(COMMITTED))
def test_every_committed_flow_version_keeps_its_sha(flow, version):
    doc, _ = loader.load_file(FLOWS / flow / f"{version}.yaml")
    assert hashlib.sha256(loader.canonical(doc)).hexdigest() == COMMITTED[(flow, version)]
