"""Matching normalization, version conflicts and provider safety tests."""

from __future__ import annotations

import json

import pytest

from app.enrichment import matching, providers
from app.enrichment.matching import TrackInfo
from app.enrichment.providers import HttpResponse, ProviderError


def _rec(title, artist, *, releases=None, duration=200.0, rec_id="r1", isrcs=None):
    return {
        "recording_mbid": rec_id,
        "title": title,
        "artist": artist,
        "duration": duration,
        "isrcs": isrcs or [],
        "releases": releases or [
            {"release_mbid": "rel1", "title": "Album", "year": 2020, "release_group_mbid": "rg1", "artist": artist}
        ],
    }


def _track(title="Song", artist="Artist", album=None, duration=200.0, missing=None, isrcs=None):
    return TrackInfo(
        title=title,
        artist=artist,
        album=album or "",
        genre="",
        year=None,
        duration=duration,
        missing=set(missing or []),
        isrcs=list(isrcs or []),
    )


def test_title_parts_preserve_semantic_version_words_unicode():
    core, versions = matching.title_parts("Песня (Slowed + Reverb)")
    assert core == "песня"
    assert versions == {"slowed", "reverb"}
    core2, versions2 = matching.title_parts("Песня (Sped Up)")
    assert core2 == "песня" and versions2 == {"sped_up"}
    assert matching.title_parts("Song (Remix)")[1] == {"remix"}
    assert matching.title_parts("Song (Radio Edit)")[1] == {"radio_edit"}
    assert matching.title_parts("Song feat. Guest")[1] == {"feat"}
    assert matching.title_parts("失焦 (Nightcore)")[0] == "失焦"
    assert matching.title_parts("Ёлка — Письмо")[0] == "ёлка письмо"


def test_confirmed_match_exact_unicode_and_duration():
    result = matching.match(
        _track(title="失焦", artist="Noir-D", album="Album", duration=200.0),
        [_rec("失焦", "Noir-D", duration=200.4, releases=[{"release_mbid": "rel1", "title": "Album", "year": 2020, "release_group_mbid": "rg1"}])],
    )
    assert result.outcome == "confirmed"
    assert result.recording_confirmed and result.release_confirmed
    assert result.conflicts == set()
    assert result.candidates[0].release_mbid == "rel1"


def test_version_conflict_blocks_auto_even_with_strong_fingerprint():
    result = matching.match(
        _track(title="Song", artist="Artist", duration=200.0),
        [_rec("Song (Slowed)", "Artist", duration=200.0, rec_id="r1")],
        fingerprint_recordings=[_rec("Song (Slowed)", "Artist", duration=200.0, rec_id="r1")],
        fingerprint_score=0.99,
    )
    assert result.recording_confirmed is False
    assert "version_mismatch" in result.conflicts
    assert result.candidates
    assert result.candidates[0].conflicts


def test_duration_and_artist_conflicts_block_auto():
    duration_conflict = matching.match(
        _track(title="Song", artist="Artist", duration=100.0),
        [_rec("Song", "Artist", duration=240.0)],
    )
    assert not duration_conflict.recording_confirmed
    assert "duration_mismatch" in duration_conflict.conflicts
    artist_conflict = matching.match(
        _track(title="Song", artist="Artist A", duration=200.0),
        [_rec("Song", "Artist B", duration=200.0)],
    )
    assert not artist_conflict.recording_confirmed
    assert "artist_mismatch" in artist_conflict.conflicts
    # Same title different artist is never auto-confirmed for the wrong artist.
    same_title = matching.match(
        _track(title="Song", artist="Artist C", duration=200.0),
        [_rec("Song", "Artist A", duration=200.0, rec_id="a"), _rec("Song", "Artist B", duration=200.0, rec_id="b")],
    )
    assert not same_title.recording_confirmed
    assert "artist_mismatch" in same_title.conflicts
    # A matching artist among results is still separated from other artists.
    separated = matching.match(
        _track(title="Song", artist="Artist A", duration=200.0),
        [_rec("Song", "Artist A", duration=200.0, rec_id="a"), _rec("Song", "Artist B", duration=200.0, rec_id="b")],
    )
    assert separated.recording_confirmed
    assert separated.candidates[0].artist == "Artist A"


