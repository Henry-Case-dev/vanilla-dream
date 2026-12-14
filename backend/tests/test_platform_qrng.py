"""Shared platform QRNG, logo draft and ANU config tests (no external network)."""

from __future__ import annotations

import base64
import json

from app.platform import db
from app.platform.constants import COLOR_ALLOWLIST, COLOR_SET, ICON_ALLOWLIST, ICON_SET
from app.platform.crypto import key_digest, key_identifier
from app.platform.qrng import (
    QRNGService,
    RandomSourceError,
    SOURCE_ANU,
    SOURCE_LFDR,
    SOURCE_SYSTEM,
)
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_admin,
    create_station,
    db_conn,
    login,
    platform_env,
    station_token,
)

ANU_URL = "https://anu.test/qrng"
LFDR_URL = "https://lfdr.test/qrng"


class Providers:
    def __init__(self):
        self.anu_calls: list[tuple[str, int]] = []
        self.lfdr_calls: list[int] = []
        self.fail_anu: dict[str, str] = {}
        self.fail_lfdr = False
        self.fail_after_anu_calls: int | None = None
        self._counter = 0

    def anu(self, key: str, url: str, length: int) -> bytes:
        self.anu_calls.append((key, length))
        if self.fail_after_anu_calls is not None and len(self.anu_calls) > self.fail_after_anu_calls:
            raise RandomSourceError("ANU server error", "server")
        if key in self.fail_anu:
            raise RandomSourceError("ANU rejected key", self.fail_anu[key])
        self._counter += 1
        raw = bytes(((self._counter * 13 + i) % 256) for i in range(length))
        return raw

    def lfdr(self, url: str, length: int) -> bytes:
        self.lfdr_calls.append(length)
        if self.fail_lfdr:
            raise RandomSourceError("LfDR down", "network")
        return b"\x2a" * length


def _install_service(env, providers=None, *, quota=100):
    from dataclasses import replace

    settings = replace(env.settings, anu_api_url=ANU_URL, lfdr_api_url=LFDR_URL, anu_monthly_quota=quota)
    env.app.state.settings = settings
    env.settings = settings
    providers = providers or Providers()
    service = QRNGService(
        settings,
        env.clock,
        fetch_anu=providers.anu,
        fetch_lfdr=providers.lfdr,
    )
    env.app.state.qrng = service
    return service, providers


def test_logo_local_fallback_allowlist_exclusion_and_unbiased_sampling(tmp_path):
    import random

    with platform_env(tmp_path) as env:
        svc = env.app.state.qrng
        assert svc.settings.lfdr_api_url == ""
        # No global key and no LfDR -> deterministic SystemRandom fallback.
        result = svc.select_logo()
        assert result["source"] == SOURCE_SYSTEM
        assert result["icon"] in ICON_SET
        assert result["color"] in COLOR_SET

        # Deterministic local generator: first available combination selected;
        # exclusion leaves exactly one combo available.
        class ZeroRandom(random.Random):
            def randbytes(self, n: int) -> bytes:
                return b"\x00" * n

        deterministic = QRNGService(
            env.settings,
            env.clock,
            fetch_anu=lambda *a: (_ for _ in ()).throw(AssertionError("no ANU")),
            fetch_lfdr=lambda *a: (_ for _ in ()).throw(AssertionError("no LfDR")),
            local_factory=ZeroRandom,
        )
        first = deterministic.select_logo()
        assert first == {"icon": ICON_ALLOWLIST[0], "color": COLOR_ALLOWLIST[0], "source": SOURCE_SYSTEM}
        only = (ICON_ALLOWLIST[5], COLOR_ALLOWLIST[3])
        all_combos = {(i, c) for i in ICON_ALLOWLIST for c in COLOR_ALLOWLIST}
        second = deterministic.select_logo(exclude=all_combos - {only})
        assert second["icon"] == only[0] and second["color"] == only[1]
        # Excluding every combination still terminates (falls back to all combos).
        exhausted = deterministic.select_logo(exclude=all_combos)
        assert exhausted["icon"] in ICON_SET and exhausted["color"] in COLOR_SET

        # Unbiased rejection sampling consumes rejected bytes and never reuses them.
        reads = []

        def reader(n: int) -> bytes:
            reads.append(n)
            return b"\xff" if len(reads) == 1 else b"\x02"

        value = QRNGService._randbelow_with(3, reader)
        assert value == 2
        assert reads == [1, 1]  # 255 rejected for m=3, then value 2 accepted

        # Logo generation does not touch music/shuffle state (no such call exists).
        assert "shuffle" not in svc.__dict__


