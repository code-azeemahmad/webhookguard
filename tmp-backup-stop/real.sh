#!/bin/bash
# real.sh <script> <rounds>: like scripts/production-smoke.sh, with a real database and pg_dump
script=$1; id=wgreal-$$; bad=0; left=0; none=0
IMG=$(grep -oE 'postgres:16-alpine@sha256:[0-9a-f]+' infrastructure/backup/Dockerfile)
docker network create --internal $id >/dev/null; docker volume create $id >/dev/null; docker volume create $id-c >/dev/null
docker run -d --name $id-db --network $id --network-alias postgres -e POSTGRES_PASSWORD=x "$IMG" >/dev/null
until docker exec $id-db psql -h 127.0.0.1 -U postgres -c 'create table if not exists users(id int)' >/dev/null 2>&1; do sleep 0.3; done
docker run -d --name $id-b --network $id --read-only --cap-drop ALL --security-opt no-new-privileges:true --memory 512m \
  --health-cmd "/bin/sh /backup.sh healthy" --health-interval 60s --health-start-period 5s --health-start-interval 1s \
  -v "$script:/backup.sh:ro" -v $id:/backups -v $id-c:/var/cache/restic --tmpfs /tmp:size=64m,uid=70,gid=70 \
  -e TMPDIR=/var/cache/restic -e PGHOST=postgres -e PGUSER=postgres -e PGPASSWORD=x -e PGDATABASE=postgres \
  -e RESTIC_REPOSITORY=/backups/smoke -e RESTIC_PASSWORD=x -e RESTIC_CACHE_DIR=/var/cache/restic wgstop:local >/dev/null
for i in $(seq "$2"); do
  n=$((n+1)); for _ in $(seq 100); do [ "$(docker logs $id-b 2>&1 | grep -c ' backup_done$\| backup_failed$')" -ge "$n" ] && break; sleep 0.2; done
  docker exec $id-b sh /backup.sh once >/dev/null 2>&1
  docker exec -d $id-db psql -U postgres -c "BEGIN; LOCK TABLE users; SELECT pg_sleep(50)"; sleep 0.5
  docker exec -d $id-b sh /backup.sh once
  ok=; for _ in $(seq 60); do [ -n "$(docker exec $id-b ls /backups/smoke/locks)" ] && { ok=1; break; }; sleep 0.${DELAY:-1}; done; [ -n "$ok" ] || none=$((none+1))
  at=$(date +%s); docker stop -t 60 $id-b >/dev/null; code=$(docker inspect -f '{{.State.ExitCode}}' $id-b)
  docker exec $id-db psql -U postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE '%pg_sleep(50)%' AND pid <> pg_backend_pid()" >/dev/null
  lock=$(docker run --rm -v $id:/backups --entrypoint ls wgstop:local /backups/smoke/locks); [ -z "$lock" ] || left=$((left+1))
  if [ "$code" != 0 ] || [ -n "$lock" ]; then bad=$((bad+1)); echo "round $i: code $code, lock ${lock:0:6}"; docker logs --timestamps --since "$at" $id-b 2>&1 | cut -c12-220 | tail -20; fi
  docker run --rm -v $id:/backups --entrypoint sh wgstop:local -c 'rm -f /backups/smoke/locks/*'
  docker start $id-b >/dev/null
done
docker rm -f $id-b $id-db >/dev/null; docker volume rm $id $id-c >/dev/null; docker network rm $id >/dev/null
echo "$(basename "$script"): $bad of $2 wrong, $left left a lock, $none never started"
