#!/bin/bash
# Unraid "User Scripts" plugin: add a new script, paste this in, and schedule it
# (for example "Scheduled Daily"). Put sonarr-season-mover.py and your
# sonarr-season-mover.conf in appdata first. Example Unraid config values:
#   SONARR_CONFIG=/mnt/user/appdata/sonarr/config.xml
#   SONARR_ROOT=/tv
#   LOCAL_ROOT=/mnt/user/Media/Anime      (what Sonarr's /tv is on the host)
#   DIR_UID=99  DIR_GID=100  DIR_MODE=0777
#   DATA_DIR=/mnt/user/appdata/sonarr-season-mover
DIR=/mnt/user/appdata/sonarr-season-mover
python3 "$DIR/sonarr-season-mover.py" --config "$DIR/sonarr-season-mover.conf"
