#!/usr/bin/env python3
"""Cloudflare R2 from the command line: share renders by link, keep projects between sessions.

A cloud session's container is thrown away when the session ends, and projects/ is not in git,
so a finished video and the project that made it only last if they leave the container. This tool
puts them in the R2 bucket the cloud GPU tools already use (R2_ACCOUNT_ID, R2_ACCESS_KEY_ID,
R2_SECRET_ACCESS_KEY, R2_BUCKET_NAME) and hands back presigned links.

The bucket stays private. A presigned link lets anyone who has it download that one object until it
expires (at most 7 days, the S3 signature limit); `url` signs a fresh one for an object already there.

Usage:
    uv run tools/r2.py share projects/my-video/out/video.mp4            # upload, print a 7 day link
    uv run tools/r2.py share out.mp4 --expires 2h --download            # link that saves instead of plays
    uv run tools/r2.py url renders/sciatica-explainer/video.mp4 --expires 3d   # re-sign an existing object
    uv run tools/r2.py ls renders/                                      # what is in the bucket
    uv run tools/r2.py rm renders/old.mp4
    uv run tools/r2.py push-project sciatica-explainer                  # back up projects/<name> (no node_modules)
    uv run tools/r2.py pull-project sciatica-explainer                  # restore it in a new session
    uv run tools/r2.py push-dir brands/my-brand                         # keep a private folder in R2, not in git
    uv run tools/r2.py pull-dir brands/my-brand                         # bring it back (changed files only)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from config import find_workspace_root  # noqa: E402
from file_transfer import get_r2_client  # noqa: E402

MAX_EXPIRES = 7 * 24 * 3600
# Rebuilt by `npm ci`, `uv sync` or a render, so a backup leaves them out.
SKIP_DIRS = {"node_modules", ".remotion", "__pycache__", ".venv", ".qc-backup"}
SKIP_IN_OUT = (".png", ".jpg")  # render stills; finished videos are kept


def parse_expires(text: str) -> int:
    """'90m', '2h', '3d', '604800' -> seconds, capped at the 7 day presign limit."""
    m = re.fullmatch(r"(\d+)\s*([smhd]?)", text.strip().lower())
    if not m:
        raise argparse.ArgumentTypeError(f"bad duration {text!r}: use e.g. 90m, 2h, 3d")
    n, unit = int(m.group(1)), m.group(2) or "s"
    seconds = n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    if not 1 <= seconds <= MAX_EXPIRES:
        raise argparse.ArgumentTypeError("a presigned link lasts between 1 second and 7 days")
    return seconds


def client_or_exit():
    client, cfg = get_r2_client()
    if not client:
        sys.exit("R2 is not configured: set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY and "
                 "R2_BUCKET_NAME (cloud: the environment's variables; local: .env). See docs/cloud.md.")
    return client, cfg["bucket_name"]


def presign(client, bucket: str, key: str, expires: int, download_name: str | None = None) -> str:
    params = {"Bucket": bucket, "Key": key}
    if download_name:
        params["ResponseContentDisposition"] = f'attachment; filename="{download_name}"'
    return client.generate_presigned_url("get_object", Params=params, ExpiresIn=expires)


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def upload(client, bucket: str, path: Path, key: str) -> None:
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    client.upload_file(str(path), bucket, key, ExtraArgs={"ContentType": ctype})


def cmd_share(a) -> dict:
    client, bucket = client_or_exit()
    path = Path(a.file)
    if not path.is_file():
        sys.exit(f"no such file: {path}")
    key = a.key or f"{a.prefix.strip('/')}/{path.name}"
    upload(client, bucket, path, key)
    head = client.head_object(Bucket=bucket, Key=key)
    if head["ContentLength"] != path.stat().st_size:
        sys.exit(f"upload size mismatch for {key}: {head['ContentLength']} != {path.stat().st_size}")
    url = presign(client, bucket, key, a.expires, path.name if a.download else None)
    return {"key": key, "bytes": path.stat().st_size, "expires_seconds": a.expires, "url": url}


def cmd_url(a) -> dict:
    client, bucket = client_or_exit()
    client.head_object(Bucket=bucket, Key=a.key)  # fails clearly if the key is wrong
    name = Path(a.key).name if a.download else None
    return {"key": a.key, "expires_seconds": a.expires, "url": presign(client, bucket, a.key, a.expires, name)}


def cmd_ls(a) -> dict:
    client, bucket = client_or_exit()
    objs = []
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=a.prefix or ""):
        objs += [{"key": o["Key"], "bytes": o["Size"], "modified": o["LastModified"].isoformat()}
                 for o in page.get("Contents", [])]
    return {"bucket": bucket, "objects": objs}


def cmd_rm(a) -> dict:
    client, bucket = client_or_exit()
    client.delete_object(Bucket=bucket, Key=a.key)
    return {"deleted": a.key}


def _keep(member: Path, root: Path) -> bool:
    rel = member.relative_to(root)
    if any(part in SKIP_DIRS for part in rel.parts):
        return False
    return not (rel.parts and rel.parts[0] == "out" and member.suffix.lower() in SKIP_IN_OUT)


def cmd_push(a) -> dict:
    client, bucket = client_or_exit()
    root = find_workspace_root() / "projects" / a.name
    if not root.is_dir():
        sys.exit(f"no project at {root}")
    files = [p for p in sorted(root.rglob("*")) if p.is_file() and _keep(p, root)]
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / f"{a.name}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for p in files:
                tar.add(p, arcname=str(Path(a.name) / p.relative_to(root)))
        key = f"projects/{a.name}.tar.gz"
        upload(client, bucket, archive, key)
        size = archive.stat().st_size
    return {"key": key, "files": len(files), "bytes": size}


def cmd_pull(a) -> dict:
    client, bucket = client_or_exit()
    projects = find_workspace_root() / "projects"
    dest = projects / a.name
    if dest.exists() and any(dest.iterdir()) and not a.force:
        sys.exit(f"{dest} already exists; pass --force to overwrite files in it")
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "p.tar.gz"
        client.download_file(bucket, f"projects/{a.name}.tar.gz", str(archive))
        with tarfile.open(archive) as tar:
            members = tar.getmembers()
            for m in members:  # an archive we wrote holds <name>/... and nothing that climbs out
                target = (projects / m.name).resolve()
                if not str(target).startswith(str(dest.resolve())) or m.issym() or m.islnk():
                    sys.exit(f"refusing unsafe archive entry: {m.name}")
            try:
                tar.extractall(projects, members=members, filter="data")
            except TypeError:  # Python without extraction filters; entries were checked above
                tar.extractall(projects, members=members)
    return {"restored": str(dest.relative_to(find_workspace_root())), "files": len(members),
            "next": f"cd projects/{a.name} && npm ci"}


# --- folders kept as loose objects: a private brand, a kit, voice references -------------------------

JUNK_NAMES = {".DS_Store", "Thumbs.db"}
# Folders are many small files, and each request through a cloud session's proxy costs a round trip,
# so they move in parallel. boto3 clients are thread-safe.
WORKERS = 8
SMALL = 16 * 1024 * 1024  # up to this size one PUT or GET; above it the multipart transfer manager


def _get(client, bucket: str, key: str, size: int, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".r2part")
    if size > SMALL:
        client.download_file(bucket, key, str(tmp))
    else:
        with open(tmp, "wb") as f:
            shutil.copyfileobj(client.get_object(Bucket=bucket, Key=key)["Body"], f)
    got = tmp.stat().st_size
    if got != size:
        tmp.unlink()
        raise RuntimeError(f"{key}: got {got} bytes, expected {size}")
    tmp.replace(target)


def _put(client, bucket: str, path: Path, key: str, digest: str) -> None:
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if path.stat().st_size > SMALL:
        client.upload_file(str(path), bucket, key, ExtraArgs={"ContentType": ctype, "Metadata": {"md5": digest}})
    else:
        with open(path, "rb") as f:
            client.put_object(Bucket=bucket, Key=key, Body=f, ContentType=ctype, Metadata={"md5": digest})


def _run_all(jobs: list) -> None:
    """Run (fn, args) pairs on WORKERS threads; raise the first error after the rest finish."""
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = [pool.submit(fn, *args) for fn, args in jobs]
    errors = [f.exception() for f in futures if f.exception()]
    if errors:
        raise errors[0]


def _md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _remote_md5(client, bucket: str, obj: dict) -> str | None:
    """MD5 of an object: its ETag for a single-part upload, else the md5 this tool stores as metadata."""
    etag = obj.get("ETag", "").strip('"')
    if etag and "-" not in etag:
        return etag
    head = client.head_object(Bucket=bucket, Key=obj["Key"])
    return head.get("Metadata", {}).get("md5")


def _workspace_path(text: str) -> tuple[Path, str]:
    """A folder inside the toolkit, as (absolute path, posix path relative to the toolkit root)."""
    root = find_workspace_root().resolve()
    path = Path(text)
    path = (path if path.is_absolute() else root / path).resolve()
    if path != root and root not in path.parents:
        sys.exit(f"{text} is outside the toolkit ({root}); pass a folder inside it")
    if path == root:
        sys.exit("refusing to sync the whole toolkit; name a folder such as brands/NAME or kits/NAME")
    return path, path.relative_to(root).as_posix()


def _dir_files(folder: Path) -> list[Path]:
    return [p for p in sorted(folder.rglob("*"))
            if p.is_file() and p.name not in JUNK_NAMES
            and not any(part in SKIP_DIRS for part in p.relative_to(folder).parts)]


def _git_exclude(path: Path) -> str | None:
    """Keep a pulled folder out of git when nothing ignores it yet (the brands/ folder is tracked).

    Writes to .git/info/exclude, which stays on this machine and is never committed, so a private brand
    pulled into a public fork cannot be added by accident. Returns the line added, or None.
    """
    root = find_workspace_root().resolve()
    exclude = root / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        return None
    rel = path.relative_to(root).as_posix()
    ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", rel],
                             capture_output=True).returncode == 0
    if ignored:
        return None
    line = f"/{rel}/"
    existing = exclude.read_text().splitlines() if exclude.exists() else []
    if line not in existing:
        with open(exclude, "a") as f:
            f.write(("" if not existing or existing[-1] == "" else "\n") + line + "\n")
    return line


def cmd_push_dir(a) -> dict:
    client, bucket = client_or_exit()
    folder, rel = _workspace_path(a.folder)
    if not folder.is_dir():
        sys.exit(f"no folder at {folder}")
    prefix = (a.prefix or rel).strip("/")
    remote = {}
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "/"):
        for o in page.get("Contents", []):
            remote[o["Key"]] = o
    sent, same, total, jobs = [], 0, 0, []
    for p in _dir_files(folder):
        key = f"{prefix}/{p.relative_to(folder).as_posix()}"
        digest = _md5(p)
        o = remote.get(key)
        if o and o["Size"] == p.stat().st_size and _remote_md5(client, bucket, o) == digest:
            same += 1
            continue
        jobs.append((_put, (client, bucket, p, key, digest)))
        sent.append(key)
        total += p.stat().st_size
    if not a.dry_run:
        _run_all(jobs)
    return {"prefix": prefix, "uploaded": len(sent), "unchanged": same, "bytes": total,
            "dry_run": a.dry_run, "keys": sent}


def cmd_pull_dir(a) -> dict:
    client, bucket = client_or_exit()
    prefix = a.prefix.strip("/")
    if not prefix:
        sys.exit("name a prefix such as brands/NAME; pulling the whole bucket is refused")
    dest, _ = _workspace_path(a.dest or prefix)
    got, same, total, jobs = [], 0, 0, []
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "/"):
        for o in page.get("Contents", []):
            rel = o["Key"][len(prefix) + 1:]
            if not rel or rel.endswith("/"):
                continue  # a folder marker
            parts = Path(rel).parts
            if Path(rel).is_absolute() or ".." in parts or any(p in SKIP_DIRS for p in parts):
                print(f"skipping unsafe or rebuilt key: {o['Key']}", file=sys.stderr)
                continue
            target = (dest / rel).resolve()
            if dest.resolve() not in target.parents:
                print(f"skipping key that leaves {dest}: {o['Key']}", file=sys.stderr)
                continue
            if target.is_file() and target.stat().st_size == o["Size"] \
                    and _remote_md5(client, bucket, o) == _md5(target):
                same += 1
                continue
            jobs.append((_get, (client, bucket, o["Key"], o["Size"], target)))
            got.append(o["Key"])
            total += o["Size"]
    if not a.dry_run:
        _run_all(jobs)
    if not got and not same:
        sys.exit(f"nothing in the bucket under {prefix}/")
    excluded = None if (a.dry_run or a.no_exclude) else _git_exclude(dest)
    result = {"dest": str(dest.relative_to(find_workspace_root().resolve())), "downloaded": len(got),
              "unchanged": same, "bytes": total, "dry_run": a.dry_run}
    if excluded:
        result["git_exclude"] = f"added {excluded} to .git/info/exclude (local only, never committed)"
    return result


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("share", help="upload a file and print a presigned download link")
    s.add_argument("file")
    s.add_argument("--prefix", default="renders", help="key prefix (default: renders)")
    s.add_argument("--key", help="exact object key (overrides --prefix)")
    s.add_argument("--expires", type=parse_expires, default="7d", help="link lifetime, e.g. 2h, 3d (max 7d)")
    s.add_argument("--download", action="store_true", help="link saves the file instead of playing it")
    s.set_defaults(fn=cmd_share)

    s = sub.add_parser("url", help="sign a fresh link for an object already in the bucket")
    s.add_argument("key")
    s.add_argument("--expires", type=parse_expires, default="7d")
    s.add_argument("--download", action="store_true")
    s.set_defaults(fn=cmd_url)

    s = sub.add_parser("ls", help="list objects")
    s.add_argument("prefix", nargs="?")
    s.set_defaults(fn=cmd_ls)

    s = sub.add_parser("rm", help="delete one object")
    s.add_argument("key")
    s.set_defaults(fn=cmd_rm)

    s = sub.add_parser("push-project", help="back up projects/<name> to projects/<name>.tar.gz")
    s.add_argument("name")
    s.set_defaults(fn=cmd_push)

    s = sub.add_parser("pull-project", help="restore projects/<name> from the bucket")
    s.add_argument("name")
    s.add_argument("--force", action="store_true", help="overwrite files in an existing project folder")
    s.set_defaults(fn=cmd_pull)

    s = sub.add_parser("push-dir", help="upload a folder as loose objects under the same path (unchanged files skipped)")
    s.add_argument("folder", help="a folder inside the toolkit, e.g. brands/NAME or kits/NAME")
    s.add_argument("--prefix", help="key prefix (default: the folder's path, e.g. brands/NAME)")
    s.add_argument("--dry-run", action="store_true", help="list what would be uploaded")
    s.set_defaults(fn=cmd_push_dir)

    s = sub.add_parser("pull-dir", help="download every object under a prefix into the same path (unchanged files skipped)")
    s.add_argument("prefix", help="e.g. brands/NAME or kits/NAME")
    s.add_argument("--dest", help="folder inside the toolkit to write to (default: the prefix's path)")
    s.add_argument("--dry-run", action="store_true", help="list what would be downloaded")
    s.add_argument("--no-exclude", action="store_true",
                   help="do not add the folder to .git/info/exclude (it is added when git would otherwise track it)")
    s.set_defaults(fn=cmd_pull_dir)

    a = p.parse_args()
    if isinstance(getattr(a, "expires", None), str):
        a.expires = parse_expires(a.expires)
    from botocore.exceptions import ClientError

    try:
        result = a.fn(a)
    except ClientError as e:
        err = e.response.get("Error", {})
        sys.exit(f"R2 {e.operation_name} failed: {err.get('Code')} {err.get('Message', '')}".rstrip())
    if a.json:
        print(json.dumps(result, indent=2))
    elif "objects" in result:
        for o in result["objects"]:
            print(f"{human(o['bytes']):>10}  {o['modified'][:19]}  {o['key']}")
        print(f"{len(result['objects'])} object(s) in {result['bucket']}")
    else:
        for k, v in result.items():
            print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
