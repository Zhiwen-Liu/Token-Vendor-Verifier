"""Model grouping never changes the physical source or its evidence."""
import asyncio
import json
import sqlite3

import pytest

from tvv.consistency.runner import execute, execute_pair
from web import interface_archives as archives
from web.app import Store
from web.archive_versions import BINDINGS
from web.tests.test_interface import transport
from web.tests.test_review_regressions import BASE, BASIC, STREAM, console, record

OFFLINE = "/api/interface/offline-compare"


def test_legacy_migration_is_additive_and_runs_once(tmp_path):
    db = sqlite3.connect(tmp_path / "state.sqlite")
    db.execute("""CREATE TABLE interface_archives (
        id TEXT PRIMARY KEY,name TEXT UNIQUE,profile TEXT,tag TEXT,notes TEXT,
        object_id TEXT,object_name TEXT,url TEXT,anthropic_url TEXT,model TEXT,
        provider_name TEXT,channel TEXT,created TEXT,updated TEXT)""")
    for tag in ("official", "platform", "snapshot"):
        db.execute("INSERT INTO interface_archives VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (tag, tag, "zhipu", tag, "notes", "id", "obj", "url", "messages",
                    "alias", "provider", "001", "created", "updated"))
    before = db.execute("SELECT * FROM interface_archives ORDER BY id").fetchall()
    db.commit()
    db.close()

    store = Store(tmp_path)
    rows = store.rows("SELECT * FROM interface_archives ORDER BY id")
    assert [tuple(row.values())[:-2] for row in rows] == before
    assert [r["standard_model"] for r in rows] == ["", "", ""]
    assert [r["source_kind"] for r in rows] == ["official", "", ""]
    store.execute("UPDATE interface_archives SET source_kind='' WHERE tag='official'")
    store.db.close()
    reopened = Store(tmp_path)
    assert not reopened.rows("SELECT id FROM interface_archives WHERE source_kind<>''")
    reopened.db.close()


def test_edit_and_version_actions_preserve_origin_and_classification(console):
    client, store = console
    task, _ = record(console, "alias")
    fields = dict(standard_model="  Canonical  ", source_kind="vendor")
    created = client.post(BASE, json=dict(name="empty", **fields)).json()
    assert created["version_count"] == 0
    assert created["standard_model"] == "Canonical" and created["model"] == ""
    aid = created["id"]
    path = f"{BASE}/{aid}"
    body = dict(task_id=task["id"], archive_id=aid, merge_mode="safe_overwrite")
    first = client.post(BASE + "/from-task", json=body).json()["archive"]
    assert first["version_count"] == 1 and first["model"] == "alias"
    assert client.get(path+"/versions").json()[0]["count"] == 0
    case = archives.get_archive_case(store, aid, BASIC)
    changed = client.patch(path, json=dict(standard_model="Renamed", source_kind="official")).json()
    assert [changed[k] for k in BINDINGS] == [first[k] for k in BINDINGS]
    assert archives.get_archive_case(store, aid, BASIC) == case
    assert changed["version_count"] == 1
    assert client.patch(path, json=dict(model="overwritten")).status_code == 422
    assert client.patch(path, json=dict(standard_model="bad\nmodel")).status_code == 422
    assert client.patch(path, json=dict(source_kind="platform")).status_code == 422
    assert client.post(BASE+"/from-task", json={**body, **fields, "allow_mixed": True}).status_code == 409
    assert client.post(BASE+"/from-task", json=body).json()["archive"]["version_count"] == 2
    assert client.get(BASE).json()["archives"][0]["version_count"] == 2
    version = client.get(path+"/versions").json()[0]
    endpoint = path + "/versions/" + version["id"]
    client.patch(path, json=dict(standard_model="Latest", source_kind="vendor"))
    for arc in (client.post(path+"/clone", json={"name": "copy"}).json(),
                client.post(endpoint, json=dict(action="clone", name="snapshot")).json(),
                client.post(endpoint, json=dict(action="restore")).json()):
        assert arc["model"] == "alias" and arc["standard_model"] == "Latest"
        assert arc["source_kind"] == "vendor"
    assert client.patch(path, json=dict(standard_model="", source_kind="")).json()["source_kind"] == ""


