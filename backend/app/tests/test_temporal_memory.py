import json
import sqlite3
from datetime import date, datetime, timezone

import pytest
from app.services import memory_consolidation
from app.services.memory_consolidation import MemoryConsolidation, ReviewConflict
from app.services.memory_consolidation_job import MemoryConsolidationJob
from app.services.memory_temporal import MAX_SCOPE
from app.services.temporal_recall import current_source_states, source_states


def save(store, key, value, **fields):
    with sqlite3.connect(store.path) as db:
        db.execute(
            """INSERT INTO memories(key,payload) VALUES(?,?)
               ON CONFLICT(key) DO UPDATE SET payload=excluded.payload""",
            (key, json.dumps({"value": value, "vectorize": True, **fields})),
        )


@pytest.fixture
def store(tmp_path):
    return MemoryConsolidation(tmp_path / "memories.sqlite3")


def scan(store, *, limit=2):
    page = store.scan_batch(limit=limit)
    while not page["done"]:
        page = store.scan_batch(page["next_cursor"], limit=limit)
    return [r for r in store.page()["proposals"] if r["kind"] == "temporal"]


def seed_program(store):
    for key, text in {
        "work": "As of May 2026, Mira works at Alder Studio.",
        "leave": "As of September 2026, Mira is on leave from Alder Studio to attend Cedar MDS.",
        "study": "As of September 2026, Mira is enrolled in Cedar MDS.",
        "primary": "As of September 2026, Mira's primary role is a student in Cedar MDS.",
        "end": "The Cedar MDS program ends in July 2027.",
    }.items():
        save(store, key, text)


def test_multisource_changes_require_review_and_full_evidence(store):
    seed_program(store)
    program, job = sorted(scan(store), key=lambda r: r["label"])
    assert store.page("accepted")["total"] == 0
    assert set(program["source_keys"]) == {"leave", "study", "primary", "end"}
    assert "recall_sources" not in program
    assert [(c["relation"], c["value"]) for c in program["temporal"]["changes"]] == [
        ("Enrollment", "Student"),
        ("Primary activity", "Student"),
        ("Leave for program", "Alder Studio"),
    ]
    assert program["temporal"]["review_on"] == "2027-07"
    assert program["temporal"]["review_evidence_keys"] == ["end"]
    change = job["temporal"]["changes"][0]
    assert (
        change["previous"],
        change["previous_from"],
        change["value"],
        change["effective_from"],
    ) == ("Active", "2026-05", "On leave", "2026-09")
    for p in (program, job):
        store.decide(p["id"], "accept", revision=p["revision"])
    assert store.page("accepted", query="study")["total"] == 1
    with sqlite3.connect(store.path) as db:
        assert source_states(db, ["work", "leave"], today="2026-11-24") == {
            "work": "superseded",
            "leave": "current",
        }
    graph = {
        "nodes": [
            dict(id=k, label=k, type="memory")
            for k in ["work", "leave", "study", "primary", "end"]
        ],
        "links": [],
        "metadata": {"anchor_count": 0, "explicit_edge_count": 0},
    }
    edges = store.augment_projection(graph)["links"]
    assert {
        (e["label"], e["superseded_on"]) for e in edges if e["category"] == "Employment"
    } == {("Active", "2026-09"), ("On leave", None)}
    assert [e["review_on"] for e in edges if e["category"] == "Enrollment"] == [
        "2027-07"
    ]
    # A source beyond the two legacy proposal columns also owns the decision.
    save(
        store,
        "study",
        "As of September 2026, Mira is enrolled in Cedar MDS.",
        sensitivity="protected",
    )
    assert store.page("accepted")["total"] == 1
    with pytest.raises(ReviewConflict):
        store.decide(program["id"], "accept", revision=program["revision"])
    stale = store.page("stale")["proposals"][0]
    assert stale["source_keys"] == [] and "temporal" not in stale


