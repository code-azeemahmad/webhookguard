#!/bin/bash
# rounds.sh <script> <rounds>: stop while a backup started by "exec" runs; prints trace when wrong
script=$1; bad=0; none=0
for i in $(seq "$2"); do n=wgr-$$-$i
  docker run -d --name "$n" --network none --user 70 --read-only --cap-drop ALL --security-opt no-new-privileges:true --health-cmd "/bin/sh /backup.sh healthy" --health-interval 1s -v "$script:/backup.sh:ro" -v "$S/fake/pg_dump:/fake/pg_dump:ro" --tmpfs /tmp:mode=1777 --tmpfs /c:mode=1777 --tmpfs /pg:mode=1777 --tmpfs /r:mode=1777 \
   -e RESTIC_REPOSITORY=/tmp/repo -e RESTIC_PASSWORD=x -e RESTIC_CACHE_DIR=/c -e PGDATA=/pg wgstop:local >/dev/null
  for _ in $(seq 100); do docker logs "$n" 2>&1 | grep -q "backup_failed" && break; sleep 0.2; done  # no database here
  docker exec -d "$n" sh -c 'PATH=/fake:$PATH sh /backup.sh once'
  ok=; for _ in $(seq 60); do [ -n "$(docker exec "$n" sh -c 'ls /tmp/repo/locks 2>/dev/null')" ] && { ok=1; break; }; sleep 0.2; done; [ -n "$ok" ] || none=$((none+1))
  docker stop -t 30 "$n" >/dev/null; code=$(docker inspect -f '{{.State.ExitCode}}' "$n")
  [ "$code" = 0 ] || { bad=$((bad+1)); echo "round $i code $code"; docker logs "$n" 2>&1 | tail -8; }
  docker rm "$n" >/dev/null
done; echo "$(basename "$script"): $bad of $2 wrong, $none never started"