def test_logo_draft_and_station_endpoints_permissions_allowlist_and_idempotency(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Logo Radio", slug="logo-radio", icon="Orbit", color="#B9A5E8"
        )["station"]
        # Admin without create permission cannot call draft logo endpoint.
        create_admin(env, "nologo", "nologo-pass", can_create=False, station_ids=[station["id"]])
        admin_headers = {"X-CSRF-Token": login(env, "nologo", "nologo-pass")}
        denied = env.client.post("/api/admin/logo/random", headers=admin_headers, json={})
        assert denied.status_code == 403
        # Admin with create permission can (and CSRF is required).
        create_admin(env, "creator", "creator-pass", can_create=True)
        creator_headers = {"X-CSRF-Token": login(env, "creator", "creator-pass")}
        assert env.client.post("/api/admin/logo/random", json={}).status_code == 403
        draft = env.client.post(
            "/api/admin/logo/random", headers=creator_headers, json={}
        )
        assert draft.status_code == 200, draft.text
        assert draft.json()["icon"] in ICON_SET
        assert draft.json()["color"] in COLOR_SET
        assert set(draft.json()) == {"icon", "color"}  # no provider leak
        # Draft does not create or mutate stations.
        assert len(db_conn(env)["stations"]) == 1
        idem_headers = {**creator_headers, "Idempotency-Key": "logo-key-1"}
        idem1 = env.client.post("/api/admin/logo/random", headers=idem_headers, json={})
        idem2 = env.client.post("/api/admin/logo/random", headers=idem_headers, json={})
        assert idem1.status_code == idem2.status_code == 200
        assert idem1.json() == idem2.json()

        # Station logo random requires station ACL and does not persist draft.
        denied_station = env.client.post(
            f"/api/admin/stations/{station['slug']}/logo/random",
            headers=creator_headers,
            json={},
        )
        assert denied_station.status_code == 403  # creator not assigned station
        # Owner changes only the draft via endpoint; stored values unchanged.
        env.client.cookies.clear()
        owner_login = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        owner_headers = {"X-CSRF-Token": owner_login.json()["csrf_token"]}
        before = env.client.get(f"/api/admin/stations/{station['slug']}/config").json()
        draft_station = env.client.post(
            f"/api/admin/stations/{station['slug']}/logo/random",
            headers=owner_headers,
            json={},
        )
        assert draft_station.status_code == 200
        assert draft_station.json()["icon"] in ICON_SET
        assert draft_station.json()["color"] in COLOR_SET
        after = env.client.get(f"/api/admin/stations/{station['slug']}/config").json()
        assert after["metadata"]["icon"] == before["metadata"]["icon"]
        assert after["metadata"]["color"] == before["metadata"]["color"]
        # Invalid logo values on config are rejected.
        bad = env.client.put(
            f"/api/admin/stations/{station['slug']}/config",
            headers=owner_headers,
            json={"revision": 1, "icon": "NotAnIcon"},
        )
        assert bad.status_code == 422
        bad_color = env.client.put(
            f"/api/admin/stations/{station['slug']}/config",
            headers=owner_headers,
            json={"revision": 1, "color": "#ff00ff"},
        )
        assert bad_color.status_code == 422


