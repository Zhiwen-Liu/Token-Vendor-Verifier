"""Regression coverage for archive integrity, task completion and baseline replay."""
import asyncio
import gzip
import json
from pathlib import Path
import shutil

import pytest

from tvv.consistency.runner import execute
from web import connectivity, engine, interface_archives as archives
from web.app import Runner
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app
from web.tests.test_interface import transport

BASIC = "openai__basic_chat"
STREAM = "openai__stream_basic"
BASE = "/api/interface/archives"


@pytest.fixture
def console(tmp_path, monkeypatch):
    monkeypatch.setattr(connectivity, "check", lambda *a, **kw: {"ready": True})
    app = create_app(tmp_path / "state", run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        yield client, app.state.store


def record(console, model, name="", cases=(BASIC,), drop_usage=False):
    client, store = console
    url = f"https://{model}.example/v1"
    obj = next((row for row in store.rows("SELECT id FROM objects WHERE name=?", (model,))), None)
    if not obj:
        obj = client.post("/api/objects", json={"name": model, "url": url}).json()
    options = {"operation": "record", "profile": "zhipu", "provider-name": model}
    if name:
        options.update({"archive-name": name, "archive-tag": "official"})
    res = client.post("/api/tasks", json={
        "mode": "consistency", "object_id": obj["id"], "model": model,
        "case_ids": list(cases), "options": options,
    })
    if res.status_code == 409:
        return None, None
    assert res.status_code == 201, res.text
    task = res.json()
    path = store.directory / "tasks" / task["id"] / "artifacts/consistency"
    fixture = transport("openai", mutate=(lambda d: d.pop("usage", None)) if drop_usage else None)
    asyncio.run(execute(task["spec"], url, "", path, transport=fixture))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task["id"],))
    sync = archives.sync_from_task_if_configured(store, store.task(task["id"]))
    return task, sync


def bundle(client, archive_id):
    res = client.get(f"{BASE}/{archive_id}/export")
    assert res.status_code == 200
    return json.loads(gzip.decompress(res.content))


def test_new_name_does_not_replace_original(console):
    client, store = console
    task, sync = record(console, "original", "official", (BASIC, STREAM))
    aid = sync["archive"]["id"]
    before = archives.get_archive_case(store, aid, BASIC)["source"]["model"]
    assert record(console, "another", "official") == (None, None)
    after = archives.get_archive_case(store, aid, BASIC)["source"]["model"]
    assert after == before


def test_skipped_merge_does_not_rebind_archive(console):
    client, store = console
    _, sync = record(console, "original", "official")
    aid = sync["archive"]["id"]
    other, _ = record(console, "another")
    res = client.post(BASE + "/from-task", json={
        "task_id": other["id"], "archive_id": aid, "merge_mode": "only_missing",
    })
    assert res.status_code == 201, res.text
    result = res.json()
    assert result["merged"] == 0 and result["skipped"] == 1
    ref = archives.build_reference_snapshot(store, aid, {"case_ids": [BASIC], "options": {"profile": "zhipu"}})
    assert ref["identity"]["model"] == ref["cases"][0]["source"]["model"]


def test_missing_facts_never_certify_different_evidence_as_consistent(console):
    client, store = console
    _, sync = record(console, "original", "official")
    different, _ = record(console, "another", drop_usage=True)
    doc = bundle(client, sync["archive"]["id"])

    def compare(aid):
        res = client.post("/api/interface/offline-compare", json={
            "source_a": {"type": "archive", "id": aid},
            "source_b": {"type": "task", "id": different["id"], "side": "a"},
        })
        if res.status_code in (409, 422):
            return "rejected"
        assert res.status_code == 201, res.text
        detail = client.get("/api/tasks/" + res.json()["id"]).json()
        status = detail["interface_results"]["cases"][0]["comparison"]["status"]
        report = client.get("/api/tasks/" + res.json()["id"] + "/interface-report")
        assert report.status_code == 200 and "准入结论：准入" not in report.text
        return status

    assert compare(sync["archive"]["id"]) == "different"
    doc["archive"]["name"] = "reconstructed"
    del doc["cases"][0]["facts"]
    imported = client.post(BASE + "/import", content=json.dumps(doc).encode())
    assert imported.status_code == 201, imported.text
    assert compare(imported.json()["archive"]["id"]) == "different"