def test_isrc_confirms_recording_and_separate_release_ambiguity():
    result = matching.match(
        _track(title="Unknown Local Title", artist="Artist", album="Album", isrcs=["USABC1234567"]),
        [_rec("Catalog Title", "Artist", isrcs=["US-ABC-12-34567"], duration=200.0, releases=[
            {"release_mbid": "rel1", "title": "Album", "year": 2020, "release_group_mbid": "rg1"},
            {"release_mbid": "rel2", "title": "Album Deluxe", "year": 2021, "release_group_mbid": "rg2"},
        ])],
    )
    # Title differs -> version conflict blocks auto recording; ISRC still proves
    # plausibility but conflicts are conservative.
    assert "version_mismatch" in result.conflicts
    same_title_isrc = matching.match(
        _track(title="Catalog Title", artist="Artist", album="Album", isrcs=["USABC1234567"]),
        [_rec("Catalog Title", "Artist", isrcs=["US-ABC-12-34567"], duration=200.0, releases=[
            {"release_mbid": "rel1", "title": "Album", "year": 2020, "release_group_mbid": "rg1"},
            {"release_mbid": "rel2", "title": "Album Deluxe", "year": 2021, "release_group_mbid": "rg2"},
        ])],
    )
    assert same_title_isrc.recording_confirmed
    assert same_title_isrc.release_confirmed is True
    assert len(same_title_isrc.candidates) == 1


def test_multiple_releases_ambiguous_cover_but_confirmed_recording():
    result = matching.match(
        _track(title="Song", artist="Artist", album=None, duration=200.0),
        [_rec("Song", "Artist", duration=200.0, releases=[
            {"release_mbid": "rel1", "title": "Album", "year": 2020, "release_group_mbid": "rg1"},
            {"release_mbid": "rel2", "title": "Album 2", "year": 2021, "release_group_mbid": "rg2"},
        ])],
    )
    assert result.recording_confirmed is True
    assert result.release_confirmed is False
    assert result.outcome == "ambiguous"
    assert "multiple_editions" in result.reasons
    assert len(result.candidates) == 2


def test_title_only_missing_artist_is_never_auto_confirmed_by_text_duration_or_album():
    nick = _rec(
        "Carefree",
        "Nick Sargent",
        duration=205.0,
        rec_id="rec-nick",
        releases=[
            {
                "release_mbid": "rel-nick",
                "title": "Leisure",
                "year": 2020,
                "release_group_mbid": "rg-nick",
                "artist": "Nick Sargent",
            }
        ],
    )
    for album in ("", "Leisure"):
        result = matching.match(
            _track(title="Carefree", artist="", album=album, duration=205.0),
            [nick],
        )
        assert result.recording_confirmed is False
        assert result.release_confirmed is False
        assert result.outcome in ("ambiguous", "none")
    # A strong per-recording fingerprint identifies the real recording even
    # when the title search returned a same-title different artist.
    kevin = _rec(
        "Carefree",
        "Kevin MacLeod",
        duration=205.0,
        rec_id="rec-kevin",
        releases=[
            {
                "release_mbid": "rel-kevin",
                "title": "Carefree",
                "year": 2014,
                "release_group_mbid": "rg-kevin",
                "artist": "Kevin MacLeod",
            }
        ],
    )
    strong = matching.match(
        _track(title="Carefree", artist="", duration=205.0),
        [nick],
        fingerprint_recordings=[{**kevin, "score": 0.95, "fingerprint": True}],
        fingerprint_duration=205.0,
    )
    assert strong.recording_confirmed is True
    assert strong.release_confirmed is True
    assert [c.artist for c in strong.candidates] == ["Kevin MacLeod"]


def test_fingerprint_confirms_recording_without_hiding_conflicts():
    recordings = [_rec("Song", "Artist", duration=200.0, rec_id="r1")]
    fp = [_rec("Song", "Artist", duration=200.0, rec_id="r1")]
    result = matching.match(
        _track(title="Song", artist=None, duration=200.0),
        recordings,
        fingerprint_recordings=fp,
        fingerprint_score=0.95,
        fingerprint_duration=200.0,
    )
    assert result.recording_confirmed is True
    assert result.candidates[0].artist == "Artist"


def test_offered_changes_only_missing_or_differ():
    row = {"title": "Song", "artist": "Artist", "album": None, "genre": None, "year": None}
    candidate = matching.CandidateMatch(
        recording_mbid="r", release_mbid="rel", release_group_mbid="rg",
        title="Song", artist="Artist", album="Album", genre=None, year=2020,
        duration=200.0, version_label=None, release_title="Album", release_year=2020,
    )
    changes = matching.offered_changes(row, candidate)
    assert set(changes) == {"album", "year"}
    assert changes["album"]["missing"] is True
    assert changes["album"]["to"] == "Album"


