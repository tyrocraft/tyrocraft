"""Workflow definitions as BPMN files, and back (#506)."""

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple
from xml.etree import ElementTree

import pytest

from agent_framework.application import bpmn as bpmn_uc
from agent_framework.application.context import AppContext
from agent_framework.bpmn_export import _NAMESPACES, ChangedDiagram, from_bpmn, to_bpmn
from agent_framework.core.bpmn import BpmnError
from agent_framework.tests.test_bpmn import INVOICE

ROOT = Path(__file__).resolve().parents[1]
BUNDLED = [
    path
    for path in sorted([*ROOT.glob("workflows/**/*.json"), *ROOT.glob("examples/**/*.json")])
    if "nodes" in json.loads(path.read_text(encoding="utf-8"))
]


def node(node_id: str, node_type: str = "task", *after: str, **more: Any) -> Dict[str, Any]:
    return {"node_id": node_id, "node_type": node_type, "dependencies": list(after), **more}


def workflow(*nodes: Dict[str, Any]) -> Dict[str, Any]:
    return {"workflow_id": "test", "workflow_name": "Test", "nodes": list(nodes)}


def flows(xml: str) -> List[Tuple[str, str, str]]:
    """(source, target, label) of each flow."""
    found = ElementTree.fromstring(xml).iterfind(".//bpmn:sequenceFlow", _NAMESPACES)
    return [(f.get("sourceRef", ""), f.get("targetRef", ""), f.get("name", "")) for f in found]


def kinds(xml: str) -> Dict[str, str]:
    process = ElementTree.fromstring(xml).find("bpmn:process", _NAMESPACES)
    assert process is not None
    return {e.get("id", ""): str(e.tag).rpartition("}")[2] for e in process.iter() if e.get("id")}


@pytest.mark.parametrize("path", BUNDLED, ids=lambda p: p.stem)
def test_every_bundled_workflow_comes_back_the_same(path: Path) -> None:
    definition = json.loads(path.read_text(encoding="utf-8"))
    xml = to_bpmn(definition)
    assert from_bpmn(xml) == definition
    root = ElementTree.fromstring(xml)
    drawn = [s.get("bpmnElement") for s in root.iter() if s.get("bpmnElement")]
    assert len(set(drawn)) == len(drawn)
    assert {n["node_id"] for n in definition["nodes"]} <= set(drawn)
    elements = kinds(xml)
    for source, target, _ in flows(xml):
        assert source in elements and target in elements


@pytest.mark.parametrize("path", BUNDLED, ids=lambda p: p.stem)
def test_elements_side_by_side_do_not_overlap(path: Path) -> None:
    root = ElementTree.fromstring(to_bpmn(json.loads(path.read_text(encoding="utf-8"))))
    boxes = {}
    for shape in root.iterfind(".//bpmndi:BPMNShape", _NAMESPACES):
        bounds = shape.find("dc:Bounds", _NAMESPACES)
        assert bounds is not None
        x, y, w, h = (int(bounds.get(k, "")) for k in ("x", "y", "width", "height"))
        boxes[shape.get("bpmnElement")] = (x, y, x + w, y + h)
    for parent in root.iter():
        inside = [
            boxes[e.get("id")]
            for e in parent
            if e.get("id") in boxes and not e.get("attachedToRef")
        ]
        for i, a in enumerate(inside):
            for b in inside[i + 1 :]:
                assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]


def test_branches_meet_again_and_only_direct_dependencies_are_drawn() -> None:
    config = {"condition": "read.output.big == true", "if_true": "approve"}
    xml = to_bpmn(
        workflow(
            node("read"),
            node("big", "conditional", "read", conditional_config=config),
            node("approve", "human"),
            node("book", "task", "read", "big"),
        )
    )
    assert sorted(flows(xml)) == [
        ("Join_big", "book", ""),
        ("Start", "read", ""),
        ("approve", "Join_big", ""),
        ("big", "Join_big", "false"),
        ("big", "approve", "true"),
        ("book", "End", ""),
        ("read", "big", ""),
    ]
    assert kinds(xml)["approve"] == "userTask" and kinds(xml)["big"] == "exclusiveGateway"


