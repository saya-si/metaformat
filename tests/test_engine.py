from metaformat import Locus, content_id, emit_facts, join_on_coordinate, seal_relation_set


def test_relative_locus_resolution():
    base = Locus.from_strings("ctx:test", "/units/*")
    assert base.resolve("./MemoryCurrent").path == ("units", "*", "MemoryCurrent")
    assert base.resolve("../host").path == ("units", "host")


def test_content_id_is_order_stable():
    assert content_id({"a": 1, "b": 2}) == content_id({"b": 2, "a": 1})


def test_semantic_join_preserves_provenance_and_detects_disagreement():
    left_profile = seal_relation_set({
        "base": {"context": "ctx:left", "path": "/"},
        "relations": {
            ".": [["origin", "left://source"], ["modality", "live-observation"]],
            "./units/*": [["identity_by", {"path": "./id", "prefix": "unit:"}]],
            "./units/*/active": [
                ["means", "runtime:active"],
                ["normalize", "runtime:active-bool"],
            ],
        },
    })
    right_profile = seal_relation_set({
        "base": {"context": "ctx:right", "path": "/"},
        "relations": {
            ".": [["origin", "right://source"], ["modality", "registry-assertion"]],
            "./records/*": [["identity_by", {"path": "./unit", "prefix": "unit:"}]],
            "./records/*/active": [
                ["means", "runtime:active"],
                ["normalize", "runtime:active-bool"],
            ],
        },
    })

    left = {"units": [{"id": "a", "active": "active"}, {"id": "b", "active": "active"}]}
    right = {"records": [{"unit": "a", "active": True}, {"unit": "b", "active": False}]}

    lf = emit_facts(left, [left_profile], context="ctx:left", observed_at="2026-01-02T00:00:00Z")
    rf = emit_facts(right, [right_profile], context="ctx:right", observed_at="2026-01-01T00:00:00Z")
    joined = [r for r in join_on_coordinate(lf, rf) if r["concept"] == "runtime:active"]

    assert len(joined) == 2
    disagreements = [r for r in joined if not r["agreement"]]
    assert len(disagreements) == 1
    assert disagreements[0]["subject"] == "unit:b"
    assert disagreements[0]["left_origin"] == "left://source"
    assert disagreements[0]["right_origin"] == "right://source"
    assert disagreements[0]["left_observed_at"] == "2026-01-02T00:00:00Z"
    assert disagreements[0]["right_observed_at"] == "2026-01-01T00:00:00Z"