def test_stale_signature_does_not_overwrite_valid_case(console):
    client, store = console
    _, sync = record(console, "original", "official")
    aid = sync["archive"]["id"]
    doc = bundle(client, aid)
    doc["cases"][0]["case_signature"] = "0" * 64
    client.post(BASE + "/import", params={"target_archive_id": aid, "merge_mode": "safe_overwrite"},
                content=json.dumps(doc).encode())
    assert archives.get_archive(store, aid)["case_statuses"][BASIC]["status"] == "valid"


def test_replay_preserves_original_reference(console):
    client, store = console
    _, sync = record(console, "original", "official")
    aid = sync["archive"]["id"]
    body = {"mode": "consistency", "object_id": sync["archive"]["object_id"], "model": "original",
            "case_ids": [BASIC], "options": {"operation": "compare", "profile": "zhipu",
                                            "reference": "archive:" + aid}}
    first = client.post("/api/tasks", json=body).json()
    task_dir = store.directory / "tasks" / first["id"]
    dest = task_dir / "artifacts/consistency"
    dest.mkdir(parents=True)
    shutil.copyfile(task_dir / "reference.json", dest / "reference.json")
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (first["id"],))
    newer, _ = record(console, "original", drop_usage=True)
    updated = client.post(BASE + "/from-task", json={
        "task_id": newer["id"], "archive_id": aid, "merge_mode": "safe_overwrite",
    })
    assert updated.status_code == 201
    replay = client.post(f"/api/tasks/{first['id']}/replay", json=body)
    assert replay.status_code == 201, replay.text
    pinned = json.loads((dest / "reference.json").read_text())
    current = json.loads((store.directory / "tasks" / replay.json()["id"] / "reference.json").read_text())
    assert current["cases"][0]["source"]["task_id"] == pinned["cases"][0]["source"]["task_id"]
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (replay.json()['id'],))
    body['latest_reference'] = True
    latest = client.post(f"/api/tasks/{first['id']}/replay", json=body)
    assert latest.status_code == 201, latest.text
    live = json.loads((store.directory / "tasks" / latest.json()["id"] / "reference.json").read_text())
    assert live["cases"][0]["source"]["task_id"] == newer["id"]


def test_perf_partial_failure_is_not_reported_as_full_success(tmp_path, console, monkeypatch):
    """Use the unmodified driver with a two-stage local EvalScope stub."""
    kit = tmp_path / "perf"
    tools = tmp_path / "bin"
    tools.mkdir()
    (kit / "datasets_clean").mkdir(parents=True)
    (kit / "datasets_clean/perf_zh_1k.jsonl").write_text("[]\n")
    shutil.copyfile(engine.ROOT / "tvv/perf/run.sh", kit / "run.sh")

    def stub(name, script):
        path = tools / name
        path.write_text("#!/bin/bash\n" + script)
        path.chmod(0o700)

    # Do not install dependencies, download data or run actual benchmarks.
    stub("python3", """
case "$1" in
  */setup_tokenizer.py) echo fixture ;;
  -c) echo 100.00 ;;
  -m) exit 95 ;;
esac
""")
    stub("evalscope", """
if [[ "$1" == "--version" ]]; then exit 0; fi
while [[ $# -gt 0 ]]; do
  case "$1" in
    --parallel) p="$2"; shift ;;
    --number) n="$2"; shift ;;
    --outputs-dir) dir="$2"; shift ;;
  esac
  shift
done
if [[ "$p" == 2 ]]; then echo "simulated stage failure"; exit 7; fi
run="$dir/provider/parallel_${p}_number_${n}"
mkdir -p "$run"
printf '%s\n' '{"Total Requests": 20, "Success Requests": 20, "TTFT (ms)": 31.5}' > "$run/benchmark_summary.json"
""")
    env = dict(PATH=f"{tools}:/usr/bin:/bin", MODEL_NAME="sample", API_KEY="fixture",
               API_URL="https://sample.example/v1/chat/completions", CONCURRENCY_LADDER="1 2",
               BUCKETS="1k", BUCKET_COOLDOWN="0")
    client, store = console
    monkeypatch.setattr(engine, "readiness", lambda: {"ready": True})
    monkeypatch.setattr(engine, "missing_perf_data", lambda spec: [])
    monkeypatch.setattr(client.app.state.environment, "validated", lambda spec: True)
    obj = client.post("/api/objects", json={"name": "perf", "url": "https://sample.example/v1"}).json()
    res = client.post("/api/tasks", json={
        "object_id": obj["id"], "model": "sample", "mode": "perf",
        "options": {"perf-command": "bench-all", "buckets": "1k", "ladder": "1 2"},
    })
    assert res.status_code == 201, res.text
    tid = res.json()["id"]

    def prepare(task, workspace, secrets):
        shutil.copytree(kit, workspace / "perf")
        return ["/bin/bash", "-o", "pipefail", "perf/run.sh", "bench-all"], env

    monkeypatch.setattr(engine, "prepare_run", prepare)
    Runner(store).run(tid)
    log = (store.directory / "tasks" / tid / "run.log").read_text()
    assert "simulated stage failure" in log, log[-600:]
    assert "完成: 1  失败: 1" in log
    task = store.task(tid)
    assert task["status"] == "partial", task
    assert [s["state"] for s in task["perf_stages"]] == ["completed", "failed"]
    report = client.get(f"/api/tasks/{tid}/report")
    assert "部分完成" in report.text and "并发 2 · 失败" in report.text
    for bad in [None, [], ["1k·并发2"]]:
        response = client.post("/api/baselines/import", json={"task_id":tid,"stages":bad})
        assert response.status_code == 409
    response = client.post("/api/baselines/import", json={"task_id":tid, "stages":["1k·并发1"]})
    assert response.status_code == 200 and response.json()["perf_imported"] == 1


