#!/usr/bin/env python3
"""Remove old GEBCO responses from the shared NGINX proxy cache of a VM.

The cache directory also holds the responses of other APIs, so it must never
be emptied as a whole. This removes only files that are

* a response of the GEBCO host of the target for one of the paths in ``PATHS``,
  with any query, as recorded in the cache key NGINX wrote in the file, and
* last written before ``--before``, the time the new version was confirmed to
  serve on that VM.

It is a dry run unless ``--apply`` and ``--confirm-host`` are given. Anything
that cannot be identified with certainty is kept and reported. NGINX is neither
reloaded nor reconfigured; it treats a removed file as a cache miss.

Run it as the owner of the cache (see AGENTS.md). It needs only the standard
library and works from standard input, because that user may not be able to
read the checkout:

    sudo -u nginx /usr/bin/python3 -I -B - --target vm37 \\
        --before '<ISO 8601 time with offset>' < scripts/purge_gebco_cache.py

Exit status: 0 the scan was complete; 1 a file system error, the result is
incomplete; 2 wrong arguments; 3 finished, but something was kept because it
was not recognised or had changed.
"""
import argparse
import datetime
import hashlib
import os
import re
import socket
import stat
import struct
import sys
import zlib

CACHE_ROOT = "/tmp/nginx-api-cache"
TARGETS = {  # name: (GEBCO host, host name of the VM)
    "vm37": ("api.odb.ntu.edu.tw", "odb37"),
    "vm34": ("ecodata.odb.ntu.edu.tw", "odb34"),
}

# The endpoints of the API, written exactly like this. Do not turn this into a
# prefix or a pattern: the key holds the address as the client sent it, but
# NGINX chooses the API after normalising it, so `/gebco/../argo` is a response
# of another API. A new endpoint must be added here.
PATHS = (b"/gebco", b"/gebco/", b"/gebco/swagger", b"/gebco/openapi.json")

# ngx_http_file_cache_header_t, version 5 (NGINX 1.11.10 and later), 64-bit
# little endian: the version, then crc32 and header_start, then the variant.
# After it come "\nKEY: ", the key and "\n", which ends at header_start.
HEADER_SIZE = 336
VERSION = 5
MARKER = b"\nKEY: "
KEY_START = HEADER_SIZE + len(MARKER)

LEVEL_1 = re.compile(r"[0-9a-f]\Z")  # proxy_cache_path ... levels=1:2
LEVEL_2 = re.compile(r"[0-9a-f]{2}\Z")
CACHE_FILE = re.compile(r"[0-9a-f]{32}\Z")
TEMPORARY = re.compile(r"[0-9a-f]{32}\.[0-9]{10}\Z")  # being written by NGINX

COUNTERS = (
    ("candidates", "Candidate old GEBCO files"),
    ("candidate_bytes", "Candidate size"),
    ("kept_new", "Kept new GEBCO files"),
    ("kept_other", "Kept files of other addresses"),
    ("removed", "Removed"),
    ("disappeared", "Disappeared during the scan"),
    ("changed", "Skipped changed files"),
    ("unrecognised", "Unreadable or unrecognised"),
    ("errors", "Errors"),
)


def parse_cutoff(text, now):
    """An ISO 8601 time with an offset, not in the future, in whole seconds."""
    match = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(Z|[+-]\d\d:\d\d)\Z", text)
    if not match:
        raise ValueError("must look like 2030-01-31T14:00:00+08:00, with the offset")
    offset = "+0000" if match.group(2) == "Z" else match.group(2).replace(":", "")
    cutoff = datetime.datetime.strptime(match.group(1) + offset, "%Y-%m-%dT%H:%M:%S%z")
    if cutoff > now:
        raise ValueError("is in the future")
    return cutoff


def is_gebco(key, host):
    """Whether `$http_host$request_uri` is certainly the GEBCO API on this host.

    The query, after the first "?", takes no part in choosing the API."""
    address = key.partition(b"?")[0]
    name, slash, rest = address.partition(b"/")
    return name.lower() in (host.encode(), host.encode() + b":443") and slash + rest in PATHS


def read_key(fd, name):
    """The cache key of an open file, or None if it is not certain.

    Reads the header and the key, at most 64 KiB, never the response. The key
    must agree with its CRC in the header and with the file name, which is its
    MD5 (or the variant hash in the header, for responses with ``Vary``)."""
    head = read_exactly(fd, HEADER_SIZE)
    if head is None or struct.unpack_from("<Q", head, 0)[0] != VERSION:
        return None
    crc, header_start = struct.unpack_from("<I2xH", head, 48)
    if header_start <= KEY_START:
        return None
    rest = read_exactly(fd, header_start - HEADER_SIZE)
    if rest is None or not rest.startswith(MARKER) or not rest.endswith(b"\n"):
        return None
    key = rest[len(MARKER):-1]
    if zlib.crc32(key) & 0xFFFFFFFF != crc:
        return None
    if name not in (hashlib.md5(key).hexdigest(), head[316:332].hex()):
        return None
    return key


def read_exactly(fd, size):
    data = b""
    while len(data) < size:
        part = os.read(fd, size - len(data))
        if not part:
            return None
        data += part
    return data


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def open_directory(name, parent=None):
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)