def test_missing_or_conflicting_evidence_never_promotes_student_or_ends_job(store):
    save(store, "job", "As of May 2026, Mira is a designer at Alder Studio.")
    save(store, "study", "September 2026 — Mira enrolled in Cedar MDS.")
    save(store, "other", "September 2026 — Ori went on leave from Alder Studio.")
    save(
        store,
        "hypothesis",
        "As of September 2026, Mira might be on leave from Alder Studio.",
    )
    save(store, "end-1", "The Cedar MDS program ends in July 2027.")
    save(store, "end-2", "The Cedar MDS program ends in June 2027.")
    [program] = scan(store)
    plan = program["temporal"]
    assert [(c["relation"], c["target"]) for c in plan["changes"]] == [
        ("Enrollment", "Cedar MDS")
    ]
    assert plan["review_on"] is None and len(plan["uncertainty"]) == 3
    assert set(plan["review_evidence_keys"]) == {"end-1", "end-2"}
    store.decide(program["id"], "accept")
    assert store.page("accepted")["total"] == 1


def test_reviewed_source_selection_is_independent_for_each_person_and_project(store):
    def field(who, project, value, when):
        return {
            "subject": who,
            "relation": "Preferred editor",
            "target": project,
            "value": value,
            "as_of": when,
            "supersedes": True,
        }

    for k, value in enumerate(["Vim", "Helix", "Zed"], 1):
        save(store, str(k), field("Mira", "Atlas", value, f"2026-0{k}"))
        save(store, f"p{k}", field("Ori", "Atlas", value, f"2026-0{k}"))
        save(store, f"x{k}", field("Mira", "West", value, f"2026-0{k}"))
    proposals = scan(store)
    for proposal in proposals:
        if set(proposal["source_keys"]) != {"x2", "x3"}:
            store.decide(proposal["id"], "accept")
    keys = ["1", "2", "3", "p1", "p2", "p3", "x1", "x2", "x3"]
    with sqlite3.connect(store.path) as db:
        selected = source_states(db, keys, today="2026-11-24")
        assert {k for k, v in selected.items() if v == "current"} == {"3", "p3", "x2"}
        assert selected["x3"] == "pending" and selected["1"] == "superseded"
        february = source_states(db, keys, today="2026-02-28")
        assert {k for k, v in february.items() if v == "current"} == {"2", "p2", "x2"}
        assert february["3"] == "future"
        # Removing the accepted source never restores its superseded predecessor.
        db.execute("DELETE FROM memories WHERE key='3'")
        assert source_states(db, ["1", "2", "3"], today="2026-11-24") == {
            "1": "superseded",
            "2": "superseded",
        }


def test_month_overlap_negation_and_unbounded_scope_abstain(store):
    save(store, "first", "September 2026 — I prefer tea for breakfast.")
    save(store, "mid", "As of September 10, 2026, I now prefer coffee for breakfast.")
    save(store, "maybe", "October 2026 — I might now prefer broth for breakfast.")
    assert not scan(store)
    for i in range(MAX_SCOPE + 1):
        save(
            store,
            f"big{i}",
            {
                "subject": "Mira",
                "relation": "Editor",
                "target": "Studio",
                "value": str(i),
                "as_of": date(2026 + i, 1, 1).isoformat(),
                "supersedes": True,
            },
        )
    assert not scan(store)


def test_undated_wording_capture_and_explicit_correction(store):
    initial = datetime(2026, 5, 7, tzinfo=timezone.utc).timestamp()
    corrected = datetime(2026, 9, 2, tzinfo=timezone.utc).timestamp()
    save(store, "old", "My primary role is a student in Cedar MDS.", created_at=initial)
    save(store, "tea", "I prefer tea for breakfast.", created_at=initial)
    save(
        store,
        "coffee",
        "I now prefer coffee for breakfast.",
        created_at=initial,
        updated_at=corrected,
    )
    proposals = scan(store)
    change = next(p for p in proposals if p["label"] == "Update preference over time")[
        "temporal"
    ]["changes"][0]
    assert (
        change["effective_from"],
        change["previous_from"],
        change["date_basis"],
    ) == ("2026-09-02", "2026-05-07", "recorded")
    assert any(p["temporal"]["subject"] == "You" for p in proposals)


