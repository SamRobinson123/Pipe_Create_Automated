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
