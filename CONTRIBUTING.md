# Working on MediaSleuthID

## Where things are

| What | Where |
|---|---|
| The app | `src/mediasleuth/` |
| Tests | `tests/` |
| Container | `Dockerfile` and `packaging/` |
| Files and directions for Docker without Umbrel | `docker/` |
| Umbrel store files (the original) | `umbrel/` |
| Umbrel store page (a copy that Umbrel reads) | the repository `keenish27/mediasleuthid-umbrel` |
| Published container | `ghcr.io/keenish27/mediasleuthid` |
| Pictures for the README and the Docker directions | `docs/looks/` and `docs/pictures/` |
| Pictures for the Umbrel store page, 1440 x 900 | `umbrel/mediasleuth-id/` |

Change store files in `umbrel/` first, then copy them to the store's repository. Never change only the copy.

## Rules

- **Nothing private:** no keys, real paths, share names, hostnames, email addresses or logs, in files or in commit
  messages.
- **Invented shows and movies** in tests, examples and pictures, such as Atlantic Lighthouses and The Violet. A real
  title is fine only when its form is the point, such as `Blade Runner 2049` for a number that isn't a year.
- **No plans, test diaries or conversation notes.** The README says what the app does; the code and tests say how.
- **Never move, replace or rename a video without the user's approval.** Every move is checked, and can be undone.
- Pages must work in all three looks, light and dark, on a phone, and in Firefox as well as Chromium.
- **Few comments.** Clear names come first. A comment is only for what the code can't show: a reason, a safety rule, an
  odd case, a unit, or what a function returns or raises when its name doesn't say. Never repeat the code.
- Run all tests before a commit: `.venv/bin/pytest -q`.

## Releasing a version

An image is looked through before anyone can download it, so a release takes two commits on `main`.

1. Set the version in `pyproject.toml`, and write `releaseNotes` in `umbrel/mediasleuth-id/umbrel-app.yml`.
2. Commit with `[lay out]` in the message and push. GitHub runs the tests, tries the container on Intel and ARM, and
   keeps both images with a list of their contents (`contents-amd64` and `contents-arm64`, kept for one day).
3. Look through both lists. Nothing private may be in them, and the app's code must be the commit's.
4. Make an empty commit with `[publish sha256:AMD64_ID sha256:ARM64_ID]` in the message, with the ids from `id.txt` in
   each list. GitHub uploads exactly those images, also as `latest`, which owners with
   Docker follow. It refuses a version that exists already.
5. Without being signed in, check that the new version can be downloaded, and that its ids are the same.
   `python packaging/new_parts.py ghcr.io/keenish27/mediasleuthid OLD-amd64 NEW-amd64` says how much the update downloads.
6. Put the new version and its digest in `umbrel/mediasleuth-id/docker-compose.yml`, and the version in
   `umbrel-app.yml`. Commit with `[skip ci]`.
7. Copy the README, `docker-compose.yml`, `umbrel-app.yml` and the pictures to the store's repository and push. Only then do Umbrel
   owners see the update.

`[skip ci]` in a message skips the build, for changes to text only.

## Renewing the parts

A release reuses the big parts of the one before: Debian's packages, the speech model and the libraries. So updates are
small, but the parts only get newer when someone renews them. `python packaging/newer.py` says when it is time. GitHub
runs it every Monday, and it fails, which sends an email, when a known flaw has a fix or the parts are over 60 days old.

- **All parts:** set `PARTS_FROM` in the `Dockerfile` to today, and use the newest Python image of the same version. This
  also gets Debian's security fixes, for example for ffmpeg.
- **A library:** change its version in `packaging/constraints.txt` or `packaging/intel.txt`. Only do this for a flaw or
  for something the app needs, and try real videos after changing one that reads the screen or listens.

The next update is then a large download again.
