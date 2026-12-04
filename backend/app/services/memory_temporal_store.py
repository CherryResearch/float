"""Index dated observations and store their review decisions without copying wording."""

from datetime import datetime, timezone
from uuid import uuid4

from app.services import memory_temporal as temporal
from app.services.temporal_recall import source_states


def schema(changed):
    invalidate = """
        INSERT INTO temporal_dirty SELECT scope FROM temporal_inputs i WHERE source_key=OLD.key
        AND NOT EXISTS (SELECT 1 FROM temporal_dirty d WHERE d.scope=i.scope);
        UPDATE consolidation_proposals SET status=CASE
            WHEN status IN ('accepted','accepted_detached') AND id IN
               (SELECT proposal_id FROM temporal_source_roles WHERE source_key=OLD.key)
            THEN 'accepted_detached' ELSE 'stale' END,source_a=NULL,source_b=NULL,tag=NULL,expires_at=NULL
        WHERE id IN (SELECT proposal_id FROM temporal_evidence WHERE source_key=OLD.key);
        DELETE FROM temporal_plans WHERE id IN (SELECT proposal_id FROM temporal_evidence WHERE source_key=OLD.key);
        DELETE FROM temporal_evidence WHERE proposal_id IN
            (SELECT proposal_id FROM temporal_evidence WHERE source_key=OLD.key);
        DELETE FROM temporal_inputs WHERE source_key=OLD.key;
    """
    return f"""
        CREATE TABLE IF NOT EXISTS temporal_inputs (
            scope TEXT NOT NULL, source_key TEXT NOT NULL, PRIMARY KEY(scope,source_key));
        CREATE INDEX IF NOT EXISTS temporal_input_keys ON temporal_inputs(source_key);
        CREATE TABLE IF NOT EXISTS temporal_dirty (scope TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS temporal_plans (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, signature TEXT NOT NULL,
            review_date TEXT, parent_id TEXT);
        CREATE INDEX IF NOT EXISTS temporal_scope_plans ON temporal_plans(scope);
        CREATE INDEX IF NOT EXISTS temporal_review_dates ON temporal_plans(review_date);
        CREATE INDEX IF NOT EXISTS temporal_parents ON temporal_plans(parent_id);
        CREATE TABLE IF NOT EXISTS temporal_evidence (
            proposal_id TEXT NOT NULL, source_key TEXT NOT NULL, revision TEXT NOT NULL,
            PRIMARY KEY(proposal_id,source_key));
        CREATE INDEX IF NOT EXISTS temporal_source_keys ON temporal_evidence(source_key);
        CREATE INDEX IF NOT EXISTS temporal_filter_keys ON temporal_evidence(source_key COLLATE NOCASE,proposal_id);
        CREATE TABLE IF NOT EXISTS temporal_source_roles (
            proposal_id TEXT NOT NULL, scope TEXT NOT NULL, source_key TEXT NOT NULL, role TEXT NOT NULL,
            effective_on TEXT NOT NULL, observed_on TEXT NOT NULL,
            PRIMARY KEY(proposal_id, source_key, role));
        CREATE INDEX IF NOT EXISTS temporal_role_keys ON temporal_source_roles(source_key,scope);
        CREATE INDEX IF NOT EXISTS temporal_role_scopes ON temporal_source_roles(scope);
        CREATE TABLE IF NOT EXISTS temporal_selection_migration (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), cursor TEXT NOT NULL);
        INSERT OR IGNORE INTO temporal_selection_migration VALUES(1,'');
        DROP TRIGGER IF EXISTS temporal_forget_selection_key;
        DROP TRIGGER IF EXISTS temporal_rename_selection_key;
        INSERT OR IGNORE INTO temporal_dirty SELECT DISTINCT scope FROM temporal_inputs;
        DROP TRIGGER IF EXISTS temporal_change;
        DROP TRIGGER IF EXISTS temporal_remove;
        DROP TRIGGER IF EXISTS temporal_remove_v2;
        DROP TRIGGER IF EXISTS temporal_change_v2;
        CREATE TRIGGER IF NOT EXISTS temporal_remove_v3 AFTER DELETE ON memories BEGIN
            {invalidate}
            DELETE FROM temporal_source_roles WHERE source_key=OLD.key;
        END;
        CREATE TRIGGER IF NOT EXISTS temporal_change_v3 AFTER UPDATE OF key,payload ON memories
            WHEN {changed} BEGIN
            {invalidate}
            DELETE FROM temporal_source_roles WHERE OLD.key IS NOT NEW.key AND source_key=OLD.key;
        END;
    """