def test_provider_chain_quota_shared_and_own_key_isolation(tmp_path):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=100)
        conn = db.open_db(env.settings)
        try:
            service.set_global_key("global-key-1", conn)
            station = create_station(
                env, name="Chain Radio", slug="chain-radio",
                icon="Orbit", color="#B9A5E8"
            )["station"]
            station_id = station["id"]
        finally:
            conn.close()
        # Global ANU works and yields direct provider bytes, once fetched.
        first = service.read_bytes(4)
        assert first["source"] == SOURCE_ANU
        assert first["bytes"] == bytes(((1 * 13 + i) % 256) for i in range(4))
        assert len(providers.anu_calls) == 1
        assert providers.anu_calls[0][0] == "global-key-1"
        assert providers.anu_calls[0][1] == 1024
        # Buffered remainder is reused without a second provider request.
        second = service.read_bytes(2)
        assert second["source"] == SOURCE_ANU
        assert second["bytes"] == bytes((13 + i) % 256 for i in (4, 5))
        assert len(providers.anu_calls) == 1
        # No byte reuse across operations.
        assert first["bytes"][:2] != second["bytes"]

        # Two blocks requested: second provider call fails -> whole operation
        # falls back to LfDR; no mixed source bytes in the result.
        providers.fail_after_anu_calls = len(providers.anu_calls)
        # Drain current ANU buffer first by requesting 2048+ bytes.
        fallback = service.read_bytes(2048)
        assert fallback["source"] == SOURCE_LFDR
        assert fallback["bytes"] == b"\x2a" * 2048
        assert len(providers.lfdr_calls) >= 2
        providers.fail_after_anu_calls = None

        # Station own key: validation failure does not overwrite configuration.
        env.client.cookies.clear()
        owner_login = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        owner_headers = {"X-CSRF-Token": owner_login.json()["csrf_token"]}
        providers.fail_anu["bad-key"] = "auth"
        rejected = env.client.put(
            f"/api/admin/stations/chain-radio/config",
            headers=owner_headers,
            json={"revision": 1, "anu_mode": "own", "anu_api_key": "bad-key"},
        )
        assert rejected.status_code == 422
        assert rejected.json()["detail"]["code"] == "anu_key_rejected"
        cfg = env.client.get("/api/admin/stations/chain-radio/config").json()
        assert cfg["effective"]["anu"]["mode"] == "inherit"
        assert cfg["effective"]["anu"]["has_own_key"] is False
        assert "bad-key" not in json.dumps(cfg)
        # Valid own key is encrypted at rest and never returned.
        providers.fail_anu.pop("bad-key", None)
        accepted = env.client.put(
            "/api/admin/stations/chain-radio/config",
            headers=owner_headers,
            json={"revision": 1, "anu_mode": "own", "anu_api_key": "own-key-1"},
        )
        assert accepted.status_code == 200, accepted.text
        cfg2 = accepted.json()
        assert cfg2["effective"]["anu"]["mode"] == "own"
        assert cfg2["effective"]["anu"]["has_own_key"] is True
        assert cfg2["effective"]["anu"]["key_masked"]
        assert "own-key-1" not in accepted.text
        conn = db.open_db(env.settings)
        try:
            dbrow = conn.execute(
                "SELECT * FROM stations WHERE id = ?", (station_id,)
            ).fetchone()
            assert dbrow["anu_mode"] == "own"
            assert dbrow["anu_key_encrypted"] != "own-key-1"
            assert "own-key-1" not in dbrow["anu_key_encrypted"]
            assert service.decrypt_key(dbrow["anu_key_encrypted"]) == "own-key-1"
            # Later invalid replacement also preserves current own key.
            providers.fail_anu["bad-key-2"] = "auth"
            bad_replace = env.client.put(
                "/api/admin/stations/chain-radio/config",
                headers=owner_headers,
                json={"revision": 2, "anu_mode": "own", "anu_api_key": "bad-key-2"},
            )
            assert bad_replace.status_code == 422
            current_row = conn.execute(
                "SELECT * FROM stations WHERE id = ?", (station_id,)
            ).fetchone()
            assert service.decrypt_key(current_row["anu_key_encrypted"]) == "own-key-1"
        finally:
            conn.close()

        # Own key request failure must fall back to LfDR, never silently to
        # the global key.
        conn = db.open_db(env.settings)
        try:
            row = dict(
                conn.execute(
                    "SELECT * FROM stations WHERE id = ?", (station_id,)
                ).fetchone()
            )
        finally:
            conn.close()
        service.reset_state()
        providers.fail_anu["own-key-1"] = "auth"
        own_calls_before = list(providers.anu_calls)
        result = service.read_bytes(32, row)
        assert result["source"] == SOURCE_LFDR
        assert result["bytes"] == b"\x2a" * 32
        new_anu_calls = providers.anu_calls[len(own_calls_before):]
        assert new_anu_calls and all(key == "own-key-1" for key, _ in new_anu_calls)
        assert all(key != "global-key-1" for key, _ in new_anu_calls)

        # Switching back to the shared global key removes only the local key
        # override; the shared monthly ledger keeps spent usage.
        conn = db.open_db(env.settings)
        try:
            own_quota_before = conn.execute(
                "SELECT used FROM quota_ledger WHERE key_digest = ? ORDER BY month DESC LIMIT 1",
                (
                    __import__(
                        "app.platform.crypto", fromlist=["key_digest"]
                    ).key_digest("own-key-1"),
                ),
            ).fetchone()
        finally:
            conn.close()
        assert own_quota_before is not None and own_quota_before["used"] >= 1
        # Reload owner session in case it changed.
        env.client.cookies.clear()
        owner_login = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        owner_headers = {"X-CSRF-Token": owner_login.json()["csrf_token"]}
        inherit = env.client.put(
            "/api/admin/stations/chain-radio/config",
            headers=owner_headers,
            json={"revision": 2, "anu_mode": "inherit"},
        )
        assert inherit.status_code == 200, inherit.text
        assert inherit.json()["effective"]["anu"]["mode"] == "inherit"
        assert inherit.json()["effective"]["anu"]["has_own_key"] is False
        conn = db.open_db(env.settings)
        try:
            row_after = conn.execute(
                "SELECT anu_mode, anu_key_encrypted FROM stations WHERE id = ?",
                (station_id,),
            ).fetchone()
            assert row_after["anu_mode"] == "inherit"
            assert row_after["anu_key_encrypted"] is None
            used_rows = conn.execute(
                "SELECT used FROM quota_ledger WHERE key_digest = ?",
                (
                    __import__(
                        "app.platform.crypto", fromlist=["key_digest"]
                    ).key_digest("own-key-1"),
                ),
            ).fetchall()
            assert used_rows and max(int(r["used"]) for r in used_rows) >= int(
                own_quota_before["used"]
            )
        finally:
            conn.close()

        # Shared quota: same key identity as global and station own shares one
        # monthly bucket and one counter, even across scopes.
        env2_tmp = tmp_path / "shared"
        env2_tmp.mkdir()
        with platform_env(env2_tmp) as env2:
            service2, providers2 = _install_service(env2, quota=2)
            conn2 = db.open_db(env2.settings)
            try:
                service2.set_global_key("shared-key", conn2)
                st = create_station(
                    env2, name="Shared Radio", slug="shared-radio",
                    icon="Orbit", color="#B9A5E8"
                )["station"]
                conn2.execute(
                    "UPDATE stations SET anu_mode = 'own', anu_key_encrypted = ? WHERE id = ?",
                    (service2.encrypt_key("shared-key"), st["id"]),
                )
                conn2.commit()
                shared_row = dict(
                    conn2.execute(
                        "SELECT * FROM stations WHERE id = ?", (st["id"],)
                    ).fetchone()
                )
                quota_rows = conn2.execute(
                    "SELECT * FROM quota_ledger"
                ).fetchall()
            finally:
                conn2.close()
            assert quota_rows == []
            # Two ANU block requests exhaust the limit via the global scope.
            data = service2.read_bytes(2048)
            assert data["source"] == SOURCE_ANU
            assert len(providers2.anu_calls) == 2
            quota_conn = db.open_db(env2.settings)
            try:
                ledgers = quota_conn.execute(
                    "SELECT * FROM quota_ledger"
                ).fetchall()
            finally:
                quota_conn.close()
            assert len(ledgers) == 1
            assert ledgers[0]["used"] == 2
            assert ledgers[0]["key_digest"] == __import__(
                "app.platform.crypto", fromlist=["key_digest"]
            ).key_digest("shared-key")
            # Same key via station own scope shares the exhausted bucket and
            # falls back to LfDR without extra ANU calls.
            fallback = service2.read_bytes(8, shared_row)
            assert fallback["source"] == SOURCE_LFDR
            assert len(providers2.anu_calls) == 2


