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
