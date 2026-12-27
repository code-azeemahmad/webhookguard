# PostgreSQL's own tools, the same version as the server, plus restic. Built on the server from
# pinned images; downloads nothing else (ADR-049).
FROM restic/restic:0.20.0@sha256:93999df80d4ac6cb148e82d2ef1fe6a81996f17ff535e772723538211b31555a AS restic

FROM postgres:16-alpine@sha256:5f667e716d3899b935aa34bea216fafc64aab6aa26636dae2db76881b526e614
COPY --from=restic /usr/bin/restic /usr/local/bin/restic
RUN install -d -o postgres -g postgres -m 700 /var/cache/restic /backups
COPY backup.sh /backup.sh
USER postgres
ENTRYPOINT ["/bin/sh", "/backup.sh"]
CMD ["run"]