def test_missing_archive_does_not_silently_succeed(console, monkeypatch):
    client, store = console
    _, sync = record(console, "original", "official")
    aid = sync["archive"]["id"]
    obj = sync["archive"]["object_id"]
    res = client.post("/api/tasks", json={
        "mode": "consistency", "object_id": obj, "model": "original", "case_ids": [STREAM],
        "options": {"profile": "zhipu", "operation": "record", "archive-id": aid},
    })
    assert res.status_code == 201, res.text
    tid = res.json()["id"]

    def prepare(task, workspace, secrets):
        asyncio.run(execute(task["spec"], task["object"]["url"], "", workspace / "consistency/results",
                            transport=transport("openai")))
        # Simulate deleting the destination in another tab while the task is running.
        deleted = client.delete(f"{BASE}/{aid}")
        if deleted.status_code == 409:
            pytest.skip("Deletion blocked during capture")
        assert deleted.status_code == 200
        return ["/bin/echo", "fixture"], {"PATH": "/usr/bin:/bin"}

    monkeypatch.setattr(engine, "prepare_run", prepare)
    Runner(store).run(tid)
    task = store.task(tid)
    assert (store.directory / "tasks" / tid / "artifacts/consistency/summary.json").exists()
    assert not archives.list_archives(store)
    assert task["status"] != "succeeded" or task.get("error") or task.get("archive_error"), (
        "capture succeeded but destination was deleted and task has no warning"
    )


def test_preview_mixed_origin_history_and_stale_write(console):
    client, store = console
    _, sync = record(console, "alpha", "ref", (BASIC, STREAM))
    aid = sync["archive"]["id"]
    other, _ = record(console, "beta")
    body = dict(task_id=other["id"], archive_id=aid, merge_mode="safe_overwrite")
    preview = client.post(BASE+"/from-task", json={**body, "preview": True}).json()
    assert preview["conflicts"] and preview["overwritten"] == 1
    history = f"{BASE}/{aid}/versions"
    assert client.get(history).json() == []
    assert client.post(BASE+"/from-task", json=body).status_code == 409
    body.update(allow_mixed=True, expected_updated=preview["updated"])
    assert client.post(BASE+"/from-task", json=body).status_code == 201
    assert client.post(BASE+"/from-task", json=body).status_code == 409
    version, = client.get(history).json()
    assert version["changed"] == [BASIC]
    uri = history + "/" + version["id"]
    clone = client.post(uri, json=dict(action="clone", name="before")).json()
    assert archives.get_archive_case(store, clone["id"], BASIC)["source"]["model"] == "alpha"
    assert archives.get_archive_case(store, aid, BASIC)["source"]["model"] == "beta"
    assert client.post(uri, json=dict(action="restore")).status_code == 200
    assert archives.get_archive_case(store, aid, BASIC)["source"]["model"] == "alpha"
    assert len(client.get(history).json()) == 2
    assert client.post(uri, json=dict(action="delete")).status_code == 200
    assert len(client.get(history).json()) == 1


