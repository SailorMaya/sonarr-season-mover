#!/usr/bin/env python3
"""Sonarr season mover: move anime (or any show) that has finished airing from
your "airing" folder(s) to a "finished" folder, one season at a time.

It asks Sonarr what has aired, instead of guessing from folder dates. It NEVER
deletes anything.

A SEASON is moved when all of these are true:
  - its last aired episode aired at least WAIT_DAYS ago
  - nothing more in that season airs soon (a gap of BREAK_DAYS or more,
    like a split-cour break, counts as done: what has aired so far moves)
  - every monitored, aired episode of the season has a file
    (after GIVE_UP_DAYS it is moved anyway; missing episodes are logged)
  - nothing for the show is in Sonarr's download queue
  - none of its files changed in the last QUIET_HOURS (e.g. still encoding)
The moved episodes are unmonitored in Sonarr, so it doesn't download them
again. The show stays in the airing folder in Sonarr, so the next season still
lands there.

When the WHOLE SHOW has ended (Sonarr: ended, nothing upcoming), the rest is
moved too and Sonarr is pointed at the finished folder, so it tracks every
season again.

Settings come from a config file (--config FILE, KEY=VALUE lines) and/or
environment variables; environment variables win. See sonarr-season-mover.conf.example.

  sonarr-season-mover.py [--config FILE] [--dry-run]
"""
import argparse, errno, json, os, re, shutil, subprocess, sys, time
import urllib.error, urllib.request
from datetime import datetime, timedelta, timezone

DEFAULTS = {
    "SONARR_URL": "http://localhost:8989",
    "SONARR_API_KEY": "",          # or SONARR_CONFIG: path to Sonarr's config.xml
    "SONARR_CONFIG": "",
    "DRY_RUN": "false",
    # folders as SONARR sees them
    "SOURCE_DIRS": "",             # required: airing folder(s), separated by |
    "FINISHED_DIR": "",            # required: where finished seasons go
    # if this script sees the files under another path than Sonarr (Docker):
    "SONARR_ROOT": "",             # e.g. /tv          (Sonarr's path)
    "LOCAL_ROOT": "",              # e.g. /mnt/media/tv (the same folder here)
    # when a season counts as finished
    "WAIT_DAYS": "14",
    "BREAK_DAYS": "45",
    "GIVE_UP_DAYS": "60",
    "QUIET_HOURS": "48",
    # new folders: owner and mode (empty = leave as created)
    "DIR_UID": "",
    "DIR_GID": "",
    "DIR_MODE": "",                # octal, e.g. 0775
    "DATA_DIR": "",                # log + state; default ~/.local/state/sonarr-season-mover
    "NOTIFY": "auto",              # auto = Unraid notifications when running on Unraid; false = off
}

UNRAID_NOTIFY = "/usr/local/emhttp/webGui/scripts/notify"
C = {}
LOG = None
DRY = False
NOW = datetime.now(timezone.utc)
moved, waiting, problems = [], [], []


def load_config(path):
    c = dict(DEFAULTS)
    if path:
        for n, line in enumerate(open(path), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                sys.exit(f"{path}:{n}: expected KEY=VALUE")
            k, v = line.split("=", 1)
            v = v.strip()
            q = re.match(r"""^(["'])(.*?)\1\s*(#.*)?$""", v)
            v = q.group(2) if q else v.split(" #")[0].strip()   # a quoted value may contain " #"
            c[k.strip()] = v
    for k in DEFAULTS:
        if k in os.environ:
            c[k] = os.environ[k]
    return c


def yes(key):
    return str(C[key]).strip().lower() in ("1", "true", "yes", "on")


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M} {msg}"
    print(line, flush=True)
    if LOG:
        LOG.write(line + "\n")
        LOG.flush()


def notify(subject, desc, importance="normal"):
    if C["NOTIFY"].lower() in ("auto", "unraid", "true") and os.access(UNRAID_NOTIFY, os.X_OK):
        subprocess.run([UNRAID_NOTIFY, "-e", "Sonarr season mover", "-s", subject, "-d", desc,
                        "-i", importance], check=False)


