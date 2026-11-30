# Documents, Data and Web Search

How to fill PowerPoint templates, read knowledge bases and databases, and search the web. All of
these nodes are generic: nothing in them knows about a particular template, database or question.
Reference workflows are in
[`examples/personas/`](../../packages/workflow-spec/examples/personas/).

| You want to | Reference workflow | Nodes |
|---|---|---|
| Fill a template from a user's text, improved by an LLM | `ppt-template-fill` | Template, Inspect, Prompt, LLM, Report |
| Fill a template, with background from the web and your documents | `ppt-briefing-research` | those, plus Web Search and Knowledge Base |
| Build a deck with no template | `ppt-report` | Prompt, LLM, Report |
| Answer a question from a web search | `web-research` | Web Search, Prompt, LLM |
| Answer a question from a database | `text2sql-db` | Database Query, Prompt, LLM |
| Find passages in uploaded files | `kb-files-search` | Knowledge Base, JSON Transform |

## Filling a PowerPoint template

```
Input ───────────────────────────────┐
                                     ├─→ Prompt → LLM ─┐
PowerPoint Template ─→ Inspect ──────┘                 ├─→ PowerPoint Report → Output
        └──────────────────────────────────────────────┘
```

1. **PowerPoint Template** selects the file once. Choose it on this node; it is uploaded to the
   project and the node keeps a reference. Inspect and Report read it from here, so they stay on
   `templateSource: upstream` and show no file picker of their own.
2. **Inspect** lists every field of the template in `text`, for the prompt, and writes `fillSchema`,
   the JSON Schema of the data that fills them.
3. **Prompt** gives the fields and the user's text to the LLM. Its `outputSchema` is
   `{nodes.inspect.fillSchema}`, so the response is held to this template's fields whatever the
   template is.
4. **LLM** writes one value per field.
5. **Report** fills the template with `data: {nodes.llm}` and returns a download link.

### What can be filled

A template does not need special markup. Both of these work, and can be mixed:

| Your template has | Field key | Example |
|---|---|---|
| A finished slide with sample text | `slide<n>.<shape name>` | `slide1.TextBox_3` |
| A table | `slide<n>.<shape name>`; the value is a list of rows below the header | `[["Visit", "10:00"], ["Lunch", "13:00"]]` |
| A picture | `slide<n>.<shape name>`, set through `images` | `{"slide1.Picture_2": "{input.photoUrl}"}` |
| `{{client}}` tags, in any text, table cell or note | the tag's name, or a path like `client.name` | `{"client": "ACME"}` |

Inspect's `fields` option picks what to offer the LLM. On `auto`, a template with any `{{tags}}` offers
only those, since its author marked what to fill; otherwise it offers its text boxes and tables.

Filling keeps the look of the slide: font, size, colour, bullets and text direction come from the
shape being filled, including right-to-left Arabic. A paragraph with several formats takes the format
of its first run. A value's line breaks become paragraphs. A table's rows grow and shrink to fit the
value, then shrink in height to stay on the slide where they can.

**Tip:** rename shapes in PowerPoint (Home → Arrange → Selection Pane). `TextBox 11` becomes the field
`slide1.TextBox_11`; rename it `Biography` and the field is `slide1.Biography`, which also tells the
LLM what it is for.

### When a fill goes wrong, the run says so

| What happened | Result |
|---|---|
| No data key matches a field | The node fails, listing the keys given and the fields available |
| A `{{tag}}` has no value | The node fails, naming the tag. Set `onMissing` to `keep` or `blank` to allow it |
| A picture was not replaced | The run succeeds, with a line in `warnings`: its picture is still the template's |
| A data key matched nothing, but others did | The run succeeds, and the key is in `unusedKeys` |

The output of a Report node:

```json
{
  "fileName": "report-run_0b27.pptx",
  "url": "/projects/<projectId>/files/file_8a6c/content",
  "fileId": "file_8a6c",
  "sizeBytes": 2913957,
  "slideCount": 1,
  "filled": ["slide1.TextBox_3", "slide1.Table_13"],
  "unfilled": [],
  "unusedKeys": [],
  "warnings": ["slide1.Picture_2 still shows the template's picture; replace it with the images param"]
}
```

`url` is relative to the API. The Flow and Run pages show it as a download button; a caller requests
`{XFLOWS_API}{url}`. Files stay until deleted on the Knowledge tab or with
`DELETE /projects/{id}/files/{fileId}`.

### Writing the prompt