def test_groups_loops_child_workflows_and_fallbacks() -> None:
    xml = to_bpmn(
        workflow(
            node("both", "group", group_execution="parallel", group_nodes=["a", "b"]),
            node("a"),
            node("b", error_handling={"fallback_node": "spare"}),
            node("spare"),
            node(
                "each",
                "loop",
                "both",
                loop_config={"condition_type": "for_each", "loop_body": ["c"]},
            ),
            node("c", "workflow"),
        )
    )
    found = kinds(xml)
    assert {k: found[k] for k in ("both", "Join_both", "Error_b", "each", "c")} == {
        "both": "parallelGateway",
        "Join_both": "parallelGateway",
        "Error_b": "boundaryEvent",
        "each": "subProcess",
        "c": "callActivity",
    }
    assert "multiInstanceLoopCharacteristics" in xml
    assert {("Error_b", "spare", ""), ("spare", "Join_b", ""), ("Join_b", "Join_both", "")} <= set(
        flows(xml)
    )
    assert ("Start_each", "c", "") in flows(xml)


def test_call_activities_name_the_called_workflow() -> None:
    definition = workflow(
        node("each", "loop", loop_config={"condition_type": "for_each", "loop_body": ["a"]}),
        node("a", "workflow", workflow_config={"workflow": "a.json"}),
        node("b", "workflow", workflow_config={"workflow": "gone.json"}),
    )
    before, xml = to_bpmn(definition), to_bpmn(definition, called={"a.json": "check_credit"})
    assert "calledElement" not in before
    assert xml.count("calledElement") == 1 and 'id="a" name="a" calledElement="check_credit"' in xml
    assert from_bpmn(before) == from_bpmn(xml) == definition  # files exported earlier still open
    with pytest.raises(ChangedDiagram):
        from_bpmn(xml.replace('"check_credit"', '"check_debit"'))
    assert 'calledElement="check_credit"' in to_bpmn(definition, False, {"a.json": "check_credit"})


def test_the_diagram_alone_has_no_prompts_schemas_and_conditions() -> None:
    config = {"condition": "read.output.secret == 1", "if_true": "act"}
    definition = workflow(
        node("read", name="Read it", agent_component={"system_prompt": "secret prompt"}),
        node("check", "conditional", "read", conditional_config=config),
        node("act"),
    )
    assert "secret prompt" in to_bpmn(definition)
    xml = to_bpmn(definition, configuration=False)
    assert "secret" not in xml and "Read it" in xml
    assert from_bpmn(xml) is None


def test_names_and_descriptions_can_change_the_steps_cannot(tmp_path: Path) -> None:
    definition = workflow(
        node("read", name="Read", description="Reads it"), node("book", "task", "read")
    )
    xml = to_bpmn(definition)
    renamed = xml.replace('name="Read"', 'name="Read the file"').replace(
        ">Reads it<", ">Reads all<"
    )
    renamed = renamed.replace('name="Test"', 'name="Invoices"').replace(
        "<dc:Bounds x=", "<dc:Bounds  x="
    )
    result = from_bpmn(renamed)
    assert result is not None
    assert result["workflow_name"] == "Invoices"
    assert result["nodes"][0] == {
        **definition["nodes"][0],
        "name": "Read the file",
        "description": "Reads all",
    }
    assert result["nodes"][1] == definition["nodes"][1]
    changed = re.sub(
        r'sourceRef="read" targetRef="book"', 'sourceRef="Start" targetRef="book"', xml
    )
    with pytest.raises(ChangedDiagram):
        from_bpmn(changed)
    context = AppContext.from_settings(tmp_path / "status.json")
    content = bpmn_uc.read_bpmn(context, changed)
    assert content.workflow is None and content.execution_plan["subtasks"]
    assert content.warnings[0].startswith("The diagram was changed since it was exported")


def test_other_files() -> None:
    assert from_bpmn(INVOICE) is None
    broken = re.sub(r"(<af:workflow>).*(</af:workflow>)", r"\1[]\2", to_bpmn(workflow(node("a"))))
    with pytest.raises(BpmnError, match="can't be read"):
        from_bpmn(broken)
    with pytest.raises(ValueError, match="can't be drawn|wait for each other"):
        to_bpmn(workflow(node("a", "task", "b"), node("b", "task", "a")))


def test_text_that_xml_cannot_hold() -> None:
    definition = workflow(node("a", name='A\x07 <b> & "c"', description="Bell \x07 \ud800"))
    assert from_bpmn(to_bpmn(definition)) == definition


def test_an_exported_file_can_be_read_after_the_drawing_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    definition = workflow(node("read"), node("book", "task", "read"))
    xml = to_bpmn(definition)
    monkeypatch.setattr("agent_framework.bpmn_export._Drawing", None)
    assert from_bpmn(xml) == definition
    with pytest.raises(BpmnError, match="can't be read"):
        from_bpmn(re.sub(r"<af:diagram>.*</af:diagram>", "", xml))