# ---- Sonarr ---------------------------------------------------------------
def sonarr_key():
    if C["SONARR_API_KEY"]:
        return C["SONARR_API_KEY"]
    if C["SONARR_CONFIG"]:
        m = re.search(r"<ApiKey>(.+?)</ApiKey>", open(C["SONARR_CONFIG"]).read())
        if m:
            return m.group(1)
    sys.exit("Set SONARR_API_KEY (Sonarr > Settings > General) or SONARR_CONFIG (path to its config.xml)")


def api(method, path, body=None):
    req = urllib.request.Request(C["SONARR_URL"].rstrip("/") + "/api/v3" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Api-Key": C["_KEY"], "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read() or "null")


# ---- paths and files --------------------------------------------------------
def to_local(p):
    """Sonarr's path -> the path this script sees."""
    sr, lr = C["SONARR_ROOT"].rstrip("/"), C["LOCAL_ROOT"].rstrip("/")
    if sr and (p == sr or p.startswith(sr + "/")):
        return lr + p[len(sr):]
    return p


def parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None


def load_state():
    try:
        return json.load(open(C["_STATE"]))
    except FileNotFoundError:
        return {}


def save_state(state):
    if DRY:
        return
    tmp = C["_STATE"] + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, C["_STATE"])


def make_dirs(path):
    missing = []
    while not os.path.isdir(path):
        missing.append(path)
        path = os.path.dirname(path)
    for p in reversed(missing):
        os.mkdir(p)
        if C["DIR_UID"] or C["DIR_GID"]:
            os.chown(p, int(C["DIR_UID"] or -1), int(C["DIR_GID"] or -1))
        if C["DIR_MODE"]:
            os.chmod(p, int(C["DIR_MODE"], 8))


def sidecars(local_file, episode_files=()):
    """Subtitles, .nfo, thumbnails etc. that belong to an episode file. Never another
    episode file ("Show 01.mkv" would otherwise claim "Show 01.5.mkv")."""
    d, base = os.path.split(local_file)
    stem = os.path.splitext(base)[0]
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return [p for p in (os.path.join(d, f) for f in names
                        if f != base and f.startswith(stem) and f[len(stem):len(stem) + 1] in (".", "-"))
            if p not in episode_files]


def newest_age(paths):
    newest = 0
    for p in paths:
        try:
            newest = max(newest, os.stat(p).st_mtime)
        except OSError:
            pass
    return time.time() - newest if newest else None


def move_file(src, src_root, dst_root):
    """Move src to the same relative place under dst_root. Never overwrites."""
    dst = os.path.join(dst_root, os.path.relpath(src, src_root))
    if os.path.exists(dst):
        problems.append(f"not moved, already exists: {dst}")
        return False
    if not DRY:
        make_dirs(os.path.dirname(dst))
        try:
            os.rename(src, dst)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            shutil.move(src, dst)
    return True


def remove_empty_dirs(root, keep_root=False):
    """Only removes directories that are completely empty."""
    if DRY:
        return
    for d, _, _ in sorted(os.walk(root), key=lambda x: -len(x[0])):
        if keep_root and d == root:
            continue
        try:
            os.rmdir(d)
        except OSError:
            pass


# ---- logic ------------------------------------------------------------------
def check_season(season, eps, files, all_files=()):
    """Return (ok, text). text is the wait reason, or a note when ok."""
    wait = timedelta(days=int(C["WAIT_DAYS"]))
    brk = timedelta(days=int(C["BREAK_DAYS"]))
    give_up = timedelta(days=int(C["GIVE_UP_DAYS"]))
    tag = f"S{season:02d}"
    se = [e for e in eps if e["seasonNumber"] == season]
    dated = [(e, parse(e.get("airDateUtc"))) for e in se]
    aired = [(e, d) for e, d in dated if d and d <= NOW]
    if not aired:
        return False, f"{tag}: nothing aired yet"
    last = max(d for _, d in aired)
    since = NOW - last
    future = sorted(d for _, d in dated if d and d > NOW)
    if future and future[0] - last < brk:
        return False, f"{tag}: still airing, next episode {future[0]:%Y-%m-%d}"
    if since < wait:
        return False, f"{tag}: last episode aired {last:%Y-%m-%d}, waiting {wait.days} days"
    undated = [e for e, d in dated if not d]
    if undated and since < give_up:
        return False, f"{tag}: {len(undated)} episode(s) without an air date yet"
    missing = [e for e, _ in aired if e["monitored"] and not e["hasFile"]]
    if missing and since < give_up:
        return False, f"{tag}: {len(missing)} aired episode(s) not downloaded yet"
    paths = [p for f in files for p in [f] + sidecars(f, all_files)]
    age = newest_age(paths)
    if age is not None and age < int(C["QUIET_HOURS"]) * 3600:
        return False, f"{tag}: files changed {age / 3600:.0f}h ago (still encoding?)"
    notes = []
    if missing:
        notes.append(f"{len(missing)} episode(s) missing")
    if future:
        notes.append(f"break, continues {future[0]:%Y-%m-%d}")
    return True, ", ".join(notes)