Models fill gaps from what they know, and a sample biography invites one. In testing with
`azure/gpt-4o`, *"never invent facts"* did not stop this: given only a name and a date, the model wrote
a full biography, with a birth date it was never told. What did stop it, across repeated runs:

- Stating at the start that the user's information is all the model knows.
- Separating wording from facts: *"Improving wording means better sentences, not more facts."*
- Saying a field may be much shorter than its sample, so it does not pad.
- An example of what a sparse answer looks like.

The prompt in `ppt-template-fill` does all four. To have background added, give the model a source
for it, as `ppt-briefing-research` does, rather than relaxing the rule.

Set `max_tokens` high enough for the whole deck: 4000 in the examples. A response cut off at the limit
fails the node with a message saying so.

### Limits

- Charts are listed by Inspect and reported in `warnings`, but their data is not changed.
- Text is not resized to fit. Inspect gives the LLM `approxMaxChars` and `approxMaxRows`, estimated from
  the shape's size and font.
- Slides are not duplicated. To add slides to a template, use `mode: hybrid` with a `slides` list; each
  slide uses one of the template's layouts.
- `output: base64` returns the file in the run's output, and through Temporal it is limited to 1 MB. Use
  the default, `url`.

## Web search with SearXNG

The compose stack includes SearXNG (`searxng` service), and API runs default to it through
`SEARXNG_BASE_URL`, so a Web Search node works with no configuration. To use your own instance, set
`searxngBaseUrl` on the Configs tab or `baseUrl` on the node. It must have `json` in `search.formats`;
without it the node fails with HTTP 403 and says so. Without any instance, the node falls back to
DuckDuckGo.

| Param | Use |
|---|---|
| `query` | Template: `{input}`, `{input.subject|default:$input} biography` |
| `topK` | Results to return, 1–50 |
| `categories` | `general`, `news`, `science`, `images`, ... |
| `engines` | `wikipedia,bing`: only these |
| `language`, `timeRange`, `safeSearch` | Passed to SearXNG; empty uses the instance's default |
| `output` | `text`, a numbered list citing URLs, for a prompt; or `json`, `{query, provider, count, results, answers, suggestions, unresponsiveEngines}` |
| `onEmpty` | `pass` or `fail` when nothing matched |

**Failures fail.** When the instance is down, or every engine it asked failed, the node fails with the
reason, so the prompt never treats the question as its own search result. To carry on without search,
set the node's **onError** to `continue`, as `ppt-briefing-research` does. A failed node then passes
its input on.

**Choose engines for your network.** Search engines block many data centre and corporate addresses. On
the network this was tested from, SearXNG's default engines all failed (`brave`, `duckduckgo` and
`startpage`, on rate limits and CAPTCHAs) and only `bing news` returned relevant results. The error names
each engine and why it failed. Test with
`curl "http://localhost:10108/search?q=test&format=json&engines=bing+news"`, then either set `engines` on
the node or enable engines for all nodes in `deploy/docker/searxng/settings.yml`.

## Reading a spreadsheet

**Spreadsheet Read** turns an uploaded Excel workbook (`.xlsx`) into records keyed by their
sheet row — the attendance sheet of a conference, for example. Upload the workbook on the
node (or hand a `file_<id>` over), then tell it how to read the list:

| Param | Use |
|---|---|
| `sheet` | Name or 1-based index; empty reads the first visible sheet |
| `synonyms` | JSON object of field → header labels, Arabic or English: `{"country": ["country", "الدولة"]}`. The field keys become the record keys |
| `headerRow` | `auto` (default): the first row within the first 40 whose labels match **two or more** `synonyms` fields — the header is found by label, never by position, so columns can move between versions of the sheet. Without `synonyms`, the first row with two filled cells. `none`: lettered columns |
| `columns` | Optional JSON array of field keys to keep; a requested key that resolves to nothing is an error, not a silent drop |
| `maxRows` | More distinct rows than this fails the node, naming the sheet (never silently truncated); default 300, ceiling 5000 |
| `output` | `json` (default): `{sheet, headerRow, columns, records: [{row, …fields}], rowCount}`; `text`: a markdown table for a prompt |

Cells are normalised: dates to ISO-8601, times to `HH:MM`, `غير محدد` / `-` / `tbd` /
`n/a` to null, numbers and booleans keep their types, multi-line cells keep their lines.
`row` is the sheet's own row number — the stable key a report's `include` and `overrides`
address. The list stops at the first row with no value in any mapped column, so summary
and totals blocks under the list are not read. The workbook is guarded like any Office
upload (a zip bomb is refused); cells are read as stored values (`data_only`), so a
formula reads its cached value.

