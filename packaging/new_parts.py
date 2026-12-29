"""How much an update downloads: the parts of a version that an older one doesn't have.

    python packaging/new_parts.py ghcr.io/keenish27/mediasleuthid 0.1.8-amd64 0.1.9-amd64 [--most MB]

Only the standard library is needed, and no login. With --most it fails if the update is larger.
"""

import argparse
import json
import urllib.request

KINDS = "application/vnd.docker.distribution.manifest.v2+json, application/vnd.oci.image.manifest.v1+json"


def parts(image: str, version: str) -> dict[str, int]:
    """The size in bytes of each part, by its digest."""
    server, name = image.split("/", 1)
    here = server.startswith("localhost")
    headers = {"Accept": KINDS}
    if not here:
        with urllib.request.urlopen(f"https://{server}/token?scope=repository:{name}:pull", timeout=30) as answer:
            headers["Authorization"] = f"Bearer {json.load(answer)['token']}"
    address = f"{'http' if here else 'https'}://{server}/v2/{name}/manifests/{version}"
    with urllib.request.urlopen(urllib.request.Request(address, headers=headers), timeout=30) as answer:
        return {part["digest"]: part["size"] for part in json.load(answer)["layers"]}


def main() -> None:
    asked = argparse.ArgumentParser()
    asked.add_argument("image")
    asked.add_argument("old")
    asked.add_argument("new")
    asked.add_argument("--most", type=float)
    given = asked.parse_args()
    old, new = parts(given.image, given.old), parts(given.image, given.new)
    size = sum(size for digest, size in new.items() if digest not in old) / 1e6
    print(f"From {given.old} to {given.new}: {size:.1f} MB to download, of {sum(new.values()) / 1e6:.0f} MB")
    if given.most is not None and size > given.most:
        raise SystemExit(f"That is more than {given.most:g} MB. Is a part made anew that didn't change?")


if __name__ == "__main__":
    main()
