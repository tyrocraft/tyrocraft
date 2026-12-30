# Running it as a service

How to run the Studio and its workers for a team or all the time, who can reach them, and how to back up, upgrade and go back.

The Studio asks everybody to [log in](access.md). Other machines should reach it over HTTPS only, through a proxy, as tokens and sessions could be read on the way otherwise.

## Container

```bash
docker build -t tyrocraft .
mkdir -p ~/tyrocraft-key && (umask 077 && openssl rand -hex 32 > ~/tyrocraft-key/store.key)
sudo chown 10001 ~/tyrocraft-key/store.key   # the user in the image, who has to read it
docker run --rm -p 127.0.0.1:8765:8765 -v tyrocraft:/data \
  -v ~/tyrocraft-key/store.key:/run/secrets/tyrocraft_store_key:ro \
  -e OPENAI_API_KEY tyrocraft
```

**Keep a copy of `store.key`, but not with the data.** The [store is encrypted](stores.md#encrypted-stores) with it, and nobody can read the data without it. The image doesn't start without a key. To enter it in the browser at each start instead, leave out the file and set `-e TYROCRAFT_STORE_KEY=`: the log shows the link. To keep the data unencrypted, name the store: `docker run ... tyrocraft studio --host 0.0.0.0 --store sqlite:////data/studio.sqlite --assets store`. A volume of an earlier version keeps its unencrypted store and needs no key.

The log (`docker logs`) shows a link that logs you in once, as super admin; `docker exec CONTAINER tyrocraft users link NAME --settings /data/studio.json` makes another. Then add users with `tyrocraft users add` in the same way.

The image runs the Studio as a user without rights, and keeps everything in the volume `/data`: the store `studio.sqlite` with runs, workflows, prompts and settings, and `access.sqlite` with the users. Give the address of the model server in **Settings** > **Project**; from inside a container, a server on the same machine is `http://host.docker.internal:8000/v1`, not `localhost`.

**Stopping it** (`docker stop`, SIGTERM or Ctrl-C, also without a container) hands its runs back to the queue, and they go on once a Studio or worker runs again. Then requests in progress have 3 seconds to finish, before they are cut off and the log shows an error for them. What such a request started may still have happened, or only a part of it, so look before you repeat it. MCP calls that wait for something may end at once. Runs in [workers of their own](#the-studio-and-workers-apart) go on, but can't call the Studio's MCP server meanwhile.

## Behind the login of your organisation

A proxy such as oauth2-proxy, Authelia or nginx can log people in, with multi-factor authentication if it has that, and pass their name on:

```bash
tyrocraft studio --allowed-host studio.example.com --allowed-host studio-api.example.com \
  --trusted-proxy 127.0.0.1 --user-header Remote-User
```

This configuration of nginx was tried with it (without the certificates). The second server is for commands and MCP clients, which send a [token](access.md#commands-programs-and-mcp-clients) instead:

```nginx
server {
    listen 443 ssl;  # with ssl_certificate and ssl_certificate_key
    server_name studio.example.com;
    auth_basic "Studio";
    auth_basic_user_file /etc/nginx/studio-users;
    location / {
        proxy_pass http://127.0.0.1:8765;
        proxy_set_header Host $host;
        proxy_set_header Remote-User $remote_user;  # replaces what a client sends
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;  # for the live updates
    }
}
server {
    listen 443 ssl;
    server_name studio-api.example.com;
    location ~ ^/(api|mcp) {
        proxy_pass http://127.0.0.1:8765;
        proxy_set_header Host $host;
        proxy_set_header Remote-User "";  # removes it
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
    }
}
```

- **The proxy must replace or remove the header** in everything that clients send. Otherwise they can be whoever they like.
- **Nobody else may reach the Studio from the proxy's address.** Whoever can, such as every account of the computer with `--trusted-proxy 127.0.0.1`, can log in as anybody. Give the proxy a computer or container of its own if others use this one. The Studio refuses the header from every other address.
- The proxy says who somebody is, not what they may do: [add them as users](access.md#users-and-roles) with the name that it sends. A name without a user, or a disabled one, gets 403.
- `--trusted-proxy` takes single addresses only. A container needs a fixed one.
- Changes that need a [confirmation](access.md#settings-and-files) still ask for a personal token. Only who isn't super admin creates [tokens](access.md#tokens) without one: there, your organisation's login is all that protects them, so let it ask often enough.

## The Studio and workers apart

Runs go on while the Studio restarts if workers of their own execute them:

```yaml
services:
  studio:
    image: tyrocraft
    command: [studio, --host, 0.0.0.0, --settings, /data/studio.json, --no-worker]
    ports: ["127.0.0.1:8765:8765"]
    volumes: [data:/data]
    secrets: [tyrocraft_store_key]
  worker:
    image: tyrocraft
    command: [worker, --settings, /data/studio.json]
    depends_on: {studio: {condition: service_healthy}}  # it creates the project of a new volume
    secrets: [tyrocraft_store_key]
    environment: [OPENAI_API_KEY]
    healthcheck: {disable: true}
    volumes: [data:/data]
    stop_grace_period: 30s
    deploy: {replicas: 1}
volumes:
  data:
secrets:
  tyrocraft_store_key: {file: ~/tyrocraft-key/store.key}
```

- All of them share one store: with SQLite **on a local disk of one machine**, as its locks don't work reliably on network drives, or in PostgreSQL for [workers on several machines](#workers-on-several-machines).
- SIGTERM hands a worker's runs back, and another one goes on with them. If a worker dies, that happens after its lease (30 seconds).

### Workers on several machines

Keep the project in [PostgreSQL](stores.md#postgresql). Each machine then needs only:

- a folder with the same `studio.json`, which names the store. It may be empty otherwise: settings, workflows, users and groups are in the database. Workers make the groups' folders themselves.
- `TYROCRAFT_STORE_PASSWORD`, and the keys that the workflows use, such as `OPENAI_API_KEY`
- `TYROCRAFT_MCP_URL=https://studio.example.com/mcp`, if workflows use the framework's own tools: the Studio's address as this machine reaches it
- a clock that is right within a few seconds, as from NTP

Then run `tyrocraft worker --settings studio.json`. The workers share the runs. If one dies, another one goes on with its runs after 30 seconds.

In the container, add `TYROCRAFT_STORE_PASSWORD=file:/run/secrets/store_password` with a secret of that name, and write `studio.json` into the volume before the first start. Without it, the container uses encrypted SQLite and needs no database.

## Health

`GET /health` answers 200 with `{"status": "ok"}`, or 503 if the store can't be read, or if its file was deleted or replaced since the Studio opened it: restart the Studio then. It says nothing about the model server: runs that need it fail with the reason.

## Backup, upgrade, and going back

- **Back up** the store while it is in use with `tyrocraft store backup backup.sqlite` ([details](stores.md#backup)), and `access.sqlite` the same way if there is one. Keep `studio.json`, if there is one, with them. To restore, stop everything and put them back.
- **Upgrade:** back up, stop the Studio and all workers, start the new version. It upgrades the store if its [format](stores.md#format-version) changed.
- **Going back:** an older version refuses a store of a newer format. Restore the backup.
- Without a container, run the same two commands (`tyrocraft studio --no-worker`, `tyrocraft worker`) as services of your system, with the same `--settings`.
