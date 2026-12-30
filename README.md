# sonarr-season-mover

<img src="assets/banner.png" alt="sonarr-season-mover">

Moves shows that have finished airing from your "airing" folder to a "finished" folder, **one season at a time**. It uses [Sonarr](https://sonarr.tv) to decide what's finished. It's made for seasonal anime, but works for any show. It's a single Python script with no dependencies, meant to run daily, and it **never deletes anything**.

Pairs well with [anichart-sonarr](https://github.com/SailorMaya/anichart-sonarr), which adds each new season's shows to the airing folder.

## Why

A common setup keeps currently airing shows in one folder, for example because they're encoded or seeded differently, and moves them elsewhere when they're done. Scripts that do this usually look at the folder's **modified date**, which goes wrong easily:

- On Unraid and other merged filesystems, a show's episodes can be spread over several disks, and the folder date only reflects one of them. Shows that are still airing look idle and get moved, or even deleted.
- A show between two cours, or with a new season coming, looks finished.
- Moving files behind Sonarr's back means Sonarr loses track of them, and may download them again.

This script asks Sonarr instead: when each episode aired, what's coming up, what's downloaded, and what's still in the queue.

## What it does

Each run, it checks every show whose Sonarr path is inside one of your airing folders.

**A season is moved when all of these are true:**

- its last aired episode aired at least `WAIT_DAYS` ago (default 14)
- nothing more in that season airs soon. A gap of `BREAK_DAYS` or more (default 45), like a split-cour break, counts as done, and what has aired so far is moved.
- every monitored, aired episode of the season has a file. After `GIVE_UP_DAYS` (default 60) it's moved anyway and the missing episodes are logged.
- nothing for the show is in Sonarr's download queue
- none of its files changed in the last `QUIET_HOURS` (default 48), for example while it's still being encoded

**When a season is moved:**

- its episode files and their sidecar files (subtitles, `.nfo`, thumbnails) move to `<finished folder>/<show folder>/…`, keeping the same layout
- the moved episodes are unmonitored in Sonarr, so it doesn't download them again
- the show itself stays in the airing folder in Sonarr, so **the next season still lands there**

**When the whole show has ended** (Sonarr says *ended* and nothing is upcoming):

- if nothing was moved before, Sonarr moves the whole show folder itself
- otherwise the remaining files are merged into the finished folder, Sonarr is pointed there and rescans, so it tracks every season again

**Safe by design:**

- It never deletes files. It only removes folders that are completely empty after a move.
- It never overwrites. If a file already exists at the destination, it's left alone and reported.
- Episodes are unmonitored in Sonarr before their files move, so a Sonarr error can't leave moved episodes that Sonarr would download again. An error with one show is reported and the other shows still run.
- `--dry-run` shows exactly what it would do.
- Every run logs which shows are waiting and why.

Example output:

```
=== run start (DRY RUN, nothing is moved)
WOULD MOVE  Some Show S01 (break, continues 2027-04-05): 12 file(s) -> /tv/Anime Finished/Some Show
WOULD MOVE  Another Show (ended, whole show)
wait   Third Show: S02: still airing, next episode 2026-12-31
wait   Fourth Show: S01: last episode aired 2026-12-24, waiting 14 days
wait   Fifth Show: S01: 2 aired episode(s) not downloaded yet
=== done: 2 would be moved, 3 waiting, 0 problem(s)
```

## Requirements

- Python 3.8 or newer. It uses only the standard library.
- Sonarr v4 (API v3) and its API key
- It must run somewhere that can see and move the media files, such as the host or a container with the media mounted, as a user allowed to move them.

## Setup

1. Get the script and make a config:

   ```sh
   git clone https://github.com/SailorMaya/sonarr-season-mover.git
   cd sonarr-season-mover
   cp sonarr-season-mover.conf.example sonarr-season-mover.conf
   ```

2. Edit `sonarr-season-mover.conf`:
   - `SONARR_URL` and `SONARR_API_KEY`
   - `SOURCE_DIRS`: your airing folder(s) **as Sonarr sees them**. Separate several with `|`.
   - `FINISHED_DIR`: where finished seasons go, **as Sonarr sees it**. It should be inside one of Sonarr's root folders, so Sonarr can be pointed there when a show ends.
   - If Sonarr runs in Docker and sees the files under a different path than the script does, set `SONARR_ROOT` and `LOCAL_ROOT`. For example, `SONARR_ROOT=/tv` and `LOCAL_ROOT=/mnt/media/tv`.
   - Optionally, the owner and mode for new folders (`DIR_UID`, `DIR_GID`, `DIR_MODE`). On Unraid, use `99`, `100` and `0777`.

3. Do a dry run and read the output carefully:

   ```sh
   ./sonarr-season-mover.py --config sonarr-season-mover.conf --dry-run
   ```

4. When it looks right, set `DRY_RUN=false` and schedule it to run daily (see below).

The log and `state.json`, which tracks shows that already have seasons moved, go to `~/.local/state/sonarr-season-mover/`, or to `DATA_DIR` if you set it. Keep `state.json`: it's how the script knows to merge a show's remaining files and repoint Sonarr when the show ends.

## Running it daily

**systemd timer:** copy `examples/sonarr-season-mover.service` and `.timer`, adjust the paths and the user, then:

```sh
systemctl --user enable --now sonarr-season-mover.timer
```

**cron:**

```cron
0 7 * * * /path/to/sonarr-season-mover.py --config /path/to/sonarr-season-mover.conf
```

**Unraid (User Scripts plugin):** put the script and your config in `/mnt/user/appdata/sonarr-season-mover/`. Then add a new user script with the contents of `examples/unraid-user-script.sh`, which includes example Unraid settings, and schedule it *Daily*. When something is moved or there's a problem, you get an Unraid notification.

## Good to know

- **Monitoring:** after a season is moved, its episodes are unmonitored, and the season too if nothing more airs in it. That stops Sonarr re-downloading files it can no longer see in the airing folder. Make sure your media server's library includes the finished folder too.
- **Specials (season 0)** are never moved on their own. They move with the show when it ends.
- **Sequels as separate TVDB entries:** some shows get a new TVDB series per season. Each is handled as its own show and moves as a whole when it ends.

## Credits

Made by [SailorMaya](https://github.com/SailorMaya) together with [Claude](https://claude.com/claude-code) (Anthropic), which wrote much of the code.

## License

[MIT](LICENSE)
