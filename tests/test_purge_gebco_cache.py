"""scripts/purge_gebco_cache.py, on synthetic cache files in tmp_path only."""
from __future__ import annotations

import datetime
import hashlib
import importlib.util
import os
from pathlib import Path
import struct
import subprocess
import sys
import zlib

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "purge_gebco_cache.py"
spec = importlib.util.spec_from_file_location("purge_gebco_cache", SCRIPT)
purge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(purge)

HOST37, HOST34 = "api.odb.ntu.edu.tw", "ecodata.odb.ntu.edu.tw"
BEFORE = "2030-01-31T14:00:00+08:00"
CUTOFF = int(datetime.datetime(2030, 1, 31, 6, tzinfo=datetime.timezone.utc).timestamp())
NOW = datetime.datetime(2030, 2, 1, tzinfo=datetime.timezone.utc)
SECRET = "lon=122.36&lat=25.02"
APPLY = ("--apply", "--confirm-host", HOST37)


def content(key, body=b'{"z":[-1173]}', version=5, crc=None, variant=b"", header_start=None):
    """A cache file as ngx_http_file_cache_set_header() lays it out."""
    key = key.encode()
    start = 336 + 6 + len(key) + 1 if header_start is None else header_start
    head = struct.pack("<QqqqqqIHHHB128sB128s16s4x", version, 1, 0, 0, 0, 1,
                       zlib.crc32(key) if crc is None else crc, 0, start & 0xFFFF, (start + 40) & 0xFFFF,
                       0, b"", len(variant) and 6, b"Origin" if variant else b"", variant)
    assert len(head) == 336
    return head + b"\nKEY: " + key + b"\n" + b"HTTP/1.1 200 OK\r\nContent-Type: a/b\r\n\r\n" + body


def put(root, key, age=100, name=None, data=None, **options):
    """Store a response written `age` seconds before the cutoff."""
    name = name or hashlib.md5(key.encode()).hexdigest()
    path = root / name[-1] / name[-3:-1] / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content(key, **options) if data is None else data)
    os.utime(path, (CUTOFF - age, CUTOFF - age))
    return path


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "cache"
    path.mkdir()
    return path


@pytest.fixture
def run(root, capsys):
    def call(*options, target="vm37", before=BEFORE, hostname="odb37", at=root):
        code = purge.main(["--target", target, "--before", before, *options], root=str(at), hostname=hostname, now=NOW)
        out, err = capsys.readouterr()
        assert SECRET not in out + err and "KEY" not in out + err
        lines = dict(line.split(": ", 1) for line in out.splitlines() if ": " in line)
        return code, {name: lines.get(label) for name, label in purge.COUNTERS}, out + err
    return call


def refused(capsys, *argv, hostname="odb37", root="/nonexistent"):
    with pytest.raises(SystemExit) as info:
        purge.main(list(argv), root=root, hostname=hostname, now=NOW)
    assert info.value.code == 2
    return capsys.readouterr().err


# --- what is removed ---------------------------------------------------------

def test_dry_run_is_the_default_and_removes_nothing(root, run):
    old, new = put(root, f"{HOST37}/gebco?{SECRET}"), put(root, f"{HOST37}/gebco?a", age=-5)
    code, count, text = run()
    assert (code, count["candidates"], count["kept_new"], count["removed"]) == (0, "1", "1", "0")
    assert "DRY-RUN" in text and old.exists() and new.exists()
    assert run("--confirm-host", HOST37)[1]["removed"] == "0" and old.exists()


@pytest.mark.parametrize("rest", ["/gebco", f"/gebco?{SECRET}", "/gebco/", "/gebco/openapi.json", "/gebco/swagger",
                                  "/gebco?jsonsrc=" + "%7B" * 12000, "/gebco/swagger?x", "/gebco/openapi.json?x",
                                  "/gebco?u=/../argo", "/gebco?u=%2F..%2Fargo&v=a/b?c", "/gebco?"])
