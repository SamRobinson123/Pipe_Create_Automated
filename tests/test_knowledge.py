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
