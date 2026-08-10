# Knowledge Base (RAG) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Embed the project's documentation (`gtm-context/gtm/context/**/*.md` + `CLAUDE.md`) into a local Chroma index with per-section citations, retrievable via `search_context(query, k)`, rebuilt with `python -m pipeline.reindex` — Phase 3 of Pipe Create Studio.

**Architecture:** `pipeline/knowledge.py` holds a pure markdown section-chunker and a thin `KnowledgeBase` wrapper over `chromadb.PersistentClient` (stored at `data/knowledge/`, gitignored). Chroma's default local embedding function is used — no API keys; swapping providers later is a reindex. Numbers stay out of the corpus by design: only prose docs are ingested.

**Tech Stack:** Python 3, `chromadb` (new dependency), pytest.

## Global Constraints

- Least and simplest code possible (CLAUDE.md). No LangChain, no chunk-overlap tuning, no abstraction over one vector store.
- Chunk = one markdown section (heading + body). Sections longer than 4000 chars are split on blank lines; sections shorter than 40 chars are dropped.
- Every chunk carries metadata `{source: <repo-relative path>, section: <heading text>}` — this is the citation the agent will surface.
- Index lives at `data/knowledge/` (gitignored, like the parquet cache). Reindex drops and rebuilds the collection — the index can never drift from the docs.
- Existing tests must stay green: `pytest tests/ -q`.

---

### Task 1: Markdown section chunker (pure)

**Files:**
- Create: `pipeline/knowledge.py`
- Test: `tests/test_knowledge.py` (create)

**Interfaces:**
- Produces: `knowledge.chunk_markdown(text: str, source: str) -> list[dict]` — dicts with keys `text` (heading + body), `source`, `section` (heading text, `''` for preamble before the first heading).

- [ ] **Step 1: Write the failing tests** (create `tests/test_knowledge.py`)

```python
from pipeline.knowledge import chunk_markdown

DOC = """Intro paragraph before any heading, long enough to keep.

# Alpha

Alpha body text that is comfortably over the minimum length.

## Beta

Beta body text that is comfortably over the minimum length.
"""


def test_chunks_split_on_headings():
    chunks = chunk_markdown(DOC, 'docs/x.md')
    sections = [c['section'] for c in chunks]
    assert sections == ['', 'Alpha', 'Beta']
    assert all(c['source'] == 'docs/x.md' for c in chunks)
    assert chunks[1]['text'].startswith('# Alpha')


def test_short_sections_dropped():
    chunks = chunk_markdown('# Stub\n\nok\n\n# Real\n\n' + 'x' * 50, 'd.md')
    assert [c['section'] for c in chunks] == ['Real']


def test_long_sections_split_on_blank_lines():
    body = '\n\n'.join('paragraph %d ' % i + 'y' * 900 for i in range(8))
    chunks = chunk_markdown('# Big\n\n' + body, 'd.md')
    assert len(chunks) > 1
    assert all(len(c['text']) <= 4000 for c in chunks)
    assert all(c['section'] == 'Big' for c in chunks)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_knowledge.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'pipeline.knowledge'`

- [ ] **Step 3: Implement** (create `pipeline/knowledge.py`)

```python
"""Knowledge base: markdown docs chunked by section into a local Chroma index.
Prose only — numbers live behind model tool calls, never in embeddings
(see docs/superpowers/plans/2026-08-10-knowledge-base.md)."""

MAX_CHUNK_CHARS = 4000
MIN_CHUNK_CHARS = 40


def chunk_markdown(text, source):
    """One chunk per markdown section (heading + body). Oversized sections are
    split on blank lines; undersized ones dropped. Returns dicts with
    text/source/section — section is the citation shown to the user."""
    sections = []          # (heading, [lines])
    heading, lines = '', []
    for line in text.splitlines():
        if line.startswith('#'):
            sections.append((heading, lines))
            heading, lines = line.lstrip('#').strip(), [line]
        else:
            lines.append(line)
    sections.append((heading, lines))

    chunks = []
    for heading, lines in sections:
        body = '\n'.join(lines).strip()
        if len(body) < MIN_CHUNK_CHARS:
            continue
        for piece in _split_max(body):
            chunks.append({'text': piece, 'source': source, 'section': heading})
    return chunks


def _split_max(body):
    if len(body) <= MAX_CHUNK_CHARS:
        return [body]
    pieces, cur = [], ''
    for para in body.split('\n\n'):
        if cur and len(cur) + len(para) + 2 > MAX_CHUNK_CHARS:
            pieces.append(cur)
            cur = para
        else:
            cur = f'{cur}\n\n{para}' if cur else para
    if cur:
        pieces.append(cur)
    return pieces
```

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_knowledge.py -q`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add pipeline/knowledge.py tests/test_knowledge.py
git commit -m "feat: markdown section chunker for the knowledge base"
```

