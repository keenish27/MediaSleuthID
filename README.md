# MediaSleuthID

Works out which episode or movie each ripped video file is, and shows the evidence.
It uses subtitles in the file, title cards, credits, speech and length, and downloads known
subtitles only when those aren't enough. You approve each match, and the app then moves the
file to your Finished folder under its proper name. Nothing moves until you approve it, and
moves can be undone.

## What it does

**It shows each match and why.** You see how sure the app is, and you can choose another episode yourself. Episodes that
other files already have are listed last.

![Five files on the Review page, each with its episode, how sure the app is, and the reasons](docs/pictures/review.jpg)

**You check the new names first.** Nothing is renamed or moved before you press the button.

![The old name of each file beside its new name](docs/pictures/names.jpg)

**It fixes wrong names in a library you already have.** Here, two episodes had each other's names.

![Two swapped episodes on the Fix names page, with what each one really is](docs/pictures/fix.jpg)

**You can undo it.** History lists every move and rename.

![History, with a button to undo each rename](docs/pictures/history.jpg)

The shows in these pictures are made up.

## Looks

It comes in three looks, which you choose at the first start or later in Settings:

| The Case Board | Night Shift | The Paperback |
|---|---|---|
| ![Home in The Case Board](docs/looks/case-board.jpg) | ![Home in Night Shift](docs/looks/night-shift.jpg) | ![Home in The Paperback](docs/looks/paperback.jpg) |

It names files you already have. It doesn't copy discs or remove copy protection.

## Which way to run it

