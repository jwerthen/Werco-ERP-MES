"""A named, reusable job plan — the catalog entry behind "run that one again".

WHAT THIS IS, AND WHAT IT DELIBERATELY IS NOT
---------------------------------------------
The shop re-runs the same work constantly: the same laser nest group, the same
press-brake part set. Two doors already existed and neither is a catalog:

* **Import Nest Package** re-extracts the PDFs, re-confirms every nest, and
  force-sets ``RELEASED`` — the new job is on the dispatch board before anyone
  has looked at it.
* **Duplicate** copies a plan onto a fresh DRAFT correctly, but you have to go
  *find* last month's work order first. There is no list of "the jobs we re-run".

This row is that list. It is a NAME, a NOTE, a captured PLAN SNAPSHOT and a
provenance link to the work order the plan was captured from. Using it hands the
snapshot to ``services/work_order_duplicate_service.build_work_order_from_plan`` —
the build half of the SAME copy engine ``POST /work-orders/{id}/duplicate`` uses — so
a template can never mint a work order a duplicate could not.

**A template holds its OWN copy of the plan, captured when it is saved.** That is an
owner decision (2026-11-30) reversing the original pointer design: a catalog entry
must not drift when somebody edits the job it came from. Before it, adding an
operation to last month's job, soft-deleting one of its nests or cancelling a tie
silently changed what every future click of the template produced, with the name —
the only thing anyone reads — unchanged.

* ``plan_snapshot`` is the JSON form of
  ``app.schemas.work_order_plan_snapshot.WorkOrderPlanSnapshot``: the header plan
  fields, operations and their instructions, live laser nests (incl. the drawing
  ``document_id`` REFERENCE) and open material ties, exactly what the duplicate copy
  reads off the source. Nothing from the production record — and none of the last
  run's ORDER references: ``customer_po``, ``po_line_item``, ``po_date`` and
  ``sales_order_id`` are stored NULL (owner decision 2026-11-30; ``customer_name`` is
  kept). A new job from a template is a new order.
* Only the source WORK ORDER's content is frozen. Master data is captured by id and
  checked or re-read at use time: a part retired since the save still refuses (409); a
  work center, component part or nest drawing that is gone (or a work center that is
  inactive) refuses 409 with a pointer to refresh; a tie on a deleted part is still
  skipped and reported; units of measure are re-snapshotted; and process-sheet steps
  still come from each family's currently-RELEASED revision.
* Editing or deleting the source job changes nothing a template produces. To take a
  newer version of the job into the template, ``POST /work-order-templates/{id}/refresh``
  re-captures the plan from a live work order (the same one, or another) under a
  required audit row. That verb is also the only writer of ``source_work_order_id``
  after the save.

**One engine, not two.** The rejected alternative used to be argued here: a frozen plan
"would need a second copy service". It does not, because the engine was SPLIT rather
than duplicated — ``capture_work_order_plan`` reads a work order into the snapshot,
``build_work_order_from_plan`` turns a snapshot into a DRAFT, and
``duplicate_work_order`` is just capture-then-build. Every rule (quantity scaling,
nest-derived quantity, tie re-derivation, skips, refusals) lives in build, once.

**Legacy rows (pre-136) have a NULL snapshot.** They are captured lazily from their
source the first time they are read by a person or used, inside that transaction,
with a required audit row (``work_order_template_service.ensure_plan_snapshot``) — so
no template keeps silently following its source after rollout. Until then a read
summarises an in-memory capture, which is exactly what the backfill will store.

THE SOURCE IS PROVENANCE NOW — AND THE FK STILL HOLDS IT
---------------------------------------------------------
``source_work_order_id`` below is ``nullable=False`` with a PLAIN
``ForeignKey("work_orders.id")`` and **no** ``ON DELETE`` clause (migration ``087``).
The template no longer reads the source to produce a job, but the link is kept and so
is ``DELETE /work-orders/{id}?hard_delete=true``'s **409** while a template names the
job: it is the provenance the catalog discloses ("captured from WO-123"), and a pre-136
template not yet backfilled still captures from it. It does NOT protect anything the
stored plan references: a captured nest's drawing ``document_id``, a work center or a
component part can be detached, deleted or deactivated after the capture without
touching the job. The build re-checks every such id before it writes and refuses 409
naming what is gone, telling the planner to refresh the template
(``work_order_duplicate_service._assert_plan_references_available``). **Soft delete is
unaffected** and changes nothing a template produces; ``plan.source_work_order_deleted``
still discloses it.

Saving a NEW template (and refreshing one) still requires a LIVE source — selection
keeps invariant 3's tombstone filter
(``work_order_template_service.resolve_catalogable_work_order``). The only read that
goes through a tombstone is the legacy backfill above, which captures the job the
template already named.

WHY THIS IS NOT A SECOND WORK-ORDER TABLE
------------------------------------------
Nothing on the shop floor reads this table. It holds no status, no operations, no
quantity produced; ``dispatch_service``, the kiosk and the wallboard have never
heard of it. The only thing a template can do is ask the duplicate service for a
new DRAFT work order — which is the same thing a planner does by hand, with the
same role gate, the same refusals and the same skip envelope.

WHY ``SoftDeleteMixin`` HERE, WHEN ``InventoryCombine`` REFUSED IT
------------------------------------------------------------------
``InventoryCombine`` and ``PartNumberAlias`` deliberately carry no tombstone,
arguing that a third state is a mask every future reader must remember to filter
(the trap invariant 3 documents after the 2026-08-16 ``Vendor`` sweep). That
argument is about EVENT rows: a combine happened or it did not, and reversing one
is a new combine, never an edit.

A template is the other kind of object — a curated catalog entry, closer to
``Vendor`` than to a ledger row — and it is deleted by a person who may be wrong.
So it takes the tombstone, and the mask is contained rather than latent: every read
of this table lives in ``services/work_order_template_service.py`` behind
``_live_template_or_404`` / ``live_templates_query``, which is the per-site
discipline invariant 3 actually asks for.

Two consequences are deliberate:

* **The unique name index is PARTIAL — live rows only.** Deleting "Miratech nest
  group" frees the name immediately. An unconditional constraint would burn the
  name forever and force the planner to invent "Miratech nest group 2".
* **There is no restore verb, on purpose.** Since the plan is now stored here, a
  deleted template's captured plan is no longer reproducible by re-saving if the
  source job has changed since — re-saving captures the job as it is NOW. Nobody has
  asked for a restore verb; revisit if that changes. The tombstone keeps the row (and
  its snapshot) physically present (invariant 3's letter), and every audit row
  carries the name verbatim in ``resource_identifier`` and
  ``extra_data.template_name``.

THIS ROW IS NOT THE AUDIT RECORD
--------------------------------
The tamper-evident account of a template being created, renamed, deleted or USED is
the ``audit_log`` row written through ``AuditService`` (invariant 2 — the
``008``/``060`` triggers refuse UPDATE and DELETE, and the hash chain covers it).
This table is a convenience index; the chain is the record.

See ``app/services/work_order_template_service.py`` for the rules,
``docs/WORK_ORDER_TEMPLATES.md`` for the runbook, and ``docs/API.md`` -> Work Orders
-> "Work order templates".
"""

