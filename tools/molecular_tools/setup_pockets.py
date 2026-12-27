"""Install P2Rank and the Java runtime it needs under data/p2rank."""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from .common import DATA, client, download

P2RANK_URL = "https://github.com/rdk/p2rank/releases/download/2.5.1/p2rank_2.5.1.tar.gz"
P2RANK_SHA256 = "d243f2d9036ac053fefb9407b5fe1c85f4fe077c519fd975ac585e995feab274"
# Eclipse Temurin 17.0.21.1+2 runtime. P2Rank is a Java archive, so only the runtime is per platform.
JRE = "https://api.adoptium.net/v3/binary/version/jdk-17.0.21.1%2B2/linux/{arch}/jre/hotspot/normal/eclipse"
JRE_SHA256 = {
    "aarch64": "ed968eb2cde06ba38c3d957956cab7faced9181aaeebed4904f89e2e6efa8d11",
    "x64": "5a092a0bc21de4c3d855480edd7945be9cfe157b38cdb84dac280511893bb009",
}
ARCH = {"aarch64": "aarch64", "arm64": "aarch64", "x86_64": "x64", "amd64": "x64"}


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def unpack(archive, target):
    """Extract one pinned archive. The "tar" filter refuses paths outside the staging folder.

    The Java runtime links its license files to each other, so the stricter "data" filter
    cannot be used. The archive's SHA-256 has already been checked.
    """
    with tarfile.open(archive, "r:gz") as tar:
        top = Path(tar.getnames()[0]).parts[0]
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            tar.extractall(tmp, filter="tar")
            if target.exists():
                shutil.rmtree(target)
            (Path(tmp) / top).replace(target)


def prepare(folder=DATA, refresh=False):
    arch = ARCH.get(platform.machine().lower())
    if arch is None:
        raise SystemExit(f"No pinned Java runtime for {platform.machine()}")
    root = folder / "p2rank"
    root.mkdir(parents=True, exist_ok=True)
    with client() as session:
        for name, url, sha, target in (
            ("p2rank.tar.gz", P2RANK_URL, P2RANK_SHA256, root / "p2rank"),
            ("jre.tar.gz", JRE.format(arch=arch), JRE_SHA256[arch], root / "jre"),
        ):
            archive = root / name

            def verify(path, expected=sha, label=name):
                if checksum(path) != expected:
                    raise ValueError(f"{label} does not match the pinned release")

            if refresh or not archive.exists():
                print("Downloading", name, flush=True)
                download(session, url, archive, verify)
            else:
                verify(archive)
            if refresh or not target.exists():
                unpack(archive, target)
    java = root / "jre" / "bin" / "java"
    version = subprocess.run(
        [str(java), "-version"], capture_output=True, text=True, check=False
    ).stderr
    manifest = {
        "p2rank": {"url": P2RANK_URL, "sha256": P2RANK_SHA256, "license": "MIT"},
        "jre": {
            "url": JRE.format(arch=arch),
            "sha256": JRE_SHA256[arch],
            "arch": arch,
            "version": version.splitlines()[0],
        },
    }
    (folder / "pockets_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--refresh", action="store_true", help="Download and unpack again"
    )
    prepare(refresh=parser.parse_args().refresh)
