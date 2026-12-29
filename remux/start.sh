#!/bin/sh
# Starts the converter as whoever owns the recordings folder (DVR_DIR), so the recordings are theirs
# to move and delete. A folder Docker just made is root's: that one is given to nobody. Root is only
# for finding that out.
dir=${DVR_DIR:-/dvr}
if [ "$(id -u)" = 0 ]; then
  mkdir -p "$dir"
  uid=$(stat -c %u "$dir") gid=$(stat -c %g "$dir")
  if [ "$uid" = 0 ]; then
    uid=65534 gid=65534
    chown "$uid:$gid" "$dir" || echo "start: couldn't give $dir to nobody; recordings may not save" >&2
  fi
  export HOME=/nonexistent
  exec setpriv --reuid "$uid" --regid "$gid" --clear-groups python3 /app/server.py
fi
exec python3 /app/server.py
