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
