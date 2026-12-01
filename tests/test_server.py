from datetime import datetime, timedelta, timezone

import pytest

from mock_server.store import ClaimError, ClaimStore, StoreConfig, valid_org_no

GOOD = {
    "creditor_reference": "F-1",
    "debtor": {"name": "Test AS", "org_no": "912340007", "email": "a@b.example"},
    "principal_amount": 1000.0,
    "due_date": "2026-10-01",
}


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    return ClaimStore(StoreConfig(path=tmp_path / "c.json", days_per_second=1.0), clock=clock)


def test_org_no_mod11():
    assert valid_org_no("912340007")
    assert not valid_org_no("912340008")
    assert not valid_org_no("12345")


def test_create_is_idempotent(store):
    a = store.create(GOOD)
    b = store.create(GOOD)
    assert a["claim_id"] == b["claim_id"]
    assert a["duplicate"] is False and b["duplicate"] is True
    assert len(store.list()) == 1


@pytest.mark.parametrize(
    "patch,msg",
    [
        ({"principal_amount": 0}, "positivt"),
        ({"due_date": "2027-01-01"}, "ikke forfalt"),
        ({"debtor": {"name": "X", "org_no": "123456789", "email": "x@y"}}, "organisasjonsnummer"),
        ({"debtor": {"name": "X"}}, "e-post eller adresse"),
        ({"creditor_reference": ""}, "creditor_reference"),
    ],
)
def test_validation(store, patch, msg):
    with pytest.raises(ClaimError, match=msg):
        store.create({**GOOD, **patch})


def test_status_moves_with_simulated_time(store, clock):
    cid = store.create(GOOD)["claim_id"]
    assert store.get(cid)["status"] == "registrert"
    clock.now += timedelta(seconds=2)
    assert store.get(cid)["status"] == "inkassovarsel_sendt"
    clock.now += timedelta(seconds=20)
    assert store.get(cid)["status"] == "betalingsoppfordring_sendt"
    clock.now += timedelta(seconds=20)
    assert store.get(cid)["status"] in {"betalt", "betalingsplan_avtalt", "klar_for_rettslig"}


def test_list_filters_and_rejects_unknown_status(store):
    store.create(GOOD)
    assert len(store.list(status="registrert")) == 1
    with pytest.raises(ClaimError):
        store.list(status="tull")


def test_get_unknown(store):
    with pytest.raises(ClaimError):
        store.get("clm_finnes_ikke")
