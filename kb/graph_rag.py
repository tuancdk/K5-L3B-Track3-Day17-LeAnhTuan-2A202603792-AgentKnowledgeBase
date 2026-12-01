"""Part 6 — GraphRAG: answer by walking the knowledge graph, not by ranking chunks.

    seeds     entities/symbols named in the question  +  pages BM25 likes best
    expand    breadth-first walk up to `hops`, skipping structural edges and hub nodes
    textualize  typed facts  "head -[REL]-> tail  (source; evidence)"  + best chunk per reached page

Global/community summaries (Edge et al., 2024) are a stretch goal; this is the *local* variant.

    python -m kb.graph_rag "Can I use the 3D view together with map mode?"
    python -m kb.graph_rag --related "map mode"
"""
from __future__ import annotations

import argparse
import re
from collections import deque
from functools import lru_cache

from . import llm
from .flat_rag import generate
from .graph_build import canon, load
from .retriever import get_retriever, rrf, tokenize

SKIP_RELATIONS = {"IN_SECTION", "NEXT", "MEMBER_OF"}   # structural: they connect everything to everything
HUB_DEGREE = 40                                        # do not expand *through* nodes busier than this
MAX_FACTS = 40
MAX_PAGES = 6


@lru_cache(maxsize=1)
def graph():
    return load()


def _label(g, n: str) -> str:
    return g.nodes[n].get("label", n)


# --------------------------------------------------------------------------- seeds
def seeds(question: str, g=None, k_pages: int = 3) -> list[str]:
    """Return seed node ids for the question, most specific first, no duplicates:
      1. every Symbol / Entity node whose canonical label occurs in the question
         (match whole words; for single-word labels require length >= 4 to avoid noise),
      2. the pages of the top-`k_pages` BM25 chunks for the question ("page:<slug>").
    """
    g = g or graph()
    text = " " + re.sub(r"\s+", " ", re.sub(r"[`'\"?!,;:()]", " ", question.lower())) + " "

    out: list[str] = []
    for label, nodes in _label_index(id(g), g):          # longest labels first
        if " " not in label and "." not in label and len(label) < 4:
            continue                                     # short single words ("map", "id") are noise
        if _page_df(label) > MAX_LABEL_DF:
            continue                                     # on most pages ("nexus", "open"): not specific
        m = re.search(rf"(?<![a-z0-9]){re.escape(label)}(?![a-z0-9])", text)
        if not m:
            continue
        out.extend(nodes)
        # blank the matched span so "map" cannot match again inside "map mode"
        text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]

    for c in get_retriever().search(question, k_pages):
        out.append(f"page:{c['slug']}")
    return [n for n in dict.fromkeys(out) if n in g]


_LABEL_CACHE: dict[int, list[tuple[str, list[str]]]] = {}
MAX_LABEL_DF = 0.3          # a label found on more than 30% of pages is too generic to be a seed


@lru_cache(maxsize=1)
def _page_texts() -> list[str]:
    from .crawl import load_pages
    return [" " + re.sub(r"\s+", " ", p["markdown"].lower()) + " " for p in load_pages()]


@lru_cache(maxsize=4096)
def _page_df(label: str) -> float:
    """Fraction of corpus pages whose text contains the label as a whole word."""
    pat = re.compile(rf"(?<![a-z0-9]){re.escape(label)}(?![a-z0-9])")
    texts = _page_texts()
    return sum(1 for t in texts if pat.search(t)) / max(1, len(texts))


def _label_index(key: int, g) -> list[tuple[str, list[str]]]:
    """[(canonical label, [node ids])] for Symbol/Entity nodes, longest label first."""
    if key not in _LABEL_CACHE:
        by_label: dict[str, list[str]] = {}
        for n, d in g.nodes(data=True):
            if d.get("type") in ("Page", "Section", "Object"):
                continue
            label = canon(d.get("label", ""))
            if label:
                by_label.setdefault(label, []).append(n)
        _LABEL_CACHE.clear()
        _LABEL_CACHE[key] = sorted(by_label.items(), key=lambda kv: (-len(kv[0]), kv[0]))
    return _LABEL_CACHE[key]


# --------------------------------------------------------------------------- expand
def expand(g, start: list[str], hops: int = 2) -> tuple[set[str], list[tuple]]:
    """Breadth-first walk from the seeds over edges in BOTH directions (g.out_edges and
    g.in_edges), up to `hops` steps. Ignore edges whose relation is in SKIP_RELATIONS.
    A node with total degree > HUB_DEGREE may be reached but is not expanded further
    (seeds are always expanded). Returns (visited nodes, list of traversed edges as
    (u, v, data) tuples, each edge once)."""
    seeds_set = [n for n in dict.fromkeys(start) if n in g]
    visited: set[str] = set(seeds_set)
    seen_edges: set[tuple] = set()
    edges: list[tuple] = []
    queue = deque((n, 0) for n in seeds_set)
    while queue:
        node, depth = queue.popleft()
        if depth >= hops:
            continue
        if node not in seeds_set and g.degree(node) > HUB_DEGREE:
            continue                                     # hub: reachable, but we do not walk through it
        incident = list(g.out_edges(node, keys=True, data=True)) + list(g.in_edges(node, keys=True, data=True))
        for u, v, k, d in incident:
            if d.get("relation") in SKIP_RELATIONS:
                continue
            if (u, v, k) not in seen_edges:
                seen_edges.add((u, v, k))
                edges.append((u, v, d))
            other = v if u == node else u
            if other not in visited:
                visited.add(other)
                queue.append((other, depth + 1))
    return visited, edges


