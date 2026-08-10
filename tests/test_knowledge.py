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


def test_corpus_paths_finds_repo_docs():
    from pathlib import Path
    from pipeline.reindex import corpus_paths
    root = Path(__file__).resolve().parents[1]
    paths = corpus_paths(root)
    rels = {p.relative_to(root).as_posix() for p in paths}
    assert 'CLAUDE.md' in rels
    assert 'gtm-context/gtm/context/sql/conventions.md' in rels
    assert all(p.suffix == '.md' for p in paths)