@pytest.mark.parametrize("host", [HOST37, HOST37 + ":443", HOST37.upper()])
def test_old_gebco_responses_are_removed(root, run, host, rest):
    path = put(root, host + rest)
    code, count, _ = run(*APPLY)
    assert (code, count["candidates"], count["removed"]) == (0, "1", "1")
    assert not path.exists() and path.parent.is_dir()


@pytest.mark.parametrize("key", [
    HOST37 + "/gebco-other", HOST37 + "/gebco2", HOST37 + "/gebco2?x=1", HOST37 + "/gebco%3Fx", HOST37 + "/GEBCO",
    HOST37 + "/other?path=/gebco", HOST37 + f"/other?u={HOST37}/gebco?x", HOST37 + "/v1/gebco", HOST37 + "/argo",
    HOST37 + "/tide", "other.example.org/gebco", HOST34 + "/gebco", "x" + HOST37 + "/gebco", "x." + HOST37 + "/gebco",
    HOST37 + ".evil.org/gebco", HOST37 + ":8443/gebco", "apixodb.ntu.edu.tw/gebco", "/gebco", "",
])
def test_everything_else_is_kept(root, run, key):
    path = put(root, key)
    code, count, _ = run(*APPLY)
    assert (code, count["candidates"], count["kept_other"], count["removed"]) == (0, "0", "1", "0")
    assert path.exists()


@pytest.mark.parametrize("path", [
    # NGINX normalises these before it chooses the API: other APIs answer them.
    "/gebco/../argo", "/gebco/%2e%2e/argo", "/gebco/%2E%2E/argo", "/gebco/..%2fargo", "/gebco/./../argo",
    "/gebco/swagger/../../argo", "/gebco/openapi.json/../../argo", "/gebco//../../argo", "/gebco/..",
    # These reach GEBCO, or nothing, but are not written like an endpoint.
    "/gebco/.", "/gebco//", "//gebco", "/%67ebco", "/argo/../gebco", "/gebco/swagger/", "/gebco/swagger/x",
    "/gebco/openapi.json.bak", "/gebco/other", "/gebco%2Fswagger", "/gebco;x", "/gebco#x", "/gebco ", "/gebco\\..\\argo",
])
@pytest.mark.parametrize("query", ["", "?lon=1", "?u=/gebco"])
def test_paths_that_are_not_written_like_an_endpoint_are_kept(root, run, path, query):
    """Codex, review of PR 8: `/gebco/../argo` was removed as if it were GEBCO."""
    kept = put(root, HOST37 + path + query)
    code, count, _ = run(*APPLY)
    assert (code, count["candidates"], count["kept_other"], count["removed"]) == (0, "0", "1", "0")
    assert kept.exists()


def test_paths_are_the_endpoints_of_the_api():
    """A new endpoint must be added to the tool, or its old answers stay."""
    import gebco_app

    routes = {route.path.encode() for route in gebco_app.app.routes}
    assert set(purge.PATHS) == {path for path in routes if path.startswith(b"/gebco")} | {b"/gebco/"}


def test_targets_are_isolated(root, run):
    a, b = put(root, HOST37 + "/gebco?x"), put(root, HOST34 + "/gebco?x")
    assert run("--apply", "--confirm-host", HOST34, target="vm34", hostname="odb34.example.org")[0] == 0
    assert a.exists() and not b.exists()


def test_cutoff_is_exact(root, run):
    at, before = put(root, HOST37 + "/gebco?at", age=0), put(root, HOST37 + "/gebco?before")
    later = put(root, HOST37 + "/gebco?later", age=-1)
    os.utime(before, ns=(CUTOFF * 10**9 - 1000,) * 2)  # a microsecond earlier
    count = run(*APPLY)[1]
    assert (count["removed"], count["kept_new"]) == ("1", "2")
    assert at.exists() and later.exists() and not before.exists()


def test_second_apply_removes_nothing_more(root, run):
    put(root, HOST37 + "/gebco?x"), put(root, HOST37 + "/argo")
    assert run(*APPLY)[1]["removed"] == "1"
    code, count, _ = run(*APPLY)
    assert (code, count["candidates"], count["removed"], count["kept_other"]) == (0, "0", "0", "1")