---

### Task 2: Chroma-backed KnowledgeBase

**Files:**
- Modify: `pipeline/knowledge.py` (append)
- Modify: `requirements.txt` (add `chromadb`) — if no requirements file exists, `pip install chromadb` and note the dependency in the module docstring instead
- Test: `tests/test_knowledge.py` (append)

**Interfaces:**
- Consumes: `chunk_markdown` from Task 1.
- Produces: `KnowledgeBase(index_dir)` with:
  - `reindex(doc_paths: list[Path], root: Path) -> int` — drop + rebuild the collection from the given markdown files (`source` = path relative to `root`), returns chunk count
  - `search(query: str, k: int = 5) -> list[dict]` — dicts `{text, source, section, distance}`, best first

- [ ] **Step 1: Write the failing tests** (append to `tests/test_knowledge.py`)

```python
def test_knowledge_base_roundtrip(tmp_path):
    from pipeline.knowledge import KnowledgeBase
    docs = tmp_path / 'docs'
    docs.mkdir()
    (docs / 'winrate.md').write_text(
        '# Win rate split\n\nWe keep In-Q and Pre-Q win rates separate because '
        'in-quarter deals are logged near signing and win far more often.',
        encoding='utf-8')
    (docs / 'slip.md').write_text(
        '# Slip\n\nSlip measures which quarter created pipe resolves in, '
        'relative to its creation quarter.', encoding='utf-8')
    kb = KnowledgeBase(tmp_path / 'index')
    n = kb.reindex([docs / 'winrate.md', docs / 'slip.md'], root=tmp_path)
    assert n == 2
    hits = kb.search('why are there two win rates', k=1)
    assert hits[0]['source'] == 'docs/winrate.md'
    assert hits[0]['section'] == 'Win rate split'


def test_reindex_replaces_stale_chunks(tmp_path):
    from pipeline.knowledge import KnowledgeBase
    doc = tmp_path / 'a.md'
    doc.write_text('# Old\n\n' + 'old content about deprecated things ' * 3,
                   encoding='utf-8')
    kb = KnowledgeBase(tmp_path / 'index')
    kb.reindex([doc], root=tmp_path)
    doc.write_text('# New\n\n' + 'fresh content about current things ' * 3,
                   encoding='utf-8')
    n = kb.reindex([doc], root=tmp_path)
    assert n == 1
    hits = kb.search('content', k=5)
    assert {h['section'] for h in hits} == {'New'}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_knowledge.py -q`
Expected: FAIL — `ImportError: cannot import name 'KnowledgeBase'`

- [ ] **Step 3: Implement** (append to `pipeline/knowledge.py`; `pip install chromadb` first if missing)

