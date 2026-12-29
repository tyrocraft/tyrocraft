# Running it as a service

How to run the Studio and its workers for a team or all the time, who can reach them, and how to back up, upgrade and go back.

The Studio asks everybody to [log in](access.md). Other machines should reach it over HTTPS only, through a proxy, as tokens and sessions could be read on the way otherwise.

## Container

```bash
docker build -t tyrocraft .
docker run --rm -p 127.0.0.1:8765:8765 -v tyrocraft:/data \
  -e OPENAI_API_KEY tyrocraft
```

The log (`docker logs`) shows a link that logs you in once, as super admin; `docker exec CONTAINER tyrocraft users link NAME --store sqlite:////data/studio.sqlite` makes another. Then add users with `tyrocraft users add` in the same way.

The image runs the Studio as a user without rights, and keeps everything in the volume `/data`: the store `studio.sqlite` with runs, workflows, prompts and settings, and `access.sqlite` with the users. Give the address of the model server in **Settings** > **Project**; from inside a container, a server on the same machine is `http://host.docker.internal:8000/v1`, not `localhost`.

## The Studio and workers apart

Runs go on while the Studio restarts if workers of their own execute them:

```yaml
services:
  studio:
    image: tyrocraft
    command: [studio, --host, 0.0.0.0, --store, "sqlite:////data/studio.sqlite", --assets, store, --no-worker]
    ports: ["127.0.0.1:8765:8765"]
    volumes: [data:/data]
  worker:
    image: tyrocraft
    command: [worker, --store, "sqlite:////data/studio.sqlite", --assets, store]
    environment: [OPENAI_API_KEY]
    healthcheck: {disable: true}
    volumes: [data:/data]
    stop_grace_period: 30s
    deploy: {replicas: 1}
volumes:
  data:
```

- All of them share one store, which has to be SQLite **on a local disk of one machine**: SQLite's locks don't work reliably on network drives.
- SIGTERM hands a worker's runs back, and another one goes on with them. If a worker dies, that happens after its lease (30 seconds).

## Health

`GET /health` answers 200 with `{"status": "ok"}`, or 503 if the store can't be read, or if its file was deleted or replaced since the Studio opened it: restart the Studio then. It says nothing about the model server: runs that need it fail with the reason.

## Backup, upgrade, and going back

- **Back up** the store while it is in use with `tyrocraft store backup backup.sqlite` ([details](stores.md#backup)), and `access.sqlite` the same way if there is one. Keep `studio.json`, if there is one, with them. To restore, stop everything and put them back.
- **Upgrade:** back up, stop the Studio and all workers, start the new version. It upgrades the store if its [format](stores.md#format-version) changed.
- **Going back:** an older version refuses a store of a newer format. Restore the backup.
- Without a container, run the same two commands (`tyrocraft studio --no-worker`, `tyrocraft worker`) as services of your system, with the same `--store`.