def test_version_diff_tracks_all_changes_to_live_archive_and_restore(console):
    client, store = console
    kept, added = "openai__basic_multi_turn", "openai__param_json_object"
    _, sync = record(console, "alpha", "reference", (BASIC, STREAM, kept))
    aid = sync["archive"]["id"]
    path = f"{BASE}/{aid}"
    assert client.delete(f"{path}/cases/{STREAM}").status_code == 200
    snapshot, = client.get(path + "/versions").json()
    assert snapshot["changed"] == [STREAM]
    endpoint = path + "/versions/" + snapshot["id"]
    newer, _ = record(console, "alpha", cases=(BASIC, added))
    body = dict(task_id=newer["id"], archive_id=aid, merge_mode="safe_overwrite")
    assert client.post(BASE + "/from-task", json=body).status_code == 201
    history = client.get(path + "/versions").json()
    before = client.get(path).json()
    assert client.get(endpoint + "/diff").json() == dict(
        created=snapshot["created"], previous_count=3, current_count=3,
        added=[added], removed=[STREAM], changed=[BASIC], unchanged_count=1,
    )
    assert client.get(path).json() == before
    assert client.get(path + "/versions").json() == history

    assert client.post(endpoint, json=dict(action="restore")).status_code == 200
    assert client.get(endpoint + "/diff").json() == dict(
        created=snapshot["created"], previous_count=3, current_count=3,
        added=[], removed=[], changed=[], unchanged_count=3,
    )


def test_version_diff_compares_complete_records_without_returning_evidence(console):
    client, store = console
    _, sync = record(console, "alpha", "reference", (BASIC, STREAM))
    aid = sync["archive"]["id"]
    archives.delete_archive_case(store, aid, STREAM)
    snapshot, = client.get(f"{BASE}/{aid}/versions").json()
    endpoint = f"{BASE}/{aid}/versions/{snapshot['id']}/diff"
    root = store.directory / "interface-archives" / aid
    previous = root / "versions" / snapshot["id"]
    case = archives.get_archive_case(store, aid, BASIC)
    case["evidence"][0]["raw"] = "private response"
    archives._write_json(root / "cases" / (BASIC + ".json"), case)
    assert json.loads((root / "index.json").read_text())["cases"][BASIC] == (
        json.loads((previous / "index.json").read_text())["cases"][BASIC])
    assert client.get(endpoint).json() == dict(
        created=snapshot["created"], previous_count=2, current_count=1,
        added=[], removed=[STREAM], changed=[BASIC], unchanged_count=0,
    )


def test_version_diff_rejects_unavailable_snapshots_without_repairing_files(console):
    client, store = console
    _, sync = record(console, "alpha", "reference", (BASIC, STREAM))
    aid = sync["archive"]["id"]
    archives.delete_archive_case(store, aid, STREAM)
    snapshot, = client.get(f"{BASE}/{aid}/versions").json()
    suffix = f"/versions/{snapshot['id']}/diff"
    other = archives.clone_archive(store, aid, name="other")
    assert client.get(f"{BASE}/{other['id']}" + suffix).status_code == 422
    assert client.get(f"{BASE}/{aid}/versions/invalid/diff").status_code == 422
    endpoint = f"{BASE}/{aid}" + suffix
    root = store.directory / "interface-archives" / aid
    previous = root / "versions" / snapshot["id"]
    (previous / "pending").touch()
    assert client.get(endpoint).status_code == 409
    (previous / "pending").unlink()
    for missing in (root / "index.json", previous / "index.json", previous / "cases" / (STREAM + ".json")):
        parked = missing.with_suffix(".saved")
        missing.rename(parked)
        assert client.get(endpoint).status_code == 409
        assert not missing.exists()
        parked.rename(missing)
    assert client.get(endpoint).status_code == 200


def test_threshold_and_incomplete_summary(tmp_path):
    from web.progress import perf_outcome, perf_stages
    group = tmp_path / "_group_1"
    group.mkdir()
    events = [dict(state=s, bucket="1k", parallel=p, planned=4)
              for s, p in [("completed", 1), ("threshold", 1), ("planned", 2)]]
    (group / "stages.jsonl").write_text("\n".join(map(json.dumps, events)))
    folder = tmp_path / "perf-1k-test/parallel_1_number_4"
    folder.mkdir(parents=True)
    file = folder / "benchmark_summary.json"
    file.write_text(json.dumps({"Total Requests":4, "Success Requests":2}))
    stages = perf_stages(tmp_path)
    assert stages[1]["state"] == "early_stopped"
    assert perf_outcome(stages, 0)[0] == "early_stopped"
    file.write_text(json.dumps({"Total Requests":3, "Success Requests":2}))
    assert perf_outcome(perf_stages(tmp_path), 0)[0] == "failed"