```python
class KnowledgeBase:
    """Thin wrapper over a local Chroma collection. Default local embedding
    function (no API key); swapping providers is a reindex away."""

    def __init__(self, index_dir):
        import chromadb
        self._client = chromadb.PersistentClient(path=str(index_dir))

    def reindex(self, doc_paths, root):
        """Drop and rebuild from the given markdown files. Full rebuild every
        time — the index can never drift silently from the docs."""
        try:
            self._client.delete_collection('docs')
        except Exception:
            pass  # first build
        col = self._client.create_collection('docs')
        chunks = []
        for path in doc_paths:
            rel = path.relative_to(root).as_posix()
            chunks.extend(chunk_markdown(path.read_text(encoding='utf-8'), rel))
        if chunks:
            col.add(
                ids=[f'{c["source"]}#{i}' for i, c in enumerate(chunks)],
                documents=[c['text'] for c in chunks],
                metadatas=[{'source': c['source'], 'section': c['section']}
                           for c in chunks])
        return len(chunks)

    def search(self, query, k=5):
        col = self._client.get_collection('docs')
        res = col.query(query_texts=[query], n_results=k)
        return [{'text': d, 'source': m['source'], 'section': m['section'],
                 'distance': dist}
                for d, m, dist in zip(res['documents'][0], res['metadatas'][0],
                                      res['distances'][0])]
```

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_knowledge.py -q`
Expected: PASS (5 tests; first run downloads Chroma's local embedding model)

- [ ] **Step 5: Commit**

```bash
git add pipeline/knowledge.py tests/test_knowledge.py requirements.txt
git commit -m "feat: Chroma-backed KnowledgeBase with citation metadata"
```

---

### Task 3: Reindex command over the real corpus

**Files:**
- Create: `pipeline/reindex.py`
- Test: `tests/test_knowledge.py` (append)

**Interfaces:**
- Consumes: `KnowledgeBase` from Task 2.
- Produces:
  - `reindex.corpus_paths(root: Path) -> list[Path]` — sorted list: `CLAUDE.md` + all `gtm-context/gtm/context/**/*.md` under `root`
  - `python -m pipeline.reindex` — rebuilds `data/knowledge/` from the repo corpus, prints per-doc chunk counts and the total

- [ ] **Step 1: Write the failing test** (append to `tests/test_knowledge.py`)

```python
def test_corpus_paths_finds_repo_docs():
    from pathlib import Path
    from pipeline.reindex import corpus_paths
    root = Path(__file__).resolve().parents[1]
    paths = corpus_paths(root)
    rels = {p.relative_to(root).as_posix() for p in paths}
    assert 'CLAUDE.md' in rels
    assert 'gtm-context/gtm/context/sql/conventions.md' in rels
    assert all(p.suffix == '.md' for p in paths)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_knowledge.py -q -k corpus`
Expected: FAIL — `ModuleNotFoundError: No module named 'pipeline.reindex'`

- [ ] **Step 3: Implement** (create `pipeline/reindex.py`)

```python
"""Rebuild the knowledge-base index from the repo's docs:
python -m pipeline.reindex"""
from collections import Counter
from pathlib import Path

from pipeline.knowledge import KnowledgeBase, chunk_markdown

ROOT = Path(__file__).resolve().parents[1]


def corpus_paths(root):
    paths = [root / 'CLAUDE.md']
    paths += sorted((root / 'gtm-context' / 'gtm' / 'context').rglob('*.md'))
    return [p for p in paths if p.exists()]


def main():
    paths = corpus_paths(ROOT)
    kb = KnowledgeBase(ROOT / 'data' / 'knowledge')
    total = kb.reindex(paths, root=ROOT)
    counts = Counter()
    for p in paths:
        rel = p.relative_to(ROOT).as_posix()
        counts[rel] = len(chunk_markdown(p.read_text(encoding='utf-8'), rel))
    for rel, n in counts.items():
        print(f'{n:4d}  {rel}')
    print(f'{total:4d}  TOTAL chunks -> data/knowledge/')


if __name__ == '__main__':
    main()
```

- [ ] **Step 4: Run the test, the full suite, and the real reindex**

Run: `pytest tests/ -q` — expected: all pass.
Run: `python -m pipeline.reindex` — expected: per-doc chunk counts, nonzero total, index written to `data/knowledge/`.
Then sanity-check retrieval on the real index:

```bash
python -c "from pipeline.knowledge import KnowledgeBase; \
kb = KnowledgeBase('data/knowledge'); \
[print(h['source'], '§', h['section']) for h in kb.search('why keep In-Q and Pre-Q win rates separate', 3)]"
```

Expected: hits citing the workbook reference / design docs, not random files.

- [ ] **Step 5: Commit**

```bash
git add pipeline/reindex.py tests/test_knowledge.py
git commit -m "feat: reindex command building the knowledge base from the repo corpus"
```
