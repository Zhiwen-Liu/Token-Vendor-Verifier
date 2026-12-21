"""A changed sequence is recaptured as a unit. Compatible v7 evidence is reusable."""
import json

import pytest

from tvv.consistency import VERSION, wire
from tvv.consistency.catalog import catalog, legacy_catalog, matches_task_signature
from web import interface, interface_archives as archives
from web.tests.test_review_regressions import BASE, BASIC, STREAM, console, record


# Fixed outputs of catalog.signature from 4749173 (zhipu, OpenAI), independent
# of today's signature implementation. The old runner only emitted "signature".
LEGACY = {
    "openai__prefix_cache_3k": "8edfba6bc65db264e4e8ee8066afa2e757e614e26436389b151e221d17f98a04",
    "openai__prefix_cache_16k": "7e9f95316b27898a0f9a6fc7880b2ba237d613f3d0ddcb337cd33892653e95ba",
    "openai__prefix_cache_60k": "ef0ec8cb79df390d9f7926d6959774fd1277c540c7b76a7da5c3194a5b946819",
    "openai__prefix_cache_115k": "8ff434b6da5ac0a91de125f028ed15c0bc70576ea060fe12a969986520878310",
}


V7_BASIC = "6a6d8c5cd58569de804fc849296d8dad493830577381d7f5c3da9ee02aa985a9"
V7_REPEAT = "46cba161564004ba28c310678458ffedf0a7cac440f1451b7845e1190cb40ef2"


def install_old_probes(store, task, aid):
    """Restore v7 wire requests with fixed legacy full signatures into a test archive."""
    folder = store.directory / "tasks" / task["id"] / "artifacts/consistency"
    items = {item["id"]: item for item in legacy_catalog("zhipu")}
    root = store.directory / "interface-archives" / aid
    index = archives._load_index(store, aid)
    for cid, signature in LEGACY.items():
        item = items[cid]
        assert matches_task_signature(task["spec"], item, signature)
        case = json.loads((folder / f"{cid}.json").read_text())
        case.pop("case_signature")
        case["signature"] = signature
        case["evidence"] = case["evidence"][:item["steps"]]
        for i, ev in enumerate(case["evidence"]):
            body = wire.request_body(task["spec"], item, nonce="legacy")
            body["messages"][-1]["content"] = wire._LEGACY_CACHE_TURNS[i]
            ev["request"] = body
        archives._write_json(root / "cases" / f"{cid}.json", case)
        index[cid] = archives._index_entry_from_case(case)
    archives._save_index(store, aid, index)


def test_v7_stream_replayed_without_timing_or_writes(console):
    _, store = console
    _, sync = record(console, "alpha", "reference", cases=(BASIC, STREAM))
    aid = sync["archive"]["id"]
    root = store.directory / "interface-archives" / aid
    path = root / "cases" / (STREAM + ".json")
    row = json.loads(path.read_text())
    idx = archives._load_index(store, aid)
    for key in ("rules_version", "capture_status", "missing_timing"):
        row.pop(key, None)
        idx[STREAM].pop(key, None)
    row["evidence"][0].pop("stream_timing", None)
    row["evidence"][0]["observed"].pop("stream_issues", None)
    row["facts"] = {"legacy": {"valid": False}}
    archives._write_json(path, row)
    archives._save_index(store, aid, idx)
    original = {file: file.read_bytes() for file in (path, root / "index.json")}
    overview = archives.get_archive(store, aid)
    assert (overview["replay_count"], overview["valid_count"], overview["recapture_count"]) == (1, 2, 0)
    assert overview["case_statuses"][STREAM]["missing_timing"]
    assert overview["case_statuses"][STREAM]["reuse"] == "replay"
    plan = archives.plan_record_skip(store, aid, "zhipu", [BASIC, STREAM])
    assert plan["skip_ids"] == [BASIC, STREAM] and not plan["run_ids"]
    snapshot = archives.build_reference_snapshot(store, aid, {"case_ids": [STREAM], "options": {"profile": "zhipu"}})
    case, = snapshot["cases"]
    assert case["rules_version"] == VERSION and "legacy" not in case["facts"]
    assert case["facts"]["step1.stream_timing"]["observed"] == "无正文时间记录"
    assert all(file.read_bytes() == data for file, data in original.items())