def test_validate_provider_url_rejects_unsafe_hosts_and_private():
    with pytest.raises(ProviderError):
        providers.validate_provider_url("http://coverartarchive.org/release/x", ("coverartarchive.org",))
    with pytest.raises(ProviderError):
        providers.validate_provider_url("https://127.0.0.1/x", ("coverartarchive.org",))
    with pytest.raises(ProviderError):
        providers.validate_provider_url("https://evil.example/x", ("coverartarchive.org",))
    with pytest.raises(ProviderError):
        providers.validate_provider_url("https://user@coverartarchive.org/x", ("coverartarchive.org",))
    assert providers.validate_provider_url("https://coverartarchive.org/x", ("coverartarchive.org",))
    assert providers.validate_provider_url("https://ia801.us.archive.org/x", ("archive.org",))


class _RedirectTransport:
    def __init__(self, location):
        self.location = location
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append(url)
        return HttpResponse(302, {"location": self.location}, b"")


def test_redirect_to_untrusted_host_rejected_before_request():
    transport = _RedirectTransport("https://127.0.0.1/secret.jpg")
    with pytest.raises(ProviderError) as excinfo:
        providers.fetch_with_redirects(
            transport, "GET", "https://coverartarchive.org/release/x/front-500",
            allowed_hosts=("coverartarchive.org", "archive.org"), follow_redirects=True,
        )
    assert excinfo.value.code == "disallowed_host"
    assert len(transport.calls) == 1


def test_pinned_https_connection_uses_standard_context(monkeypatch):
    import socket

    created = []
    wrapped = []

    class FakeSocket:
        pass

    class FakeContext:
        def wrap_socket(self, sock, server_hostname=None):
            wrapped.append((sock, server_hostname))
            return "tls-socket"

    def fake_create_connection(address, timeout):
        created.append((address, timeout))
        return FakeSocket()

    monkeypatch.setattr(socket, "create_connection", fake_create_connection)
    conn = providers._PinnedHTTPSConnection(
        "musicbrainz.org", 443, "142.132.241.153", timeout=7.0
    )
    conn._context = FakeContext()
    conn.connect()
    assert created == [(("142.132.241.153", 443), 7.0)]
    assert conn.sock == "tls-socket"
    assert wrapped[0][1] == "musicbrainz.org"


def test_safe_transport_falls_back_across_public_addresses():
    import socket

    addresses = [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2a01:4f8:c011:f68::1", 443, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.132.241.153", 443)),
    ]

    def fake_resolver(host, port, proto=0):
        return addresses

    used = []

    class FakeConnection:
        def __init__(self, host, port, address, *, timeout):
            self.host = host
            self.port = port
            self.address = address
            self.timeout = timeout

        def request(self, method, path, body=None, headers=None):
            used.append(self.address)
            if self.address.startswith("2a01:"):
                raise OSError("ipv6 unreachable")

        def getresponse(self):
            class Response:
                status = 200

                def read(self, limit=None):
                    return b'{"ok":true}'

                def getheaders(self):
                    return [("Content-Type", "application/json")]

            return Response()

        def close(self):
            pass

    transport = providers.SafeHTTPTransport(
        resolver=fake_resolver, connection_factory=FakeConnection
    )
    response = transport.request(
        "GET",
        "https://musicbrainz.org/ws/2/recording/x?fmt=json",
        allowed_hosts=("musicbrainz.org",),
    )
    assert response.status == 200
    # IPv4 is preferred and succeeds without touching unreachable IPv6.
    assert used == ["142.132.241.153"]

    # If the preferred address fails, the next validated public address is used.
    used.clear()

    class FailFirstConnection(FakeConnection):
        def request(self, method, path, body=None, headers=None):
            used.append(self.address)
            if self.address == "142.132.241.153":
                raise TimeoutError("v4 timeout")

    transport2 = providers.SafeHTTPTransport(
        resolver=fake_resolver, connection_factory=FailFirstConnection
    )
    response2 = transport2.request(
        "GET",
        "https://musicbrainz.org/ws/2/recording/x?fmt=json",
        allowed_hosts=("musicbrainz.org",),
    )
    assert response2.status == 200
    assert used == ["142.132.241.153", "2a01:4f8:c011:f68::1"]


