"""Assemble the standalone Windows runtime from pinned distribution artifacts."""

import argparse
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ZIP = "python-3.13.17-embed-amd64.zip"
ENGINE_ZIP = "llama-b12651-bin-win-vulkan-x64.zip"
MODEL = "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
WHEEL_INDEX = "https://abetlen.github.io/llama-cpp-python/whl/cpu"
ASSETS = {
    RUNTIME_ZIP: (
        "https://www.python.org/ftp/python/3.13.17/",
        "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38",
    ),
    ENGINE_ZIP: (
        "https://github.com/ggml-org/llama.cpp/releases/download/b12651/",
        "e58fa9a137d8046c69334005ad6fb3e904ddc7e56f2a61ad1b844335826ef3f4",
    ),
    MODEL: (
        "https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/a06e946bb6b655725eafa393f4a9745d460374c9/",
        "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597",
    ),
}


def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024**2), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def acquire(path, name):
    base_url, checksum = ASSETS[name]
    if path.exists():
        if digest(path) != checksum:
            raise ValueError(f"Niezgodny SHA-256 istniejącego pliku {path}.")
        return path
    print(f"Pobieranie {name}", flush=True)
    partial = path.with_suffix(path.suffix + ".part")
    offset = partial.stat().st_size if partial.exists() else 0
    if offset and digest(partial) == checksum:
        partial.replace(path)
        return path
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    request = Request(f"{base_url}{name}?download=1", headers=headers)
    with urlopen(request, timeout=60) as response:
        append = response.status == 206 and response.headers.get("Content-Range", "").startswith(f"bytes {offset}-")
        with partial.open("ab" if append else "wb") as stream:
            shutil.copyfileobj(response, stream, length=1024**2)
    if digest(partial) != checksum:
        partial.unlink()
        raise ValueError(f"Pobrany plik {name} nie zgadza się z opublikowaną sumą SHA-256.")
    partial.replace(path)
    return path


def locked_wheels(cache):
    wheelhouse = cache / "offline-wheelhouse"
    wheelhouse.mkdir(exist_ok=True)
    expected = {line.rsplit("=", 1)[-1] for line in (ROOT / "requirements-win313.lock").read_text(
        encoding="utf-8").splitlines() if "--hash=sha256:" in line}
    expected = {value.removeprefix("sha256:") for value in expected}

    def matching():
        return {digest(path): path for path in wheelhouse.glob("*.whl")}

    available = matching()
    if not expected.issubset(available):
        subprocess.run([
            sys.executable, "-m", "pip", "download", "--disable-pip-version-check", "--no-deps",
            "--only-binary=:all:", "--platform", "win_amd64", "--python-version", "3.13",
            "--implementation", "cp", "--abi", "cp313", "--extra-index-url", WHEEL_INDEX,
            "--require-hashes", "--dest", str(wheelhouse), "-r", str(ROOT / "requirements-win313.lock"),
        ], check=True)
        available = matching()
    if not expected or not expected.issubset(available):
        raise ValueError("Brakuje paczek zgodnych z plikiem requirements-win313.lock.")
    return [available[checksum] for checksum in sorted(expected)]


def extract_member(archive, name, destination):
    with archive.open(name) as source, destination.open("wb") as target:
        shutil.copyfileobj(source, target, length=1024**2)


def prepare_runtime(cache):
    runtime = ROOT / "runtime"
    if (runtime / "python.exe").is_file():
        print("Znaleziono przygotowane środowisko runtime.")
        return
    if runtime.exists():
        raise ValueError(f"Katalog {runtime} już istnieje i nie zawiera kompletnego środowiska.")
    python_zip = acquire(cache / RUNTIME_ZIP, RUNTIME_ZIP)
    engine_zip = acquire(cache / ENGINE_ZIP, ENGINE_ZIP)
    wheels = locked_wheels(cache)
    with tempfile.TemporaryDirectory(prefix=".runtime-", dir=ROOT) as temp:
        staged = Path(temp) / "runtime"
        with ZipFile(python_zip) as archive:
            archive.extractall(staged)
        (staged / "python313._pth").write_text(
            "python313.zip\n.\nLib\\site-packages\n..\nimport site\n", encoding="ascii",
        )
        packages = staged / "Lib/site-packages"
        # The wheels were resolved for the embedded Python 3.13, not the bootstrap interpreter.
        subprocess.run([
            sys.executable, "-m", "pip", "install", "--no-index", "--no-deps", "--no-compile",
            "--ignore-requires-python", "--only-binary=:all:", "--disable-pip-version-check",
            "--platform", "win_amd64", "--python-version", "3.13", "--implementation", "cp",
            "--abi", "cp313", "--target", str(packages), *(str(wheel) for wheel in wheels),
        ], check=True)
        binding = packages / "llama_cpp/lib"
        (binding / "ggml-cpu.dll").unlink(missing_ok=True)
        accelerators = staged / "accelerators"
        accelerators.mkdir()
        licenses = staged / "licenses"
        licenses.mkdir()
        with ZipFile(engine_zip) as archive:
            for name in ("llama.dll", "mtmd.dll", "ggml.dll", "ggml-base.dll", "libomp.dll"):
                extract_member(archive, name, binding / name)
            for name in archive.namelist():
                if name.startswith("ggml-cpu-") and name.endswith(".dll"):
                    extract_member(archive, name, staged / name)
            extract_member(archive, "ggml-vulkan.dll", accelerators / "ggml-vulkan.dll")
            extract_member(archive, "LICENSE-LLVM-OpenMP", licenses / "LICENSE-LLVM-OpenMP")
        msvc, = (packages / "numpy.libs").glob("msvcp140-*.dll")
        shutil.copy2(msvc, staged / "MSVCP140.dll")
        shutil.copy2(ROOT / "tools/llama.cpp-LICENSE.txt", licenses / "LICENSE-llama.cpp")
        shutil.copy2(ROOT / "tools/NATIVE-LIBRARIES.txt", licenses)
        subprocess.run([str(staged / "python.exe"), "-c", "import streamlit, llama_cpp, openpyxl"], check=True)
        staged.rename(runtime)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / ".bootstrap-cache")
    parser.add_argument("--without-model", action="store_true", help="Przygotuj tylko środowisko Windows.")
    args = parser.parse_args()
    if os.name != "nt" or struct.calcsize("P") != 8:
        parser.error("Uruchom skrypt w 64-bitowym Pythonie na Windows.")
    cache = args.cache.resolve()
    cache.mkdir(exist_ok=True, parents=True)
    try:
        prepare_runtime(cache)
        if not args.without_model:
            acquire(ROOT / "models" / MODEL, MODEL)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Przygotowanie nie powiodło się. {error}\n")
    print("Gotowe. Uruchom start.bat.")


if __name__ == "__main__":
    main()