def test_confirmed_due_month_wakes_finished_job_once_without_expiring_source(
    store, monkeypatch
):
    def today(month):
        when = datetime(2027, month, 1, tzinfo=timezone.utc).timestamp()
        monkeypatch.setattr(memory_consolidation.time, "time", lambda: when)

    today(6)
    seed_program(store)
    job = MemoryConsolidationJob(store.path)
    first = job.start()
    while job.step():
        pass
    for p in store.page()["proposals"]:
        store.decide(p["id"], "accept")
    while job.step():
        pass
    assert job.status()["state"] == "complete"
    assert not job.needs_tick(store.path.resolve(), publish_receipts=False)
    today(7)
    assert job.needs_tick(store.path.resolve(), publish_receipts=False)
    assert not job.step()
    request = job.status()
    assert (
        request["state"] == "awaiting_review"
        and request["origin"] == "review_date"
        and request["id"] != first["id"]
    )
    [due] = store.page()["proposals"]
    assert (
        due["predicate"] == "needs_review" and due["temporal"]["review_on"] == "2027-07"
    )
    store.decide(due["id"], "accept")
    while job.step():
        pass
    assert job.status()["state"] == "complete" and not job.needs_tick(
        store.path.resolve(), publish_receipts=False
    )
    assert store.page("accepted")["total"] >= 2
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 5


def test_stable_wording_date_survives_indexing_and_legacy_materialization(store):
    dates = [datetime(2026, m, 1, tzinfo=timezone.utc).timestamp() for m in (3, 6, 10)]
    save(
        store,
        "a",
        "Di prefers tea for breakfast.",
        created_at=dates[0],
        updated_at=dates[0],
    )
    save(
        store,
        "b",
        "Di now prefers coffee for breakfast.",
        created_at=dates[0],
        updated_at=dates[1],
    )
    [proposal] = scan(store)
    store.decide(proposal["id"], "accept")
    save(
        store,
        "b",
        "Di now prefers coffee for breakfast.",
        created_at=dates[0],
        wording_updated_at=dates[1],
        updated_at=dates[2],
    )
    [accepted] = store.page("accepted")["proposals"]
    assert (
        accepted["id"] == proposal["id"]
        and accepted["temporal"]["changes"][0]["effective_from"] == "2026-06-01"
    )


def test_past_tense_day_first_preference_scope_and_single_note_program(store):
    save(
        store,
        "job",
        "7 May 2026: Ira Thorn worked as an accounts officer at Green Studio. Another sentence describes the office.",
    )
    save(
        store,
        "leave",
        "September 2026: Ira Thorn took an approved leave of absence from her position at Green Studio.",
    )
    save(store, "a", "March 2026: For the Kite project, Ira Thorn prefers email.")
    save(
        store,
        "b",
        "September 2026: For the Kite project, Ira Thorn switched from email to chat.",
    )
    save(
        store,
        "program",
        "As of September 2026, Ira Thorn attends Harbor Design. The program ends in July 2027.",
    )
    proposals = scan(store)
    assert len(proposals) == 3
    by_relation = {
        p["temporal"]["changes"][0]["relation"]: p["temporal"] for p in proposals
    }
    assert by_relation["Enrollment"]["review_on"] == "2027-07"
    assert by_relation["Employment"]["changes"][0]["previous_from"] == "2026-05-07"
    assert by_relation["Preference"]["changes"][0]["target"] == "the Kite project"


