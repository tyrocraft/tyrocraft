"""Tests for the bundled component classes in agent_framework.components."""

import importlib
import inspect
import json
import pkgutil
from typing import List, Type, get_args
from unittest.mock import Mock

import pytest
from openai import OpenAI

import agent_framework.components as components_package
from agent_framework.core import PrebuiltAgentComponent
from agent_framework.core.prebuilt_agent_component import AvailablePrebuiltComponents


def _component_classes() -> List[Type[PrebuiltAgentComponent]]:
    """Every PrebuiltAgentComponent subclass defined in agent_framework.components."""
    classes = []
    for info in pkgutil.iter_modules(components_package.__path__):
        module = importlib.import_module(f"{components_package.__name__}.{info.name}")
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if issubclass(cls, PrebuiltAgentComponent) and cls.__module__ == module.__name__:
                classes.append(cls)
    return sorted(classes, key=lambda cls: cls.__name__)


COMPONENT_CLASSES = _component_classes()


def test_all_bundled_components_are_covered() -> None:
    assert len(COMPONENT_CLASSES) == 17


def test_every_component_has_its_own_bundled_name() -> None:
    names = [cls(Mock(spec=OpenAI)).component_name for cls in COMPONENT_CLASSES]
    assert sorted(names) == sorted(get_args(AvailablePrebuiltComponents))


@pytest.mark.parametrize("component_class", COMPONENT_CLASSES, ids=lambda cls: cls.__name__)
def test_constructor_arguments(component_class: Type[PrebuiltAgentComponent]) -> None:
    """Library users pass these by position too."""
    parameters = inspect.signature(component_class).parameters.values()
    assert [(p.name, p.default) for p in parameters] == [
        ("llm_client", inspect.Parameter.empty),
        ("schema_loader", None),
        ("prompt_loader", None),
        ("max_retries", 3),
        ("llm_parameters", None),
    ]


@pytest.mark.parametrize("component_class", COMPONENT_CLASSES, ids=lambda cls: cls.__name__)
def test_llm_parameters_reach_the_request(component_class: Type[PrebuiltAgentComponent]) -> None:
    client = Mock(spec=OpenAI)
    response = Mock()
    response.choices = [Mock()]
    response.choices[0].message.content = json.dumps({})
    response.usage.total_tokens = 1
    client.chat.completions.create.return_value = response

    component = component_class(client, llm_parameters={"model": "local-model", "temperature": 0.1})
    component._call_llm("Answer in JSON")

    request = client.chat.completions.create.call_args.kwargs
    assert request["model"] == "local-model"
    assert request["temperature"] == 0.1