def handle_file(directory, name, host, cutoff_ns, apply, count):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        count["unrecognised"] += 1
        return
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        if identity(os.fstat(fd)) != identity(info):
            count["changed"] += 1
            return
        key = read_key(fd, name)
    finally:
        os.close(fd)

    if key is None:
        count["unrecognised"] += 1
    elif not is_gebco(key, host):
        count["kept_other"] += 1
    elif info.st_mtime_ns >= cutoff_ns:
        count["kept_new"] += 1
    else:
        count["candidates"] += 1
        count["candidate_bytes"] += info.st_size
        if apply:
            # NGINX may replace the file at any time. What remains is the
            # moment between these two calls: then a new response is removed,
            # and NGINX fetches it again.
            if identity(os.stat(name, dir_fd=directory, follow_symlinks=False)) != identity(info):
                count["changed"] += 1
                return
            os.unlink(name, dir_fd=directory)
            count["removed"] += 1


def scan(root, host, cutoff_ns, apply, report=None):
    """Go through root/<1 hex>/<2 hex>/<32 hex> without following links."""
    count = {name: 0 for name, _ in COUNTERS}

    def guarded(action, *where):
        try:
            action()
        except FileNotFoundError:
            count["disappeared"] += 1  # NGINX removes expired files itself
        except OSError as exc:
            count["errors"] += 1
            if report:
                report("%s: %s" % ("/".join(where) or "cache root", exc.strerror))

    def enter(name, parent, level, *where):
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            count["unrecognised"] += 1
            return
        fd = open_directory(name, parent)
        try:
            level(fd, *where)
        finally:
            os.close(fd)

    def top(fd):
        for name in sorted(os.listdir(fd)):
            if LEVEL_1.match(name):
                guarded(lambda: enter(name, fd, middle, name), name)
            else:
                count["unrecognised"] += 1

    def middle(fd, one):
        for name in sorted(os.listdir(fd)):
            if LEVEL_2.match(name):
                guarded(lambda: enter(name, fd, bottom, one, name), one, name)
            else:
                count["unrecognised"] += 1

    def bottom(fd, one, two):
        for name in sorted(os.listdir(fd)):
            if CACHE_FILE.match(name) and name.endswith(two + one):
                guarded(lambda: handle_file(fd, name, host, cutoff_ns, apply, count), one, two, name)
            elif not TEMPORARY.match(name):
                count["unrecognised"] += 1

    # Not guarded: without the root nothing was scanned.
    root_fd = open_directory(root)
    try:
        top(root_fd)
    finally:
        os.close(root_fd)
    return count


def main(argv=None, root=CACHE_ROOT, hostname=None, now=None):
    """`root`, `hostname` and `now` are for the tests; there is no option or
    environment variable for them."""
    parser = argparse.ArgumentParser(
        prog="purge_gebco_cache.py", allow_abbrev=False,
        description="Remove old GEBCO responses from the shared NGINX cache. A dry run unless --apply is given.")
    parser.add_argument("--target", required=True, choices=sorted(TARGETS), help="the VM this runs on")
    parser.add_argument("--before", required=True, metavar="TIME",
                        help="remove only files last written before this ISO 8601 time with an offset: "
                             "when the new version was confirmed to serve on this VM")
    parser.add_argument("--apply", action="store_true", help="really remove the files; needs --confirm-host")
    parser.add_argument("--confirm-host", metavar="HOST", help="the public GEBCO host of the target, in full")
    args = parser.parse_args(argv)

    host, vm = TARGETS[args.target]
    try:
        cutoff = parse_cutoff(args.before, now or datetime.datetime.now(datetime.timezone.utc))
    except ValueError as exc:
        parser.error("--before: %s" % exc)
    if args.confirm_host is not None and args.confirm_host != host:
        parser.error("--confirm-host is not the host of %s" % args.target)
    if args.apply:
        if args.confirm_host is None:
            parser.error("--apply needs --confirm-host %s" % host)
        if (hostname or socket.gethostname()).split(".")[0].lower() != vm:
            parser.error("--apply: this machine is not %s" % vm)

    print("Target: %s" % args.target)
    print("Host: %s" % host)
    print("Mode: %s" % ("APPLY" if args.apply else "DRY-RUN, nothing is removed"))
    print("Cutoff: %s\n" % cutoff.isoformat())

    try:
        count = scan(root, host, int(cutoff.timestamp()) * 10**9, args.apply,
                     lambda text: print("error: " + text, file=sys.stderr))
    except OSError as exc:
        print("FAILED: cannot read the cache root: %s. Nothing was scanned." % exc.strerror, file=sys.stderr)
        return 1

    for name, label in COUNTERS:
        value = "%.2f MiB" % (count[name] / 2**20) if name == "candidate_bytes" else count[name]
        print("%s: %s" % (label, value))
    if count["errors"]:
        print("\nINCOMPLETE: old GEBCO files may remain.")
        return 1
    if count["unrecognised"] or count["changed"]:
        print("\nFinished, but the files that were skipped or not recognised were kept. Run it again or check them.")
        return 3
    print("\nThe scan was complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