def test_new_same_date_contradiction_keeps_explicit_accepted_transition(store):
    save(store, "a", "As of March 2026, Ira works at Green Studio.")
    save(store, "b", "As of September 2026, Ira is on leave from Green Studio.")
    [claim] = scan(store)
    store.decide(claim["id"], "accept")
    save(store, "c", "As of September 2026, Ira works at Green Studio.")
    assert not scan(store)
    [conflict] = [
        row for row in store.page()["proposals"] if row.get("acknowledgment_only")
    ]
    assert set(conflict["source_keys"]) == {"b", "c"}
    store.decide(conflict["id"], "accept")
    with sqlite3.connect(store.path) as db:
        assert source_states(db, ["a", "b", "c"], today="2026-11-24") == {
            "a": "superseded",
            "b": "current",
            "c": "pending",
        }
    assert claim["id"] in {r["id"] for r in store.page("accepted")["proposals"]}
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM memories WHERE key='c'")
    assert not scan(store)
    store.decide(claim["id"], "reopen")
    with sqlite3.connect(store.path) as db:
        assert source_states(db, ["a", "b"], today="2026-11-24") == {
            "a": "current",
            "b": "pending",
        }


def test_selection_uses_metadata_only_and_source_lifetime(store):
    save(store, "a", "As of May 2020, Uri works at Cedar Studio.")
    save(store, "b", "As of July 2020, Uri is on leave from Cedar Studio.")
    [claim] = scan(store)
    store.decide(claim["id"], "dismiss")
    assert current_source_states(store.path, ["a", "b"]) == {
        "a": "current",
        "b": "pending",
    }
    store.decide(claim["id"], "reopen")
    store.decide(claim["id"], "accept")
    with sqlite3.connect(store.path) as db:

        def deny_wording(action, table, *_):
            if action == sqlite3.SQLITE_READ and table in {
                "memories",
                "memory_source_versions",
                "temporal_plans",
            }:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny_wording)
        assert source_states(db, ["a", "b", *(f"other{i}" for i in range(20000))]) == {
            "a": "superseded",
            "b": "current",
        }
    save(store, "b", "A direct correction to my wording.")
    assert current_source_states(store.path, ["a", "b"]) == {
        "a": "superseded",
        "b": "current",
    }
    assert store.page("accepted")["total"] == 0
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM memories WHERE key='b'")
    save(store, "b", "An unrelated recipe.")
    assert current_source_states(store.path, ["a", "b"]) == {"a": "superseded"}
    with sqlite3.connect(store.path) as db:
        db.execute("BEGIN EXCLUSIVE")
        assert current_source_states(store.path, ["a", "b"]) == {
            "a": "unavailable",
            "b": "unavailable",
        }


def test_upgrade_existing_decisions_without_a_job(tmp_path):
    path = tmp_path / "memory.sqlite3"
    store = MemoryConsolidation(path)
    save(store, "a", "As of May 2020, Uri works at Cedar Studio.")
    save(store, "b", "As of July 2020, Uri is on leave from Cedar Studio.")
    [claim] = scan(store)
    store.decide(claim["id"], "accept")
    with sqlite3.connect(path) as db:
        db.execute("DROP INDEX temporal_selection_ready_v2")
        db.execute("DELETE FROM temporal_source_roles")
        for i in range(34):
            ident = f"obsolete-review-{i}"
            db.execute(
                """INSERT INTO consolidation_proposals(id,rule,revision_a,status,created_at)
                VALUES(?,'temporal_due','','stale',0)""",
                (ident,),
            )
            db.execute(
                "INSERT INTO temporal_plans VALUES(?,'other','',NULL,NULL)", (ident,)
            )
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='memory_review_jobs'"
        ).fetchone()
    assert current_source_states(path, ["a", "b"]) == {
        "a": "unavailable",
        "b": "unavailable",
    }
    assert MemoryConsolidation.upgrade_existing(path)
    assert current_source_states(path, ["a", "b"]) == {
        "a": "unavailable",
        "b": "unavailable",
    }
    assert MemoryConsolidation.upgrade_existing(path)
    assert not MemoryConsolidation.upgrade_existing(path)
    assert current_source_states(path, ["a", "b"]) == {
        "a": "superseded",
        "b": "current",
    }