from datetime import datetime

from sqlalchemy import JSON, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text, text

from app.db.database import Base
from app.db.mixins import SoftDeleteMixin, TenantMixin

# One LIVE template per name per company. Declared as a PARTIAL unique index rather
# than a UniqueConstraint precisely so a deleted template releases its name — see the
# module docstring.
#
# The predicate is written ``NOT is_deleted`` rather than ``is_deleted = false``
# because ONE string has to compile on both dialects: Postgres rejects
# ``is_deleted = 0`` (type error) and SQLite — which the entire pytest suite runs on —
# has no ``false`` literal before 3.23. ``NOT is_deleted`` is valid in both, and it is
# total because ``SoftDeleteMixin.is_deleted`` is ``nullable=False`` with a
# ``server_default='false'``, so it is never NULL and no row can fall out of the index
# through three-valued logic.
#
# It is declared for BOTH dialects (``postgresql_where`` AND ``sqlite_where``, the
# 074/076 convention). A ``postgresql_where`` alone degrades to a FULL unique index on
# SQLite, which would make the test suite enforce a rule production does not — here,
# refusing to reuse a deleted template's name.
LIVE_NAME_PREDICATE = "NOT is_deleted"

UNIQUE_LIVE_NAME_INDEX = "uq_work_order_templates_company_name_live"


