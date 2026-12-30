"""Take the screenshots of the Studio's user guide, for a release.

    python -m tyrocraft.scripts.studio_screenshots

A page asks for a screenshot with a comment on a line of its own, which readers don't see::

    <!-- screenshot: inbox | The Inbox with one open request -->

This script serves a Studio with demo data (no model needed), takes each of :data:`SHOTS`
into the guide's ``images/`` and puts the image, with the comment's text as its alternative
text, on the line below the comment. An image that looks the same as before isn't written
again, so git history only grows with visible changes. Needs the ``studio`` extra, Node.js
and Playwright with a Chromium.
"""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "tyrocraft" / "studio" / "static" / "guide"
WORKFLOW = ROOT / "tyrocraft" / "workflows" / "templates" / "reply_approval.json"
MARKER = re.compile(
    r"^<!-- screenshot: (?P<name>[\w-]+) \| (?P<alt>.+?) -->\n(?:!\[[^\]\n]*\]\([^)\n]*\)\n)?", re.M
)
REPLY = (
    "I'm sorry your order A-100 arrived damaged. We are sending you a replacement today, "
    "and you don't need to return the damaged item."
)


@dataclass(frozen=True)
class Shot:
    """A screenshot: the page (``{waiting}``, ``{done}``, ...: :func:`_seed`'s IDs) and what to do on it."""

    page: str
    clip: str = ""  # CSS selector of the part to show (default: the window)
    click: str = ""  # name of a button to click first
    choose: Tuple[Tuple[str, str], ...] = ()  # (name, value) of selects to choose from
    menu: str = ""  # CSS selector of a menu to open first
    team: bool = False  # of the Studio with a login and several groups


SHOTS: Dict[str, Shot] = {
    "your-name": Shot("/settings", clip=".settings-card"),
    "runs": Shot("/"),
    "inbox": Shot("/inbox"),
    "request": Shot("/escalations/{waiting}"),
    "edit-answer": Shot("/escalations/{waiting}", clip=".answer", click="Edit and approve"),
    "run-panel": Shot("/workflows/reply_approval.json", clip=".run-panel"),
    "run-result": Shot("/runs/{done}"),
    "schedule": Shot(
        "/schedules/new",
        clip=".settings-card",
        choose=(("Workflow", WORKFLOW.name), ("How often", "weekdays")),
    ),
    "new-workflow": Shot("/create?start"),
    "editor": Shot("/workflows/reply_approval.json", click="Edit"),
    "failed-run": Shot("/runs/{rejected_run}"),
    "analytics": Shot("/analytics/reply_approval"),
    "groups": Shot("/", menu="#groups summary", team=True),
    "tokens": Shot("/settings", clip='section[aria-label="Your tokens"]', team=True),
    "members": Shot("/members", team=True),
    "users": Shot("/users", team=True),
}


class _DemoClient:
    """Answers every request with :data:`REPLY`, as a model would."""

    def __init__(self) -> None:
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **_: Any) -> SimpleNamespace:
        message = SimpleNamespace(content=json.dumps({"reply": REPLY}), tool_calls=None)
        usage = SimpleNamespace(prompt_tokens=180, completion_tokens=40, total_tokens=220)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=usage
        )


def _wait_for(check: Any, timeout: float = 30) -> Any:
    deadline = time.monotonic() + timeout
    while not (value := check()):
        if time.monotonic() > deadline:
            raise TimeoutError("The demo Studio didn't get ready")
        time.sleep(0.05)
    return value


def _seed(client: Any) -> Dict[str, str]:
    """Earlier runs for the analytics, then an approved, a rejected and a waiting run;
    the IDs the pages need."""
    example = json.loads(WORKFLOW.read_text(encoding="utf-8"))["workflow_input"]["examples"][0]
    ids: Dict[str, str] = {}
    earlier = [(f"earlier{i}", "reject" if i in (3, 4, 8, 13) else "approve") for i in range(20)]
    last = [("done", "approve"), ("rejected", "reject"), ("waiting", None)]
    for name, action in [*earlier, *last]:
        started = client.post("/api/runs", json={"file": WORKFLOW.name, "input": example})
        started.raise_for_status()
        ids[f"{name}_run"] = run_id = started.json()["run_id"]

        def question(run_id: str = run_id) -> Any:
            found = client.get("/api/escalations", params={"status": "open", "run_id": run_id})
            return found.json()["escalations"]

        escalation = _wait_for(question)[0]["escalation_id"]
        if action is None:
            ids[name] = escalation
            continue
        answer = {"responder": "Sam Lee", "action": action, "idempotency_key": name}
        client.post(f"/api/escalations/{escalation}/resolve", json=answer).raise_for_status()
        _wait_for(
            lambda run_id=run_id: (
                client.get(f"/api/runs/{run_id}").json()["status"] in ("succeeded", "failed")
            )
        )
    ids["done"] = ids["done_run"]
    return ids


@contextmanager
def _served(app: Any) -> Iterator[str]:
    """The app, already started, on a free local port: its URL."""
    import uvicorn

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    # Idle connections stay open: Playwright may reuse one just as the server closes it
    config = uvicorn.Config(app, log_level="warning", lifespan="off", timeout_keep_alive=300)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        _wait_for(lambda: server.started)
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(10)