@pytest.mark.parametrize("operation", ["record", "direct", "compare"])
def test_capture_only_groups_requested_side_and_keeps_channel(console, operation):
    client, store = console
    obj = client.post("/api/objects", json=dict(name="V", url="https://v.example/v1", api_key="test-v-key")).json()
    prefix = "archive" if operation == "record" else "sync-archive"
    options = {"operation": operation, "profile": "zhipu", "provider-name": "Vendor", "channel": "-007",
               prefix+"-name": "new", prefix+"-source-kind": "vendor", prefix+"-standard-model": " Core "}
    body = dict(mode="consistency", object_id=obj["id"], model="vendor-alias", case_ids=[BASIC], options=options)
    if operation == "direct":
        other = client.post("/api/objects", json=dict(name="A", url="https://a.example/v1", api_key="test-a-key")).json()
        body.update(object_id=other["id"], model="other",
                    target_b=dict(object_id=obj["id"], model="vendor-alias", provider_name="Vendor", channel="007"))
        options.update({"provider-name": "other", "channel": "008"})
    elif operation == "compare":
        _, ref = record(console, "ref", "orig")
        options["reference"] = "archive:" + ref["archive"]["id"]
    for key, value in (("-source-kind", "platform"), ("-standard-model", "a"*301)):
        invalid = {**body, "options": {**options, prefix+key: value}}
        assert client.post("/api/tasks", json=invalid).status_code == 422
    res = client.post("/api/tasks", json=body)
    assert res.status_code == 201, res.text
    task = res.json()
    folder = store.directory / "tasks" / task["id"]
    output = folder / "artifacts/consistency"
    if operation == "direct":
        asyncio.run(execute_pair(task["spec"], other, obj, ("", ""), output,
                                 transports=(transport("openai"), transport("openai"))))
    else:
        ref = json.loads((folder/"reference.json").read_text()) if operation == "compare" else None
        asyncio.run(execute(task["spec"], obj["url"], "", output, reference=ref, transport=transport("openai")))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task["id"],))
    arc = archives.sync_from_task_if_configured(store, store.task(task["id"]))["archive"]
    assert (arc["source_kind"], arc["standard_model"], arc["version_count"]) == ("vendor", "Core", 1)
    assert arc["object_id"] == obj["id"] and not arc["mixed"]
    origin = archives.get_archive_case(store, arc["id"], BASIC)["source"]
    for row in (arc, origin):
        assert (row["model"], row["provider_name"], row["channel"]) == ("vendor-alias", "Vendor", "007")
    assert origin["side"] == ("a" if operation == "record" else "b")
    assert origin["task_id"] == task["id"]


def test_same_group_cannot_override_channel_or_reclassify_target(console):
    client, store = console
    task, _ = record(console, "alias")
    empty = client.post(BASE, json=dict(name="bound", model="alias", channel="005",
                                        source_kind="vendor", standard_model="group")).json()
    aid = empty["id"]
    body = dict(task_id=task["id"], archive_id=aid)
    preview = client.post(BASE+"/from-task", json={**body, "preview": True}).json()
    assert any("渠道" in c for c in preview["conflicts"])
    assert client.post(BASE+"/from-task", json=body).status_code == 409
    assert archives.get_archive(store, aid)["version_count"] == 0
    options = {**task["spec"]["options"], "archive-id": aid, "channel": "005", "archive-source-kind": "official"}
    res = client.post("/api/tasks", json=dict(mode="consistency", object_id=task["object"]["id"],
                                              model="alias", case_ids=[BASIC], options=options))
    assert res.status_code == 409
    mixed = client.post(BASE+"/from-task", json={**body, "allow_mixed": True}).json()["archive"]
    assert mixed["channel"] == "005" and mixed["mixed"] and mixed["source_kind"] == "vendor"


def test_official_pair_checks_current_archive_and_raw_origin_before_comparing(console):
    client, store = console
    original, ref = record(console, "alpha", "official", (BASIC, STREAM))
    aid = ref["archive"]["id"]
    task, _ = record(console, "beta", cases=(BASIC, STREAM))
    source = dict(task_id=task["id"], name="vendor", source_kind="vendor", standard_model=" ALPHA ")
    assert client.post(BASE+"/from-task", json={**source, "preview": True}).json()["merged"] == 2
    assert len(client.get(BASE).json()["archives"]) == 1
    b = client.post(BASE+"/from-task", json=source).json()["archive"]
    assert b["standard_model"] == "ALPHA" and b["model"] == "beta" and b["source_kind"] == "vendor"
    a_src, b_src = dict(type="archive", id=aid), dict(type="archive", id=b["id"])
    pair = dict(source_a=a_src, source_b=b_src, official_pair=True, case_ids=[BASIC])
    selected = dict(pair, source_a=dict(a_src, expected_updated=ref["archive"]["updated"]),
                    source_b=dict(b_src, expected_updated=b["updated"]))
    result = client.post(OFFLINE, json=selected)
    assert result.status_code == 201, result.text
    assert result.json()["spec"]["target_b"]["model"] == "beta"
    for key, current in (("source_a", original), ("source_b", task)):
        body = dict(task_id=current["id"], archive_id=selected[key]["id"], merge_mode="safe_overwrite")
        updated = client.post(BASE+"/from-task", json=body).json()["archive"]
        assert client.post(OFFLINE, json=selected).status_code == 409
        selected[key]["expected_updated"] = updated["updated"]
    assert client.post(OFFLINE, json={**pair, "source_b": a_src}).status_code == 422
    assert client.post(OFFLINE, json={**pair, "source_a": b_src, "source_b": a_src}).status_code == 422
    assert client.post(OFFLINE, json={**pair, "source_b": dict(type="task", id=task["id"])}).status_code == 422
    other = archives.create_archive(store, name="other", source_kind="vendor", profile="deepseek", model="alpha")
    assert "套件" in client.post(OFFLINE, json={**pair, "source_b": dict(type="archive", id=other["id"])}).text
    empty = archives.create_archive(store, name="alpha", source_kind="vendor")
    assert "标准模型" in client.post(OFFLINE, json={**pair, "source_b": dict(type="archive", id=empty["id"])}).text

    path = BASE + "/" + b["id"]
    client.patch(path, json=dict(source_kind=""))
    assert client.post(OFFLINE, json=pair).status_code == 422
    client.patch(path, json=dict(source_kind="vendor", standard_model="changed"))
    assert client.post(OFFLINE, json=pair).status_code == 422
    assert client.post(OFFLINE, json=dict(source_a=a_src, source_b=b_src)).status_code == 201
    client.patch(path, json=dict(standard_model="alpha"))
    # Stale clean index, conflicting actual evidence, even outside the requested case.
    raw = store.directory / "interface-archives" / b["id"] / "cases" / f"{STREAM}.json"
    case = json.loads(raw.read_text())
    case["source"]["channel"] = "other"
    raw.write_text(json.dumps(case))
    assert "混合来源" in client.post(OFFLINE, json=pair).text
    assert client.post(OFFLINE, json={**pair, "official_pair": False}).status_code == 201


