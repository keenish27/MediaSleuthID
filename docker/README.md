# MediaSleuthID with Docker

For a Linux computer or server with Docker and Docker Compose 2, with a 64-bit Intel, AMD or ARM processor. Docker on a Mac or on
Windows may work, but hasn't been tried. On an Umbrel, use the [community app store](https://github.com/keenish27/mediasleuthid-umbrel),
which also says what the app asks of your computer.

It is meant for your home network. Don't open its port to the internet.

## Install

1. Make a folder for the app, with two folders in it:

       mkdir -p mediasleuthid/data mediasleuthid/secret && cd mediasleuthid

2. Download the two files:

       curl -fLO https://raw.githubusercontent.com/keenish27/MediaSleuthID/main/docker/compose.yml
       curl -fL -o .env https://raw.githubusercontent.com/keenish27/MediaSleuthID/main/docker/example.env

3. Open `.env` in a text editor. Set `VIDEOS` to the folder with your videos, and `PUID` and `PGID` to the user that owns them.
   The commands `id -u` and `id -g` show your own numbers. That user must also own the `data` and `secret` folders.
4. Start it:

       docker compose up -d

5. Open `https://` with your server's address and `:8484`, such as `https://192.168.1.20:8484`. Type the `https://`, because plain
   http isn't answered. Each browser warns once, because the app signs its own certificate. Continue only if the address is
   your own server's.
6. Create the app's login. Whoever opens the app first does that, so it is only possible in the first hour after a start. If you are
   later, run `docker compose restart`.

   ![The page where you create the login](../docs/pictures/login.jpg)

7. Use the suggested Input and Finished, which the app makes inside your videos folder, or choose others. Then enter a free
   [TMDB](https://www.themoviedb.org/settings/api) key. A free
   [OpenSubtitles](https://www.opensubtitles.com/en/consumers) key is optional. It helps most with movies, cartoons and older
   shows. Subtitles for TV shows come from Subvault, which needs no key and gets the show's TheTVDB number, season and episode,
   never file names.

## Folders in other places

If your library isn't inside the videos folder, attach it beside that folder. In `compose.yml`, take away the `#` before the example
that ends in `/library/Plex`, set `source` to where your folder is, and give it any name after `/library/`. Then run
`docker compose up -d`. You can add more lines like it.

- The app lists each one by its name when you choose a folder. Fix names works in them too.

  ![Choosing the Finished folder, with Plex listed beside the videos folder](../docs/pictures/folders.jpg)

- As Finished, choose the folder that holds your TV Shows and Movies folders. Attach that one, not each of the two by itself.
- Moving a file from one attached folder to another copies it first, even on the same drive. Inside one folder it takes a moment.
- Keep the name after `/library/` once you use it. Under another name the app matches the files again, and can't undo what it
  did there before.
- `/library` itself is only a place inside the container, so nothing can be saved there.

## Update

    docker compose pull && docker compose up -d

To stay on one version, add `VERSION=` with its number to `.env`.

## Good to know

- **It doesn't start?** `docker compose logs` says why, such as a folder that the app's user can't write to.
- **Backups:** back up `data`. Keep `secret` out of it: it holds what unlocks your saved keys. Without it, you enter the keys again.
- **Forgot the password?** Run `docker compose exec mediasleuthid reset-password`.
- **A drive that was away:** connect it, then run `docker compose restart`.
- **Your own reverse proxy:** set `GATEWAY=proxy` and your name for the app in `HOSTS`. The proxy must provide https, pass on the
  `Host` header, and set `X-Forwarded-Proto` itself. In `compose.yml`, change the port to `127.0.0.1:8484:8484`, or let only the proxy
  reach it, because the app then speaks plain http.

This product uses the TMDB API but is not endorsed or certified by TMDB.