def test_stream_timing_must_match_recorded_events(console):
    _, store = console
    _, sync = record(console, "alpha", "reference", cases=(STREAM,))
    case = archives.get_archive_case(store, sync["archive"]["id"], STREAM)
    item = next(c for c in catalog("zhipu") if c["id"] == STREAM)
    ev = case["evidence"][0]
    assert ev["stream_timing"]["event_ms"]
    ev["stream_timing"]["content_ms"] = [2000] * 6
    replay = archives.checked_case("zhipu", item, case)
    assert "stream_timing" not in replay["evidence"][0]
    assert replay["facts"]["step1.stream_timing"]["observed"] == "无正文时间记录"
    assert ev["stream_timing"]["content_ms"] == [2000] * 6


@pytest.mark.parametrize("damage", ["missing", "corrupt", "pending"])
def test_incomplete_snapshot_cannot_replace_current_archive(console, damage):
    client, store = console
    _, sync = record(console, "alpha", "reference", cases=(BASIC, STREAM))
    aid = sync["archive"]["id"]
    archives.delete_archive_case(store, aid, STREAM)
    saved, = archives.archive_history(store, aid)
    root = store.directory / "interface-archives" / aid
    old = root / "versions" / saved["id"]
    archived = old / "cases" / (BASIC + ".json")
    current = root / "cases" / (BASIC + ".json")
    original = current.read_bytes()
    if damage == "pending":
        (old / "pending").touch()
    elif damage == "missing":
        archived.unlink()
    else:
        archives._write_json(archived, {"id": STREAM})
    endpoint = f"{BASE}/{aid}/versions/{saved['id']}"
    response = client.post(endpoint, json={"action": "restore"})
    assert response.status_code == 409, response.text
    assert current.read_bytes() == original
    assert not (current.parent / (STREAM + ".json")).exists()
    assert list((root / "versions").iterdir()) == [old]


def test_legacy_cache_recaptures_entire_sequences_and_preserves_old_versions(console):
    client, store = console
    task, _ = record(console, "alpha", cases=[BASIC, *LEGACY])

    def transfer(**options):
        response = client.post(BASE + "/from-task", json={"task_id": task["id"], **options})
        assert response.status_code == 201, response.text
        return response.json()

    aid = transfer(name="reference", source_kind="official", case_ids=[BASIC])["archive"]["id"]
    path = store.directory / "interface-archives" / aid / "cases" / f"{BASIC}.json"
    before = path.read_bytes()
    install_old_probes(store, task, aid)
    cold = path.parent / "openai__prefix_cache_3k.json"
    original = cold.read_bytes()
    previous = archives.get_archive(store, aid)
    assert previous["recapture_count"] == 4 and previous["valid_count"] == 1
    assert previous["case_statuses"]["openai__prefix_cache_3k"]["required_steps"] == 6
    todo = archives.plan_record_skip(store, aid, "zhipu", [BASIC, *LEGACY])
    assert todo["skip_ids"] == [BASIC] and todo["run_ids"] == list(LEGACY)
    assert todo["run_requests_max"] == 18
    with pytest.raises(ValueError, match="重采"):
        archives.build_reference_snapshot(store, aid, task["spec"])
    target = dict(archive_id=aid, merge_mode="only_missing")
    plan = transfer(**target, preview=True)
    assert plan["rejected"] == plan["conflicts"] == []
    assert (plan["added"], plan["skipped"], plan["overwritten"]) == (0, 1, 4)
    assert archives.get_archive(store, aid)["valid_count"] == 1

    saved = transfer(**target, expected_updated=plan["updated"])
    assert (saved["added"], saved["skipped"], saved["overwritten"], saved["invalid_skipped"]) == (0, 1, 4, 0)
    again = transfer(**target)
    assert (again["merged"], again["skipped"], again["invalid_skipped"]) == (0, 5, 0)
    assert again["archive"]["version_count"] == saved["archive"]["version_count"] == 2
    assert path.read_bytes() == before
    snapshot = archives.build_reference_snapshot(store, aid, task["spec"])
    signatures = {c["id"]: c["case_signature"] for c in catalog("zhipu")}
    assert {c["id"] for c in snapshot["cases"]} == {BASIC, *LEGACY}
    assert all(c["case_signature"] == signatures[c["id"]] for c in snapshot["cases"])
    assert cold.read_bytes() != original
    version, = archives.archive_history(store, aid)
    assert version["action"] == "补采前"
    restored = archives.archive_history(store, aid, version["id"], action="restore")
    assert cold.read_bytes() == original
    assert restored["recapture_count"] == 4