def upgrade_selection(db, now, load, version):
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='temporal_selection_ready_v2'"
    ).fetchone():
        return
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='temporal_source_transitions'"
    ).fetchone():
        db.execute(
            """UPDATE consolidation_proposals SET status='accepted_detached' WHERE status='stale' AND id IN
            (SELECT proposal_id FROM temporal_source_transitions WHERE decision='accepted')"""
        )
        db.execute(
            """INSERT OR IGNORE INTO temporal_source_roles
            SELECT proposal_id,scope,source_key,role,effective_on,observed_on FROM temporal_source_transitions"""
        )
        db.execute("DROP TABLE temporal_source_transitions")
    cursor = db.execute(
        "SELECT cursor FROM temporal_selection_migration WHERE singleton=1"
    ).fetchone()[0]
    rows = db.execute(
        """SELECT c.*,p.scope FROM temporal_plans p JOIN consolidation_proposals c ON c.id=p.id
        WHERE p.id>? ORDER BY p.id LIMIT 33""",
        (cursor,),
    ).fetchall()
    for row in rows[:32]:
        if row["rule"] != "temporal" or row["status"] == "stale":
            continue
        if db.execute(
            "SELECT 1 FROM temporal_source_roles WHERE proposal_id=? LIMIT 1",
            (row["id"],),
        ).fetchone():
            continue
        rendered = present(db, row, now, load, version)
        if rendered:
            index_transition(db, row["id"], row["scope"], rendered[0])
        else:
            # Legacy evidence may already be private or expired. Hold all
            # participants if the former transition cannot be safely reconstructed.
            db.execute(
                """INSERT OR IGNORE INTO temporal_source_roles
                SELECT proposal_id,?,source_key,'unavailable','','' FROM temporal_evidence WHERE proposal_id=?""",
                (row["scope"], row["id"]),
            )
    if len(rows) > 32:
        db.execute(
            "UPDATE temporal_selection_migration SET cursor=? WHERE singleton=1",
            (rows[31]["id"],),
        )
    else:
        db.execute(
            "CREATE INDEX temporal_selection_ready_v2 ON temporal_source_roles(scope,effective_on)"
        )


def index_observations(db, key, item):
    for scope in {fact.scope for fact in temporal.observations(key, item)}:
        if db.execute(
            "INSERT OR IGNORE INTO temporal_inputs VALUES(?,?)", (scope, key)
        ).rowcount:
            db.execute("INSERT OR IGNORE INTO temporal_dirty VALUES(?)", (scope,))


def _stale(db, proposal_id):
    db.execute(
        """UPDATE consolidation_proposals SET status=CASE
           WHEN status IN ('accepted','accepted_detached') AND EXISTS
             (SELECT 1 FROM temporal_source_roles r WHERE r.proposal_id=consolidation_proposals.id)
           THEN 'accepted_detached' ELSE 'stale' END, source_a=NULL,source_b=NULL,expires_at=NULL WHERE id=?""",
        (proposal_id,),
    )
    db.execute("DELETE FROM temporal_evidence WHERE proposal_id=?", (proposal_id,))
    db.execute("DELETE FROM temporal_plans WHERE id=?", (proposal_id,))


def _keyed_facts(sources, scope):
    return [
        fact
        for key, item in sources.items()
        for fact in temporal.observations(key, item)
        if fact.scope == scope
    ]


def index_transition(db, ident, scope, plan):
    # Only store identities and dates here. Automatic recall never needs to
    # fetch the previous observation or decrypt a wording revision to filter it.
    for change in plan["changes"]:
        if not change["previous_evidence_keys"]:
            continue
        effective = change["effective_from"]
        for role, keys, observed in (
            ("previous", change["previous_evidence_keys"], change["previous_from"]),
            ("replacement", change["evidence_keys"], effective),
        ):
            db.executemany(
                "INSERT OR REPLACE INTO temporal_source_roles VALUES(?,?,?,?,?,?)",
                [(ident, scope, key, role, effective, observed) for key in keys],
            )