class WorkOrderTemplate(Base, SoftDeleteMixin, TenantMixin):
    """A named plan the shop re-runs: a captured copy of a work order's plan."""

    __tablename__ = "work_order_templates"
    __table_args__ = (
        # The catalog read: this company's live templates, in name order. Mirrored
        # into migration 087 in the same PR (the 042/078/079/080 lock-step
        # convention: an index declared only in a migration is skipped entirely by
        # the ``create_all`` + ``alembic stamp`` bootstrap, which is how prod lost
        # ~42 read-path indexes and 22 lineage FKs).
        Index("ix_work_order_templates_company_live", "company_id", "is_deleted", "name"),
        # "Which templates point at this work order?" — not read by a screen today; it
        # serves the batched source lookup in ``plan_summaries_for`` (an ``IN`` over
        # source ids on every catalog page) and keeps the obvious future question
        # answerable without a scan.
        Index("ix_work_order_templates_company_source", "company_id", "source_work_order_id"),
        Index(
            UNIQUE_LIVE_NAME_INDEX,
            "company_id",
            "name",
            unique=True,
            postgresql_where=text(LIVE_NAME_PREDICATE),
            sqlite_where=text(LIVE_NAME_PREDICATE),
        ),
    )

    id = Column(Integer, primary_key=True, index=True)

    # What the planner calls this job. Stored VERBATIM: there is no ingest-time
    # sanitization anywhere in this system (bleach was removed 2026-07-30 because
    # stripping corrupted quality records), and nothing renders it as raw HTML.
    name = Column(String(120), nullable=False, index=True)

    # Free text: "the Miratech housing set — run 3 sheets unless Ken says otherwise".
    notes = Column(Text, nullable=True)

    # PROVENANCE: the work order the current plan snapshot was captured from. Not
    # nullable, plain FK, no ``ON DELETE`` — see "THE SOURCE IS PROVENANCE NOW" above for
    # why the link (and the hard-delete refusal it implies) is kept. Moved only by the
    # refresh verb, which re-captures the plan in the same write.
    source_work_order_id = Column(Integer, ForeignKey("work_orders.id"), nullable=False, index=True)

    # A PREFILL, not a stored plan number. ``POST /work-order-templates/{id}/use``
    # falls back to it when the caller sends no quantity, which is what makes the
    # click-once case click-once. It is IGNORED for a nest-bearing template, because
    # a laser work order's ``quantity_ordered`` is DEFINED as the sum of its nests'
    # planned runs and the duplicate service derives it — see
    # ``laser_nest_service._recompute_child_quantity_ordered``. Nullable: "whatever
    # the source ran" is a legitimate answer and is what the use path falls back to.
    default_quantity = Column(Float, nullable=True)

    # THE PLAN, captured at save / refresh: ``WorkOrderPlanSnapshot.model_dump(mode="json")``.
    # Plain ``JSON`` like every other JSON column in this schema (``json`` on Postgres,
    # TEXT-backed on SQLite). NULL only on a pre-136 row awaiting its lazy backfill
    # (module docstring) — never written NULL by any verb.
    plan_snapshot = Column(JSON, nullable=True)
    # When the STORED plan last changed (naive UTC). A capture (save, refresh, backfill)
    # sets it to the snapshot's own ``captured_at``; a template nest replace
    # (``POST /work-order-templates/{id}/nests/{key}/replace``, migration 138) edits the
    # stored plan without re-capturing and moves only this column, so the snapshot keeps
    # saying when it was read from its source job. It is the value the refresh and
    # nest-replace compare-and-swaps read, which is what makes the two detect each other.
    # A column so the catalog can show it without parsing the JSON.
    plan_captured_at = Column(DateTime, nullable=True)
    # ``WorkOrderPlanSnapshot.schema_version`` of the stored snapshot, so a future
    # schema change can find the rows it must upgrade with a plain WHERE.
    plan_snapshot_version = Column(Integer, nullable=True)

    # Hand-rolled rather than ``TimestampMixin``, matching ``WorkOrder`` itself: the
    # mixin's tz-aware columns with ``server_default='now()'`` are not what the rest
    # of this table's neighbourhood uses, and mixing the two shapes is how a schema
    # diff between the create_all and migrated bootstraps stops coming back empty.
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    # Deliberately NO ``relationship()`` to the source work order. Nothing reads one:
    # the catalog's provenance read is BATCHED in
    # ``work_order_template_service.plan_summaries_for`` precisely so a catalog page
    # costs a bounded number of round trips, and a lazy relationship sitting here is an
    # invitation to write the per-row version that reintroduces the N+1.

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<WorkOrderTemplate {self.name!r} -> work_order {self.source_work_order_id}>"
