"""Where the app runs: on someone's own computer, or as a package on a home server."""

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from html import escape
from pathlib import Path

PORT = 8484
COMPUTER = "the computer that runs the app"
MOUNTS = Path("/proc/self/mountinfo")
_PRIVATE = tuple(ipaddress.ip_network(network) for network in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
    "100.64.0.0/10",  # Tailscale
    "::1/128", "fc00::/7", "fe80::/10"))
_HOST = re.compile(r"(\[[0-9a-f:.]+\]|[a-z0-9._-]+)(?::\d{1,5})?", re.IGNORECASE)
_LABEL = re.compile(r"[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?")


@dataclass(frozen=True)
class Server:
    """`production` is the package on a server: keys are saved, and other devices may open the app."""
    production: bool = False
    data: Path = Path("data")
    videos: Path | None = None  # the one folder the server gives the app
    key_file: Path | None = None  # what the saved keys are encrypted with
    model: Path | None = None  # the speech model, if it isn't in the data folder
    hosts: tuple[str, ...] = ()  # more names that the app may be opened at
    name: str = ""
    folder: str = ""  # what the user called the folder at `videos`, if that can be found out
    library: Path | None = None  # more folders of the user's can be attached in here
    gateway: str = ""  # what takes https for the app: umbrel, the user's own proxy, or nothing

    @property
    def own_https(self) -> bool:
        return self.production and not self.gateway

    @property
    def first_login_guarded(self) -> bool:
        """Whether a stranger can't be the first to open the app: nobody else reaches a computer's own address, and
        Umbrel asks for its password."""
        return not self.production or self.gateway == "umbrel"

    def may_open(self, path: Path) -> bool:
        """`path` has no links in it. The place that holds the attached folders isn't one: it is gone after an update."""
        videos = self.videos.resolve()
        return path == videos or videos in path.parents or (
            self.library is not None and self.library.resolve() in path.parents)

    def attached(self) -> list[Path]:
        try:
            return sorted((Path(entry.path) for entry in os.scandir(self.library or "")
                           if entry.is_dir(follow_symlinks=False)), key=lambda path: path.name.casefold())
        except OSError:
            return []

    @property
    def mode(self) -> str:
        return "production" if self.production else "test"

    @property
    def address(self) -> str:
        return "0.0.0.0" if self.production else "127.0.0.1"

    @property
    def place(self) -> str:
        """What the pages call the computer that runs the app."""
        return f"your {self.name or 'server'}" if self.production else COMPUTER

    @property
    def keys_kept(self) -> str:
        return f"Saved on {self.place}" if self.production else "Kept until the app is closed"

    @property
    def key_once(self) -> str:
        return "It’s free, and you enter it once" + ("." if self.production else " each time the app starts.")

    def shown(self, text: object) -> str:
        """Paths as the user knows them: the app sees the shared folder at an address of its own."""
        return self._named(str(text), self.folder_name)

    @property
    def folder_name(self) -> str:
        return self.folder or "Your folder"

    def _named(self, text: str, name: str) -> str:
        if not self.videos:
            return text
        if self.library:
            text = re.sub(rf"(?<![^\s>“(]){re.escape(str(self.library))}/(?=[^\s/<])", "", text)
        return re.sub(rf"(?<![^\s>“(]){re.escape(str(self.videos))}(?![\w.-])", lambda found: name, text)

    def words(self, text: str) -> str:
        """The app's words for where it runs, in a finished page."""
        if not self.production:
            return text
        for usual, here in ((COMPUTER, self.place), (" and its computer is awake", ""), (" and its computer awake", ""),
                            ("Check that its drive is connected",
                             f"Connect its drive, then restart the app{' in ' + self.name if self.name else ''}")):
            text = text.replace(usual, here)
        return self._named(text, escape(self.folder_name))

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Server":
        env = os.environ if env is None else env

        def folder(name: str) -> Path | None:
            return Path(env[name]) if env.get(name) else None

        mode = env.get("MEDIASLEUTH_MODE") or "test"
        if mode not in ("test", "production"):
            raise SystemExit(f"Unknown MEDIASLEUTH_MODE: {mode}. Use test or production.")
        gateway = env.get("MEDIASLEUTH_GATEWAY", "").strip().lower()
        if gateway not in ("", "proxy", "umbrel"):
            raise SystemExit(f"Unknown MEDIASLEUTH_GATEWAY: {gateway}. Use proxy if your own proxy provides https, or "
                             "leave it out.")
        data, videos, key_file = (folder(f"MEDIASLEUTH_{name}") for name in ("DATA", "VIDEOS", "KEY_FILE"))
        if mode == "test":
            return cls()
        for name, value in (("DATA", data), ("VIDEOS", videos), ("KEY_FILE", key_file)):
            if value is None or not value.is_absolute():
                raise SystemExit(f"MEDIASLEUTH_{name} must be a full path in production mode.")
        library = folder("MEDIASLEUTH_LIBRARY")
        if library and not library.is_absolute():
            raise SystemExit("MEDIASLEUTH_LIBRARY must be a full path.")
        if any(place in key_file.parents for place in (data, videos, library)):
            raise SystemExit("MEDIASLEUTH_KEY_FILE must be outside the data and video folders, so that no copy of "
                             "the data has it.")
        return cls(True, data, videos, key_file, folder("MEDIASLEUTH_MODEL"),
                   tuple(host.lower() for host in re.split(r"[\s,]+", env.get("MEDIASLEUTH_HOSTS", "")) if host),
                   env.get("MEDIASLEUTH_NAME", ""), folder_name(videos), library, gateway)


def folder_name(place: Path, table: Path = MOUNTS) -> str:
    """What the folder that a server gives the app is called outside. Linux lists it beside the place where the app
    sees it. Empty if it isn't known: for a whole drive, and where there is no such list."""
    root = mounts(table).get(str(place), "")
    return "" if root.endswith("//deleted") else " ".join(root.rpartition("/")[2].split())


def mounts(table: Path = MOUNTS) -> dict[str, str]:
    """Every place where something is attached, and what. Empty where there is no such list."""
    try:
        lines = table.read_bytes().splitlines()
    except OSError:
        return {}
    # a later one lies over an earlier one
    return {_unescaped(fields[4]): _unescaped(fields[3]) for fields in (line.split() for line in lines) if len(fields) > 4}


def _unescaped(field: bytes) -> str:
    """The list writes spaces and backslashes as octal numbers."""
    return re.sub(rb"\\([0-7]{3})", lambda found: bytes([int(found[1], 8) & 255]), field).decode(errors="replace")


def host_allowed(host: str, extra: tuple[str, ...] = ()) -> bool:
    """Whether a Host header is an address at home. A website elsewhere can point a name of its own at a home address,
    but it can't use an IP address, a name without a dot or a .local name for that."""
    if not (found := _HOST.fullmatch(host)):
        return False
    name = found[1].lower()
    try:
        address = ipaddress.ip_address(name.strip("[]"))
    except ValueError:
        labels = name.split(".")
        if name.startswith("[") or not all(_LABEL.fullmatch(label) for label in labels):
            return False
        return name in extra or labels[-1] == "local" and len(labels) > 1 or len(labels) == 1 and not name.isdigit()
    return any(address in network for network in _PRIVATE if network.version == address.version)