def _offer(db, plan, scope, sources, now, version, expiry, *, parent=None):
    keys = temporal.evidence_keys(plan)
    sig = temporal.digest(plan)
    revisions = [(key, version(sources[key])) for key in keys]
    rule = "temporal_due" if parent else "temporal"
    ident = temporal.digest([rule, scope, sig, revisions])
    previous = db.execute(
        "SELECT status FROM consolidation_proposals WHERE id=?", (ident,)
    ).fetchone()
    if previous and previous[0] == "accepted_detached":
        # Restoration or key reuse starts a fresh review. The detached receipt
        # continues to suppress the old predecessor, without inheriting its vote.
        for (candidate,) in db.execute(
            "SELECT id FROM temporal_plans WHERE scope=? AND signature=?", (scope, sig)
        ):
            evidence = db.execute(
                "SELECT source_key,revision FROM temporal_evidence WHERE proposal_id=? ORDER BY source_key",
                (candidate,),
            )
            if revisions == [tuple(row) for row in evidence]:
                return candidate, 0
        ident = uuid4().hex
    dates = [expiry(sources[k]) for k in keys]
    expires = min((n for n in dates if n is not None), default=None)
    second = revisions[1] if len(keys) > 1 else (None, None)
    inserted = db.execute(
        """INSERT INTO consolidation_proposals(id,rule,source_a,revision_a,source_b,revision_b,created_at,expires_at)
           VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status='pending',
           source_a=excluded.source_a,source_b=excluded.source_b,created_at=excluded.created_at,
           reviewed_at=NULL,expires_at=excluded.expires_at WHERE consolidation_proposals.status='stale'""",
        (ident, rule, *revisions[0], *second, now, expires),
    ).rowcount
    if inserted:
        if not parent:
            index_transition(db, ident, scope, plan)
        # An accepted decision arms the reminder. Unreviewed suggestions can
        # stay pending indefinitely without occupying the scheduler's due range.
        db.execute(
            "INSERT INTO temporal_plans VALUES(?,?,?,?,?)",
            (ident, scope, sig, None, parent),
        )
        db.executemany(
            "INSERT INTO temporal_evidence VALUES(?,?,?)",
            [(ident, k, v) for k, v in revisions],
        )
        if parent:
            db.execute(
                "UPDATE temporal_plans SET review_date=NULL WHERE id=?", (parent,)
            )
    return ident, inserted


def due_rows(db, now, limit):
    today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    return db.execute(
        """SELECT c.* FROM temporal_plans p INDEXED BY temporal_review_dates
           JOIN consolidation_proposals c ON c.id=p.id
           WHERE p.review_date<=? AND c.status='accepted' AND (c.expires_at IS NULL OR c.expires_at>?)
           AND NOT EXISTS (SELECT 1 FROM temporal_plans child WHERE child.parent_id=p.id)
           ORDER BY p.review_date,p.id LIMIT ?""",
        (today, now, limit),
    ).fetchall()


def release_due(db, now, limit, load, version, expiry):
    created = 0
    for row in due_rows(db, now, limit):
        rendered = present(db, row, now, load, version)
        if rendered is None:
            _stale(db, row["id"])
            continue
        plan, sources = rendered
        scope = db.execute(
            "SELECT scope FROM temporal_plans WHERE id=?", (row["id"],)
        ).fetchone()[0]
        _, inserted = _offer(
            db, plan, scope, sources, now, version, expiry, parent=row["id"]
        )
        created += inserted
    return created


def _offer_conflicts(db, facts, sources, today, now, offer):
    competing = []
    for i, first in enumerate(facts):
        for other in facts[i + 1 :]:
            if (
                first.key == other.key
                or first.subject.casefold() != other.subject.casefold()
                or first.relation.casefold() != other.relation.casefold()
                or first.target.casefold() != other.target.casefold()
            ):
                continue
            if first.value.casefold() != other.value.casefold() and (
                first.when.startswith(other.when) or other.when.startswith(first.when)
            ):
                competing.append((first.key, other.key))
    if not competing:
        return 0
    states = source_states(db, sources, today=today)
    created = 0
    for left, right in competing:
        if {states.get(left), states.get(right)} == {"current", "pending"}:
            created += offer(
                db,
                "temporal_conflict",
                {left: sources[left], right: sources[right]},
                now,
            )
    return created


def reconcile(db, now, limit, load, version, expiry, offer):
    """Finish a bounded number of dirty scopes after the source cursor reaches its end."""
    today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    scopes = db.execute(
        "SELECT scope FROM temporal_dirty ORDER BY scope LIMIT ?", (limit,)
    ).fetchall()
    created = 0
    for (scope,) in scopes:
        rows = db.execute(
            "SELECT source_key FROM temporal_inputs WHERE scope=? ORDER BY source_key LIMIT ?",
            (scope, temporal.MAX_SCOPE + 1),
        ).fetchall()
        # Partial evidence can hide contradictions. Abstain when the scope exceeds
        # the bound rather than choosing arbitrary facts to represent the subject.
        sources = {}
        if len(rows) <= temporal.MAX_SCOPE:
            for (key,) in rows:
                item = load(db, key, now)
                if item is not None:
                    sources[key] = item
        current_ids = set()
        facts = _keyed_facts(sources, scope)
        for plan in temporal.plans(facts):
            ident, inserted = _offer(db, plan, scope, sources, now, version, expiry)
            current_ids.add(ident)
            created += inserted
            if (
                plan["review_on"]
                and plan["review_on"] <= today
                and db.execute(
                    "SELECT 1 FROM consolidation_proposals WHERE id=? AND status='accepted'",
                    (ident,),
                ).fetchone()
            ):
                child, inserted = _offer(
                    db, plan, scope, sources, now, version, expiry, parent=ident
                )
                current_ids.add(child)
                created += inserted
        created += _offer_conflicts(db, facts, sources, today, now, offer)
        for (ident,) in db.execute(
            "SELECT id FROM temporal_plans WHERE scope=?", (scope,)
        ).fetchall():
            if ident not in current_ids:
                # Separate new or contradictory evidence cannot revoke a user's
                # accepted source selection. Its own source revisions still do.
                if db.execute(
                    """SELECT 1 FROM consolidation_proposals p
                    WHERE p.id=? AND p.status='accepted' AND EXISTS
                    (SELECT 1 FROM temporal_source_roles r WHERE r.proposal_id=p.id)""",
                    (ident,),
                ).fetchone():
                    continue
                _stale(db, ident)
        db.execute("DELETE FROM temporal_dirty WHERE scope=?", (scope,))
    remaining = bool(db.execute("SELECT 1 FROM temporal_dirty LIMIT 1").fetchone())
    return created, remaining


