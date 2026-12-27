"""The check of the builder's prompts with a model (#653), here with a stand-in for one."""

from typing import Any

import pytest

pytest.importorskip("mcp.client.stdio")  # now: it keeps the stderr of when it is imported

from agent_framework.dry_run import DryRunClient  # noqa: E402
from agent_framework.scripts import check_prompts  # noqa: E402


def test_it_builds_each_task_and_judges_it_with_code(capfd: pytest.CaptureFixture[str]) -> None:
    code = check_prompts.main(
        ["--model", "m", "--only", "Sequence", "--only", "Loop"], DryRunClient()
    )
    head, _, sequence, loop, total = capfd.readouterr().out.splitlines()
    assert head.startswith("| task | valid | dry run | steps | answers |")
    assert sequence.startswith("| Sequence | yes | yes | yes |")
    # The stand-in plans one task node whatever is asked: a step is missing
    assert loop.startswith("| Loop | yes | yes | NO |") and code == 1
    assert total.startswith("| all | 2/2 | 2/2 | 1/2 |")


def test_a_build_that_fails_is_a_row_too(capfd: pytest.CaptureFixture[str]) -> None:
    class Broken(DryRunClient):
        def __init__(self) -> None:
            super().__init__()
            self.chat.completions.create = self._refuse  # type: ignore[method-assign]

        def _refuse(self, **_: Any) -> Any:
            raise RuntimeError("no such | model")

    assert check_prompts.main(["--model", "m", "--only", "Tool"], Broken()) == 1
    row = capfd.readouterr().out.splitlines()[2]
    assert row.startswith("| Tool | – | – | – |") and "no such / model" in row