@contextmanager
def _team_studio(folder: Path) -> Iterator[Tuple[str, Callable[[], str]]]:
    """A Studio with a login and three groups: its URL, and what makes one-time login links."""
    from fastapi.testclient import TestClient

    from tyrocraft.application import access, groups, runs
    from tyrocraft.application.models import PreferencesRequest
    from tyrocraft.application.project_settings import create_served_project
    from tyrocraft.application.roles import acting_as
    from tyrocraft.studio import create_app

    settings = folder / "team" / "studio.json"
    settings.parent.mkdir()
    with _config_folder(folder / "config"):  # a key of its own, not the account's
        create_served_project(settings)
        app = create_app(settings_path=settings, login=True)
        ctx = app.state.ctx
        with TestClient(app):
            access.add_user(ctx, "alex", "super_admin")
            with acting_as(ctx.access.person(ctx.access.user("alex")["user_id"])):
                # Else every page has the notice about the key, with a path that changes
                access.set_preferences(ctx, PreferencesRequest(key_backed_up=True))
            people = {"sales": ("dana", "sam", "kim"), "support": ("lee", "noor")}
            for group, names in people.items():
                groups.create_group(ctx, group)
                project = ctx.groups.open(ctx.groups.find(group))
                for name, role in zip(names, ("admin", "creator", "runner"), strict=False):
                    access.add_user(project, name, role)
            access.set_role(project, "sam", "viewer")
            access.create_token(ctx, "laptop", "alex")
            access.create_token(ctx, "assistant", "alex", 365, "sales", "runner")
            asks = "prebuilt:templates/expense_approval.json"
            example = json.loads(
                (WORKFLOW.parent / "expense_approval.json").read_text(encoding="utf-8")
            )["workflow_input"]["examples"][0]
            run_id = runs.start_run(project, asks, example)
            store = project.run_store()
            _wait_for(lambda: store.count("workflow_escalations", {"run_id": run_id}))
            with _served(app) as url:
                yield url, lambda: access.login_link(ctx, "alex").path


@contextmanager
def _config_folder(folder: Path) -> Iterator[None]:
    """A block in which this account's configuration is in ``folder``."""
    before = os.environ.get("XDG_CONFIG_HOME")
    os.environ["XDG_CONFIG_HOME"] = str(folder)
    try:
        yield
    finally:
        if before is None:
            del os.environ["XDG_CONFIG_HOME"]
        else:
            os.environ["XDG_CONFIG_HOME"] = before


@contextmanager
def _demo_studio(folder: Path) -> Iterator[tuple[str, Dict[str, str]]]:
    """A Studio with demo runs on a free local port: its URL and the demo's IDs."""
    from fastapi.testclient import TestClient

    from tyrocraft.studio import create_app

    workflows = folder / "workflows"
    workflows.mkdir()
    shutil.copy(WORKFLOW, workflows)
    app = create_app(
        folder / "status.sqlite",
        workflows,
        llm_client=_DemoClient(),
        default_model="demo-model",
        login=False,
    )
    # As from this machine: the Studio refuses other names
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 0)) as client:
        ids = _seed(client)
        try:
            with _served(app) as url:
                yield url, ids
        finally:
            cancel = f"/api/runs/{ids['waiting_run']}/cancel"  # or it outlives its store
            client.post(cancel, json={"responder": "Sam Lee"})
            _wait_for(
                lambda: (
                    client.get(f"/api/runs/{ids['waiting_run']}").json()["status"] == "cancelled"
                )
            )


def take(images: Path) -> List[str]:
    """Take every screenshot into ``images``; the names of those that look different now."""
    images.mkdir(parents=True, exist_ok=True)
    seeded_at = time.time()
    with (
        tempfile.TemporaryDirectory() as folder,
        _demo_studio(Path(folder)) as (url, ids),
        _team_studio(Path(folder)) as (team_url, link),
    ):
        shots = {
            name: {
                **asdict(shot),
                "url": f"{team_url}/?group=sales" if shot.team else f"{url}/",
                "login": f"{team_url}{link()}" if shot.team else None,
                "page": shot.page.format(**ids),
            }
            for name, shot in SHOTS.items()
        }
        runs = [run_id for name, run_id in ids.items() if name.endswith("_run")]
        job = {
            "images": str(images),
            "shots": shots,
            "runs": runs,
            "seededAt": seeded_at * 1000,
        }
        done = subprocess.run(
            ["node", str(Path(__file__).with_suffix(".js")), json.dumps(job)],
            stdout=subprocess.PIPE,
            text=True,
            timeout=300,
            check=True,
        )
    changed: List[str] = json.loads(done.stdout)
    return changed


def place(text: str, images: Path) -> str:
    """A page's text with each screenshot that exists on the line below its comment."""

    def replace(match: "re.Match[str]") -> str:
        name, alt = match["name"], match["alt"]
        if name not in SHOTS:
            raise ValueError(f"Unknown screenshot {name!r}: add it to SHOTS")
        comment = f"<!-- screenshot: {name} | {alt} -->\n"
        if not (images / f"{name}.webp").exists():
            return comment
        return f"{comment}![{alt}]({images.name}/{name}.webp)\n"

    return MARKER.sub(replace, text)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.parse_args(argv)
    images = GUIDE / "images"
    for name in take(images):
        print(f"updated: {(images / name).relative_to(ROOT)}.webp")
    for page in sorted(GUIDE.glob("*.md")):
        text = page.read_text(encoding="utf-8")
        if (new := place(text, images)) != text:
            page.write_text(new, encoding="utf-8")
            print(f"updated: {page.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
