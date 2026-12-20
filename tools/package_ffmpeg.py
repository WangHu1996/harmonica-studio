"""Download verified FFmpeg builds and make the platform ZIPs used by Harmonica."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import HTTPException
from pathlib import Path
import sys
import tarfile
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from core.ffmpeg import BUNDLES, VERSION


GYAN = f"https://github.com/GyanD/codexffmpeg/releases/download/{VERSION}"
MARTIN = "https://ffmpeg.martin-riedl.de"
BTBN_RELEASE = "autobuild-2026-12-06-12-40"
BTBN = f"https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/{BTBN_RELEASE}"
RELEASE_SOURCE = f"https://ffmpeg.org/releases/ffmpeg-{VERSION}.tar.xz"
LINUX_SOURCE = "https://github.com/FFmpeg/FFmpeg/archive/79619c55e3882426a7e511c5e41186c4ba3b2e12.tar.gz"
BUILD_SOURCES = {
    "windows-x64": (
        f"{GYAN}/ffmpeg-{VERSION}-essentials_build.zip",
        "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd",
        "https://github.com/GyanD/codexffmpeg/releases/tag/9.1", RELEASE_SOURCE,
    ),
    "macos-x64": (
        f"{MARTIN}/download/macos/amd64/1795212433_9.1/ffmpeg.zip",
        "35b3d82cccc2c1d644d49d15f5e57eb913a08ef68f798042c90eecec62c51f1e",
        f"{MARTIN}/info/detail/macos/amd64/1795212433_9.1", RELEASE_SOURCE,
    ),
    "macos-arm64": (
        f"{MARTIN}/download/macos/arm64/1795207104_9.1/ffmpeg.zip",
        "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1",
        f"{MARTIN}/info/detail/macos/arm64/1795207104_9.1", RELEASE_SOURCE,
    ),
    "linux-x64": (
        f"{BTBN}/ffmpeg-n9.1-12-g79619c55e3-linux64-gpl-9.1.tar.xz",
        "4e6bd1dd17359d4be6e3cc862e7f8a46b767bb06c90b31e698d4d24de1e1c20b",
        f"https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/{BTBN_RELEASE}", LINUX_SOURCE,
    ),
    "linux-arm64": (
        f"{BTBN}/ffmpeg-n9.1-12-g79619c55e3-linuxarm64-gpl-9.1.tar.xz",
        "5eb4aa4e6d4f788eb461560be35b025ffc1eab3e4603e0b1cd24f2f6c8359c89",
        f"https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/{BTBN_RELEASE}", LINUX_SOURCE,
    ),
}
# The macOS build server supports range requests for these pinned archives.
MACOS_ARCHIVE_SIZES = {"macos-x64": 34064287, "macos-arm64": 28623086}


def download(url, expected, target):
    for attempt in range(3):
        checksum = sha256()
        try:
            request = Request(url, headers={"User-Agent": "harmonica-studio FFmpeg packager"})
            with urlopen(request, timeout=30) as origin, target.open("wb") as stream:
                for block in iter(lambda: origin.read(1024 * 1024), b""):
                    checksum.update(block)
                    stream.write(block)
            if checksum.hexdigest() != expected:
                raise ValueError(f"SHA-256 mismatch: {url}")
            return
        except (OSError, HTTPException):
            if attempt == 2:
                raise


def download_in_parts(url, expected, target, size):
    chunk_size = 4 * 2**20

    def receive(offset):
        end = min(offset + chunk_size, size) - 1
        request = Request(f"{url}?download=range-{offset}-{end}", headers={
            "User-Agent": "harmonica-studio FFmpeg packager",
            "Range": f"bytes={offset}-{end}",
            "Accept-Encoding": "identity",
        })
        for attempt in range(4):
            try:
                with urlopen(request, timeout=30) as response:
                    if response.getheader("Content-Range") != f"bytes {offset}-{end}/{size}":
                        raise OSError(f"Unexpected HTTP range for {url}")
                    data = response.read()
                if len(data) != end - offset + 1:
                    raise OSError(f"Incomplete HTTP range for {url}")
                return data
            except (OSError, HTTPException):
                if attempt == 3:
                    raise

    checksum = sha256()
    with target.open("wb") as stream, ThreadPoolExecutor(max_workers=5) as pool:
        for chunk in pool.map(receive, range(0, size, chunk_size)):
            checksum.update(chunk)
            stream.write(chunk)
    if checksum.hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch: {url}")


def write_zip(output, executable, members, open_member, license_text, provenance):
    binaries = [name for name in members if name.rsplit("/", 1)[-1] == executable]
    if len(binaries) != 1:
        raise ValueError(f"Expected one {executable} in the upstream archive, found {binaries}")
    checksum = sha256()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as bundle:
        member = ZipInfo(executable)
        member.compress_type = ZIP_DEFLATED
        member.create_system = 3
        member.external_attr = 0o100755 << 16
        with open_member(binaries[0]) as source, bundle.open(member, "w") as stream:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                checksum.update(block)
                stream.write(block)
        bundle.writestr(ZipInfo("LICENSE.GPLv3"), license_text, compress_type=ZIP_DEFLATED)
        bundle.writestr(ZipInfo("BUILD.txt"),
                        provenance + f"Executable SHA-256: {checksum.hexdigest()}\n",
                        compress_type=ZIP_DEFLATED)
        for name in members:
            basename = name.rsplit("/", 1)[-1]
            if basename in {"LICENSE", "LICENSE.txt", "COPYING.GPLv3", "README.txt"}:
                with open_member(name) as stream:
                    bundle.writestr(ZipInfo(f"upstream/{basename}"), stream.read(), compress_type=ZIP_DEFLATED)


def package(platform, license_text):
    url, digest, publisher, source = BUILD_SOURCES[platform]
    executable = "ffmpeg.exe" if platform.startswith("windows-") else "ffmpeg"
    destination = BUNDLES / f"ffmpeg-{VERSION}-{platform}.zip"
    provenance = (
        f"FFmpeg {VERSION} ({platform})\n"
        f"Build information: {publisher}\n"
        f"Upstream binary archive: {url}\n"
        f"Upstream archive SHA-256: {digest}\n"
        f"FFmpeg source for this build: {source}\n"
    )
    with tempfile.TemporaryDirectory(dir=BUNDLES, prefix=".build-") as temporary:
        work = Path(temporary)
        archive = work / "download"
        packed = work / destination.name
        print(f"{platform}: downloading {url}", flush=True)
        if platform in MACOS_ARCHIVE_SIZES:
            download_in_parts(url, digest, archive, MACOS_ARCHIVE_SIZES[platform])
        else:
            download(url, digest, archive)
        if url.endswith(".zip"):
            with ZipFile(archive) as upstream:
                write_zip(packed, executable, upstream.namelist(), upstream.open, license_text, provenance)
        else:
            with tarfile.open(archive, "r:xz") as upstream:
                members = [member.name for member in upstream if member.isfile()]
                write_zip(packed, executable, members, upstream.extractfile, license_text, provenance)
        packed.replace(destination)
    print(f"{platform}: {destination} ({destination.stat().st_size / 2**20:.2f} MiB)", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platforms", nargs="*", metavar="PLATFORM",
                        help=f"platforms to package (default: all), available: {', '.join(BUILD_SOURCES)}")
    args = parser.parse_args()
    platforms = list(dict.fromkeys(args.platforms or BUILD_SOURCES))
    invalid = set(platforms) - BUILD_SOURCES.keys()
    if invalid:
        parser.error(f"unknown platforms: {', '.join(sorted(invalid))}")
    BUNDLES.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        license_file = Path(temporary) / "COPYING.GPLv3"
        download(f"https://raw.githubusercontent.com/FFmpeg/FFmpeg/n{VERSION}/COPYING.GPLv3",
                 "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903", license_file)
        license_text = license_file.read_bytes()
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda platform: package(platform, license_text), platforms))


if __name__ == "__main__":
    main()