# --------------------------------------------------------------------------- textualize
def _edge_score(d: dict, question_tokens: set[str], g, u, v) -> float:
    """Prefer semantic (llm) edges and edges whose endpoints share words with the question."""
    words = set(tokenize(_label(g, u) + " " + _label(g, v)))
    return {"llm": 3.0, "derived": 1.0}.get(d.get("layer"), 0.5) + len(words & question_tokens)


def textualize(g, question: str, nodes: set[str], edges: list[tuple]) -> tuple[str, list[str]]:
    """Turn the subgraph into LLM context. Returns (context text, page slugs used).

    * Facts: keep llm-layer and RELATED/LINKS_TO/MENTIONS edges, rank them with _edge_score,
      keep the top MAX_FACTS, one line each:
          Chart.layout -[REQUIRES]-> chart.load   [graph-nexus-api-chart-layout] "evidence..."
      (llm edges carry an evidence quote; other edges just the source slug).
    * Passages: for the reached pages (page:<slug> nodes), rank them by how many kept facts
      cite them, keep MAX_PAGES, and add the best BM25 chunk *from that page* for the question.
      Format passages as "[slug] text" so generate() can cite them.
    """
    qtok = set(tokenize(question))
    keep = [(u, v, d) for u, v, d in edges
            if d.get("layer") == "llm" or d.get("relation") in ("RELATED", "LINKS_TO", "MENTIONS")]
    keep.sort(key=lambda e: (-_edge_score(e[2], qtok, g, e[0], e[1]), e[0], e[1], e[2].get("relation", "")))
    keep = keep[:MAX_FACTS]

    def page_slug(n: str) -> str | None:
        return n[5:] if n.startswith("page:") else None

    facts, cites = [], {}
    for u, v, d in keep:
        refs = [s for s in (d.get("source"), page_slug(u), page_slug(v))
                if s and f"page:{s}" in g]
        refs = list(dict.fromkeys(refs))
        for s in refs:
            cites[s] = cites.get(s, 0) + 1
        line = f"{_label(g, u)} -[{d.get('relation')}]-> {_label(g, v)}   " + " ".join(f"[{s}]" for s in refs)
        if d.get("evidence"):
            line += f' "{d["evidence"]}"'
        facts.append(line)

    # rank reached pages by fusing two orders with RRF: how often kept facts cite the page, and how
    # well its best chunk matches the question (BM25). Citations alone favour hub pages.
    retriever = get_retriever()
    scores = retriever.bm25.scores(tokenize(question))
    best: dict[str, int] = {}
    for i, c in enumerate(retriever.chunks):
        if c["slug"] not in best or scores[i] > scores[best[c["slug"]]]:
            best[c["slug"]] = i
    reached = sorted(page_slug(n) for n in nodes if page_slug(n) and page_slug(n) in best)
    by_cites = sorted(reached, key=lambda s: (-cites.get(s, 0), s))
    by_bm25 = sorted(reached, key=lambda s: (-scores[best[s]], s))
    fused = rrf([by_cites, by_bm25])
    pages = [s for s, _ in fused[:MAX_PAGES]]
    passages = [f"[{s}] {retriever.chunks[best[s]]['text']}" for s in pages]

    context = ("Knowledge graph facts (head -[RELATION]-> tail  [source page] \"evidence\"):\n"
               + ("\n".join(facts) or "(none)")
               + "\n\nPassages:\n" + ("\n\n".join(passages) or "(none)"))
    return context, pages


# --------------------------------------------------------------------------- answer
def answer(question: str, hops: int = 2, hybrid: bool = False) -> dict:
    """GraphRAG answer. hybrid=True also appends the flat-RAG top-4 chunks (graph + text)."""
    g = graph()
    start = seeds(question, g)
    nodes, edges = expand(g, start, hops)
    context, pages = textualize(g, question, nodes, edges)
    if hybrid:
        extra = [c for c in get_retriever().search(question, 4) if c["slug"] not in pages]
        context += "\n\n" + "\n\n".join(f"[{c['slug']}] {c['text']}" for c in extra)
        pages += list(dict.fromkeys(c["slug"] for c in extra))
    return {"answer": generate(question, context), "pages": pages, "seeds": start[:10],
            "subgraph": {"nodes": len(nodes), "edges": len(edges)},
            "context_tokens": llm.approx_tokens(context)}


def related(entity: str, g=None) -> list[str]:
    """Every semantic (llm-layer) edge touching an entity, for exploration in class."""
    g = g or graph()
    key = canon(entity)
    nodes = [n for n, d in g.nodes(data=True) if canon(d.get("label", "")) == key]
    out = []
    for n in nodes:
        for u, v, d in list(g.out_edges(n, data=True)) + list(g.in_edges(n, data=True)):
            if d.get("layer") == "llm":
                out.append(f"{_label(g, u)} -[{d['relation']}]-> {_label(g, v)}  [{d['source']}]")
    return sorted(set(out))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--related")
    ap.add_argument("--hybrid", action="store_true")
    args = ap.parse_args()
    if args.related:
        print("\n".join(related(args.related)) or "(no semantic edges: did you build with the LLM layer?)")
    else:
        q = " ".join(args.question) or "Can I use the 3D view together with map mode?"
        out = answer(q, hybrid=args.hybrid)
        print(out["answer"], "\n\npages:", ", ".join(out["pages"]))
        print("seeds:", out["seeds"], "| subgraph:", out["subgraph"])