def test_quota_ledger_is_atomic_under_concurrent_threads(tmp_path):
    import concurrent.futures

    with platform_env(tmp_path) as env:
        service, _providers = _install_service(env, quota=5)
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            results = list(
                pool.map(
                    lambda _i: service.reserve_anu_request("concurrent-key"),
                    range(12),
                )
            )
        assert results.count(True) == 5
        assert results.count(False) == 7
        conn = db.open_db(env.settings)
        try:
            rows = conn.execute("SELECT * FROM quota_ledger").fetchall()
            assert len(rows) == 1
            assert rows[0]["used"] == 5
            assert rows[0]["key_digest"] == __import__(
                "app.platform.crypto", fromlist=["key_digest"]
            ).key_digest("concurrent-key")
        finally:
            conn.close()


def test_internal_qrng_endpoint_service_token_and_station_anu_status(tmp_path):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=50)
        conn = db.open_db(env.settings)
        try:
            service.set_global_key("global-secret-key", conn)
        finally:
            conn.close()
        station = create_station(
            env, name="Internal Radio", slug="internal-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        station_id = station["id"]

        # Service token is mandatory and must be the per-station HMAC token.
        token = station_token(env, station_id)
        assert token != env.internal_token
        missing = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Station-Id": station_id},
            json={"station_id": station_id, "length": 4},
        )
        assert missing.status_code == 403
        wrong = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": "wrong", "X-VD-Station-Id": station_id},
            json={"station_id": station_id, "length": 4},
        )
        assert wrong.status_code == 403
        master = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={
                "X-VD-Platform-Token": env.internal_token,
                "X-VD-Station-Id": station_id,
            },
            json={"station_id": station_id, "length": 4},
        )
        assert master.status_code == 403
        ok = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token, "X-VD-Station-Id": station_id},
            json={"station_id": station_id, "length": 4},
        )
        assert ok.status_code == 200, ok.text
        payload = ok.json()
        assert payload["source"] == SOURCE_ANU
        assert payload["length"] == 4
        assert len(base64.b64decode(payload["bytes"])) == 4
        assert payload["station_id"] == station_id
        # Token alone identifies the station when no header/body id is sent.
        token_only = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token},
            json={"length": 2},
        )
        assert token_only.status_code == 200
        assert token_only.json()["station_id"] == station_id
        # Cross-station tampering via body/header is rejected even with a valid
        # token for another station.
        other = create_station(
            env, name="Other Internal", slug="other-internal",
            icon="Star", color="#93D18D"
        )["station"]
        other_id = other["id"]
        assert other_id != station_id
        foreign_body = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token},
            json={"station_id": other_id, "length": 4},
        )
        assert foreign_body.status_code == 403
        mismatch_header = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token, "X-VD-Station-Id": other_id},
            json={"station_id": station_id, "length": 4},
        )
        assert mismatch_header.status_code == 403
        foreign_header = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token, "X-VD-Station-Id": other_id},
            json={"station_id": other_id, "length": 4},
        )
        assert foreign_header.status_code == 403
        # A token for station B works only for station B.
        ok_other = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": station_token(env, other_id)},
            json={"station_id": other_id, "length": 2},
        )
        assert ok_other.status_code == 200
        assert ok_other.json()["station_id"] == other_id
        # Documented aliases: /api/internal/platform/qrng/bytes and GET raw.
        alias = env.client.post(
            "/api/internal/platform/qrng/bytes",
            headers={"X-Internal-Token": token},
            json={"length": 2},
        )
        assert alias.status_code == 200
        assert alias.json()["station_id"] == station_id
        raw = env.client.get(
            f"/internal/platform/qrng/bytes?station_id={station_id}&length=3",
            headers={"X-VD-Platform-Token": token, "Accept": "application/octet-stream"},
        )
        assert raw.status_code == 200
        assert len(raw.content) == 3
        assert raw.headers["content-type"] == "application/octet-stream"
        assert raw.headers["x-vd-qrng-source"] in ("anu", "lfdr", "local")
        assert (
            env.client.post(
                "/internal/platform/qrng/bytes",
                headers={"X-VD-Platform-Token": token},
                json={"station_id": "st_000000000000", "length": 4},
            ).status_code
            == 403
        )
        assert (
            env.client.post(
                "/internal/platform/qrng/bytes",
                headers={"X-VD-Platform-Token": token},
                json={"station_id": station_id, "length": 0},
            ).status_code
            == 422
        )

        # Global/station status never leaks the key.
        status = env.client.get("/api/platform/anu")
        assert status.status_code == 200
        assert status.json()["status"]["has_key"] is True
        assert "global-secret-key" not in status.text
        assert env.client.get("/api/platform/admins").status_code == 200

        # Config exposes effective ANU status without secret.
        cfg = env.client.get(f"/api/admin/stations/{station['slug']}/config")
        assert cfg.status_code == 200
        assert "global-secret-key" not in cfg.text
        assert cfg.json()["effective"]["anu"]["configured"] is True
        assert cfg.json()["effective"]["anu"]["mode"] == "inherit"
        assert cfg.json()["effective"]["anu"]["key_masked"]

        # Station ANU check uses the effective key (counts one shared request)
        # and rejects an invalid candidate without changing config.
        checked = env.client.post(
            f"/api/admin/stations/{station['slug']}/anu/check",
            headers=env.owner_headers,
            json={},
        )
        assert checked.status_code == 200
        assert checked.json()["ok"] is True
        assert checked.json()["status"]["has_key"] is True
        providers.fail_anu["bad-candidate"] = "auth"
        bad = env.client.post(
            f"/api/admin/stations/{station['slug']}/anu/check",
            headers=env.owner_headers,
            json={"api_key": "bad-candidate"},
        )
        assert bad.status_code == 200
        assert bad.json()["ok"] is False
        assert bad.json()["category"] == "auth"
        assert "bad-candidate" not in bad.text
        # Platform global key update rejects bad key and keeps old key.
        put_bad = env.client.put(
            "/api/platform/anu",
            headers=env.owner_headers,
            json={"api_key": "bad-candidate"},
        )
        assert put_bad.status_code == 422
        # Valid replacement saves encrypted; deleting clears but preserves quota.
        providers.fail_anu.pop("bad-candidate", None)
        put_ok = env.client.put(
            "/api/platform/anu",
            headers=env.owner_headers,
            json={"api_key": "new-global-key"},
        )
        assert put_ok.status_code == 200, put_ok.text
        assert "new-global-key" not in put_ok.text
        deleted = env.client.delete(
            "/api/platform/anu", headers=env.owner_headers
        )
        assert deleted.status_code == 200
        assert deleted.json()["status"]["has_key"] is False
        quota_rows = db_conn(env)["quota"]
        assert any(int(row["used"]) > 0 for row in quota_rows)


