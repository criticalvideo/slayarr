"""Built catalogs kept on disk, so a restart serves them in a second instead of building them
again from the raw lists (45 s on a big provider).

A file per kind (DATA_DIR/warm/<kind>.bin): one line of JSON saying what it was built from (key),
when, and the sizes and sha1 of what follows, then the parts as they were made. No pickle: a file
that doesn't read back exactly (missing, cut short, another key or format) is no file, and the
caller builds from the raw lists as before. Written whole, then moved into place, so a reader
(the running indexer, or one starting) only ever sees a whole file, old or new."""

import hashlib
import json
import os
import tempfile

FORMAT = 1


def save(path, key, built, parts, extra=None):
    """parts: bytes, kept in order. extra: small JSON-able details for the header."""
    body = b"".join(parts)
    head = {"f": FORMAT, "key": key, "built": built, "sizes": [len(p) for p in parts],
            "sha1": hashlib.sha1(body).hexdigest(), **(extra or {})}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Its own temp file (0600), so two writers never mix, even in two containers with the same pid.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(head, separators=(",", ":")).encode() + b"\n" + body)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def load(path, key):
    """(header, [parts]) if the file is whole and was built from key (any key: None), else None."""
    try:
        with open(path, "rb") as f:
            head = json.loads(f.readline())
            body = f.read()
    except (OSError, ValueError):
        return None
    if not isinstance(head, dict) or head.get("f") != FORMAT or (key is not None and head.get("key") != key):
        return None
    sizes = head.get("sizes")
    if not (isinstance(sizes, list) and all(isinstance(n, int) and n >= 0 for n in sizes)) or sum(sizes) != len(body):
        return None
    if hashlib.sha1(body).hexdigest() != head.get("sha1"):
        return None
    parts, at = [], 0
    for n in sizes:
        parts.append(body[at:at + n])
        at += n
    return head, parts