@pytest.mark.parametrize("damage", [None, "signature", "case_signature", "request", "type", "missing_step", "wire", "raw"])
def test_legacy_multistep_requires_exact_signature_and_rebuildable_evidence(console, damage):
    _, store = console
    cid = "openai__input_token_repeat_stability"
    task, _ = record(console, "alpha", cases=[cid])
    path = store.directory / "tasks" / task["id"] / "artifacts/consistency" / f"{cid}.json"
    case = json.loads(path.read_text())
    case.pop("case_signature")
    case["signature"] = V7_REPEAT
    if damage in ("signature", "case_signature"):
        case[damage] = LEGACY["openai__prefix_cache_16k"]
    elif damage == "request":
        case["evidence"][1]["request"]["messages"][-1]["content"] = "altered"
    elif damage == "type":
        case["evidence"][1]["request"]["stream"] = 0
    elif damage == "missing_step":
        case["evidence"].pop()
    elif damage == "wire":
        case["evidence"][0]["wire_complete"] = False
    elif damage == "raw":
        case["evidence"][0]["raw"] = "{"
    path.write_text(json.dumps(case))
    preview = archives.import_from_task(store, task["id"], preview=True)
    if damage is None:
        assert preview["merged"] == 1 and not preview["rejected"]
        return
    assert preview["merged"] == 0 and preview["invalid_skipped"] == 1
    assert preview["rejected"][0]["id"] == cid


def test_legacy_record_reference_matches_current_capture_and_replays(console):
    client, store = console
    cid = BASIC
    task, _ = record(console, "alpha", cases=[cid])
    folder = store.directory / "tasks" / task["id"] / "artifacts/consistency"
    path = folder / "summary.json"
    summary = json.loads(path.read_text())
    case = summary["cases"][0]
    current = case.pop("case_signature")
    case["signature"] = V7_BASIC
    summary["rules_version"] = "7"
    case["facts"] = {"step1.text": {"observed": "legacy-value", "valid": False}}
    case["verdict"] = "fail"
    summary["cases"].append(dict(case, id="openai__prefix_cache_16k", signature=LEGACY["openai__prefix_cache_16k"]))
    path.write_text(json.dumps(summary))
    before = path.read_bytes()
    assert client.get("/api/interface/references").json()[0]["case_ids"] == [cid]
    body = dict(mode="consistency", object_id=task["spec"]["object_id"], model="alpha", case_ids=[cid],
                options=dict(operation="compare", profile="zhipu", reference=task["id"]))
    response = client.post("/api/tasks", json=body)
    assert response.status_code == 201, response.text
    candidate = response.json()
    pinned_path = store.directory / "tasks" / candidate["id"] / "reference.json"
    ref = json.loads(pinned_path.read_text())
    assert ref["cases"][0]["case_signature"] == current
    assert ref["cases"][0]["signature"] == V7_BASIC
    assert ref["rules_version"] == VERSION and "legacy-value" not in json.dumps(ref["cases"][0]["facts"])
    assert ref["cases"][0]["capture_status"] == "complete"
    assert path.read_bytes() == before

    # Saved reference snapshots carry both the original and verified per-case digest.
    pinned = interface.reference_snapshot(store, candidate["spec"], source=candidate["id"])
    assert pinned["cases"][0]["case_signature"] == current
    ref["cases"][0]["signature"] = LEGACY["openai__prefix_cache_16k"]
    pinned_path.write_text(json.dumps(ref))
    with pytest.raises(ValueError, match="条件已变化"):
        interface.reference_snapshot(store, candidate["spec"], source=candidate["id"])