def test_responses_with_vary(root, run):
    """NGINX names a variant by another hash, which the header repeats."""
    variant = hashlib.md5(b"variant").digest()
    good = put(root, HOST37 + "/gebco?x", name=variant.hex(), variant=variant)
    wrong = put(root, HOST37 + "/gebco?x", name=hashlib.md5(b"no").hexdigest(), variant=variant)
    code, count, _ = run(*APPLY)
    assert (code, count["removed"], count["unrecognised"]) == (3, "1", "1")
    assert not good.exists() and wrong.exists()


# --- arguments ---------------------------------------------------------------

def test_apply_needs_the_right_confirmation_and_machine(root, capsys):
    path = put(root, HOST37 + "/gebco")
    base = ("--target", "vm37", "--before", BEFORE)
    for extra in (("--apply",), ("--apply", "--confirm-host", HOST34), ("--apply", "--confirm-host", "api"),
                  ("--apply", "--confirm-host", HOST37.upper()), ("--confirm-host", HOST34)):
        refused(capsys, *base, *extra, root=str(root))
    for name in ("odb34", "odb370", "localhost", "odb37x.odb37"):
        assert "not odb37" in refused(capsys, *base, *APPLY, hostname=name, root=str(root))
    assert path.exists()


@pytest.mark.parametrize("argv", [
    (), ("--target", "vm37"), ("--before", BEFORE), ("--target", "vm99", "--before", BEFORE),
    ("--target", HOST37, "--before", BEFORE), ("--target", ".*", "--before", BEFORE),
    ("--target", "vm37", "--before", BEFORE, "--all"), ("--target", "vm37", "--before", BEFORE, "--force"),
    ("--target", "vm37", "--before", BEFORE, "--root", "/"), ("--target", "vm37", "--before", BEFORE, "--app"),
])
def test_bad_options_are_refused(capsys, argv):
    refused(capsys, *argv)


@pytest.mark.parametrize("time", [
    "2030-01-31T14:00:00", "2030-01-31", "2030-01-31 14:00:00+08:00", "2030-13-31T14:00:00+08:00", "now", "",
    "1900000000", "2030-01-31T14:00:00+0800", "2030-02-01T00:00:01+00:00", "2030-02-01T08:00:01+08:00",
])
def test_bad_or_future_times_are_refused(capsys, time):
    assert "--before" in refused(capsys, "--target", "vm37", "--before", time)


def test_utc_and_offset_mean_the_same():
    assert purge.parse_cutoff("2030-01-31T06:00:00Z", NOW) == purge.parse_cutoff(BEFORE, NOW)


def test_production_root_is_fixed(monkeypatch):
    assert purge.CACHE_ROOT == "/tmp/nginx-api-cache"
    seen = []
    monkeypatch.setattr(purge, "scan", lambda root, *_: seen.append(root) or {n: 0 for n, _ in purge.COUNTERS})
    monkeypatch.setenv("CACHE_ROOT", "/elsewhere")
    assert purge.main(["--target", "vm37", "--before", BEFORE], now=NOW) == 0
    assert seen == ["/tmp/nginx-api-cache"]


# --- files that are not certain ----------------------------------------------

KEY = HOST37 + f"/gebco?{SECRET}"
GOOD = content(KEY)


@pytest.mark.parametrize("data", {
    "empty": b"",
    "text": b"hello",
    "no KEY": GOOD.replace(b"\nKEY: ", b"\nYEK: ", 1),
    "header cut off": GOOD[:200],
    "key cut off": GOOD[:350],
    "no line end": GOOD[:336 + 6 + len(KEY)],
    "KEY only in the response": content(HOST37 + "/argo").replace(b"\nKEY: ", b"\nXXX: ", 1) + b"\nKEY: " + KEY.encode() + b"\n",
    "bare KEY line": b"\nKEY: " + KEY.encode() + b"\n",
    "other version": content(KEY, version=3),
    "wrong CRC": content(KEY, crc=1),
    "start too small": content(KEY, header_start=0),
    "start too large": content(KEY, header_start=60000),
}.items(), ids=lambda item: item[0])
def test_uncertain_header_is_kept_and_reported(root, run, data):
    path = put(root, KEY, data=data[1])
    code, count, _ = run(*APPLY)
    assert (code, count["unrecognised"], count["removed"]) == (3, "1", "0")
    assert path.exists()