def test_new_competitor_held_at_save_before_any_worker_pass(tmp_path):
    from app.base_services import MemoryManager

    path = tmp_path / "memory.sqlite3"
    manager = MemoryManager({"memory_store_path": path})
    store = MemoryConsolidation(path)
    manager.upsert_item("a", "As of May 2020, Oli works at Bright Studio.")
    manager.upsert_item("b", "As of July 2020, Oli is on leave from Bright Studio.")
    [proposal] = scan(store)
    store.decide(proposal["id"], "accept")
    manager.upsert_item("competing", "As of July 2020, Oli works at Bright Studio.")
    manager.upsert_item("other", "As of July 2020, Ren works at Bright Studio.")
    assert current_source_states(path, ["a", "b", "competing", "other"]) == {
        "a": "superseded",
        "b": "current",
        "competing": "pending",
    }
    manager.upsert_item("b", "I corrected the selected wording.")
    assert current_source_states(path, ["a", "b", "competing"]) == {
        "a": "superseded",
        "b": "current",
        "competing": "pending",
    }


def test_same_key_and_identical_observation_require_fresh_decision_after_deletion(
    store,
):
    line = "As of July 2020, Uri is on leave from Cedar Studio."
    save(store, "a", "As of May 2020, Uri works at Cedar Studio.")
    save(store, "b", line)
    [original] = scan(store)
    store.decide(original["id"], "accept")
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM memories WHERE key='b'")
    save(store, "b", line)
    [fresh] = scan(store)
    assert fresh["id"] != original["id"]
    assert current_source_states(store.path, ["a", "b"]) == {
        "a": "superseded",
        "b": "pending",
    }
    store.decide(fresh["id"], "accept")
    assert current_source_states(store.path, ["a", "b"]) == {
        "a": "superseded",
        "b": "current",
    }


def test_new_evidence_updates_waiting_job_without_approving_obsolete_proposal(store):
    save(store, "job", "May 2026: Di works for Pine Studio.")
    save(store, "study", "June 2026: Di attends Birch Design.")
    job = MemoryConsolidationJob(store.path)
    started = job.start()
    while job.step():
        pass
    assert job.status()["state"] == "awaiting_review"
    [old] = store.page()["proposals"]
    save(
        store,
        "leave",
        "June 2026: Di took leave from Pine Studio to attend Birch Design.",
    )
    while job.step():
        pass
    assert job.status()["id"] == started["id"] and job.status()["pass_number"] == 2
    assert len(store.page()["proposals"]) == 2
    with pytest.raises(ReviewConflict):
        store.decide(old["id"], "accept", revision=old["revision"])


def test_normal_memory_edits_keep_observation_date_until_wording_changes(
    store, monkeypatch
):
    from app.base_services import MemoryManager

    manager = MemoryManager({"memory_store_path": store.path})
    march, may, july, november = [
        datetime(2026, month, 12, tzinfo=timezone.utc).timestamp()
        for month in (3, 5, 7, 11)
    ]
    monkeypatch.setattr(memory_consolidation.time, "time", lambda: march)
    manager.upsert_item("earlier", "I prefer tea for breakfast.")
    monkeypatch.setattr(memory_consolidation.time, "time", lambda: may)
    wording = "I now prefer coffee for breakfast."
    manager.upsert_item("later", wording)
    [proposal] = scan(store)
    store.decide(proposal["id"], "accept")

    monkeypatch.setattr(memory_consolidation.time, "time", lambda: july)
    manager.get_item("later", touch=True)
    manager.upsert_item("later", wording, pinned=True)
    manager.upsert_item("later", wording)
    reopened = MemoryManager({"memory_store_path": store.path})
    assert reopened.get_item("later", touch=False)["wording_updated_at"] == may
    [accepted] = store.page("accepted")["proposals"]
    assert accepted["id"] == proposal["id"]
    assert accepted["temporal"]["changes"][0]["effective_from"] == "2026-05-12"

    monkeypatch.setattr(memory_consolidation.time, "time", lambda: november)
    reopened.upsert_item("later", "I now prefer juice for breakfast.")
    assert reopened.get_item("later", touch=False)["wording_updated_at"] == november
    assert store.page("accepted")["total"] == 0
    [replacement] = scan(store)
    assert replacement["temporal"]["changes"][0]["effective_from"] == "2026-11-12"
