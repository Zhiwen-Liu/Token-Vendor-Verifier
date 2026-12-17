"""Archive compatibility for the v7 prefix probes recorded before per-case signatures."""
import json

import pytest

from tvv.consistency.catalog import catalog
from web import interface, interface_archives as archives
from web.tests.test_review_regressions import BASE, BASIC, console, record


# Fixed outputs of catalog.signature from 4749173 (zhipu, OpenAI), independent
# of today's signature implementation. The old runner only emitted "signature".
LEGACY = {
    "openai__prefix_cache_3k": "8edfba6bc65db264e4e8ee8066afa2e757e614e26436389b151e221d17f98a04",
    "openai__prefix_cache_16k": "7e9f95316b27898a0f9a6fc7880b2ba237d613f3d0ddcb337cd33892653e95ba",
    "openai__prefix_cache_60k": "ef0ec8cb79df390d9f7926d6959774fd1277c540c7b76a7da5c3194a5b946819",
    "openai__prefix_cache_115k": "8ff434b6da5ac0a91de125f028ed15c0bc70576ea060fe12a969986520878310",
}


def legacy_task(console, ids):
    _, store = console
    task, _ = record(console, "alpha", cases=ids)
    folder = store.directory / "tasks" / task["id"] / "artifacts/consistency"
    for cid in ids:
        if cid in LEGACY:
            path = folder / f"{cid}.json"
            case = json.loads(path.read_text())
            case.pop("case_signature")
            case["signature"] = LEGACY[cid]
            path.write_text(json.dumps(case, ensure_ascii=False))
    return task


def test_legacy_cache_import_fills_gaps_once_and_preserves_existing_evidence(console):
    client, store = console
    task = legacy_task(console, [BASIC, *LEGACY])

    def transfer(**options):
        response = client.post(BASE + "/from-task", json={"task_id": task["id"], **options})
        assert response.status_code == 201, response.text
        return response.json()

    aid = transfer(name="reference", source_kind="official", case_ids=[BASIC])["archive"]["id"]
    path = store.directory / "interface-archives" / aid / "cases" / f"{BASIC}.json"
    before = path.read_bytes()
    target = dict(archive_id=aid, merge_mode="only_missing")
    plan = transfer(**target, preview=True)
    assert plan["rejected"] == plan["conflicts"] == []
    assert (plan["added"], plan["skipped"], plan["overwritten"]) == (4, 1, 0)
    assert archives.get_archive(store, aid)["valid_count"] == 1

    saved = transfer(**target, expected_updated=plan["updated"])
    assert (saved["added"], saved["skipped"], saved["overwritten"], saved["invalid_skipped"]) == (4, 1, 0, 0)
    again = transfer(**target)
    assert (again["merged"], again["skipped"], again["invalid_skipped"]) == (0, 5, 0)
    assert again["archive"]["version_count"] == saved["archive"]["version_count"] == 2
    assert path.read_bytes() == before
    snapshot = archives.build_reference_snapshot(store, aid, task["spec"])
    signatures = {c["id"]: c["case_signature"] for c in catalog("zhipu")}
    assert {c["id"] for c in snapshot["cases"]} == {BASIC, *LEGACY}
    assert all(c["case_signature"] == signatures[c["id"]] for c in snapshot["cases"])


@pytest.mark.parametrize("damage", ["signature", "case_signature", "request", "missing_step", "wire", "raw"])
def test_legacy_cache_requires_exact_signature_and_rebuildable_evidence(console, damage):
    _, store = console
    cid = "openai__prefix_cache_3k"
    task = legacy_task(console, [cid])
    path = store.directory / "tasks" / task["id"] / "artifacts/consistency" / f"{cid}.json"
    case = json.loads(path.read_text())
    if damage in ("signature", "case_signature"):
        case[damage] = LEGACY["openai__prefix_cache_16k"]
    elif damage == "request":
        case["evidence"][1]["request"]["messages"][-1]["content"] = "altered"
    elif damage == "missing_step":
        case["evidence"].pop()
    elif damage == "wire":
        case["evidence"][0]["wire_complete"] = False
    elif damage == "raw":
        case["evidence"][0]["raw"] = "{"
    path.write_text(json.dumps(case))
    preview = archives.import_from_task(store, task["id"], preview=True)
    assert preview["merged"] == 0 and preview["invalid_skipped"] == 1
    assert preview["rejected"][0]["id"] == cid


def test_legacy_record_reference_matches_current_capture_and_replays(console):
    client, store = console
    cid = "openai__prefix_cache_3k"
    task = legacy_task(console, [cid])
    folder = store.directory / "tasks" / task["id"] / "artifacts/consistency"
    path = folder / "summary.json"
    summary = json.loads(path.read_text())
    case = summary["cases"][0]
    current = case.pop("case_signature")
    case["signature"] = LEGACY[cid]
    path.write_text(json.dumps(summary))
    before = path.read_bytes()
    body = dict(mode="consistency", object_id=task["spec"]["object_id"], model="alpha", case_ids=[cid],
                options=dict(operation="compare", profile="zhipu", reference=task["id"]))
    response = client.post("/api/tasks", json=body)
    assert response.status_code == 201, response.text
    candidate = response.json()
    pinned_path = store.directory / "tasks" / candidate["id"] / "reference.json"
    ref = json.loads(pinned_path.read_text())
    assert ref["cases"][0]["case_signature"] == current
    assert ref["cases"][0]["signature"] == LEGACY[cid]
    assert path.read_bytes() == before

    # Saved reference snapshots carry both the original and verified per-case digest.
    pinned = interface.reference_snapshot(store, candidate["spec"], source=candidate["id"])
    assert pinned["cases"][0]["case_signature"] == current
    ref["cases"][0]["signature"] = LEGACY["openai__prefix_cache_16k"]
    pinned_path.write_text(json.dumps(ref))
    with pytest.raises(ValueError, match="条件已变化"):
        interface.reference_snapshot(store, candidate["spec"], source=candidate["id"])