def run():
    sources = [s.strip().rstrip("/") for s in C["SOURCE_DIRS"].split("|") if s.strip()]
    finished = C["FINISHED_DIR"].rstrip("/")
    if not sources or not finished:
        sys.exit("Set SOURCE_DIRS and FINISHED_DIR (see sonarr-season-mover.conf.example)")
    try:
        series = api("GET", "/series")
        queue = api("GET", "/queue?pageSize=10000&includeUnknownSeriesItems=false")
    except Exception as e:
        log(f"ERROR: Sonarr not reachable at {C['SONARR_URL']}: {e}")
        notify("Sonarr season mover failed", f"Sonarr not reachable: {e}", "warning")
        sys.exit(1)
    in_queue = {r.get("seriesId") for r in queue.get("records", [])}
    state = load_state()

    for s in sorted(series, key=lambda x: x["title"].lower()):
        try:
            process_series(s, sources, finished, in_queue, state)
        except urllib.error.HTTPError as e:       # one show's problem shouldn't stop the others
            problems.append(f"{s['title']}: Sonarr API error HTTP {e.code}: {e.read()[:300]!r}")
        except Exception as e:
            problems.append(f"{s['title']}: error: {e!r}")
        finally:
            save_state(state)


def process_series(s, sources, finished, in_queue, state):
    path = s["path"].rstrip("/")
    if not any(path.startswith(src + "/") for src in sources):
        return
    sid, title = s["id"], s["title"]
    local_path = to_local(path)
    dest = finished + "/" + os.path.basename(path)
    local_dest = to_local(dest)
    known = str(sid) in state
    if not os.path.isdir(local_path) and not known:
        return
    efs = [f for f in api("GET", f"/episodefile?seriesId={sid}")
           if to_local(f["path"]).startswith(local_path + "/")]
    if not efs and not known:
        return                     # nothing of ours to move
    if sid in in_queue:
        waiting.append(f"{title}: still downloading")
        return
    eps = api("GET", f"/episode?seriesId={sid}")
    by_season = {}
    for f in efs:
        by_season.setdefault(f["seasonNumber"], []).append(to_local(f["path"]))
    all_files = {p for fl in by_season.values() for p in fl}
    checks = {n: check_season(n, eps, fl, all_files) for n, fl in sorted(by_season.items()) if n > 0}
    ended = s["status"] == "ended" and not s.get("nextAiring")

    if ended:
        not_ready = [txt for ok, txt in checks.values() if not ok]
        if not_ready:
            waiting.extend(f"{title}: {t}" for t in not_ready)
            return
        note = "; ".join(f"S{n:02d} {t}" for n, (ok, t) in checks.items() if t)
        note = f" ({note})" if note else ""
        if not os.path.exists(local_dest) and not known:
            # Simple case: let Sonarr move the whole folder.
            if not DRY:
                s["path"] = dest
                api("PUT", f"/series/{sid}?moveFiles=true", s)
            log(f"{'WOULD MOVE' if DRY else 'MOVED'}  {title} (ended, whole show){note}")
        else:
            # Earlier seasons are already in the finished folder: merge the
            # rest in, then point Sonarr at the finished folder and rescan.
            n = 0
            if os.path.isdir(local_path):
                for d, _, names in os.walk(local_path):
                    for name in names:
                        n += move_file(os.path.join(d, name), local_path, local_dest)
                remove_empty_dirs(local_path)
            if not DRY:
                s["path"] = dest
                api("PUT", f"/series/{sid}?moveFiles=false", s)
                api("POST", "/command", {"name": "RescanSeries", "seriesId": sid})
                state.pop(str(sid), None)
            log(f"{'WOULD MOVE' if DRY else 'MOVED'}  {title} (ended, last {n} file(s), "
                f"Sonarr now points at the finished folder){note}")
        moved.append(title + note)
        return

    # Still airing / more seasons coming: move each finished season.
    done = []
    for n, (ok, txt) in checks.items():
        if not ok:
            waiting.append(f"{title}: {txt}")
            continue
        season_files = {x["id"] for x in efs if x["seasonNumber"] == n}
        ep_ids = [e["id"] for e in eps if e["seasonNumber"] == n and e.get("hasFile")
                  and e.get("episodeFileId") in season_files]
        season_over = not any((parse(e.get("airDateUtc")) or NOW) >= NOW
                              for e in eps if e["seasonNumber"] == n)
        # unmonitor BEFORE moving: if Sonarr fails here nothing has moved yet, while
        # files moved away from still-monitored episodes would be downloaded again
        if not DRY and ep_ids:
            api("PUT", "/episode/monitor", {"episodeIds": ep_ids, "monitored": False})
        done.append((n, season_over))
        if not DRY:                       # recorded before the move, so a crash halfway is still known
            entry = state.setdefault(str(sid), {"title": title, "dest": dest, "seasons": []})
            entry["seasons"] = sorted(set(entry["seasons"]) | {n})
            save_state(state)
        count = 0
        for f in by_season[n]:
            for p in [f] + sidecars(f, all_files):
                count += move_file(p, local_path, local_dest)
        label = f"{title} S{n:02d}" + (f" ({txt})" if txt else "")
        log(f"{'WOULD MOVE' if DRY else 'MOVED'}  {label}: {count} file(s) -> {dest}")
        moved.append(label)
    if done:
        remove_empty_dirs(local_path, keep_root=True)   # e.g. an emptied "Season 01" folder
    if done and not DRY:
        over = {n for n, o in done if o}
        if over:
            fresh = api("GET", f"/series/{sid}")
            for season in fresh["seasons"]:
                if season["seasonNumber"] in over:
                    season["monitored"] = False
            api("PUT", f"/series/{sid}?moveFiles=false", fresh)
        api("POST", "/command", {"name": "RescanSeries", "seriesId": sid})


