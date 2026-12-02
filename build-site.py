#!/usr/bin/env python3
"""Rebuild the exact approved static site; never synthesize or modify media."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zipfile import ZipFile


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def safe_path(base, name):
    require(isinstance(name, str) and name and "\\" not in name, "Unsafe path")
    parts = name.rstrip("/").split("/")
    require(not PurePosixPath(name).is_absolute() and all(p not in ("", ".", "..") for p in parts)
            and ":" not in parts[0], "Unsafe path")
    target = base.joinpath(*parts)
    require(target.resolve().is_relative_to(base.resolve()), "Path escapes output")
    return target


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(stream.read()).hexdigest()


def matches(path, row):
    return path.is_file() and path.stat().st_size == row["bytes"] and digest(path) == row["sha256"]


def unpack(archive, output):
    with ZipFile(archive) as package:
        require(len(package.namelist()) == len(set(package.namelist())), "Duplicate ZIP members")
        for entry in package.infolist():
            target = safe_path(output, entry.filename)
            mode = stat.S_IFMT(entry.external_attr >> 16)
            require(mode in (0, stat.S_IFREG, stat.S_IFDIR), "Nonregular ZIP member")
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with package.open(entry) as source, target.open("wb") as dest:
                    shutil.copyfileobj(source, dest)


def fetch(url, destination):
    parsed = urlsplit(url)
    require(parsed.scheme == "https" and parsed.hostname in
            {"github.com", "codeload.github.com", "www.archive.org", "archive.org"}, "Unexpected download source")
    for attempt in range(4):
        try:
            request = Request(url, headers={"User-Agent": "ChenRanReading-verified-build/1.0"})
            with urlopen(request, timeout=60) as response, destination.open("wb") as dest:
                require(urlsplit(response.url).scheme == "https", "Insecure redirect")
                shutil.copyfileobj(response, dest)
            return destination
        except Exception:
            destination.unlink(missing_ok=True)
            if attempt == 3:
                raise RuntimeError("Source download failed after three retries") from None
            time.sleep(2 ** attempt)


def restore(job, output, temporary):
    url, rows = job
    archive = fetch(url, temporary / hashlib.sha256(url.encode()).hexdigest())
    package = ZipFile(archive) if rows[0].get("archiveUrl") else None
    try:
        for row in rows:
            target = safe_path(output, row["path"])
            if package:
                member = safe_path(Path("/archive"), row["archiveMember"])
                with package.open(member.relative_to("/archive").as_posix()) as stream:
                    data = stream.read()
            else:
                data = archive.read_bytes()
            require(len(data) == row["bytes"] and hashlib.sha256(data).hexdigest() == row["sha256"], "Source content checksum mismatch")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    finally:
        if package:
            package.close()
    return len(rows)


def main():
    root = Path.cwd()
    output = Path(os.environ.get("SITE_OUTPUT", "_site")).resolve()
    require(output != root and not root.is_relative_to(output), "Unsafe output directory")
    require(not output.exists() or (output.is_dir() and not any(output.iterdir())), "Output must be empty")
    for name in ("site-part-01.zip", "site-part-02.zip", "site-part-07.zip", "personal-brand.zip", "missing-media-sources.json"):
        require((root / name).is_file(), "Required build input is missing")
    with ZipFile(root / "personal-brand.zip") as brand:
        manifest = brand.read("deployment-files.json")
    expected = json.loads(manifest)
    require(len(expected) == 1203 and "deployment-files.json" not in expected, "Unexpected deployment manifest")
    expected["deployment-files.json"] = hashlib.sha256(manifest).hexdigest()
    for name in expected:
        safe_path(output, name)
    mapping = json.loads((root / "missing-media-sources.json").read_text())
    require(not mapping["excludedChangedOrMissing"] and len(mapping["files"]) == 805, "Incomplete source mapping")
    output.mkdir(parents=True, exist_ok=True)
    packages = [root / f"site-part-{i:02}.zip" for i in range(1, 8)] + [root / "library-metadata.zip", root / "personal-brand.zip"]
    for package in packages:
        if package.is_file():
            unpack(package, output)
    jobs = defaultdict(list)
    for row in mapping["files"] + mapping["requiresLocalPackaging"]:
        require(expected.get(row["path"]) == row["sha256"], "Source differs from approved deployment")
        if not matches(safe_path(output, row["path"]), row):
            require(row.get("sourceUrl"), "Required local metadata is missing or changed")
            jobs[row.get("archiveUrl", row["sourceUrl"])].append(row)
    print(f"Packages extracted; recovery files: {sum(map(len, jobs.values()))}; downloads: {len(jobs)}", flush=True)
    with tempfile.TemporaryDirectory(prefix="reading-build-") as folder, ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(restore, job, output, Path(folder)) for job in jobs.items()]
        for future in as_completed(futures):
            print(f"Verified recovery batch: {future.result()} files", flush=True)
    actual = {p.relative_to(output).as_posix(): p for p in output.rglob("*") if p.is_file()}
    require(set(actual) == set(expected), "Deployment file set mismatch")
    require(all(digest(actual[name]) == checksum for name, checksum in expected.items()), "Deployment checksum mismatch")
    require(sum(name.endswith(".mp3") for name in actual) == 701, "Unexpected audio count")
    app = json.loads((output / "manifest.webmanifest").read_text())
    require(app["short_name"] == "宸冉阅读" and app["name"] == "曹亦宸和曹静冉专属阅读馆", "Incorrect app branding")
    print(f"Verified: {len(actual)} files, 701 MP3, approved branding", flush=True)


if __name__ == "__main__":
    main()
