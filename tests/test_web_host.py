"""The web client answers a request addressed to this PC only (B26).

Bound to 127.0.0.1 it allows a 4-character password, on the grounds that
only someone at this PC can reach it. Nothing checked the Host header, so a
page whose domain re-resolves to 127.0.0.1 (DNS rebinding) became the app's
own origin, and could call /api/login as a loopback caller - guessing short
passwords - and then read the list and the files."""
import socket

import pytest

import utils
import web_auth
from api_server import create_app
from test_api_server import _FakeQueue


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "app_data_dir", lambda: str(tmp_path))
    web_auth.set_password("1234", user="admin")
    web_auth.set_enabled(True)
    return create_app(_FakeQueue(), str(tmp_path), token="T").test_client()


@pytest.mark.parametrize("host", ["evil.example:21456", "evil.example", "127.0.0.1.nip.io:21456"])
def test_a_name_that_is_not_this_pcs_is_refused(client, host):
    for path in ("/api/session", "/ui/", "/"):
        assert client.get(path, headers={"Host": host}).status_code == 403, (path, host)
    r = client.post("/api/login", json={"username": "admin", "password": "1234"},
                    headers={"Host": host})
    assert r.status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1:21456", "localhost:21456", "[::1]:21456",
                                  "192.168.1.5:21456", "LOCALHOST"])
def test_this_pcs_addresses_and_names_are_answered(client, host):
    assert client.get("/api/session", headers={"Host": host}).status_code == 200


def test_this_pcs_own_name_is_answered(client):
    me = socket.gethostname()
    for host in (me, me + ".local", me.upper() + ":21456"):
        assert client.get("/api/session", headers={"Host": host}).status_code == 200, host


def test_the_extensions_routes_are_not_held_to_it(client):
    """They are the token's and loopback's to guard, as ever."""
    assert client.get("/ping", headers={"Host": "evil.example"}).status_code == 200


def test_this_pcs_name_under_any_network_suffix_is_answered(client, monkeypatch):
    """A router's name for the PC (deb-pc.lan), a hosts file's, Tailscale's
    (deb-pc.tail1234.ts.net) were refused once B26 took only the bare name.
    DNS names have no "_": a Windows name DEB_PC is deb-pc there."""
    import socket
    monkeypatch.setattr(socket, "gethostname", lambda: "DEB_PC")
    for host in ("deb-pc.lan", "DEB-PC.home.arpa:21456", "deb-pc.tail1234.ts.net",
                 "deb_pc.localdomain"):
        assert client.get("/api/session", headers={"Host": host}).status_code == 200, host
    for host in ("deb-pcx.lan", "evil.deb-pc.com", "pc.lan"):
        assert client.get("/api/session", headers={"Host": host}).status_code == 403, host
