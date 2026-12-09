# Running Tenku in a container

Tenku has no sandbox: the model's commands run with your permissions (see the
[security model](security.md)). When you work on a repository you do not trust, or want a task to
run unattended, put the boundary around Tenku itself. A container that sees only your project and a home of its
own is the simplest way.

What this gives you: commands can change the project folder you mount and nothing else on your machine. They cannot
read your home directory, SSH keys, cloud credentials or other repositories. What it does not: the container still
reaches the network (it has to, to reach the model server), so anything in the mounted folder can be sent out, and
whatever
the model writes into the folder is there when you open it on your machine (review it, including `.git/hooks` and
`.git/config`, before running it outside).

## The image

Save this as `Dockerfile` at the root of your checkout of this fork (and add a `.dockerignore` with `.git` and
`.venv`, so the build does not copy them):

```dockerfile
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Built from this checkout (the build context), so the container runs the fork, not upstream
COPY . /src
RUN pip install --no-cache-dir /src

# Tenku's own home (settings, the server's key, sessions) lives in a volume, not in your home directory.
ENV TENKU_HOME=/tenku-home
RUN mkdir -p /tenku-home /work && chmod 777 /tenku-home /work
WORKDIR /work
ENTRYPOINT ["tenku"]
```

Add what your projects need to build and test (`nodejs`, `build-essential`, ...) to the `apt-get install` line, so
the model does not have to install it on every run.

```bash
cd /path/to/tenku && docker build -t tenku .
```

## Reaching the model server

Inside the container, 127.0.0.1 is the container itself, not your machine. Start the server so that it listens on
an address the container can reach, and connect to your machine by the name Docker gives it:

```bash
llama-server -m your-model.gguf --jinja -c 65536 --host 0.0.0.0 --api-key "$(openssl rand -hex 16)"
docker run --rm -it --add-host=host.docker.internal:host-gateway \
    -v "$PWD":/work -v tenku-home:/tenku-home tenku connect host.docker.internal:8080
```

`--host 0.0.0.0` makes the server reachable from your network as well, which is why it gets a key here: give the
same key when `tenku connect` asks, and it is kept in the `tenku-home` volume. Docker Desktop (macOS, Windows) knows
`host.docker.internal` without `--add-host`. A server on another machine is reached at its own address.

Keep the `tenku-home` volume for the container only: do not point an ordinary `tenku` session on your machine at it,
since the container can write to its settings (hooks among them).

## Using it

Everything after the image name goes to `tenku`:

```bash
H=--add-host=host.docker.internal:host-gateway
docker run --rm -it $H -v "$PWD":/work -v tenku-home:/tenku-home tenku          # a session
docker run --rm -it $H -v "$PWD":/work -v tenku-home:/tenku-home tenku -c       # continue it
docker run --rm $H -v "$PWD":/work -v tenku-home:/tenku-home tenku -p "fix the failing test"
```

The server's address and key, the sessions, the folder's trust answer and `/undo` snapshots stay in the
`tenku-home` volume between runs.

- **File ownership (Linux).** The container runs as root, so files it creates in the project belong to root. Add
  `--user "$(id -u):$(id -g)" -e HOME=/tmp` to run as you, and use it on every run with that volume: a volume first
  used as root keeps its sessions root's, and a later run as you cannot write there (`docker volume rm
  tenku-home` starts it again).
- **The project looks empty inside (macOS).** Colima and some other runtimes share only your home directory with
  their VM by default, so a project elsewhere (under `/tmp`, another disk) is mounted as an empty folder. Keep the
  project under your home directory, or add the path to the runtime's mounts.
- **Committing and pushing.** The container has no SSH keys or git credentials, so the model can commit but not
  push. Push from your machine after reading what it did.
- **Do not mount** your home directory, `~/.ssh`, `/var/run/docker.sock` or an SSH agent socket into the container:
  each of them hands back what the container takes away.
