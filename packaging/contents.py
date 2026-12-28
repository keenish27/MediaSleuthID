"""Lay out what is inside a built image, layer by layer, to look through before it is published.

    python packaging/contents.py IMAGE FOLDER

FOLDER gets the image's settings and build history, a list of every file in every layer (also ones that a later layer
hides), the files that don't come from Debian, Python or a library, and any file anywhere that mentions a home folder.
"""

import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

USUAL = re.compile(r"(usr/(lib|share|bin|sbin|include|libexec|games|src|local/(lib|include|bin|share|man))|etc|var|bin|sbin|lib|lib64)(/|$)")
OURS = re.compile(r"mediasleuth|usr/local/bin/reset-password")
SUSPECT = re.compile(rb"/Users/[A-Za-z]|/home/runner|/Volumes/[A-Za-z]|github_pat_|gh[pousr]_[A-Za-z0-9]{30}")
BIG = 30_000_000  # the speech model


def docker(*words: str) -> str:
    return subprocess.run(["docker", *words], capture_output=True, text=True, check=True).stdout


def main(image: str, folder: Path) -> None:
    folder.mkdir()
    (folder / "settings.json").write_text(docker("image", "inspect", image))
    (folder / "history.txt").write_text(docker("history", "--no-trunc", "--format", "{{.CreatedBy}} | {{.Comment}}", image))
    listed, suspects = [], []
    with tempfile.TemporaryDirectory() as made:
        saved = Path(made) / "image.tar"
        docker("save", "--output", str(saved), image)
        with tarfile.open(saved) as whole:
            manifest = json.load(whole.extractfile("manifest.json"))
            (folder / "outer.txt").write_text("\n".join(whole.getnames()) + "\n")
            (folder / "config.json").write_bytes(whole.extractfile(manifest[0]["Config"]).read())
            for number, name in enumerate(manifest[0]["Layers"]):
                with tarfile.open(fileobj=whole.extractfile(name)) as layer:
                    for file in layer:
                        listed.append(f"{number}\t{file.size}\t{file.uid}\t{file.uname}\t{file.name}")
                        if not file.isfile():
                            continue
                        inside = layer.extractfile(file).read()
                        if found := set(SUSPECT.findall(inside)):
                            suspects.append(f"{number}\t{file.name}\t{sorted(found)}")
                        if file.size < BIG and (OURS.search(file.name) or not USUAL.match(file.name)):
                            to = folder / "files" / str(number) / file.name
                            to.parent.mkdir(parents=True, exist_ok=True)
                            to.write_bytes(inside)
    (folder / "every-file.txt").write_text("\n".join(listed) + "\n")
    (folder / "suspects.txt").write_text("\n".join(suspects) + "\n")
    print(f"{len(listed)} files in {number + 1} layers, {len(suspects)} that mention a home folder or a token")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], Path(sys.argv[2]))
