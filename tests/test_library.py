import os
import unicodedata
from pathlib import Path

import pytest

from mediasleuth import library
from mediasleuth.library import (NotAShow, guess_show, looks_like_a_movie, names_fit, read_show, season_folder, season_number,
                                 subtitle_ending, subtitle_files)
from mediasleuth.scan import InputUnavailable


def fill(root, *names, size=5):
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "TV Shows" / "Foxtail"
    folder.mkdir(parents=True)
    return folder


def inside(show, paths):
    return [str(path.relative_to(show.root)) for path in paths]


@pytest.mark.parametrize("name, number", [
    ("Season 2", 2), ("season 02", 2), ("Series 2", 2), ("S02", 2), ("Season 10", 10),
    ("Specials", 0), ("Season 00", 0), ("Season", None), ("Season 2 extras", None), ("2", None),
    ("Featurettes", None), ("Stories 2", None)])
def test_season_number(name, number):
    assert season_number(name) == number


# --- reading a folder

def test_reads_seasons_and_loose_episodes(root):
    fill(root, "Season 01/b.mkv", "Season 01/a.mkv", "season 2/c.MP4", "loose.mkv",
         "Season 01/a.jpg", "Season 01/.hidden.mkv", ".trash/d.mkv")
    show = read_show(root)
    assert inside(show, [v.path for v in show.videos]) == [
        "loose.mkv", "Season 01/a.mkv", "Season 01/b.mkv", "season 2/c.MP4"]
    assert [v.folder for v in show.videos] == ["", "Season 01", "Season 01", "season 2"]
    assert show.seasons == {1: (root / "Season 01",), 2: (root / "season 2",)}
    assert show.name == "Foxtail" and show.left_alone == () and show.unreadable == ()
    assert (show.videos[0].size, show.videos[0].mtime_ns) == (5, (root / "loose.mkv").stat().st_mtime_ns)
    assert set(show.names[root / "Season 01"]) == {"a.mkv", "b.mkv", "a.jpg", ".hidden.mkv"}


def test_extras_specials_and_links_are_left_alone(root, tmp_path):
    fill(root, "Season 01/a.mkv", "Season 01/Extras/x.mkv", "Featurettes/f.mkv", "Specials/s.mkv",
         "Season 01/z.mkv.mediasleuth-temp", "Featurettes/notes.txt")
    fill(tmp_path / "elsewhere", "e.mkv")
    (root / "Season 01" / "link.mkv").symlink_to(root / "Season 01" / "a.mkv")
    (root / "Season 03").symlink_to(tmp_path / "elsewhere")
    show = read_show(root)
    assert inside(show, [v.path for v in show.videos]) == ["Season 01/a.mkv"]
    assert sorted(inside(show, show.left_alone)) == [
        "Featurettes/f.mkv", "Season 01/Extras/x.mkv", "Season 01/link.mkv",
        "Season 01/z.mkv.mediasleuth-temp", "Season 03", "Specials/s.mkv"]
    assert 3 not in show.seasons
    assert show.names[root / "Featurettes"] == ("f.mkv", "notes.txt")


def test_a_season_folder_says_to_choose_the_show(root):
    fill(root, "Season 01/a.mkv")
    with pytest.raises(NotAShow, match="Foxtail"):
        read_show(root / "Season 01")


def test_a_folder_of_shows_says_to_choose_one(root):
    fill(root, "Season 01/a.mkv")
    fill(root.parent, "Stillness Show/loose.mkv", "stray.mkv")
    with pytest.raises(NotAShow, match="holds shows"):
        read_show(root.parent)


def test_a_folder_without_videos_says_so(root):
    fill(root, "notes.txt")
    with pytest.raises(NotAShow, match="No video files"):
        read_show(root)


def test_a_lone_leftover_temporary_file_is_still_shown(root):
    fill(root, "a.mkv.mediasleuth-temp")
    show = read_show(root)
    assert show.videos == () and inside(show, show.left_alone) == ["a.mkv.mediasleuth-temp"]


def test_folder_that_drops_while_reading_is_unavailable(root, monkeypatch):
    fill(root, "Season 01/a.mkv", "Season 02/b.mkv")
    with pytest.raises(InputUnavailable):
        read_show(root / "gone")
    real = os.scandir

    def drops(folder):
        if Path(folder).name == "Season 02":
            root.rename(root.with_name("away"))
        return real(folder)
    monkeypatch.setattr(library.os, "scandir", drops)
    with pytest.raises(InputUnavailable):
        read_show(root)


def test_unreadable_season_folder_is_reported(root):
    fill(root, "Season 01/a.mkv", "Season 02/b.mkv")
    (root / "Season 02").chmod(0)
    try:
        show = read_show(root)
    finally:
        (root / "Season 02").chmod(0o700)
    assert show.unreadable == ("Season 02",) and len(show.videos) == 1


# --- where a season's files go

def test_existing_season_folder_is_used_whatever_its_style(root):
    fill(root, "season 2/a.mkv")
    show = read_show(root)
    assert season_folder(show, 2, root / "a.mkv") == root / "season 2"
    assert season_folder(show, 3, root / "a.mkv") == root / "Season 03"


def test_two_folders_for_one_season(root):
    fill(root, "Season 2/a.mkv", "Season 02/b.mkv", "Season 01/c.mkv")
    show = read_show(root)
    assert season_folder(show, 2, root / "Season 2/a.mkv") == root / "Season 2"
    assert season_folder(show, 2, root / "Season 02/b.mkv") == root / "Season 02"
    assert season_folder(show, 2, root / "Season 01/c.mkv") == root / "Season 02"


# --- subtitle files

