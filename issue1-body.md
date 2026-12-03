## Goal

Ability to extract ranked keywords for a set of documents of a profiled dataset. This is a platform level feature: any use case or component can call it. MathE is the first pilot.

The input is a dataset id, a list of FileObject ids of that dataset, and a list of candidate keywords. The output is, per file, the candidates that best match it, ranked with a score. The requestor does no polling or orchestration: it gets the result as the response to its request.

**Feature owner:** @fabioscherrer  **First pilot:** MathE (UC1P1, IPB).

**Test team:**
- @fabioscherrer
- Technical teams of the involved components

## Flow

```mermaid
sequenceDiagram
    participant C as Caller (e.g. MathE backend)
    participant G as Gateway (CITE)
    participant N as AP Generator (CNRS)
    participant D as DMM / Task Orchestrator (UNIVR)
    participant P as dataset-profiler (ARC)
    participant Mo as MoMa (CNRS)
    participant I as in-dataset-discovery (ZHAW)
    C->>G: POST /api/search/document/keywords
    G->>G: check the caller's grant on the dataset
    G->>N: POST /plan (task, dataset_ids)
    N-->>G: {ap, state}
    G->>G: fill state with the request (files, candidates, k)
    G->>D: POST AP (exchanged token, scope datagems)
    D->>P: POST /documents/convert4ap (AP)
    P->>Mo: GET /api/nodes/{fileObjectId} with the caller's token (needs dg_ds-browse)
    Mo-->>P: contentUrl, encodingFormat, sha256
    P-->>D: AP + Markdown node filled
    D->>I: POST /keywordMatching4ap (AP)
    I-->>D: AP + keywords node filled
    D->>D: store AP in Grafeo
    D-->>G: AP
    G-->>C: k keywords per file
```

How the requested files and parameters reach the operators (in `state`, or as nodes of the AP), and whether `/plan` or a stored composed AP is used, are open questions 6 and 8.

### Gateway endpoint

