"""Local UI security: DNS-rebinding and cross-site request protection (no rendering needed)."""

import http.client
import threading
from http.server import ThreadingHTTPServer

import pytest

from reelgen.server import App, make_handler


@pytest.fixture
def server(tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: None)
    port = srv.server_address[1]
    srv.RequestHandlerClass = make_handler(App(str(tmp_path / "s.db"), None, tmp_path / "runs"), port)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield port
    srv.shutdown()


def req(port, method, path, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Host": f"127.0.0.1:{port}"}
    h.update(headers or {})
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    return r.status, dict(r.getheaders())


def test_page_served_with_security_headers(server):
    status, headers = req(server, "GET", "/")
    assert status == 200
    assert headers["X-Frame-Options"] == "DENY" and headers["X-Content-Type-Options"] == "nosniff"


def test_dns_rebinding_host_rejected(server):
    assert req(server, "GET", "/api/jobs", {"Host": f"evil.example:{server}"})[0] == 403


def test_cross_site_post_rejected(server):
    h = {"Origin": "https://evil.example", "Content-Type": "application/json"}
    assert req(server, "POST", "/api/approve", h, b'{"job": "x"}')[0] == 403


def test_simple_form_post_rejected(server):
    assert req(server, "POST", "/api/approve", {"Content-Type": "text/plain"}, b'{"job": "x"}')[0] == 403


def test_same_page_post_reaches_app(server):
    h = {"Origin": f"http://127.0.0.1:{server}", "Content-Type": "application/json"}
    assert req(server, "POST", "/api/generate", h, b'{"text": ""}')[0] == 400  # validation, not forbidden


def test_media_path_traversal_blocked(server):
    assert req(server, "GET", "/media/x/../../reelgen.toml")[0] == 404
