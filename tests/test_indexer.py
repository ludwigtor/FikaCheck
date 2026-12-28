import json
import zipfile
from io import BytesIO
from types import SimpleNamespace as NS

import pytest

from src.code_search import SemanticIndex, is_searchable, read_archive
from src.demo import DemoProvider, archive_of
from src.indexer import IndexingStopped, IndexSchedule, RepoIndexer
from src.metrics import Metrics


class NotFound(Exception):
    status_code = 404


class FakeOpenAI:
    """Just enough of the files and vector store APIs, kept in memory."""

    def __init__(self):
        self.uploaded, self.attached, self.stores = {}, {}, 0
        self.fail_on = None
        self.files = NS(create=self._upload, delete=lambda i: self.uploaded.pop(i))
        self.vector_stores = NS(
            create=self._create, search=self._search,
            files=NS(create=self._attach, delete=self._detach, list=self._list),
        )

    def _create(self, name):
        self.stores += 1
        return NS(id=f"vs_{self.stores}")

    def _upload(self, file, purpose):
        if self.fail_on and self.fail_on in file[1].decode():
            raise RuntimeError("quota")
        file_id = f"file_{len(self.uploaded)}_{id(file)}"
        self.uploaded[file_id] = file[1].decode()
        return NS(id=file_id)

    def _attach(self, vector_store_id, file_id, attributes):
        self.attached[file_id] = attributes["path"]

    def _detach(self, vector_store_id, file_id):
        if file_id not in self.attached:
            raise NotFound()
        del self.attached[file_id]

    def _list(self, vector_store_id, limit):
        return NS(data=[NS(id=i) for i in list(self.attached)[:limit]])

    def _search(self, vector_store_id, query, max_num_results):
        return NS(data=[NS(attributes={"path": "a.py"}, filename="a.txt", content=[NS(text="x" * 5000)])])


@pytest.fixture
def openai():
    return FakeOpenAI()


@pytest.fixture
def indexer(openai):
    return RepoIndexer(openai, Metrics())


def test_uploads_everything_once_then_only_what_changed(indexer, openai):
    provider = DemoProvider(files={"a.py": "a = 1", "b.py": "b = 1", "logo.png": "x"})
    store = indexer.index_repo("me/app", "main", provider)
    assert sorted(openai.attached.values()) == ["a.py", "b.py"]
    assert SemanticIndex(openai).store_for("me/app") == store

    assert indexer.index_repo("me/app", "main", provider) == store
    assert provider.archive_downloads == 1  # the branch hadn't moved

    before = set(openai.uploaded)
    provider.files = {"a.py": "a = 1", "b.py": "b = 2", "c.py": "c = 1"}
    provider.head = "f" * 40
    indexer.index_repo("me/app", "main", provider)
    assert len(set(openai.uploaded) - before) == 2
    assert sorted(openai.attached.values()) == ["a.py", "b.py", "c.py"]
    assert len(openai.uploaded) == 3  # the old version is gone, storage and all

    provider.files, provider.head = {"a.py": "a = 1"}, "e" * 40
    indexer.index_repo("me/app", "main", provider)
    assert list(openai.attached.values()) == ["a.py"]


def test_old_files_that_would_not_go_away_are_removed_later(indexer, openai):
    provider = DemoProvider(files={"a.py": "a = 1"})
    indexer.index_repo("me/app", "main", provider)
    delete = openai.files.delete

    def refuse(file_id):
        raise RuntimeError("try later")

    openai.files.delete = refuse
    provider.files, provider.head = {"a.py": "a = 2"}, "f" * 40
    indexer.index_repo("me/app", "main", provider)
    assert len(openai.uploaded) == 2

    openai.files.delete = delete
    indexer.index_repo("me/app", "main", provider)  # the branch hasn't moved
    # Detached the first time, so this time the store says 404
    assert len(openai.uploaded) == 1 and list(openai.attached.values()) == ["a.py"]
    manifest = json.loads(next(indexer.manifests.glob("*.json")).read_text())
    assert manifest["leftover"] == []


def test_a_store_with_unknown_contents_is_emptied_first(indexer, openai):
    openai.uploaded["old"], openai.attached["old"] = "x", "stale.py"
    indexer.registry.parent.mkdir()
    indexer.registry.write_text(json.dumps({"me/app": "vs_old"}))
    assert indexer.index_repo("me/app", "main", DemoProvider(files={"a.py": "a"})) == "vs_old"
    assert list(openai.attached.values()) == ["a.py"] and openai.stores == 0


def test_failed_uploads_are_retried_next_time(indexer, openai):
    provider = DemoProvider(files={"a.py": "a = 1", "b.py": "b = 1"})
    openai.fail_on = "b = 1"
    with pytest.raises(RuntimeError, match="1 files could not be uploaded"):
        indexer.index_repo("me/app", "main", provider)
    openai.fail_on = None
    indexer.index_repo("me/app", "main", provider)
    assert sorted(openai.attached.values()) == ["a.py", "b.py"]
    assert openai.stores == 1


def test_stops_when_the_reviewer_is_paused(indexer, openai):
    indexer.should_stop = lambda: True
    with pytest.raises(IndexingStopped):
        indexer.index_repo("me/app", "main", DemoProvider())
    assert not openai.uploaded


def test_archives_are_read_without_trusting_them():
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("repo/ok.py", "x")
        archive.writestr("repo/data.py", b"\0\1\2")
        archive.writestr("repo/huge.py", "x" * 300_000)
        archive.writestr("repo/node_modules/lib.py", "x")
        link = zipfile.ZipInfo("repo/link.py")
        link.external_attr = 0o120777 << 16
        archive.writestr(link, "/etc/passwd")
    assert [path for path, _ in read_archive(buffer.getvalue())] == ["ok.py"]


@pytest.mark.parametrize("path, searchable", [
    ("src/cabinet.py", True), ("bin/tool.py", False), ("a/dist/x.js", False), ("photo.jpg", False), ("x.lock.json", False),
])
def test_what_is_searchable(path, searchable):
    assert is_searchable(path, ["*.lock.json"]) is searchable


def test_search_results_carry_the_real_path(openai):
    hit = SemanticIndex(openai).search("vs_1", "anything")[0]
    assert hit["path"] == "a.py" and len(hit["content"]) == 2000


def test_schedule_waits_and_backs_off():
    now, runs = [0.0], []

    def index(repo):
        runs.append(repo["slug"])
        if repo["slug"] == "bad":
            raise RuntimeError("no")

    schedule = IndexSchedule(index, clock=lambda: now[0])

    def tick():
        started = schedule.tick([{"slug": "good"}, {"slug": "bad"}], refresh_hours=24)
        schedule.wait(5)
        return started

    assert tick() and runs == ["good", "bad"]
    assert not tick()
    now[0] = 7 * 3600
    assert tick() and runs[2:] == ["bad"]
    now[0] = 25 * 3600
    assert tick() and sorted(runs[3:]) == ["bad", "good"]


def test_demo_archive_matches_what_hosts_serve():
    assert dict(read_archive(archive_of({"a.py": "1"}))) == {"a.py": b"1"}
