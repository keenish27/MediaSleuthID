"""The settings of the server version, and which addresses may open it."""

from pathlib import Path

import pytest

from mediasleuth.server import Server, folder_name, host_allowed


def test_a_computer_is_the_default(monkeypatch):
    for name in ("MODE", "DATA", "VIDEOS", "KEY_FILE", "MODEL", "HOSTS", "NAME"):
        monkeypatch.delenv(f"MEDIASLEUTH_{name}", raising=False)
    server = Server.from_env()
    assert not server.production and server.address == "127.0.0.1" and server.data == Path("data")
    assert server.place == "the computer that runs the app"


def production(**more):
    return {"MEDIASLEUTH_MODE": "production", "MEDIASLEUTH_DATA": "/data", "MEDIASLEUTH_VIDEOS": "/videos",
            "MEDIASLEUTH_KEY_FILE": "/secret/key", **more}


def test_the_package_sets_everything():
    server = Server.from_env(production(MEDIASLEUTH_NAME="Umbrel", MEDIASLEUTH_HOSTS="Films.Example.org, box.ts.net"))
    assert server.production and server.address == "0.0.0.0" and server.place == "your Umbrel"
    assert server.videos == Path("/videos") and server.key_file == Path("/secret/key")
    assert server.hosts == ("films.example.org", "box.ts.net")


@pytest.mark.parametrize("name", ["MEDIASLEUTH_VIDEOS", "MEDIASLEUTH_KEY_FILE", "MEDIASLEUTH_DATA"])
def test_production_needs_its_folders(name):
    with pytest.raises(SystemExit, match=name):
        Server.from_env(production(**{name: ""}))


@pytest.mark.parametrize("key", ["/data/key", "/data/deep/key", "/videos/key"])
def test_the_encryption_key_is_never_beside_the_database(key):
    with pytest.raises(SystemExit, match="MEDIASLEUTH_KEY_FILE"):
        Server.from_env(production(MEDIASLEUTH_KEY_FILE=key))


def test_an_unknown_mode_refuses_to_start():
    with pytest.raises(SystemExit, match="tset"):
        Server.from_env({"MEDIASLEUTH_MODE": "tset"})


@pytest.mark.parametrize("host", [
    "umbrel.local", "umbrel.local:8484", "UMBREL.LOCAL:8484", "umbrel", "umbrel:8484", "localhost", "127.0.0.1:8484",
    "192.168.1.20:8484", "10.0.0.5", "172.16.3.4", "100.101.102.103", "[::1]:8484", "[fd00::12]", "[fe80::1]:8484",
    "films.example.org:8484"])
def test_addresses_at_home_are_allowed(host):
    assert host_allowed(host, ("films.example.org",))


@pytest.mark.parametrize("host", [
    "", "evil.example", "evil.example:8484", "umbrel.local.evil.example", "8.8.8.8", "8.8.8.8:8484", "[2606:4700::1]",
    "192.168.1.20.evil.example", "umbrel.local@evil.example", "evil.example#umbrel.local", "umbrel.local/x", "a b",
    "[::1", "umbrel.local:port", ".local", "3232235796", "0x7f.1", "sub.films.example.org"])
def test_other_addresses_are_not(host):
    assert not host_allowed(host, ("films.example.org",))


# --- what the shared folder is called

def mounts(tmp_path, *lines):
    table = tmp_path / "mountinfo"
    table.write_bytes(b"\n".join(line.encode() for line in lines) + b"\n")
    return table


@pytest.mark.parametrize("root, name", [
    ("/My\\040test", "My test"),
    ("/umbrel/home/Downloads", "Downloads"),
    ("/Films\\040&\\040more", "Films & more"),
    ("/S\\303\\251ries", "Séries"),
    ("/a\\134b", "a\\b"),
    ("/", ""),  # a whole drive: its name isn't known in here
    ("/gone//deleted", ""),
])
def test_the_shared_folder_has_the_name_the_user_gave_it(tmp_path, root, name):
    table = mounts(tmp_path, "21 1 0:20 / / rw - overlay overlay rw", f"40 21 8:1 {root} /videos rw,relatime - ext4 /dev/sda1 rw",
                   "41 21 8:1 /elsewhere /videos-old rw - ext4 /dev/sda1 rw")
    assert folder_name(Path("/videos"), table) == name


def test_the_newest_of_two_mounts_counts(tmp_path):
    table = mounts(tmp_path, "40 21 8:1 /old /videos rw - ext4 /dev/sda1 rw", "41 40 8:2 /new /videos rw - ext4 /dev/sdb1 rw")
    assert folder_name(Path("/videos"), table) == "new"


def test_without_a_readable_table_the_folder_has_no_name(tmp_path):
    assert folder_name(Path("/videos"), tmp_path / "none") == ""
    assert folder_name(Path("/videos"), mounts(tmp_path, "nonsense")) == ""


def test_paths_are_shown_with_the_folders_name():
    server = Server(True, Path("/data"), Path("/videos"), Path("/secret/key"), folder="My \\1 test")
    assert server.shown("/videos/Input") == "My \\1 test/Input"
    assert Server(True, Path("/data"), Path("/videos"), Path("/secret/key")).shown("/videos/Input") == "Your folder/Input"
