@fabioscherrer thanks, answers below.

**Candidates**
- Agreed: `candidates` is required and inline in the request. A request without it gets an error. The CSV can come later.
- In the AP Generator's model, `candidates` and `k` are inputs of your operator marked `"wiring": "parameter"`. `/plan` returns their values in `state` (`{operator_id: {"inputs": {"candidates": [...], "k": 10}}}`), and the Gateway fills them from the request. So your operator AP in the catalogue should declare them that way.
- For the CSV later, I would keep keywordMatching taking a list, and have another operator read the file and output `candidates`. The generator then wires that output like any other, and keywordMatching does not change. We can decide then who owns that operator: IDD, or the generic "FileObject to path" operator already listed as a follow-up.

**Generic, not MathE only**
Agreed. Nothing in the flow depends on MathE: the convert operator converts any PDF FileObject of a dataset the caller can browse. I will make the wording in the issue neutral and leave the final operator names to ap-schemas (@SoTrx).

**ResultType nodes**
My comment of 27/11 is outdated here. It assumed the Gateway pre-creates one Markdown node per file. Now that the AP Generator builds the AP:
- When it chains convert and keywordMatching, the generator creates **one** `ResultType` node between them (`name: "markdown"`), with an `output` edge from convert and an `input` edge to keywordMatching. The profiler fills that node: `value` becomes a list with one entry per file, `{fileObjectId, markdown, pages, model, fallbackPages, sha256}`, or `{fileObjectId, error}` when that file failed. So IDD reads that one node, matches by `fileObjectId` and skips entries with `error`.
- For the keywords, the generator does not create a node: it only creates `ResultType` nodes between operators, so the last operator's output has none. There are two options:
  1. IDD appends it, as text2sql4ap already appends table nodes: one `ResultType` (`name: "keywords"`) with an `output` edge from your operator, and in `value` e.g. `[{fileObjectId, keywords: [{keyword, score}]}]`.
  2. The generator also creates the output node of the last operator, and IDD only fills it.

I prefer 2. Every operator then follows the same rule (fill the node, never create it), the node ids are fixed when the AP is planned, and the Gateway knows in advance which node to read. If the generator cannot do it, option 1 works too, and the Gateway finds the node through the `output` edge from your operator.

**AP Generator** (@SoTrx)

From what I read in `ap-management` (as of 1/12), this flow needs the following from the generator. Please correct me where I got it wrong:

1. **Output node of the last operator.** `_generate_new_nodes_and_edges` creates a `ResultType` only between two operators. Could the planner also create one for each entry in the last operator's `outputs` (option 2 above)?
2. **The requested files.** `/plan` takes `dataset_ids`, but the planned AP has no dataset or FileObject nodes. The convert operator needs the FileObject ids of the request, and the dataset they must belong to. Which do you prefer?
   - **(a)** They are inputs of the operator marked `"wiring": "parameter"` (`fileObjectIds`, `datasetId`), and the Gateway puts the values in `state`.
   - **(b)** The `sc:Dataset` and its `cr:FileObject` nodes are in the AP, with `input` edges to the convert operator, as the profiler reads them today. Then who adds them: the generator from `dataset_ids`, or the Gateway after planning?
3. **`state` at run time.** DMM does not read `state` today: it sends the whole AP to each service. Are the services meant to read `state` from the request DMM sends them, or will the AP Executor pass the resolved inputs to each operator? The answer decides what the profiler and IDD read: nodes and properties of the AP, or input values.
4. **Catalogue.** Should each component send you its operator AP (`inputs`, `outputs`, and a description the catalogue search can match) for you to register in MoMa, or do you write them?
5. **Port type.** Is `array` right for a list of per-file objects (`markdown` and `keywords`)? The simple strategy compares the type strings only.
6. **PDF only.** `dataset_compat.py` links operators whose label contains `pdf` to PDF datasets. `Document_Convert_Operator` matches no rule, so the matchmaker would offer it for any dataset. Should the operator's label contain `pdf` (e.g. `Pdf_To_Markdown_Operator`), or will you add a rule?
7. **A fixed flow.** The steps here are always the same two operators. Is `/plan` with a natural language task reliable enough to return exactly them, and fast enough for acceptance criterion 7 (~30 s end to end for a 3-page PDF)? Or should the Gateway instantiate a stored, already composed AP without the matchmaker?

I will update my 27/11 comment and the issue body accordingly.