def main():
    global C, LOG, DRY
    ap = argparse.ArgumentParser(description="Move finished seasons from airing to finished folders, using Sonarr.")
    ap.add_argument("--config", "-c", help="config file with KEY=VALUE lines")
    ap.add_argument("--dry-run", "-n", action="store_true", help="only show what would be moved")
    a = ap.parse_args()
    C = load_config(a.config)
    if a.dry_run:
        C["DRY_RUN"] = "true"
    DRY = yes("DRY_RUN")
    data = os.path.expanduser(C["DATA_DIR"] or os.path.join(
        os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")), "sonarr-season-mover"))
    os.makedirs(data, exist_ok=True)
    C["_STATE"] = os.path.join(data, "state.json")
    LOG = open(os.path.join(data, "sonarr-season-mover.log"), "a")
    C["_KEY"] = sonarr_key()

    log(f"=== run start{' (DRY RUN, nothing is moved)' if DRY else ''}")
    try:
        run()
    except urllib.error.HTTPError as e:
        problems.append(f"Sonarr API error HTTP {e.code}: {e.read()[:300]!r}")
    except Exception as e:
        problems.append(f"error: {e!r}")
    for w in waiting:
        log(f"wait   {w}")
    for p in problems:
        log(f"PROBLEM {p}")
    log(f"=== done: {len(moved)} {'would be ' if DRY else ''}moved, {len(waiting)} waiting, {len(problems)} problem(s)")
    if not DRY:
        if moved:
            notify(f"Moved {len(moved)} finished season(s)/show(s)", ", ".join(moved)[:900])
        if problems:
            notify("Sonarr season mover: check the log", "; ".join(problems)[:900], "warning")


if __name__ == "__main__":
    main()