def test_safe_transport_rejects_dns_resolving_to_private_address():
    import socket

    def fake_resolver(host, port, proto=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    transport = providers.SafeHTTPTransport(resolver=fake_resolver)
    with pytest.raises(ProviderError) as excinfo:
        transport.request(
            "GET",
            "https://coverartarchive.org/release/x/front-500",
            allowed_hosts=("coverartarchive.org",),
        )
    assert excinfo.value.code == "disallowed_host"


def test_cover_validation_rejects_html_svg_oversize_and_limits_pixels(monkeypatch):
    with pytest.raises(ProviderError):
        providers.validate_cover_image_bytes(b"<html>not an image</html>")
    with pytest.raises(ProviderError):
        providers.validate_cover_image_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")
    with pytest.raises(ProviderError):
        providers.validate_cover_image_bytes(b"\xff" * (providers.MAX_COVER_BYTES + 1))
    # Oversized pixel image is rejected before normalization.
    from PIL import Image
    import io
    image = Image.new("1", (6000, 5000))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    monkeypatch.setattr(providers, "MAX_COVER_PIXELS", 1_000_000)
    with pytest.raises(ProviderError) as excinfo:
        providers.validate_cover_image_bytes(buffer.getvalue())
    assert excinfo.value.code == "cover_too_large"


def test_provider_status_classification_and_retry_after():
    assert providers._classify_status
    with pytest.raises(ProviderError) as excinfo:
        providers._classify_status(HttpResponse(429, {"retry-after": "7"}, b""))
    assert excinfo.value.category == "transient"
    assert excinfo.value.retry_after == 7.0
    with pytest.raises(ProviderError) as excinfo:
        providers._classify_status(HttpResponse(401, {}, b""))
    assert excinfo.value.category == "auth"
    with pytest.raises(ProviderError) as excinfo:
        providers._classify_status(HttpResponse(400, {}, b""))
    assert excinfo.value.category == "permanent"


def test_rate_limiter_spacing_and_acoustid_error_codes():
    now = [100.0]
    limiter = providers.RateLimiter(monotonic=lambda: now[0])
    assert limiter.wait_seconds("musicbrainz") == 0.0
    assert limiter.wait_seconds("musicbrainz") == pytest.approx(1.0)
    now[0] += 1.1
    assert limiter.wait_seconds("musicbrainz") == 0.0
    # AcoustID error 21 is an auth/unavailable class handled without hot loop.
    class T:
        def __init__(self, payload):
            self.payload = payload
            self.calls = []
        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            return HttpResponse(200, {"content-type": "application/json"}, json.dumps(self.payload).encode())
    from app.config import Settings
    from pathlib import Path
    import tempfile
    root = Path(tempfile.mkdtemp())
    settings = Settings(
        db_path=root / "app.db", music_dir=root / "music", cover_dir=root / "covers",
        engine_dir=root / "run", engine_queue_file=root / "run" / "q", engine_socket=root / "run" / "s",
        queue_link_dir=root / "run" / "queue", encoder_file=root / "e", station_file=root / "st",
        internal_token="x", public_base_url="https://radio.test", public_origins=("https://radio.test",),
        backend_url="http://127.0.0.1", icecast_stats_url="http://127.0.0.1", icecast_admin_user="a",
        icecast_admin_password="b", secure_cookies=False, scheduler_tick=1, frontend_dist=root / "f",
        log_dir=root / "l", min_free_bytes=0, scheduler_enabled=False, lfdr_api_url="",
    )
    transport = T({"status": "error", "error": {"code": 21, "message": "user key required"}})
    client = providers.ProviderClient(settings, transport=transport, app_key="fake-app", user_key="fake-user")
    with pytest.raises(ProviderError) as excinfo:
        client.lookup_fingerprint("FINGERPRINT_VALUE", 10)
    assert excinfo.value.code == "user_key_required"
    assert excinfo.value.category == "auth"
    method, url, kwargs = transport.calls[0]
    assert method == "POST" and url == "https://api.acoustid.org/v2/lookup"
    assert kwargs["headers"]["Acoustid-App-Key"] == "fake-app"
    assert kwargs["headers"]["Acoustid-User-Key"] == "fake-user"
    body = kwargs["body"].decode()
    assert "duration=10" in body and "FINGERPRINT_VALUE" in body
    assert "fake-app" not in body and "fake-user" not in body
    assert "fake-app" not in str(excinfo.value)