def test_compare_detail_uses_frozen_reference_verdict_and_time_only(console):
    client, store = console
    _, synced = record(console, "alpha", "reference", cases=(BASIC, STREAM), drop_usage=True)
    arc = synced["archive"]
    body = dict(mode="consistency", object_id=arc["object_id"], model="candidate", case_ids=[BASIC, STREAM],
                options=dict(operation="compare", profile="zhipu", reference="archive:"+arc["id"]))
    task = client.post("/api/tasks", json=body).json()
    folder = store.directory / "tasks" / task["id"]
    output = folder / "artifacts/consistency"
    pinned = folder / "reference.json"
    snapshot = json.loads(pinned.read_text())
    asyncio.run(execute(task["spec"], arc["url"], "", output, reference=snapshot, transport=transport("openai")))
    store.execute("UPDATE tasks SET status='succeeded', finished=? WHERE id=?", ("2030-01-01T00:00:00Z", task["id"]))
    raw_summary = (output / "summary.json").read_bytes()
    original = {c["id"]: c for c in snapshot["cases"]}
    assert original[BASIC]["verdict"] == "fail"
    _, newer = record(console, "alpha", "newer")
    plan = client.post(BASE+"/from-task", json=dict(
        task_id=task["id"], side="a", archive_id=newer["archive"]["id"], case_ids=[BASIC],
        merge_mode="keep_newer", preview=True)).json()
    assert plan["skipped"] == 1 and plan["overwritten"] == 0
    # The current archive can be removed or replaced without changing reference A.
    archives.delete_archive(store, arc["id"])
    snapshot["cases"].reverse()
    original[BASIC]["evidence"][0]["headers"] = {"internal": "sensitive-raw-response"}
    original[BASIC]["reason"] = "private-reason"
    snapshot["cases"].append(dict(id="extra", verdict="pass", evidence_complete=True))
    pinned.write_text(json.dumps(snapshot))

    def detail():
        response = client.get("/api/tasks/" + task["id"])
        assert response.status_code == 200
        assert "sensitive-raw-response" not in response.text and "private-reason" not in response.text
        return response.json()["interface_results"]

    summary = detail()
    assert summary["reference_cases"] == {
        cid: dict(verdict=original[cid]["verdict"], captured_at=original[cid]["captured_at"],
                  capture_status="complete", evidence_complete=True)
        for cid in (BASIC, STREAM)}
    assert next(row for row in summary["cases"] if row["id"] == BASIC)["verdict"] == "pass"

    # Published snapshot takes precedence over the original task folder.
    legacy = {**original[BASIC], "captured_at": "private-reason"}
    legacy.pop("verdict")
    legacy.pop("evidence_complete")
    published = output / "reference.json"
    published.write_text(json.dumps({"cases": [legacy, {"id": STREAM, "verdict": "private-reason"}]}))
    assert detail()["reference_cases"] == {
        BASIC: dict(verdict="unknown", captured_at="", capture_status="complete", evidence_complete=True),
        STREAM: dict(verdict="unknown", captured_at="", capture_status="failed", evidence_complete=False),
    }
    pinned.unlink()
    published.write_text("broken snapshot")
    assert detail()["reference_cases"] == {}
    assert (output / "summary.json").read_bytes() == raw_summary