def test_global_anu_change_pushes_inheriting_station_only_and_invalidates_buffers(tmp_path):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=100)
        conn = db.open_db(env.settings)
        try:
            service.set_global_key("global-old", conn)
            inherit = create_station(
                env, name="Inherit ANU", slug="inherit-anu",
                icon="Orbit", color="#B9A5E8"
            )["station"]
            own = create_station(
                env, name="Own ANU", slug="own-anu",
                icon="Star", color="#93D18D"
            )["station"]
            conn.execute(
                "UPDATE stations SET anu_mode = 'own', anu_key_encrypted = ? WHERE id = ?",
                (service.encrypt_key("own-key"), own["id"]),
            )
            conn.commit()
            inherit_row = dict(
                conn.execute(
                    "SELECT * FROM stations WHERE id = ?", (inherit["id"],)
                ).fetchone()
            )
            gen_before = service.global_generation(conn)
            anu_url = service._anu_url()
        finally:
            conn.close()

        old_identity = f"{key_digest('global-old')}:{anu_url}"
        primed = service.read_bytes(4, inherit_row)
        assert primed["source"] == SOURCE_ANU
        assert len(service._states[("anu", old_identity)].data) > 0
        env.station.effective_calls.clear()

        replaced = env.client.put(
            "/api/platform/anu",
            headers=env.owner_headers,
            json={"api_key": "global-new"},
        )
        assert replaced.status_code == 200, replaced.text
        body = replaced.json()
        assert [item["id"] for item in body["affected_stations"]] == [inherit["id"]]
        assert body["affected_count"] == 1
        assert body["apply_results"][0]["applied"] is True
        expected_id = key_identifier(env.platform_secret, "global-new")
        raw_digest = key_digest("global-new")
        assert expected_id and expected_id != raw_digest
        assert body["status"]["key_digest"] == expected_id
        assert body["status"]["key_digest"] != raw_digest
        assert raw_digest not in replaced.text
        assert body["status"]["generation"] == gen_before + 1
        assert len(env.station.effective_calls) == 1
        pushed = env.station.effective_calls[0]
        assert pushed["station_id"] == inherit["id"]
        assert pushed["anu"]["mode"] == "inherit"
        assert pushed["anu"]["configured"] is True
        assert pushed["anu"]["key_digest"] == expected_id
        assert pushed["anu"]["key_digest"] != raw_digest
        assert pushed["anu"]["generation"] == gen_before + 1
        assert raw_digest not in json.dumps(pushed)
        # An admin of the inheriting station sees only the opaque identifier in
        # config/effective payloads, never the key or its raw SHA-256 digest.
        create_admin(
            env, "anuadmin", "anu-pass-1", station_ids=[inherit["id"]]
        )
        admin_headers = {"X-CSRF-Token": login(env, "anuadmin", "anu-pass-1")}
        admin_cfg = env.client.get(
            f"/api/admin/stations/{inherit['slug']}/config",
            headers=admin_headers,
        )
        assert admin_cfg.status_code == 200, admin_cfg.text
        assert raw_digest not in admin_cfg.text
        assert "global-new" not in admin_cfg.text
        cfg_anu = admin_cfg.json()["effective"]["anu"]
        assert cfg_anu["key_digest"] == expected_id
        assert cfg_anu["key_digest"] != raw_digest
        assert cfg_anu["key_masked"]
        env.owner_headers = {
            "X-CSRF-Token": login(env, OWNER_USERNAME, OWNER_PASSWORD)
        }
        # Old key buffer was invalidated; next byte request fetches new key.
        assert len(service._states[("anu", old_identity)].data) == 0
        calls_before = len(providers.anu_calls)
        fetched = service.read_bytes(4, inherit_row)
        assert fetched["source"] == SOURCE_ANU
        new_calls = providers.anu_calls[calls_before:]
        assert new_calls and new_calls[-1][0] == "global-new"
        # Own override was not pushed and stayed unchanged.
        assert all(
            call["station_id"] != own["id"] for call in env.station.effective_calls
        )
        conn = db.open_db(env.settings)
        try:
            own_row = dict(
                conn.execute(
                    "SELECT * FROM stations WHERE id = ?", (own["id"],)
                ).fetchone()
            )
            assert own_row["anu_mode"] == "own"
            assert service.decrypt_key(own_row["anu_key_encrypted"]) == "own-key"
        finally:
            conn.close()
        own_cfg = env.client.get("/api/admin/stations/own-anu/config").json()
        assert own_cfg["effective"]["anu"]["mode"] == "own"
        assert own_cfg["effective"]["anu"]["has_own_key"] is True
        assert own_cfg["effective"]["anu"]["configured"] is True

        # Deleting the global key pushes disabled effective ANU to inheriting
        # stations, leaves the own override untouched and increments generation.
        env.station.effective_calls.clear()
        gen_before_delete = service.global_generation()
        new_identity = f"{key_digest('global-new')}:{anu_url}"
        assert len(service._states[("anu", new_identity)].data) > 0
        cleared = env.client.delete(
            "/api/platform/anu", headers=env.owner_headers
        )
        assert cleared.status_code == 200, cleared.text
        cbody = cleared.json()
        assert [item["id"] for item in cbody["affected_stations"]] == [inherit["id"]]
        assert cbody["status"]["has_key"] is False
        assert cbody["status"]["generation"] == gen_before_delete + 1
        assert len(env.station.effective_calls) == 1
        cpush = env.station.effective_calls[0]
        assert cpush["station_id"] == inherit["id"]
        assert cpush["anu"]["configured"] is False
        assert cpush["anu"]["key_digest"] is None
        assert cpush["anu"]["generation"] == gen_before_delete + 1
        assert len(service._states[("anu", new_identity)].data) == 0
        conn = db.open_db(env.settings)
        try:
            own_row = dict(
                conn.execute(
                    "SELECT * FROM stations WHERE id = ?", (own["id"],)
                ).fetchone()
            )
            assert own_row["anu_mode"] == "own"
            assert service.decrypt_key(own_row["anu_key_encrypted"]) == "own-key"
        finally:
            conn.close()


