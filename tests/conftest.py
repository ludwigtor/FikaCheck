"""
Tests never use real credentials and never leave this machine.

Four separate guards, so that one mistake is not enough:
1. .env loading is switched off, and opening any file named .env raises.
2. Credentials in the environment are removed before anything is imported.
3. The OpenAI and Anthropic clients refuse any key but the made-up ones here.
4. Name lookups and connections to other machines raise.

tests/test_safety.py checks that each of them works.
"""

import json
import os
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

SECRET_VARS = [
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GITHUB_OWNER", "GITLAB_TOKEN",
    "GITLAB_NAMESPACE", "BITBUCKET_USERNAME", "BITBUCKET_ACCESS_TOKEN", "BITBUCKET_WORKSPACE",
    "JIRA_EMAIL", "JIRA_API_TOKEN", "PANEL_PASSWORD", "LOG_LEVEL",
]
FAKE_KEYS = {"test", "sk-very-secret"}
LOCAL = ("127.0.0.1", "::1", "localhost")


class RealWorldAccess(BaseException):
    """Not an Exception, so that no error handling in the program can hide it."""


def _no_env_files(event, args):
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        if os.path.basename(os.fsdecode(args[0])) == ".env":
            raise RealWorldAccess(f"a test tried to read {os.fsdecode(args[0])}")


sys.addaudithook(_no_env_files)
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for _name in SECRET_VARS:
    os.environ.pop(_name, None)

import anthropic  # noqa: E402
import openai  # noqa: E402

from src.config import with_defaults  # noqa: E402


def _only_fake_keys(cls):
    original = cls.__init__

    def checked(self, *args, **kwargs):
        original(self, *args, **kwargs)
        if self.api_key not in FAKE_KEYS:
            raise RealWorldAccess(f"a test gave {cls.__name__} a key that is not a made-up one")

    cls.__init__ = checked


_only_fake_keys(openai.OpenAI)
_only_fake_keys(anthropic.Anthropic)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in SECRET_VARS:
        monkeypatch.delenv(name, raising=False)

    connect = socket.socket.connect

    def local_only(self, address):
        if isinstance(address, tuple) and address[0] not in LOCAL:
            raise RealWorldAccess(f"a test tried to reach {address}")
        return connect(self, address)

    lookup = socket.getaddrinfo

    def local_names(host, *args, **kwargs):
        if host not in (None, "", *LOCAL):
            raise RealWorldAccess(f"a test tried to look up {host}")
        return lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", local_only)
    monkeypatch.setattr(socket, "getaddrinfo", local_names)


@pytest.fixture
def config():
    return with_defaults({})


class FakeServer:
    """
    A web server on this machine that gives prepared answers.

    on("GET", "/path", body) takes a dict or list (sent as JSON), str, bytes,
    or a function of the request. Several answers for one path are given in
    turn, and the last one is repeated.
    """

    def __init__(self):
        self.routes = {}
        self.requests = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self):
                server._answer(self)

            do_GET = do_POST = do_PUT = do_DELETE = handle_any

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def on(self, method, path, body="", status=200, headers=None):
        self.routes.setdefault((method, path), []).append((status, headers or {}, body))

    def calls(self, method, path):
        return [r for r in self.requests if r["method"] == method and r["path"] == path]

    def _answer(self, handler):
        url = urlsplit(handler.path)
        raw = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = raw
        request = {
            "method": handler.command, "path": unquote(url.path), "raw_path": url.path,
            "query": parse_qs(url.query), "headers": dict(handler.headers), "body": body,
        }
        self.requests.append(request)
        answers = self.routes.get((handler.command, request["path"]))
        if not answers:
            status, headers, content = 404, {}, {"message": f"no route for {handler.command} {request['path']}"}
        else:
            status, headers, content = answers.pop(0) if len(answers) > 1 else answers[0]
        if callable(content):
            content = content(request)
        headers = dict(headers)
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
            headers.setdefault("Content-Type", "application/json")
        content = content.encode() if isinstance(content, str) else content
        handler.send_response(status)
        for name, value in headers.items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(content)))
        handler.end_headers()
        handler.wfile.write(content)


@pytest.fixture
def server():
    fake = FakeServer()
    yield fake
    fake.httpd.shutdown()
    fake.httpd.server_close()


@pytest.fixture
def no_waiting(monkeypatch):
    """Retries without the pauses."""
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    return waits