An example of how the Gateway could expose the functionality. It is generic: no use case specific usage, and no restriction on file types (dg-app-api#123).

```
POST /api/search/document/keywords
{ "datasetId": "<uuid>", "fileObjectIds": ["<uuid>", ...], "candidates": ["...", ...], "k": 10? }

200
{ "files": [ { "fileObjectId": "<uuid>", "keywords": [ { "keyword": "...", "score": 0.97 } ], "error": null } ] }
```

`candidates` is required. A request without it gets 400.

### Analytical Pattern

The AP Generator builds the AP, by composing the operator APs of the two components from its catalogue. Operator and property names below are placeholders: the final ones are defined in ap-schemas.

```text
Analytical_Pattern --consist_of--> Document_Convert_Operator
    {mode: "quality" | "fast",
     inputs:  [files],
     outputs: [{name: "markdown", type: "array"}]}
Analytical_Pattern --consist_of--> Keyword_Matching_Operator
    {method,
     inputs:  [{name: "markdown", type: "array"},
               {name: "candidates", wiring: "parameter"},
               {name: "k", wiring: "parameter"}],
     outputs: [{name: "keywords", type: "array"}]}
Keyword_Matching_Operator --follows--> Document_Convert_Operator   (the generator's direction: later to earlier)

created by the generator when it composes the two:
  Document_Convert_Operator --output--> ResultType/array {name: "markdown"} --input--> Keyword_Matching_Operator

the final output (open question 7):
  Keyword_Matching_Operator --output--> ResultType/array {name: "keywords"}
```

- **One Markdown node for all files.** The generator creates one `ResultType` per output port between two operators, not one per file. The profiler fills its `value` with a list, one entry per requested file, in request order:
  - `{fileObjectId, markdown, pages, model, fallbackPages, sha256}` when the file was converted;
  - `{fileObjectId, error, ...}` when it was not.
- **One keywords node.** in-dataset-discovery fills it with one entry per file, matched by `fileObjectId`, e.g. `{fileObjectId, keywords: [{keyword, score}]}`. Files whose Markdown entry carries `error` keep that error.
- **Parameters.** `candidates` and `k` are instantiation-time inputs (`"wiring": "parameter"`): `/plan` returns them in `state`, and the Gateway fills them from the request.

## Key points

- **Generic.** Nothing in the flow is specific to MathE or to a dataset. Names stay neutral.
- **Split of work.** The profiler only converts documents to Markdown, with a vision model. The keywords come from in-dataset-discovery's keyword matching, which ranks the candidates against the Markdown.
- **The flow runs as an AP through the Task Orchestrator.** The AP Generator builds the AP and does not chain the services itself. The Gateway gets the AP from the AP Generator, sends it to the Task Orchestrator, and maps the returned AP to its response.
- **Input: dataset.** The id of the dataset the operation runs on. The caller must have the `search` grant on it.
- **Input: files.** One or more FileObject ids. They must belong to that dataset.
  - Only PDFs are converted for now. Any other file gets an error entry for that file, and the other files are still processed.
  - The same holds for a file that cannot be opened, has more than 300 pages, or that the vision model could not transcribe at all.
  - A file outside the dataset, unknown, or on a dataset the caller has no grant on, fails the request with an error message naming it.
- **Input: candidates.** Required, inline in the request. Reading candidates from a file of the dataset (e.g. MathE's `Keywords.csv`) is a follow-up. Ideally it would be another operator whose output feeds `candidates`, so the keyword matching operator does not change. Who fetches, parses and validates that file is still open.
- **Turning a FileObject id into a path.** For now the profiler resolves the id itself, through MoMa with the caller's token, as `in-dataset-discovery` `text2sql4ap` does for database nodes. A generic "FileObject to path" AP operator is the cleaner long-term solution and is tracked as a follow-up.
- **Conversions are cached** by the profiler, by content hash, mode and model, for 30 days. A second request for the same file is answered without the vision model.
- **MathE specific.** MathE maps its own material ids to FileObject ids. It reads the dataset profile (the file names are material ids, e.g. `129.pdf`) and calls the Gateway with FileObject ids. IPB provides the dataset to work and test on.

## Acceptance criteria

When all implementation steps are done, the feature owner tests these in dev:

1. With the MathE service account, a request with one PDF FileObject and a list of candidates returns 200 with ranked keywords for that file, each with a score, at most `k` of them.
2. A request with several FileObject ids returns one entry per requested file.
3. A FileObject that is not a PDF gets an entry with a proper error message, and the other files are processed.
4. A FileObject that is unknown, or belongs to a dataset the caller has no grant on, returns an error with a proper error message.
5. A caller without the `search` grant gets 403.
6. The executed AP, with both operators and their outputs, is stored in Grafeo and can be retrieved through DMM's AP log.
7. A ~3-page PDF completes end to end in about 30 s. The longest PDF of the test set completes without a timeout at any hop, with a maximum of 10 minutes.
8. IPB reviews the keywords for the test PDFs and confirms that they are usable (already done by Fabio and IPB; to confirm that the results stay the same).
9. A request without `candidates` gets 400.

## Involved components & expected functionality

### Gateway (CITE)
- Expose the generic endpoint (dg-app-api#123)
- Check the caller's grant on the dataset
- Get the AP from the AP Generator and fill its inputs from the request
- Send the AP to the Task Orchestrator and map the returned AP to the response

### AAI (CITE)
- Done: `mathe-integration-client` (direct access grant), user `dg-mathe`, group `MathE` with browse, search and download on the use case datasets
- Done: audience `dataset-profiler` and the profiler's client (project-sms#163)

### AP Generator (CNRS)
- Register the operator APs of the convert and keyword matching operators in the catalogue, with `inputs` and `outputs`
- Compose them into the keywords AP and return it with its `state`
- Answer open questions 6 to 9

### ap-schemas (CNRS)
- Add the two operators and their properties
- Allow `ResultType` as the target of `input` and `output` edges (`ap-common.schema.json` does not yet)

### DMM / Task Orchestrator (UNIVR)
- Route both operators to their services, with the forwarded token: convert to `/documents/convert4ap`, keyword matching to `/keywordMatching4ap` (neither is routed today)
- Execute an AP of several operators in order, passing the AP returned by one service to the next
- Pass on the called service's error message on 4xx. Today it is replaced by "<service> returned error 400" and kept only in DMM's log. Acceptance criteria 3 and 4 need the message to reach the Gateway.
- Store the executed AP in Grafeo

### dataset-profiler (ARC)
- Done (v0.0.37): `POST /documents/convert4ap` and `POST /documents/convert`. PDFs are converted with SCAYLE's `glm-5.3-flash` vision model (`quality`, default) or with CPU extraction and Tesseract OCR (`fast`). Files are found through MoMa with the caller's token, and conversions are cached. Docs: [Document Endpoints](https://datagems-eosc.github.io/dg-dataset-profiler/latest/mathe-documents/)
- To do: fill the single `markdown` node with a list instead of one node per file, and return non-PDF files as error entries instead of failing the request
- To do: read the files the way the AP Generator provides them (open question 6)

### in-dataset-discovery (ZHAW)
- Create the AP operator for keyword matching (`keywordMatching4ap` suggested): read the `markdown` node, rank `candidates` per file, fill (or append) the `keywords` node
- `candidates` is required

### IPB: MathE backend
- Integrate with the DataGEMS Gateway API with the provided credentials
- Read the dataset profile and map FileObject ids to the internal material ids
- Send keyword extraction requests and consume the responses

## Open questions

| # | Question | Owner | Status |
|---|---|---|---|
| 1 | **Candidates.** Request's `candidates`, MathE's `Keywords.csv` in the dataset, or both? | ZHAW | Decided: required, inline. A file as source is a follow-up. Open for it: who fetches, parses and validates it (IDD or another operator). |
| 2 | **Markdown inside the AP.** Every AP is stored in Grafeo, and each file adds tens of KB. Should the Markdown go inline, or should the node carry a reference? With a reference, how is it purged? | UNIVR | Open |
| 4 | **Long documents.** A 3-page PDF takes ~15-20 s, a 40-page one ~2 min. The timeouts in the chain are: the caller, prod `/gw` ingress (60 s today), Gateway to DMM, DMM to services (300 s), profiler ceiling (240 s). | CITE, UNIVR, ARC, IPB | Open |
| 5 | **UI.** Later the functionality could be exposed in the UI. That needs a way to tag a dataset as applicable for keyword matching, instead of hardcoding its id. | IDEGO, CITE | Open |
| 6 | **Requested files in the AP.** As parameters in `state` (`fileObjectIds`, `datasetId`), or as `sc:Dataset` and `cr:FileObject` nodes with `input` edges to the convert operator? If nodes, does the generator or the Gateway add them? | CNRS, CITE | Open |
| 7 | **Final output node.** The generator creates a `ResultType` only between operators. Should it also create the last operator's output (`keywords`), so every operator only fills nodes, or does in-dataset-discovery append it? | CNRS, ZHAW | Open |
| 8 | **Running the AP.** DMM sends the whole AP to each service and does not read `state`. Do the services read their inputs from the AP and `state`, or does the AP Executor resolve the inputs and pass them to each operator? Since the flow is always the same two operators, does the Gateway call `/plan` each time, or instantiate a stored composed AP? | CNRS, UNIVR | Open |
| 9 | **Operator names and types.** Final labels in ap-schemas. Port type `array` for per-file lists. The generator's PDF-only rule matches labels containing `pdf`, which `Document_Convert_Operator` does not. | CNRS | Open |

## Implementation tracking (will be updated by @MikeXydas)

| Component | Partner | Component issue | Version with the change | Status |
|---|---|---|---|---|
| `dg-aai` (Keycloak config) | CITE | https://github.com/datagems-eosc/project-sms/issues/163 | v1.0.1 | Done |
| `dg-app-api` | CITE | https://github.com/datagems-eosc/dg-app-api/issues/123 | - | Ongoing (waits for the AP Generator integration) |
| `ap-management` (AP Generator) | CNRS | | | |
| `ap-schemas` | CNRS | | | |
| `data-model-management` | UNIVR | | | |
| `dg-dataset-profiler` | ARC | | v0.0.37 (convert operator) | Ongoing (AP shape update) |
| `in-dataset-discovery` | ZHAW | | | |

(UI might be added later on)
