"""The Analytical Pattern (AP) of the document conversion operator.

The AP Generator builds the AP, DMM (the Task Orchestrator) posts it as PG-JSON
under ``ap``, with the plan's ``state`` next to it. The profiler reads its
``Document_Convert_Operator`` node and fills the one Markdown ``ResultType``
node the operator points to with ``output``: the node the AP Generator creates
when it chains the operator to the next one (in-dataset-discovery's keyword
matching). Every other node and edge, and ``state``, is returned unchanged.

```
Analytical_Pattern --consist_of--> Document_Convert_Operator {mode, inputs, outputs}
Document_Convert_Operator --output--> ResultType {name: "markdown"} --input--> next operator
the files, either in state:  state[<operator id>].inputs.fileObjectIds (and datasetId)
           or as nodes:      Document_Convert_Operator --input-- cr:FileObject (id only)
                             optional: sc:Dataset --distribution--> cr:FileObject
```

The operator's inputs (``mode``, ``fileObjectIds``, ``datasetId``) are read
from ``state[<operator id>]["inputs"]`` first, the instantiation-time values of
the AP Generator's ``/plan``, and else from the AP itself: ``mode`` from the
operator's properties, the files from the ``cr:FileObject`` nodes linked to the
operator by ``input`` (either direction), the dataset from the ``sc:Dataset``
distributing them.

The Markdown node's ``value`` becomes a list, one entry per file in request
order: ``{fileObjectId, markdown, pages, model, fallbackPages, sha256}``, or
``{fileObjectId, error, sha256?}`` for a file that could not be converted.

Property names are camelCase, as ap-schemas' ``ap-common.schema.json`` requires.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from dataset_profiler.document_processing.service import ConversionMode, ConvertResult

OPERATOR_LABEL = "Document_Convert_Operator"
FILE_OBJECT_LABEL = "cr:FileObject"
RESULT_LABEL = "ResultType"
DATASET_LABEL = "sc:Dataset"
MARKDOWN_RESULT_NAME = "markdown"


class APError(ValueError):
    """The AP lacks what the operator needs (answered with 422)."""


@dataclass
class ConvertAP:
    """What the operator reads from the AP, and the node it fills."""
    mode: ConversionMode
    file_object_ids: List[str]
    # The Markdown ResultType node: the payload's own dict, filled in place.
    output: dict
    dataset_id: Optional[str]


def _labels(item: dict) -> list:
    labels = item.get("labels")
    return labels if isinstance(labels, list) else []


def _properties(item: dict) -> dict:
    properties = item.get("properties")
    return properties if isinstance(properties, dict) else {}


def _state_inputs(payload: dict, operator_id: str) -> dict:
    """The operator's instantiation-time inputs in the plan's state, or {}."""
    state = payload.get("state")
    operator_state = state.get(operator_id) if isinstance(state, dict) else None
    inputs = operator_state.get("inputs") if isinstance(operator_state, dict) else None
    return inputs if isinstance(inputs, dict) else {}


def parse_convert_ap(payload: Any) -> ConvertAP:
    ap = payload.get("ap") if isinstance(payload, dict) else None
    if not isinstance(ap, dict) or not isinstance(ap.get("nodes"), list):
        raise APError("The request must hold the Analytical Pattern under 'ap', with 'nodes'")
    nodes = [n for n in ap["nodes"] if isinstance(n, dict) and "id" in n]
    edges = [e for e in (ap.get("edges") or []) if isinstance(e, dict)]
    by_id = {str(n["id"]): n for n in nodes}

    operators = [n for n in nodes if OPERATOR_LABEL in _labels(n)]
    if len(operators) != 1:
        raise APError(f"The AP must have exactly one {OPERATOR_LABEL} node, it has {len(operators)}")
    operator = operators[0]
    operator_id = str(operator["id"])
    inputs = _state_inputs(payload, operator_id)

    mode_value = (inputs.get("mode") or _properties(operator).get("mode")
                  or ConversionMode.QUALITY.value)
    try:
        mode = ConversionMode(mode_value)
    except ValueError:
        raise APError(f"Unknown mode {mode_value!r}; use one of "
                      f"{', '.join(m.value for m in ConversionMode)}")

    def linked(label: str, outgoing_only: bool = False) -> List[dict]:
        """Nodes linked to the operator by an edge with this label, in edge order."""
        found = []
        for edge in edges:
            if label not in _labels(edge):
                continue
            if str(edge.get("from")) == operator_id:
                other = edge.get("to")
            elif not outgoing_only and str(edge.get("to")) == operator_id:
                other = edge.get("from")
            else:
                continue
            node = by_id.get(str(other))
            if node is not None and node not in found:
                found.append(node)
        return found

    file_nodes = [n for n in linked("input") if FILE_OBJECT_LABEL in _labels(n)]
    if "fileObjectIds" in inputs:
        requested = inputs["fileObjectIds"]
        if (not isinstance(requested, list)
                or not all(isinstance(i, str) and i.strip() for i in requested)):
            raise APError(f"state's fileObjectIds of the {OPERATOR_LABEL} must be a list of ids")
        file_object_ids = [i.strip() for i in requested]
    else:
        file_object_ids = [str(n["id"]) for n in file_nodes]
    file_object_ids = list(dict.fromkeys(file_object_ids))
    if not file_object_ids:
        raise APError(f"The {OPERATOR_LABEL} has no input {FILE_OBJECT_LABEL}: give "
                      f"fileObjectIds in its state inputs, or link FileObject nodes by 'input'")

    results = [n for n in linked("output", outgoing_only=True) if RESULT_LABEL in _labels(n)]
    named = [n for n in results if _properties(n).get("name") == MARKDOWN_RESULT_NAME]
    unnamed = [n for n in results if not _properties(n).get("name")]
    markdown_nodes = named or unnamed
    if not markdown_nodes:
        raise APError(f"No Markdown {RESULT_LABEL} output node: the {OPERATOR_LABEL} needs one "
                      f"node linked by 'output', with property name 'markdown'")
    if len(markdown_nodes) > 1:
        raise APError(f"The {OPERATOR_LABEL} has {len(markdown_nodes)} Markdown {RESULT_LABEL} "
                      f"output nodes; it fills one, with an entry per file")

    if "datasetId" in inputs and inputs["datasetId"] is not None:
        dataset_id = str(inputs["datasetId"])
    else:
        dataset_id = _dataset_id(nodes, edges, set(file_object_ids))
    return ConvertAP(mode=mode, file_object_ids=file_object_ids, output=markdown_nodes[0],
                     dataset_id=dataset_id)


def _dataset_id(nodes: List[dict], edges: List[dict], files: set) -> Optional[str]:
    """The dataset the files belong to: the sc:Dataset distributing them, or the AP's only one."""
    datasets = {str(n["id"]) for n in nodes if DATASET_LABEL in _labels(n)}
    distributing = {str(e.get("from")) for e in edges
                    if "distribution" in _labels(e) and str(e.get("to")) in files} & datasets
    candidates = distributing or datasets
    if len(candidates) > 1:
        raise APError(f"The AP names several datasets ({', '.join(sorted(candidates))}); "
                      f"the files must belong to one")
    return next(iter(candidates), None)


def converted_entry(file_object_id: str, result: ConvertResult, sha256: str) -> Dict[str, Any]:
    return {
        "fileObjectId": file_object_id,
        "markdown": result.markdown,
        "pages": result.pages,
        "model": result.model,
        "fallbackPages": list(result.fallback_pages),
        "sha256": sha256,
    }


def error_entry(file_object_id: str, error: str, sha256: Optional[str]) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"fileObjectId": file_object_id, "error": error}
    if sha256:
        entry["sha256"] = sha256
    return entry


def write_entries(node: dict, entries: List[Dict[str, Any]]) -> None:
    """Fill the Markdown node: its value is the list of per-file entries."""
    properties = node.get("properties")
    if not isinstance(properties, dict):
        properties = node["properties"] = {}
    properties.setdefault("name", MARKDOWN_RESULT_NAME)
    properties["value"] = entries
