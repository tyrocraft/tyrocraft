"""The Studio that ``scripts/fuzz_api.sh`` tests: a project with runs, a schedule and an open request.

python scripts/fuzz_api_server.py FOLDER   # writes its address to FOLDER/url
"""

import json
import shutil
import socket
import sys
import time
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_framework.application import runs, schedules  # noqa: E402
from agent_framework.application.project_settings import (  # noqa: E402
    StudioSettings,
    save_settings,
)
from agent_framework.dry_run import DryRunClient  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402

folder = Path(sys.argv[1])
templates = ROOT / "agent_framework" / "workflows" / "templates"
(folder / "workflows").mkdir()
examples = {}
for name in ("single_task_summary.json", "expense_approval.json"):
    shutil.copy(templates / name, folder / "workflows" / name)
    definition = json.loads((templates / name).read_text(encoding="utf-8"))
    examples[name] = definition["workflow_input"]["examples"][0]
save_settings(folder / "studio.json", StudioSettings(store="s.sqlite", workflows="workflows"))
app = create_app(settings_path=folder / "studio.json", llm_client=DryRunClient())  # type: ignore[arg-type]
ctx = app.state.ctx
runs.start_run(ctx, "single_task_summary.json", examples["single_task_summary.json"], dry_run=True)
waiting = str(runs.start_run(ctx, "expense_approval.json", examples["expense_approval.json"]))
while runs.get_run(ctx, waiting).status in ("queued", "running"):
    time.sleep(0.05)
example = examples["single_task_summary.json"]
schedule = {"workflow_file": "single_task_summary.json", "cron": "0 9 * * 1", "input": example}
schedules.create_schedule(ctx, schedule)

listening = socket.socket()
listening.bind(("127.0.0.1", 0))
(folder / "url").write_text(f"http://127.0.0.1:{listening.getsockname()[1]}")
uvicorn.Server(uvicorn.Config(app, log_level="error")).run(sockets=[listening])