def present(db, row, now, load, version):
    """Recreate the proposed changes from the current, revision-checked evidence."""
    if row["status"] == "stale":
        return None
    plan_row = db.execute(
        "SELECT * FROM temporal_plans WHERE id=?", (row["id"],)
    ).fetchone()
    if plan_row is None:
        return None
    if (
        plan_row["parent_id"]
        and not db.execute(
            "SELECT 1 FROM consolidation_proposals WHERE id=? AND status='accepted'",
            (plan_row["parent_id"],),
        ).fetchone()
    ):
        return None
    evidence = db.execute(
        "SELECT source_key,revision FROM temporal_evidence WHERE proposal_id=? ORDER BY source_key",
        (row["id"],),
    ).fetchall()
    sources = {}
    for key, expected in evidence:
        item = load(db, key, now)
        if item is None or version(item) != expected:
            return None
        sources[key] = item
    for plan in temporal.plans(_keyed_facts(sources, plan_row["scope"])):
        if temporal.digest(plan) == plan_row["signature"]:
            return plan, sources
    return None


def decision_changed(db, ident, status, review_on):
    row = db.execute(
        "SELECT scope,parent_id FROM temporal_plans WHERE id=?", (ident,)
    ).fetchone()
    if row is None or row["parent_id"]:
        return
    db.execute(
        "UPDATE temporal_plans SET review_date=? WHERE id=?",
        (review_on if status == "accepted" else None, ident),
    )
    db.execute("INSERT OR IGNORE INTO temporal_dirty VALUES(?)", (row["scope"],))
    if status != "accepted":
        for (child,) in db.execute(
            "SELECT id FROM temporal_plans WHERE parent_id=?", (ident,)
        ).fetchall():
            _stale(db, child)


def project(edge, visible, nodes, links):
    """Project approved observations and evidence onto the existing graph view."""
    plan = edge["temporal"]

    def node(label, role):
        fingerprint = temporal.digest([role, label.casefold()])
        key = f"memory:dated:{fingerprint[:24]}"
        nodes[key] = dict(
            id=key, label=label, type="reviewed_anchor", graph_key="memory", level=1
        )
        return key

    subject = node(plan["subject"], "person")
    for key in edge["source_keys"]:
        links[(key, subject)] = dict(
            source=visible[key],
            target=subject,
            category="supports_observation",
            type="explicit",
            graph_key="memory",
            weight=1.0,
            proposal_id=edge["id"],
        )
    for change in plan["changes"]:
        role = {
            "Leave for program": "program",
            "Enrollment": "program",
            "Primary activity": "program",
            "Employment": "employer",
        }.get(change["relation"], "context")
        target = node(change["target"], role)
        source = (
            node(change["value"], "employer")
            if change["relation"] == "Leave for program"
            else subject
        )
        for previous in (True, False):
            value = change["previous"] if previous else change["value"]
            if not value:
                continue
            observed = change["previous_from"] if previous else change["effective_from"]
            identity = (subject, change["relation"], target, value, observed)
            existing = links.get(identity, {})
            links[identity] = dict(
                source=source,
                target=target,
                subject=plan["subject"],
                weight=1.0,
                type="explicit",
                category=change["relation"],
                label=value,
                graph_key="memory",
                proposal_id=edge["id"],
                observed_from=observed,
                superseded_on=change["effective_from"]
                if previous
                else existing.get("superseded_on"),
                review_on=plan["review_on"],
                evidence_keys=change["previous_evidence_keys"]
                if previous
                else change["evidence_keys"],
            )