def test_misleading_key_in_the_response_is_ignored(root, run):
    body = b"\nKEY: " + KEY.encode() + b"\n"
    other = put(root, HOST37 + "/argo", body=body)
    code, count, _ = run(*APPLY)
    assert (code, count["kept_other"], other.exists()) == (0, "1", True)


def test_key_that_does_not_match_the_file_name(root, run):
    path = put(root, KEY, name=hashlib.md5(b"another").hexdigest())
    assert run(*APPLY)[0] == 3 and path.exists()


def test_key_longer_than_the_format_allows(root, run):
    path = put(root, HOST37 + "/gebco?" + "a" * 70000)
    assert run(*APPLY)[:2][0] == 3 and path.exists()


def test_response_is_never_read(root, run, monkeypatch):
    path, read, real = put(root, KEY, body=b"x" * 10**6), [], os.read
    monkeypatch.setattr(purge.os, "read", lambda fd, n: read.append(n) or real(fd, n))
    assert run()[1]["candidates"] == "1"
    assert sum(read) == 336 + 6 + len(KEY) + 1 and path.exists()


# --- file system -------------------------------------------------------------

def test_links_and_special_files_are_kept(root, run, tmp_path):
    outside = put(tmp_path / "outside", KEY)
    name = outside.name
    leaf = root / name[-1] / name[-3:-1]
    leaf.mkdir(parents=True)
    (leaf / name).symlink_to(outside)
    hard = put(root, HOST37 + "/gebco?hard")
    os.link(hard, tmp_path / "second")
    pipe = hashlib.md5(b"pipe").hexdigest()
    (root / pipe[-1] / pipe[-3:-1]).mkdir(parents=True, exist_ok=True)
    os.mkfifo(root / pipe[-1] / pipe[-3:-1] / pipe)  # must not block
    code, count, _ = run(*APPLY)
    assert (code, count["unrecognised"], count["removed"]) == (3, "3", "0")
    assert outside.exists() and hard.exists() and (leaf / name).is_symlink()


@pytest.mark.parametrize("level", ["first", "second", "root"])
def test_linked_directories_are_not_entered(root, run, tmp_path, level):
    outside = tmp_path / "outside"
    target = put(outside, KEY)
    one, two = target.name[-1], target.name[-3:-1]
    if level == "first":
        (root / one).symlink_to(outside / one)
    elif level == "second":
        (root / one).mkdir()
        (root / one / two).symlink_to(outside / one / two)
    else:
        (tmp_path / "link").symlink_to(outside)
        assert run(*APPLY, at=tmp_path / "link")[0] == 1
    if level != "root":
        code, count, _ = run(*APPLY)
        assert (code, count["unrecognised"], count["removed"]) == (3, "1", "0")
    assert target.exists()


def test_unexpected_names_and_places_are_kept(root, run):
    good = put(root, KEY)
    name = good.name
    kept = [root / name, root / name[-1] / name, good.with_name(name + ".bak"), good.with_name(name[:-1]),
            root / "zz" / name, good.parent / ("0" * 32)]
    for path in kept:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(GOOD)
        os.utime(path, (CUTOFF - 9, CUTOFF - 9))
    code, count, _ = run(*APPLY)
    assert (code, count["removed"], count["unrecognised"]) == (3, "1", "6")
    assert not good.exists() and all(path.exists() for path in kept)


def test_temporary_files_of_nginx_are_normal(root, run):
    path = put(root, HOST37 + "/argo")
    temporary = path.with_name(path.name + ".0000000123")
    temporary.write_bytes(GOOD)
    assert run(*APPLY)[0] == 0 and temporary.exists()


