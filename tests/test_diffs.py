import pytest

from src.demo import DIFF
from src.diffs import (
    build_file_diff,
    estimate_tokens,
    matches_ignore_pattern,
    parse_diff,
    render,
    select_files,
)


def file_diff(path, added_lines=1):
    body = f"@@ -0,0 +1,{added_lines} @@\n" + "".join(f"+line {i}\n" for i in range(added_lines))
    return parse_diff(build_file_diff(path, path, body))[0]


def test_reads_files_and_counts():
    orders, readme = parse_diff(DIFF)
    assert (orders.path, orders.added, orders.removed) == ("shop/orders.py", 5, 2)
    assert (readme.path, readme.added, readme.removed) == ("README.md", 1, 1)


def test_line_map_knows_new_and_unchanged_lines():
    lines = parse_diff(DIFF)[0].line_map
    assert lines[8] is None  # added
    assert lines[7] == 7  # unchanged, "db = connect()"
    assert lines[14] == 11  # unchanged after the insertion
    assert 15 not in lines


def test_rendered_line_numbers_match_the_new_file():
    from src.demo import FILES

    source = FILES["shop/orders.py"].splitlines()
    for line in render(parse_diff(DIFF)[0]).splitlines():
        number = line[:5].strip()
        if number.isdigit():
            assert line[7:] == source[int(number) - 1]


def test_content_that_looks_like_a_diff_is_content():
    inner = "+diff --git a/evil.py b/evil.py\n+--- a/evil.py\n+++ b/evil.py\n"
    files = parse_diff(build_file_diff("x.patch", "x.patch", "@@ -0,0 +1,3 @@\n" + inner))
    assert [f.path for f in files] == ["x.patch"]
    assert files[0].added == 3


@pytest.mark.parametrize("header, path", [
    ("diff --git a/my file.py b/my file.py", "my file.py"),
    ("diff --git a/a b/c.py b/a b/c.py", "a b/c.py"),
    ('diff --git "a/r\\303\\244ka.py" "b/r\\303\\244ka.py"', "räka.py"),
])
def test_unusual_file_names(header, path):
    assert parse_diff(header + "\nBinary files differ\n")[0].path == path


def test_renamed_and_deleted_files():
    text = (
        "diff --git a/old.py b/new.py\nsimilarity index 90%\nrename from old.py\nrename to new.py\n"
        "--- a/old.py\n+++ b/new.py\n@@ -1 +1 @@\n-a\n+b\n"
        "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n"
    )
    renamed, gone = parse_diff(text)
    assert (renamed.path, renamed.old_path) == ("new.py", "old.py")
    assert "renamed from old.py" in render(renamed)
    assert gone.deleted and gone.path == "gone.py" and not gone.line_map


def test_missing_newline_marker_does_not_shift_lines():
    text = build_file_diff("a.py", "a.py", "@@ -1 +1,2 @@\n-a\n\\ No newline at end of file\n+a\n+b\n")
    assert parse_diff(text)[0].line_map == {1: None, 2: None}


@pytest.mark.parametrize("path, ignored", [
    ("dist/app.js", True), ("web/dist/app.js", True), ("src/distance.js", False),
    ("poetry.lock", True), ("a/b/poetry.lock", True), ("docs/api.md", True), ("api.md", False),
])
def test_ignore_patterns(path, ignored):
    assert matches_ignore_pattern(path, ["dist/*", "*.lock", "docs/*.md"]) is ignored


def test_code_is_kept_before_documentation_when_space_is_short():
    files = [file_diff("guide.md", 50), file_diff("config.yaml", 50), file_diff("test_app.py", 50), file_diff("app.py", 50)]
    room = sum(estimate_tokens(render(f)) for f in files[2:])
    selection = select_files(files, room, 10_000)
    assert [f.path for f in selection.files] == ["test_app.py", "app.py"]
    assert {path for path, _ in selection.left_out} == {"guide.md", "config.yaml"}


def test_one_huge_file_does_not_push_out_the_rest():
    selection = select_files([file_diff("huge.py", 5000), file_diff("app.py")], 60_000, 2_000)
    assert [f.path for f in selection.files] == ["app.py"]
    assert selection.left_out[0][0] == "huge.py"


def test_diffs_the_host_left_out_are_reported():
    files = parse_diff(build_file_diff("big.py", "big.py", "", omitted=True))
    assert select_files(files, 1000, 1000).left_out == [("big.py", "the git host did not return its diff")]