A, AB = "Show - S01E01 - A", "Show - S01E01 - A B"


def test_subtitle_files_belong_only_to_their_own_video():
    names = [f"{A}.mkv", f"{A}.en.srt", f"{A}.EN.forced.SRT", f"{A}.srt", f"{A}.nfo", f"{A}.jpg",
             f"{AB}.mkv", f"{AB}.srt", f"{AB}.idx", "Show - Mr. K.mkv", "Show - Mr. K.en.srt",
             "Show - Mr.mkv", "Show - Mrs.srt"]

    def of(video):
        return [path.name for path in subtitle_files(Path("/s", video), names)]
    assert of(f"{A}.mkv") == [f"{A}.en.srt", f"{A}.EN.forced.SRT", f"{A}.srt"]
    assert of(f"{AB}.mkv") == [f"{AB}.srt", f"{AB}.idx"]
    assert of("Show - Mr. K.mkv") == ["Show - Mr. K.en.srt"]
    assert of("Show - Mr.mkv") == []


def test_subtitle_file_that_fits_two_videos_stays(root):
    fill(root, f"{A}.mkv", f"{A}.mp4", f"{A}.en.srt")
    show = read_show(root)
    assert show.subtitles == {}
    assert show.strays == ((root / f"{A}.en.srt", "Two videos have this name"),)


def test_subtitle_names_ignore_capitals_and_accent_form():
    video = Path("/s", unicodedata.normalize("NFC", "Rose Consommé.mkv"))
    name = unicodedata.normalize("NFD", "rose consommé.en.srt")
    assert subtitle_files(video, [video.name, name]) == [Path("/s", name)]
    assert subtitle_ending(video, name) == ".en.srt"


def test_empty_or_linked_subtitle_file_stays(root):
    fill(root, "Season 01/a.mkv", "Season 01/a.en.srt", "Season 01/other.srt")
    fill(root, "Season 01/a.srt", size=0)
    (root / "Season 01/a.fr.srt").symlink_to(root / "Season 01/a.en.srt")
    show = read_show(root)
    [(video, files)] = show.subtitles.items()
    assert video == root / "Season 01/a.mkv" and inside(show, [f.path for f in files]) == ["Season 01/a.en.srt"]
    assert files[0].size == 5
    assert show.strays == ((root / "Season 01/a.fr.srt", "It is a link"),
                           (root / "Season 01/a.srt", "It is empty"))


# --- the show

class Search:
    def __init__(self, *years):
        self.asked, self.years = [], years

    def search_show(self, query):
        self.asked.append(query)
        return [{"id": n, "name": query, "year": year} for n, year in enumerate(self.years)]


def test_year_in_the_folder_picks_the_show():
    tmdb = Search("2003", "1964")
    assert guess_show("The Ashton Family (1964)", tmdb)["id"] == 1
    assert tmdb.asked == ["The Ashton Family"]
    assert guess_show("The Ashton Family", tmdb)["id"] == 0
    assert guess_show("The Ashton Family (1999)", tmdb)["id"] == 0
    assert guess_show("Nothing", Search()) is None


@pytest.mark.parametrize("folder, show", [
    ("The Ashton Family", "Ashton Family"), ("Ashton Family (1964)", "The Ashton Family"),
    ("Captain Foxtail", "Captain Foxtail: The Tail Master"), ("Its Always Foggy", "It's Always Foggy in Dover"),
    ("Stilness", "The Stillness"), ("SG1", "Harbor SG-1"), ("9-1-1", "9-1-1"), ("24", "24"),
    ("CLIFF", "C*L*I*F*F"), ("Café Noir", "Cafe Noir"), ("The Who", "The Who"), ("灯台の物語", "灯台の物語 第二章")])
def test_a_name_that_fits(folder, show):
    assert names_fit(folder, show)


@pytest.mark.parametrize("folder, show", [
    ("The Moth The Fall of the Lamp (1995)", "The Keepers"), ("The Moth", "The Keepers"), ("Foxtail 2", "Harbor 2"),
    ("Show of the Sea", "The Lamp Show"), ("灯台の物語", "Harbor")])
def test_a_name_that_doesnt_fit(folder, show):
    assert not names_fit(folder, show)


@pytest.mark.parametrize("files, movie", [
    (["Moth (1995) {edition-Extended Edition} - part 1.mkv", "Moth (1995) {edition-Extended Edition} - part 2.mkv"], True),
    (["Moth (1995) - pt1.mkv", "Moth (1995) - pt2.mkv"], True),
    (["Moth (1995).mkv"], True), (["Moth (1995).mkv", "Making of.mkv"], True),
    (["moth.(1995).mkv"], True), (["title_t00.mkv", "title_t01.mkv"], False), (["Moth.mkv"], False),
    (["Moth (1995) - Pilot.mkv", "Moth (1995) - The Lamp.mkv"], False),
    (["Moth (1995) - S01E01 - part 1.mkv", "Moth (1995) - S01E02 - part 2.mkv"], False),
    (["Moth (1995) 1x01 part 1.mkv"], False), (["Moth CD2.mkv"], False),
    (["Season 01/Moth (1995) - part 1.mkv"], False), (["Moth (1995).mkv", "Specials/x.mkv"], False)])
def test_a_movie_folder_is_recognized_by_its_names(tmp_path, files, movie):
    root = tmp_path / "Moth (1995)"
    fill(root, *files)
    assert looks_like_a_movie(read_show(root)) == movie


def test_a_folder_without_a_year_is_not_a_movies(tmp_path):
    fill(tmp_path / "Moth", "Moth.mkv")
    assert not looks_like_a_movie(read_show(tmp_path / "Moth"))