## Reading a database

Set `databaseUrl` on the Configs tab, as `postgresql://host:5432/name`. Keep credentials in the user and
password fields: the password is stored as a secret. A project with no `databaseUrl` gets a clear error.
PostgreSQL only.

| Operation | Returns |
|---|---|
| `query` | `{columns, rows, rowCount, truncated}`; `resultFormat: records` gives objects, for `{nodes.db.records.0.total}` |
| `schema` | `{tables: [{qualifiedName, type, columns: [{name, type, kind, primaryKey, references}]}], text}`; `resultFormat: text` gives one line per table, for a prompt |
| `list_tables` | `{tables, text}` |

**Put input into SQL through `parameters`, never into the SQL text.**

```json
{
  "sql": "SELECT name FROM users WHERE city = $1 AND age > $2",
  "parameters": "[\"{input.city}\", {input.age}]"
}
```

Values are bound by the database and take the column's type, so an input like `x' OR '1'='1` matches
nothing.

**Read-only is enforced by the database.** With `readOnly` on, the statement runs in a read-only
transaction, so `WITH d AS (DELETE ...) SELECT` is refused however it is written. For text-to-SQL, also
connect as a database user with read access only to what the workflow should see: read-only stops
writes, not reads.

Results stop at `maxRows`, or at 1 MB of data, since they travel through workflow payloads and prompts;
`truncated` and `truncatedBy` say which. `timeoutS` cancels a slow statement.

On a large database, set `schemaFilter` (`public.*`, `orders`, `user%`) so the schema does not fill the
prompt.

## Vector search

Searches a pgvector table: set `table`, and `embeddingColumn`, `metadataColumn` and `returnColumns` if
yours differ from `embedding`, `metadata` and `id, content, metadata`. The query is embedded with
`embeddingModel` (Configs tab), which must be the model that produced the table's embeddings. The
endpoint and key default to the project's LiteLLM.

A higher `score` is closer, whatever the `metric`, so `minScore` keeps the close matches. Cosine scores
run from 1 (same) to -1 (opposite). `filter` matches the metadata column: `{"lang": "ar"}`.

## Knowledge base

Upload documents on the Knowledge tab, in a collection: **PDF, Word (.docx), PowerPoint (.pptx)** and
text files (`.txt .md .csv .tsv .json .log`). The text is read out when you upload, so searching
works the same for every format. The node's `query` is a template, and `output: text` gives cited
passages for a prompt.

| Format | Limit | What is read |
|---|---|---|
| PDF | 20 MB | the text layer, page by page |
| DOCX | 20 MB | paragraphs and tables in order; Word headings become section headings, so a passage keeps its heading |
| PPTX | 20 MB | each slide as `Slide N: <title>` with its text, tables and speaker notes |
| text | 2 MB | the file as is |

The extracted text of any one document may be up to 2 MB (about a thousand pages of text); a
document over that is refused, so split it. Pictures, headers and footers, footnotes, Word text
boxes, charts and SmartArt are not read. The original file is not kept, only its text.

**Scanned PDFs.** A PDF whose pages are pictures has no text to read and is refused with *"has no
text layer: it looks like a scanned PDF"* rather than stored empty. OCR is not built in: run OCR first
(Acrobat, a scanner's "searchable PDF" mode, or `ocrmypdf`) and upload the result. A PDF that mixes
text pages and scanned pages uploads, but only the text pages are searchable; check the passage
count on the Knowledge tab against what you expect. Password-protected PDFs are refused; remove
the password first. Old `.doc` and `.ppt` files must be saved as DOCX or PPTX.

**Arabic.** DOCX and PPTX store text in reading order, so Arabic is exact. PDFs are read in reading
order too: tested with a PDF written by Word and with one whose shaped, visually ordered letters
come from a reshaping library; shaped letter forms are normalised to plain letters so queries match.
A PDF holds glyph positions, not sentences, so some detail is lost: spacing and punctuation next to
numbers inside Arabic text can be off (for example a missing space before `1240`), and Arabic-Indic
digit runs such as ٣١ may come out reversed. PDFs from other tools are untested; if their words come out
reversed, upload the DOCX or PPTX source. Search on words rather than figures, check a sample with
**Try a search** after uploading, and use the DOCX or PPTX source when a figure matters.

A collection with no documents returns no passages, the same as no match. If a search unexpectedly
finds nothing, check the node's `collection` against the tab. Set `onEmpty: fail` when a workflow should
stop instead of answering without its documents.

Ranking is lexical (BM25), with Arabic normalisation. It does not match synonyms.
