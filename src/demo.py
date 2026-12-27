"""
A made-up repository and pull request, for `review_pr.py --demo` and the
tests. Everything runs for real except the two ends: the git host is this
file, and the model's answers are written down in advance.
"""

import io
import json
import zipfile
from typing import Dict, List, Optional

from src.llm.base import ToolCall, Turn, Usage
from src.llm.scripted import ScriptedBackend
from src.models import PRInfo
from src.providers.base import ChangesSince

SLUG = "demo/coffee-shop"
HEAD = "c0ffee1c0ffee1c0ffee1c0ffee1c0ffee1c0ff1"

FILES: Dict[str, str] = {
    "shop/orders.py": '''"""Orders."""

from shop.db import connect


def find_orders(customer, status):
    db = connect()
    query = "SELECT * FROM orders WHERE customer = '" + customer + "'"
    if status:
        query += " AND status = ?"
    return db.execute(query, [status] if status else []).fetchall()


def order_total(order):
    return sum(line["price"] * line["count"] for line in order["lines"])
''',
    "shop/web.py": '''"""HTTP endpoints."""

from flask import Flask, jsonify, request

from shop.orders import find_orders

app = Flask(__name__)


@app.get("/orders")
def orders():
    return jsonify(find_orders(request.args["customer"], request.args.get("status")))
''',
    "shop/db.py": '''"""Database access."""

import sqlite3


def connect():
    return sqlite3.connect("shop.db")
''',
    "README.md": "# Coffee shop\n\nOrders and a small API.\n",
}

DIFF = """diff --git a/shop/orders.py b/shop/orders.py
index 1111111..2222222 100644
--- a/shop/orders.py
+++ b/shop/orders.py
@@ -3,9 +3,12 @@
 from shop.db import connect
 
 
-def find_orders(customer):
+def find_orders(customer, status):
     db = connect()
-    return db.execute("SELECT * FROM orders WHERE customer = ?", [customer]).fetchall()
+    query = "SELECT * FROM orders WHERE customer = '" + customer + "'"
+    if status:
+        query += " AND status = ?"
+    return db.execute(query, [status] if status else []).fetchall()
 
 
 def order_total(order):
diff --git a/README.md b/README.md
index 3333333..4444444 100644
--- a/README.md
+++ b/README.md
@@ -1,3 +1,3 @@
 # Coffee shop
 
-Orders.
+Orders and a small API.
"""

PULL_REQUEST = PRInfo(
    id=7,
    title="SHOP-42: Filter orders by status",
    description="Adds an optional status filter to the order list.",
    author="sam",
    source_branch="order-status-filter",
    source_commit=HEAD,
    destination_branch="main",
    state="OPEN",
    created_on="2026-12-01T09:00:00Z",
    updated_on="2026-12-01T09:00:00Z",
)


def archive_of(files: Dict[str, str]) -> bytes:
    """A ZIP shaped like the ones git hosts serve: one top folder."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in files.items():
            archive.writestr(f"repo-{HEAD[:7]}/{path}", content)
    return buffer.getvalue()


class DemoProvider:
    """A git host with one repository, kept in memory."""

    name = "demo"
    last_error: Optional[str] = None

    def __init__(self, prs: Optional[List[PRInfo]] = None, diff: Optional[str] = DIFF, files=None):
        self.prs = [PULL_REQUEST.model_copy(deep=True)] if prs is None else prs
        self.diff = diff
        self.files = FILES if files is None else files
        self.changes = ChangesSince("unknown")
        self.head: Optional[str] = HEAD
        self.archive_downloads = 0
        self.accept_inline = self.accept_comments = True
        self.inline: List[dict] = []
        self.comments: List[str] = []
        self.approved: List[int] = []

    def test_connection(self):
        return True

    def get_open_pull_requests(self, slug):
        return None if self.prs is None else [pr.model_copy(deep=True) for pr in self.prs]

    def get_pull_request_diff(self, slug, pr_id):
        return self.diff

    def get_changes_since(self, slug, base_sha, head_sha):
        return self.changes

    def get_branch_head(self, slug, branch):
        return self.head

    def download_archive(self, slug, ref):
        self.archive_downloads += 1
        return archive_of(self.files)

    def get_file_content(self, slug, path, ref="HEAD"):
        return self.files.get(path)

    def list_directory(self, slug, path="", ref="HEAD"):
        prefix = f"{path}/" if path else ""
        names = {p[len(prefix):].split("/")[0] for p in self.files if p.startswith(prefix)}
        return [
            {
                "path": prefix + name,
                "type": "commit_file" if prefix + name in self.files else "commit_directory",
                "size": None,
            }
            for name in sorted(names)
        ] or None

    def post_comment(self, slug, pr_id, comment, **_):
        if self.accept_comments:
            self.comments.append(comment)
        return self.accept_comments

    def post_inline_comment(self, slug, pr_id, file_path, line_number, comment, **position):
        if self.accept_inline:
            self.inline.append({"path": file_path, "line": line_number, "body": comment, **position})
        return self.accept_inline

    def approve_pull_request(self, slug, pr_id):
        self.approved.append(pr_id)
        return True


def finding(**changes) -> dict:
    """A well-formed finding about the demo pull request."""
    return {
        "severity": "critical",
        "category": "security",
        "title": "Customer name is pasted into the SQL query",
        "description": (
            "The customer value comes straight from the query string in shop/web.py and is now "
            "concatenated into the statement. A request with a quote in it can read every order."
        ),
        "file_path": "shop/orders.py",
        "line_number": 8,
        "code_snippet": "query = \"SELECT * FROM orders WHERE customer = '\" + customer + \"'\"",
        "suggestion": 'query = "SELECT * FROM orders WHERE customer = ?"',
        "evidence": "shop/web.py:12 passes request.args[\"customer\"] unchecked to find_orders",
        "confidence": 0.98,
        **changes,
    }


def answer(*findings: dict, **usage) -> Turn:
    numbers = {"input": 5200, "cached": 4100, "output": 420, "cost_usd": 0.0068, **usage}
    return Turn(
        stop="done", text=json.dumps({"issues": list(findings)}), usage=Usage(**numbers), model="demo"
    )


def lookup(name: str, call_id: str = "call-1", **arguments) -> Turn:
    return Turn(
        stop="tools",
        tool_calls=[ToolCall(call_id, name, arguments)],
        usage=Usage(input=4100, output=60, cost_usd=0.0088),
        model="demo",
    )


def demo_backend() -> ScriptedBackend:
    return ScriptedBackend(model="demo", script=[
        lookup("search_text", text="find_orders("),
        lookup("read_file", path="shop/web.py", start_line=1),
        answer(
            finding(),
            finding(
                severity="warning", category="bug", title="Connection might be None", line_number=7,
                description="connect() could possibly return None.", evidence="", confidence=0.4,
            ),
        ),
    ])