def test_historical_eval_gap_reproducible_after_baseline_edit(console, monkeypatch):
    client, store = console
    monkeypatch.setattr(engine, "readiness", lambda: {"ready": True})
    monkeypatch.setattr(client.app.state.environment, "validated", lambda spec: True)
    obj = client.post("/api/objects", json={"name": "sample", "url": "https://sample.example/v1"}).json()
    data = {"results": [{"dataset": "arxivmath", "score": 0.7, "success": True, "num_samples": 10}]}

    def baseline(score):
        res = client.post("/api/baselines", json={"model": "sample", "dataset": "arxivmath", "score": score})
        assert res.status_code == 201, res.text

    baseline(60)
    res = client.post("/api/tasks", json={"object_id": obj["id"], "model": "sample", "mode": "eval",
                                          "datasets": ["arxivmath"], "baseline": "custom", "baseline_model": "sample"})
    assert res.status_code == 201, res.text
    tid = res.json()["id"]

    def fake_eval(task, workspace, secrets):
        folder = workspace / "eval/results/run"
        folder.mkdir(parents=True)
        (folder / "all_eval_summary.json").write_text(json.dumps(data))
        return ["/bin/echo", "eval fixture"], {"PATH": "/usr/bin:/bin"}

    monkeypatch.setattr(engine, "prepare_run", fake_eval)
    Runner(store).run(tid)
    assert store.task(tid)["status"] == "succeeded"
    first = client.get(f"/api/tasks/{tid}/report").text
    assert "(+10.00)" in first
    baseline(80)
    second = client.get(f"/api/tasks/{tid}/report").text
    assert "(+10.00)" in second, f"same task now shows -10.00: {'(-10.00)' in second}"


@pytest.mark.parametrize("problem", ["request", "signature", "timeout", "raw", "429"])
def test_bad_wire_evidence_never_replaces_reference(console, problem):
    client, store = console
    _, sync = record(console, "alpha", "ref")
    aid = sync["archive"]["id"]
    doc = bundle(client, aid)
    case = doc["cases"][0]
    ev = case["evidence"][0]
    if problem == "request":
        ev["request"]["messages"] = []
    elif problem == "signature":
        case.pop("case_signature")
        case.pop("signature")
    elif problem == "raw":
        ev["raw"] = "not JSON"
    else:
        ev["status"] = 408 if problem == "timeout" else 429
    res = client.post(BASE+"/import", params=dict(target_archive_id=aid,merge_mode="safe_overwrite"),
                      content=json.dumps(doc).encode())
    assert res.status_code == 201
    assert res.json()["merged"] == 0 and res.json()["invalid_skipped"] == 1
    assert client.get(f"{BASE}/{aid}/versions").json() == []
    assert bundle(client, aid)["cases"] != doc["cases"]


def test_restore_on_write_failure_and_recover_pending_snapshot(console, monkeypatch):
    from web import archive_versions
    client, store = console
    _, sync = record(console, "alpha", "ref", (BASIC, STREAM))
    aid = sync["archive"]["id"]
    before = bundle(client, aid)["cases"]
    newer, _ = record(console, "alpha", drop_usage=True)
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("simulated index failure")
        patch.setattr(archives, "_save_index", fail)
        with pytest.raises(OSError, match="index failure"):
            archives.import_from_task(store, newer["id"], archive_id=aid, merge_mode="safe_overwrite")
    assert bundle(client, aid)["cases"] == before
    archives.delete_archive_case(store, aid, BASIC)
    directory = store.directory / "interface-archives" / aid
    version, = archive_versions.versions(directory)
    (directory / "versions" / version["id"] / "pending").touch()
    archive_versions.recover(store)
    assert bundle(client, aid)["cases"] == before
    assert not archive_versions.versions(directory)
    assert not list((directory / "cases").glob("*.restore"))


def test_keep_newer_uses_instants_and_preserves_unchanged_origin(console):
    client, store = console
    _, sync = record(console, "alpha", "ref")
    aid = sync["archive"]["id"]
    doc = bundle(client, aid)
    case = doc["cases"][0]
    case["captured_at"] = "2000-01-01T23:30:00-03:00"
    params = dict(target_archive_id=aid, merge_mode="safe_overwrite")
    response = client.post(BASE+"/import",params=params,content=json.dumps(doc).encode())
    assert response.json()["overwritten"] == 1
    params["merge_mode"] = "keep_newer"
    case["captured_at"] = "2000-01-02T01:30:00Z"
    response = client.post(BASE+"/import",params=params,content=json.dumps(doc).encode())
    assert response.json()["skipped"] == 1
    case["captured_at"] = "2000-01-02T04:30:00Z"
    response = client.post(BASE+"/import",params=params,content=json.dumps(doc).encode())
    assert response.json()["overwritten"] == 1
