from types import SimpleNamespace

from tests.conftest import make_test_principal
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.database.base import Base
import app.models  # noqa: F401


def _context(owner_subject="phase7-owner", **overrides):
    base = dict(
        case_id="case-1",
        workflow_id="wf-1",
        workflow_revision_id="rev-1",
        baseline_id="bl-1",
        baseline_digest="d" * 64,
        definition_digest="e" * 64,
        definition_revision_id="defrev-1",
        input_digest="f" * 64,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_assertion_persistence_and_readback(db_session):
    from app.services.assertion_result_store import M1AssertionResultStore

    owner = make_test_principal("phase7-owner")
    store = M1AssertionResultStore(session_factory=lambda: db_session)
    context = _context()
    outcomes = (("A1", True), ("A2", False))

    ack = store.persist(owner, context, "exec-1", outcomes)
    assert ack is not None
    assert ack.accepted is True
    assert ack.outcomes == outcomes
    assert ack.principal_id == owner.principal_id

    rows = store.read_assertion_results(owner, execution_id="exec-1")
    assert len(rows) == 1
    assert rows[0].case_id == "case-1"
    assert rows[0].execution_id == "exec-1"


def test_assertion_idempotent_retry(db_session):
    from app.services.assertion_result_store import M1AssertionResultStore

    owner = make_test_principal("phase7-idempotent")
    store = M1AssertionResultStore(session_factory=lambda: db_session)
    context = _context()
    outcomes = (("A1", True),)

    first = store.persist(owner, context, "exec-2", outcomes)
    second = store.persist(owner, context, "exec-2", outcomes)
    assert first is not None
    assert second is not None
    assert first == second

    rows = store.read_assertion_results(owner, execution_id="exec-2")
    assert len(rows) == 1


def test_assertion_conflicting_duplicate_returns_none(db_session):
    from app.services.assertion_result_store import M1AssertionResultStore

    owner = make_test_principal("phase7-conflict")
    store = M1AssertionResultStore(session_factory=lambda: db_session)
    context = _context()
    first = store.persist(owner, context, "exec-3", (("A1", True),))
    assert first is not None
    conflicting = store.persist(owner, context, "exec-3", (("A1", False),))
    assert conflicting is None

    rows = store.read_assertion_results(owner, execution_id="exec-3")
    assert len(rows) == 1


def test_assertion_owner_isolation(db_session):
    from app.services.assertion_result_store import M1AssertionResultStore

    owner = make_test_principal("phase7-owner-iso")
    intruder = make_test_principal("phase7-intruder-iso")
    store = M1AssertionResultStore(session_factory=lambda: db_session)
    context = _context()
    ack = store.persist(owner, context, "exec-4", (("A1", True),))
    assert ack is not None

    assert store.read_assertion_results(intruder, execution_id="exec-4") == []
    assert store.persist(intruder, context, "exec-4", (("A1", True),)) is not None
    rows_owner = store.read_assertion_results(owner, execution_id="exec-4")
    rows_intruder = store.read_assertion_results(intruder, execution_id="exec-4")
    assert len(rows_owner) == 1
    assert len(rows_intruder) == 1
    assert rows_owner[0].principal_id == owner.principal_id
    assert rows_intruder[0].principal_id == intruder.principal_id


def test_assertion_readback_filters(db_session):
    from app.services.assertion_result_store import M1AssertionResultStore

    owner = make_test_principal("phase7-filters")
    store = M1AssertionResultStore(session_factory=lambda: db_session)
    context = _context(workflow_id="wf-a")
    store.persist(owner, context, "exec-5", (("A1", True),))
    context2 = _context(workflow_id="wf-b", case_id="case-2", definition_digest="1" * 64)
    store.persist(owner, context2, "exec-6", (("B1", False),))

    all_rows = store.read_assertion_results(owner)
    assert len(all_rows) == 2
    wf_rows = store.read_assertion_results(owner, workflow_id="wf-a")
    assert len(wf_rows) == 1
    exec_rows = store.read_assertion_results(owner, execution_id="exec-6")
    assert len(exec_rows) == 1


def test_assertion_unauthenticated_readback_returns_empty(db_session):
    from app.services.assertion_result_store import M1AssertionResultStore

    store = M1AssertionResultStore(session_factory=lambda: db_session)
    assert store.read_assertion_results(None) == []
    assert store.persist(None, _context(), "exec-7", (("A1", True),)) is None


def test_assertion_persistence_across_reinitialization():
    from app.services.assertion_result_store import M1AssertionResultStore

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    owner = make_test_principal("phase7-reinit")
    store = M1AssertionResultStore(session_factory=lambda: db)
    context = _context()
    ack = store.persist(owner, context, "exec-reinit", (("A1", True),))
    assert ack is not None
    db.commit()

    # Reinitialize a new session against the same database.
    db2 = Session()
    store2 = M1AssertionResultStore(session_factory=lambda: db2)
    rows = store2.read_assertion_results(owner, execution_id="exec-reinit")
    assert len(rows) == 1
    assert rows[0].case_id == "case-1"
    db.close()
    db2.close()
    engine.dispose()
