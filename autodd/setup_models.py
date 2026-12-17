"""Install and verify the AutoDD models from their pinned upstream revisions."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parent
E5_FILES = {
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    "onnx/model_qint8_avx512_vnni.onnx": "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88",
}


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def install(repo, revision, files, directory):
    directory.mkdir(exist_ok=True)
    for source, expected in files.items():
        target = directory / Path(source).name
        if target.is_file() and sha256(target) == expected:
            print(f"Verified {directory.name}/{target.name}", flush=True)
            continue
        url = f"https://huggingface.co/{repo}/resolve/{revision}/{source}"
        print(f"Downloading {directory.name}/{target.name}", flush=True)
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            download = Path(staging) / target.name
            with urlopen(url, timeout=60) as response, download.open("wb") as file:
                shutil.copyfileobj(response, file, length=1024 * 1024)
            if sha256(download) != expected:
                raise ValueError(f"SHA-256 mismatch for {url}")
            download.replace(target)


if __name__ == "__main__":
    nli = json.loads((ROOT / "nli" / "provenance.json").read_text(encoding="utf-8"))
    install(nli["repo"], nli["revision"], nli["files"], ROOT / "nli")
    install("intfloat/multilingual-e5-small", "614241f", E5_FILES, ROOT / "e5")
