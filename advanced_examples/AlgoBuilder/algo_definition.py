"""Helpers to compose a CQG ALGOBUILDER algo definition.

An AlgoBuilder definition is a tree of JSON objects. Every node describes one algo block:

    {"@type": "<algo message name>", <algo parameters...>, "child": {<next node>}}

- "@type" is the name of the algo parameters message (e.g. "UniformSlicer", "Peg", "Iceberg").
- Parameters use the proto field names, encoded the same way as protobuf JSON
  (timestamps are RFC 3339 strings, e.g. "2026-10-28T14:30:00Z").
- "child" is the next algo block. The last block must be a native exchange order type,
  e.g. {"@type": "Limit"}.

The whole tree is serialized to a string and sent in the ALGO_CQG_json_definition extra attribute
of a WebAPI order whose algo_strategy is "CQG ALGOBUILDER".
"""
import json

from google.protobuf import json_format
from google.protobuf.descriptor import FieldDescriptor

TYPE_KEY = "@type"
CHILD_KEY = "child"
NAME_KEY = "@algo_template_name"

_INT64_TYPES = (FieldDescriptor.CPPTYPE_INT64, FieldDescriptor.CPPTYPE_UINT64)


def native_order(order_type="Limit"):
    """Leaf node: a native exchange order, e.g. "Limit" (priced by the parent algo blocks)."""
    return {TYPE_KEY: order_type}


def algo_node(params, child):
    """Converts an algo parameters message into an AlgoBuilder node with the given child node.

    @param params Algo parameters message, e.g. PegAlgo_pb2.Peg.
    @param child Child node (result of algo_node() or native_order()).
    """
    missing = [f for f in params.FindInitializationErrors() if f != CHILD_KEY]
    if missing:
        raise ValueError(f"{params.DESCRIPTOR.name}: required parameters are not set: {', '.join(missing)}")
    if not isinstance(child, dict) or TYPE_KEY not in child:
        raise ValueError(f"{params.DESCRIPTOR.name}: child must be a node with '{TYPE_KEY}'")

    values = json_format.MessageToDict(params, preserving_proto_field_name=True)
    values.pop(CHILD_KEY, None)
    _int64_strings_to_numbers(params, values)

    node = {TYPE_KEY: params.DESCRIPTOR.name}
    node.update(values)
    node[CHILD_KEY] = child
    return node


def block_names(node):
    """Default display name: the algo blocks of the tree joined with " -> ", e.g. "UniformSlicer -> Peg -> Iceberg"."""
    names = []
    while isinstance(node, dict) and CHILD_KEY in node:
        names.append(node[TYPE_KEY])
        node = node[CHILD_KEY]
    return " -> ".join(names)


def to_json(node, name=None):
    """Serializes the definition tree to the string expected by ALGO_CQG_json_definition.

    @param name Display name of the algo, shown by CQG front ends as "CQG ALGOBUILDER(<name>)".
    Defaults to block_names(node).
    """
    node = dict(node)
    node[NAME_KEY] = name or block_names(node)
    return json.dumps(node, separators=(",", ":"))


def _int64_strings_to_numbers(msg, values):
    # Protobuf JSON writes 64-bit integers as strings; plain JSON numbers are used by CQG front ends.
    for field, value in msg.ListFields():
        if field.name not in values:
            continue
        if field.cpp_type in _INT64_TYPES:
            v = values[field.name]
            values[field.name] = [int(x) for x in v] if isinstance(v, list) else int(v)
        elif field.cpp_type == FieldDescriptor.CPPTYPE_MESSAGE and isinstance(values[field.name], dict) \
                and field.message_type.full_name.startswith("bts."):
            _int64_strings_to_numbers(value, values[field.name])