def intercept(monkeypatch, function, name, action):
    """Run `action` just before the n-th `function` call on the file `name`."""
    real, calls = getattr(os, function), []

    def wrapper(path, *args, **kwargs):
        if path == name:
            calls.append(1)
            action(len(calls))
        return real(path, *args, **kwargs)
    monkeypatch.setattr(purge.os, function, wrapper)


@pytest.mark.parametrize("change", ["replaced", "touched"])
def test_file_changed_before_removal_is_kept(root, run, monkeypatch, change):
    path = put(root, KEY)

    def action(call):
        if call == 2:  # the check right before the removal
            if change == "replaced":
                fresh = path.with_name("fresh")
                fresh.write_bytes(GOOD)
                os.utime(fresh, (CUTOFF - 100, CUTOFF - 100))
                os.replace(fresh, path)
            else:
                os.utime(path, (CUTOFF + 9, CUTOFF + 9))
    intercept(monkeypatch, "stat", path.name, action)
    code, count, _ = run(*APPLY)
    assert (code, count["changed"], count["removed"]) == (3, "1", "0")
    assert path.exists()


@pytest.mark.parametrize("function, call", [("stat", 1), ("open", 1), ("stat", 2), ("unlink", 1)])
def test_file_that_disappears_is_not_an_error(root, run, monkeypatch, function, call):
    path, other = put(root, KEY), put(root, HOST37 + "/gebco?other")
    intercept(monkeypatch, function, path.name, lambda n: path.unlink() if n == call else None)
    code, count, _ = run(*APPLY)
    assert (code, count["disappeared"], count["removed"], count["errors"]) == (0, "1", "1", "0")
    assert not other.exists()


@pytest.mark.parametrize("function", ["open", "unlink", "stat"])
def test_permission_failure_is_reported(root, run, monkeypatch, function):
    path, other = put(root, KEY), put(root, HOST37 + "/gebco?other")

    def deny(_):
        raise PermissionError(13, "Permission denied")
    intercept(monkeypatch, function, path.name, deny)
    code, count, text = run(*APPLY)
    assert (code, count["errors"], count["removed"]) == (1, "1", "1")
    assert "INCOMPLETE" in text and "complete." not in text and path.exists() and not other.exists()


def test_unreadable_directory_is_an_error(root, run, monkeypatch):
    path = put(root, KEY)
    real = os.listdir
    calls = []

    def listdir(fd):
        calls.append(fd)
        if len(calls) == 3:  # root, first level, second level
            raise PermissionError(13, "Permission denied")
        return real(fd)
    monkeypatch.setattr(purge.os, "listdir", listdir)
    code, count, _ = run(*APPLY)
    assert (code, count["errors"], count["removed"]) == (1, "1", "0") and path.exists()


def test_missing_root_or_file_as_root_fails(run, tmp_path):
    (tmp_path / "file").write_text("")
    for at in (tmp_path / "missing", tmp_path / "file"):
        code, count, text = run(at=at)
        assert code == 1 and count["removed"] is None and "FAILED" in text


def test_empty_cache_is_complete(run):
    assert run()[0] == 0


# --- as a program ------------------------------------------------------------

@pytest.mark.parametrize("from_stdin", [True, False])
def test_runs_alone_without_the_project(tmp_path, from_stdin):
    """Only refusals and the help: a real run would look at the real cache."""
    def program(*argv):
        source = SCRIPT.read_text() if from_stdin else None
        return subprocess.run([sys.executable, "-I", "-S", "-B", "-" if from_stdin else str(SCRIPT), *argv],
                              input=source, capture_output=True, text=True, cwd=tmp_path, timeout=30)
    shown = program("--help")
    assert shown.returncode == 0 and "--confirm-host" in shown.stdout
    late = program("--target", "vm37", "--before", "2999-01-01T00:00:00Z")
    assert late.returncode == 2 and "future" in late.stderr


def test_only_the_standard_library_is_used():
    text = SCRIPT.read_text()
    names = {line.split()[1] for line in text.splitlines() if line.startswith(("import ", "from "))}
    assert names <= set(sys.stdlib_module_names)
    compile(text, "x", "exec")
    assert "os.environ" not in text and "getenv" not in text and "subprocess" not in text and "__file__" not in text
