import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from applemusic_mcp.curation import Curation, CurationError


class FakeApple:
    rail = "official"
    account = "hashed-account"

    def __init__(self):
        self.creates = 0
        self.payload = None
        self.create_error = False
        self.read_error = False
        self.reverse = False

    def resolve(self, ids):
        return [{"id": x, "name": "Song " + x} for x in ids]

    def create(self, payload):
        self.creates += 1
        self.payload = payload
        if self.create_error:
            raise TimeoutError("secret-token-must-not-leak")
        return "p.example"

    def read(self, playlist_id):
        if self.read_error:
            raise RuntimeError("secret-token-must-not-leak")
        ids = list(self.payload["song_ids"])
        return {**self.payload, "song_ids": ids[::-1] if self.reverse else ids, "complete": True}


@pytest.fixture
def setup(tmp_path):
    api = FakeApple()
    return Curation(tmp_path / "state.db", api, writes=True), api


def plan(service, key="night-2026-01"):
    return service.plan("Night", "A deliberate sequence", ["111", "222"], key)


def apply(service, preview):
    return service.apply(preview["plan_id"], preview["approval_token"], True)


def test_create_verify_and_restart_replay(setup):
    service, api = setup
    preview = plan(service)
    assert api.creates == 0
    assert apply(service, preview)["status"] == "succeeded"
    reopened = Curation(service.path, api, writes=True)
    assert apply(reopened, preview)["status"] == "succeeded"
    assert api.creates == 1
    assert plan(reopened)["plan_id"] == preview["plan_id"]
    assert "approval_token" not in plan(reopened)
    assert service.path.stat().st_mode & 0o777 == 0o600
    assert preview["approval_token"].encode() not in service.path.read_bytes()


def test_concurrent_apply_claims_only_once(setup):
    service, api = setup
    preview = plan(service)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: apply(service, preview), range(4)))
    assert api.creates == 1
    assert any(x["status"] == "succeeded" for x in results)


def test_unknown_write_is_not_retried(setup):
    service, api = setup
    api.create_error = True
    preview = plan(service)
    result = apply(service, preview)
    assert result["status"] == "unknown"
    assert "secret-token" not in json.dumps(result)
    assert apply(service, preview)["status"] == "unknown"
    assert service.recheck(preview["plan_id"])["status"] == "unknown"
    assert api.creates == 1


def test_readback_failure_can_recover_without_writing(setup):
    service, api = setup
    api.read_error = True
    preview = plan(service)
    assert apply(service, preview)["status"] == "unknown"
    api.read_error = False
    assert service.recheck(preview["plan_id"])["status"] == "succeeded"
    assert api.creates == 1


def test_wrong_order_is_partial_not_success(setup):
    service, api = setup
    api.reverse = True
    result = apply(service, plan(service))
    assert result["status"] == "partial_success"
    assert result["result"]["checks"]["ordered_song_ids"] is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "Wrong"),
        ("description", None),
        ("complete", False),
        ("is_public", True),
        ("is_public", None),
    ],
)
def test_unverified_fields_never_claim_complete_success(setup, monkeypatch, field, value):
    service, api = setup
    read = api.read
    monkeypatch.setattr(api, "read", lambda pid: {**read(pid), field: value})
    assert apply(service, plan(service))["status"] == "partial_success"


@pytest.mark.parametrize(
    "gate", ["read_only", "approval", "token", "expiry", "cancel", "account", "rail", "crash"]
)
def test_apply_gates(setup, gate):
    service, api = setup
    preview = plan(service)
    args = [preview["plan_id"], preview["approval_token"], True]
    if gate == "read_only":
        service.writes = False
    elif gate == "approval":
        args[2] = False
    elif gate == "token":
        args[1] = "incorrect"
    elif gate == "account":
        api.account = "different-account"
    elif gate == "rail":
        api.rail = "web"
    elif gate == "cancel":
        service.cancel(args[0])
    elif gate in {"expiry", "crash"}:
        with sqlite3.connect(service.path) as db:
            db.execute(
                "UPDATE plans SET expires=0"
                if gate == "expiry"
                else "UPDATE plans SET status='applying'"
            )
    try:
        result = service.apply(*args)
        assert result["status"] in {"expired", "cancelled", "applying"}
    except CurationError:
        pass
    assert api.creates == 0


def test_idempotency_conflict(setup):
    service, _ = setup
    plan(service)
    with pytest.raises(CurationError, match="IDEMPOTENCY_KEY_CONFLICT"):
        service.plan("Changed", "", ["111"], "night-2026-01")


@pytest.mark.parametrize("ids", [[], ["111", "111"], ["name"], [111], ["1"] * 51])
def test_reject_invalid_tracks_before_io(setup, ids):
    service, api = setup
    with pytest.raises(CurationError):
        service.plan("Night", "", ids, "test-key-01")
    assert api.creates == 0


def test_incomplete_catalog_resolution_rejected(setup, monkeypatch):
    service, api = setup
    monkeypatch.setattr(api, "resolve", lambda ids: [{"id": ids[0]}])
    with pytest.raises(CurationError, match="RESOLUTION_INCOMPLETE"):
        plan(service)