- **On an Umbrel home server:** install it from the
  [community app store](https://github.com/keenish27/mediasleuthid-umbrel), which has the directions.
- **On your own computer:** follow Set up below.
- **With Docker on another Linux computer:** follow [docker/README.md](docker/README.md).

## Set up

Needs Python 3.14 and ffmpeg.

    python3.14 -m venv .venv
    .venv/bin/pip install -e '.[dev]'

Listening to files that have no subtitles needs a 75 MB speech model, once:

    .venv/bin/hf download Systran/faster-whisper-tiny.en \
        --revision 0d3d19a32d3338f10357c0889762bd8d64bbdeba --local-dir data/models/tiny.en

After that it runs on this computer only. The app never downloads a model by itself.

## Run the tests

    .venv/bin/pytest -q

## Start the app

    .venv/bin/python -m mediasleuth

Then open http://127.0.0.1:8484. Press Control-C in the terminal to stop it.

The app runs in test mode: keys are held in memory only, so you enter them again
on the Settings page each time it starts. Everything else is kept in `data/`.

You need a free [TMDB](https://www.themoviedb.org/settings/api) key.
A free [OpenSubtitles](https://www.opensubtitles.com/en/consumers) key is optional. It helps most with movies, cartoons
and older shows.

### Where subtitles come from

When a file's own clues aren't enough, the app downloads subtitles and compares them with what is said in the file.

1. **Subvault** (formerly Gestdown) comes first for TV shows. It needs no key. It gets the show's TheTVDB number, season
   and episode, never file names. You can turn it off in Settings.
2. **OpenSubtitles** is the backup for shows, and the only source for movies. The app uses it only if you add a
   key: when Subvault has no subtitles for an episode, or when they leave a match Unsure.

OpenSubtitles limits downloads by the day. Home and Settings say how many are left and, once known, when
that resets. Without a login, the app learns the number from its first download. The limit can be
different with and without a login.

### Your login

The first time you open the app, you create its one login: a username and a password of at least
10 characters. Nothing else opens before that. You stay signed in on a browser until you sign out in
Settings, or don't open the app for 90 days. Restarting the app doesn't sign you out.

To change your username or password, go to Settings, then Login.

If you forget the password, run this in the folder you start the app from, and type a new one. The app may keep running.
Every browser is signed out, and nothing else changes.

    .venv/bin/python -m mediasleuth reset-password

After five wrong passwords, each further one means a wait of a minute.

Started this way, the app answers only on the computer it runs on. To open it from other devices, run it on a
home server, as below, or with Docker.

## On a home server

`umbrel/` holds the app files for umbrelOS 2.1, and `Dockerfile` builds the container, with ffmpeg and the speech
model inside. It is published as a community app store, with directions:
https://github.com/keenish27/mediasleuthid-umbrel. It runs on Intel and AMD (tried on a real Umbrel) and on ARM (tried
in a container only).

- **Keys** are entered once and saved encrypted. What unlocks them is in a separate folder that is left out of
  Umbrel's backups, so a copy of the database alone doesn't give them away.
- **Folders:** in Umbrel, choose one folder for the app, also on an external drive. In the app, choose Input and
  Finished inside it. Input may stand beside `TV Shows` and `Movies`.
- **A drive that is away** is never taken for an empty folder. Connect it, then restart the app in Umbrel.
- **The first visit** needs Umbrel's own login, so nobody else can create the app's. After that, only the app's login
  is asked for. Each device warns about the certificate once, because Umbrel signs its own.
- **A forgotten password:** in Umbrel, open Settings, App settings, MediaSleuthID, Advanced, Open terminal, and run
  `reset-password`.
- **Backups** hold a daily copy of the app's data, and seven days are kept. After a restore the app puts the newest one
  back by itself, and you enter the keys again. Videos are not part of it.
- **The time zone** is set in the app's settings in Umbrel.

`python packaging/trial.py IMAGE` tries a built container with made-up videos. It needs Docker on Linux.
`python packaging/small_arm.py IMAGE` checks that an ARM one also runs on a Raspberry Pi 4 or 5.

## Use it

After your login, the first start asks for a look, how files should be named, your folders and your TMDB key.
You can change them later in Settings.

1. Put your videos in the Input folder, with a folder for each disc. The names matter:

   | What you have | Good name | Hard to work out |
   |---|---|---|
   | TV disc | `Night Show S1 D1` | `DISC_1` |
   | Movie | `Night Movie (1986)` | `NEW_FOLDER` |
   | Movie file without a folder | `Night Movie (1986).mkv` | `title_t00.mkv` |
   | Another edition of a movie | `Night Movie (1986) Extended Edition` | `Night Movie 2` |

2. Home has a card for each show and movie. Press Match on a card, or Match all. If the app can't tell
   whether something is a show or a movie, its card asks.
3. Review shows each match, how sure the app is and why. Edit match opens one file, where you can
   choose the answer yourself. Select the matches that are right, then press Next: see new names.
4. Look through the new names, then press the Rename and move button.
5. History shows what was moved and renamed, with Undo. If something can't be undone, it says why.

Credits are compared person by person, so a writer shown as Jim still counts when TMDB lists James.

Files are named for Plex or Jellyfin, whichever you choose in setup or Settings. Shows and most movies get the same names
either way, as in
`TV Shows/Atlantic Lighthouses/Season 01/Atlantic Lighthouses - S01E01 - Pilot.mkv`. You can also
[build your own names](#your-own-naming-pattern). The year
is added to the show's name only when TMDB lists another show with the same name.

A file already in Finished is only replaced if you select Replace the file that’s there. The old one is
set aside in `.mediasleuth-replaced` until you delete it on the History page.

When the last file leaves a folder in Input, the empty folder is removed. A folder with anything else in it stays, such
as one with subtitle files, and Undo makes the folder again.

### Movies

When no show has a folder's name, or a file isn't in a folder, Home asks whether it is a movie. If you
answer by mistake, press Not a movie? on its card. An answer for a folder covers the folders inside it too.

A movie is looked up by its file name or its folder's name, so one of them needs to hold the title, as
in `Moth (1995).mkv`. If neither does, choose the movie yourself on Review. The name is only used to
search. A match is Strong only if the title on screen or known subtitles also say so.

With Jellyfin names, each movie always gets a folder. With Plex names, Settings has two ways to file movies:

- A folder for each movie: `Movies/Moth (1995)/Moth (1995).mkv`
- Straight in Movies: `Movies/Moth (1995).mkv`

To file one part of a movie or an extra, press Edit match on Review:

- For a part, choose the movie and which part it is. It becomes
  `Movies/Moth (1995)/Moth (1995) - pt1.mkv`. Plex joins up to 8 parts of the same format.
- For an extra, choose the movie and type a name. It becomes
  `Movies/Moth (1995)/Featurettes/Bloopers.mkv`. Both apps look there. Plex shows
  extras only for movies that have a folder.

#### Editions

An edition is another version of a movie, such as an extended edition or a director's cut. Only here do the two apps
need different names:

| | Extended Edition of Moth |
|---|---|
| Plex: each edition gets its own folder | `Movies/Moth (1995) {edition-Extended Edition}/Moth (1995) {edition-Extended Edition}.mkv` |
| Jellyfin: all editions share one folder | `Movies/Moth (1995)/Moth (1995) - Extended Edition.mkv` |

- The app reads the edition from the file's name, or else its folder's. It keeps a `{edition-...}` label as it is, and
  knows common words such as Extended Edition, Director's Cut, Unrated or Theatrical Cut. Single words such as Uncut
  count only in brackets or after the year, because they can also be part of a title.
- It never guesses an edition from a movie's length. If the name doesn't say, press Edit match on Review and type it.
  To take one away, empty the box.
- Two editions of a movie aren't duplicates, so you can keep both. With movies straight in Movies, only the file has
  Plex's label.
- For a part, the edition comes first: `Moth (1995) {edition-Extended Edition} - pt1.mkv` or
  `Moth (1995) - Extended Edition - pt1.mkv`. With Plex names, an extra goes in the folder of the edition you type. With
  Jellyfin names, all extras of a movie share one folder.
- If you change between Plex and Jellyfin, only files you approve afterwards get the new names. Editions already in
  Finished stay as they are, and the app can't rename them for you.
- An edition can have up to 32 characters, which is Plex's limit. Plex
  [says](https://support.plex.tv/articles/naming-and-organizing-your-movie-media-files/) that editions need Plex Pass.

#### One episode in two files

Some discs split a long episode, such as a finale, while TMDB lists it as one. When two files match the same episode, each
is about half as long as TMDB says, and they say different things, the app offers to name them the way
[Plex asks](https://support.plex.tv/articles/naming-and-organizing-your-tv-show-files/):

`TV Shows/Atlantic Lighthouses/Season 04/Atlantic Lighthouses - S04E18 - pt1.mkv`

- They are never included for you. If Plex already shows each file as its own episode, leave the names as they are.
- The order comes from the dialogue. If that can't tell, it goes by the file names, and the page says so.
- For more than two parts, or to change the order, press Edit match and choose "This is one part of the episode".
- Plex joins up to 8 parts of the same format. It says that some of its apps and features don't work with split files.

Not possible yet: finding the parts of a movie automatically, joining them, and Fix names for movies.

### Your own naming pattern

Choose My own pattern in setup, or press Build my pattern under Naming pattern in Settings. There is one box for episodes and one for movies. Start
from Plex's or Jellyfin's names and change what you like. A keyword in brackets is filled in for each file, and a `/` makes a
folder. The page shows what you get while you type.

| Episodes | Gives | Movies | Gives |
|---|---|---|---|
| `{show}` | Night Show | `{title}` | Moth |
| `{year}` | 2004 | `{year}` | 1995 |
| `{season}` | 01 | `{edition}` | Extended Edition |
| `{season-short}` | 1 | `{plex-edition}` | {edition-Extended Edition} |
| `{code}` | S01E01 | `{tmdb}` | 5678, its number on TMDB |
| `{title}` | Pilot | | |
| `{tmdb}` | 1234, its number on TMDB | | |

- An episode's file name needs `{code}`, and a movie's needs `{title}`.
- The names always start with `TV Shows/` or `Movies/`, so choose the folder that holds those two as your Finished folder.
- If a movie has no year or edition, the brackets or dash around it are left out.
- For files in several parts, the app adds `- pt1` and so on, and leaves out an episode's title. Extras go in `Featurettes`.
- A new pattern is for files you approve from then on. To rename shows you already have, use Fix names, one show at a time. It
  changes file names, not folders. Movies already in Finished keep their names.

## Fix names

For a show that is already in your library, with wrong or swapped episode names.

1. On Fix names, choose the show's folder, the one that holds its season folders, and press
   Match. The present names are never used as a clue.
2. Include the files whose match is right. Files that hold each other's names share one checkbox,
   because they can only change together. "Select all" includes every file in its section.
3. Press Next: see new names, look through them, then press Rename. History has Undo.

- Files with the right episode but another way of writing it, such as after you change your naming pattern, have their own
  section. They keep their names unless you include them.
- Files are only renamed, inside that folder. Nothing is copied, replaced or deleted. The
  show's folder keeps its name, and the files use it.
- A subtitle file named after a video, such as `… .en.srt`, gets the video's new name too.
  Pictures and `.nfo` files stay as they are.
- If you leave before renaming, or choose another show, Home says that names are waiting, until you rename them or press Stop reminding me.
- Specials, extras and links are left alone.
- If a folder looks like a movie's, the app says so and doesn't match it. If the show TMDB finds has a very different
  name from the folder, it asks you to choose the show.
- During a swap, one file at a time has its old name plus `.mediasleuth-temp`. If the app or the
  drive stops at that moment, Fix names offers to finish or to put the old names back. Without
  the app, take `.mediasleuth-temp` off the end to get the old name.
- The app adds a small hidden file, `.mediasleuth-finished`, to the show's folder at the first
  rename, so that it can tell later that the right drive is connected.

## Protected folders

To make sure the app never moves anything in or out of a folder, list it in
`data/protected-folders.txt`, one full path a line. Lines starting with `#` are ignored.

## Help and changes

Report a problem in this repository's Issues. Don't post your keys, or paths and logs that you want to keep private.
[CONTRIBUTING.md](CONTRIBUTING.md) says how the project is laid out and how a version is released.

## License

[MIT](LICENSE). The libraries it uses, and ffmpeg and the speech model in the container, have licenses of their own.

This product uses the TMDB API but is not endorsed or certified by TMDB.
