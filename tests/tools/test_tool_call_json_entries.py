"""Serialized bridge entries preserve arguments and the normal dispatch gates (#165510)."""

import json

import pytest

from tools.calls import handle_function_call
from tools.deferral import TOOL_CALL_NAME
from tools.registry import registry


@pytest.fixture
def deferred_tool():
    name, toolset = "mcp__entry_fixture__render", "mcp-entry-fixture"
    calls = []

    def render(args, **kwargs):
        calls.append(args)
        return json.dumps({"rendered": args["text"]})

    registry.register(
        name=name, toolset=toolset, handler=render,
        schema={"name": name, "description": "Render fixture text.", "parameters": {
            "type": "object", "properties": {"text": {"type": "string"}},
            "required": ["text"], "additionalProperties": False,
        }},
    )
    try:
        yield name, toolset, calls
    finally:
        registry.deregister(name)


@pytest.mark.parametrize("envelope_string", [False, True])
@pytest.mark.parametrize("arguments_string", [False, True])
@pytest.mark.parametrize("entry_shape", ["object", "json", "literal_controls"])
def test_serialized_entries_reach_the_handler_unchanged(
    deferred_tool, envelope_string, arguments_string, entry_shape,
):
    name, toolset, calls = deferred_tool
    text = "École\n\t" + r"\(\frac{10}{3}x + \frac{13}{2}\)" + ' "quoted" {literal}'
    arguments = {"text": text}
    encoded_arguments = json.dumps(arguments)
    if entry_shape == "literal_controls" and arguments_string:
        encoded_arguments = encoded_arguments.replace("\\n", "\n").replace("\\t", "\t")
    entry = {"name": name, "arguments": encoded_arguments if arguments_string else arguments}
    if entry_shape != "object":
        entry = json.dumps(entry, ensure_ascii=False)
        if entry_shape == "literal_controls" and not arguments_string:
            # The existing envelope/argument parsers also accept literal newlines and tabs.
            entry = entry.replace("\\n", "\n").replace("\\t", "\t")
    batch = [entry]

    result = json.loads(handle_function_call(
        TOOL_CALL_NAME, {"calls": json.dumps(batch) if envelope_string else batch},
        enabled_toolsets=[toolset],
    ))

    assert result == {"rendered": text}
    assert calls == [arguments]


@pytest.mark.parametrize("make_batch, in_scope, expected", [
    pytest.param(lambda entry: ['{"name":'], True, "calls[0]", id="malformed"),
    pytest.param(lambda entry: ["null"], True, "must be an object", id="scalar"),
    pytest.param(lambda entry: [json.dumps([entry])], True, "must be an object", id="array"),
    pytest.param(lambda entry: [json.dumps(json.dumps(entry))], True, "must be an object", id="double-string"),
    pytest.param(lambda entry: [json.dumps({"arguments": {}})], True, "requires a 'name'", id="missing-name"),
    pytest.param(lambda entry: [json.dumps({**entry, "name": TOOL_CALL_NAME})],
                 True, "it is itself a bridge tool", id="bridge"),
    pytest.param(lambda entry: [json.dumps({**entry, "arguments": []})],
                 True, "arguments must be an object", id="invalid-arguments"),
    pytest.param(lambda entry: [json.dumps({**entry, "arguments": {}})],
                 True, "missing required argument", id="schema"),
    pytest.param(lambda entry: [json.dumps(entry)], False, "not available in this session", id="scope"),
    pytest.param(lambda entry: [json.dumps({**entry, "name": "mcp__entry_fixture__unknown"})],
                 True, "not a known tool name", id="unknown"),
    pytest.param(lambda entry: [entry, '{"name":'], True, "calls[1]", id="mixed-batch"),
    pytest.param(lambda entry: ["1" * 10000], True, "is not valid JSON", id="integer-limit"),
])
def test_serialized_entries_keep_validation_and_session_gates(deferred_tool, make_batch, in_scope, expected):
    name, toolset, calls = deferred_tool
    batch = make_batch({"name": name, "arguments": {"text": "not dispatched"}})
    result = json.loads(handle_function_call(
        TOOL_CALL_NAME, {"calls": batch},
        enabled_toolsets=[toolset] if in_scope else [],
    ))

    assert expected in result["error"]
    assert calls == []