def test_anu_last_used_source_is_per_station_music_shuffle_only(tmp_path):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=100)
        conn = db.open_db(env.settings)
        try:
            service.set_global_key("global-diag", conn)
        finally:
            conn.close()
        station = create_station(
            env, name="Diagnostics Radio", slug="diagnostics-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        station_id = station["id"]

        cfg = env.client.get("/api/admin/stations/diagnostics-radio/config").json()
        assert cfg["effective"]["anu"]["last_used_source"] is None
        assert cfg["effective"]["anu"]["last_source"] is None

        # Station and draft logo picks never set the music shuffle source.
        station_logo = env.client.post(
            "/api/admin/stations/diagnostics-radio/logo/random",
            headers=env.owner_headers,
            json={},
        )
        assert station_logo.status_code == 200, station_logo.text
        draft_logo = env.client.post(
            "/api/admin/logo/random",
            headers=env.owner_headers,
            json={},
        )
        assert draft_logo.status_code == 200, draft_logo.text
        cfg = env.client.get("/api/admin/stations/diagnostics-radio/config").json()
        assert cfg["effective"]["anu"]["last_used_source"] is None
        assert cfg["effective"]["anu"]["last_source"] is None
        assert cfg["effective"]["anu"]["last_used_at"] is None

        # Music shuffle byte request through the station-token endpoint records
        # this station's source (ANU in this fixture).
        music = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": station_token(env, station_id)},
            json={"length": 4},
        )
        assert music.status_code == 200, music.text
        assert music.json()["source"] == SOURCE_ANU
        cfg = env.client.get("/api/admin/stations/diagnostics-radio/config").json()
        assert cfg["effective"]["anu"]["last_used_source"] == "anu"
        assert cfg["effective"]["anu"]["last_source"] == "anu"
        music_at = cfg["effective"]["anu"]["last_used_at"]
        assert music_at is not None

        # Force subsequent provider picks to LfDR. Station logo again must not
        # overwrite the music shuffle source or timestamp.
        service.reset_state()
        providers.fail_anu["global-diag"] = "auth"
        lfdr_before = len(providers.lfdr_calls)
        env.clock.advance(10)
        logo_again = env.client.post(
            "/api/admin/stations/diagnostics-radio/logo/random",
            headers=env.owner_headers,
            json={},
        )
        assert logo_again.status_code == 200, logo_again.text
        assert len(providers.lfdr_calls) > lfdr_before
        cfg = env.client.get("/api/admin/stations/diagnostics-radio/config").json()
        assert cfg["effective"]["anu"]["last_used_source"] == "anu"
        assert cfg["effective"]["anu"]["last_used_at"] == music_at

        # Next music request falls back to LfDR and updates station diagnostics.
        env.clock.advance(10)
        music2 = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": station_token(env, station_id)},
            json={"length": 4},
        )
        assert music2.status_code == 200, music2.text
        assert music2.json()["source"] == SOURCE_LFDR
        cfg = env.client.get("/api/admin/stations/diagnostics-radio/config").json()
        assert cfg["effective"]["anu"]["last_used_source"] == "lfdr"
        assert cfg["effective"]["anu"]["last_source"] == "lfdr"
        lfdr_at = cfg["effective"]["anu"]["last_used_at"]
        assert lfdr_at is not None and lfdr_at != music_at

        # Draft logo and station logo after that keep the LfDR timestamp intact.
        env.clock.advance(10)
        env.client.post(
            "/api/admin/logo/random", headers=env.owner_headers, json={}
        )
        env.client.post(
            "/api/admin/stations/diagnostics-radio/logo/random",
            headers=env.owner_headers,
            json={},
        )
        cfg = env.client.get("/api/admin/stations/diagnostics-radio/config").json()
        assert cfg["effective"]["anu"]["last_used_source"] == "lfdr"
        assert cfg["effective"]["anu"]["last_used_at"] == lfdr_at
