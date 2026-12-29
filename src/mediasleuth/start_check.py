"""Whether the container was given its folders, and may use them. Asked before anything is written."""

import os
from pathlib import Path
from tempfile import TemporaryFile

from .server import MOUNTS, Server, mounts


def problems(server: Server, table: Path = MOUNTS) -> list[str]:
    if os.getuid() == 0:
        return ["The app runs as an ordinary user, not as root. Set PUID and PGID to the user that owns your videos."]
    secret, given = server.key_file.parent, mounts(table)
    return [problem for place in (server.data, secret, server.videos)
            if (problem := _lost(place, given) or _refused(place, writes=place != server.videos))]


def _lost(place: Path, given: dict[str, str]) -> str:
    if not given or str(place) in given:
        return ""
    return (f"No folder of yours is attached at {place}, so what the app saves there would be lost at the next update. "
            "Add it under volumes in the compose file.")


def _refused(place: Path, writes: bool) -> str:
    try:
        os.listdir(place)
        if writes:
            with TemporaryFile(dir=place):
                pass
    except OSError as error:
        return f"The app can't {'write to' if writes else 'open'} the folder at {place}: {error.strerror}. {_who(place)}"
    return ""


def _who(place: Path) -> str:
    try:
        owner = place.stat()
    except OSError:
        return "Check that it exists."
    if (owner.st_uid, owner.st_gid) == (os.getuid(), os.getgid()):
        return "Check its permissions."
    return (f"It belongs to user {owner.st_uid} and group {owner.st_gid}, but the app runs as user {os.getuid()} and group "
            f"{os.getgid()}. Make them the same: set PUID and PGID, or give the folder to that user.")
