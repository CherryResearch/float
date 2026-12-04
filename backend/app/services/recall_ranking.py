"""Rank eligible recall sources by evidence in their wording and reviewed links."""

import re
from calendar import month_abbr, month_name
from itertools import chain

_QUERY_STOP_WORDS = frozenset(
    "a an and are as at be by did do does for from how i in is it me my of on or "
    "our should than that the their them to was were what when which who with would "
    "you your say said want wanted".split()
)

_NAME_WORD = re.compile(r"\b[A-Z][^\W_]*(?:[-'][A-Z][^\W_]*)*\b")
_SENTENCE_LEADS = frozenset(
    "A An The As At By For From In On To With Who What When Where Which Why How Is Was "
    "Are Were Did Does Do Can Could Would Will Has Have My Our I Please Tell Give Of And "
    "Earlier According Currently After Before".casefold().split()
) | {name.casefold() for name in (*month_name, *month_abbr) if name}

_BROAD_OR_NEGATED = re.compile(
    r"\b(?:both|either|compare|comparison|contrast|versus|between|except|excluding|"
    r"other than|instead of|rather than|apart from|not|neither|nor|without)\b",
    re.I,
)


def _linked_evidence(match):
    return (match.get("metadata") or {}).get("retrieved_via") in {
        "graph",
        "supporting_source",
    }


def _named_phrases(text):
    """Keep adjacent capitalized name tokens. Possessives end a phrase."""
    result = []
    phrase = []
    end = 0
    for token in _NAME_WORD.finditer(text):
        word = token.group().casefold()
        if text[end : token.start()] != " " or word in _SENTENCE_LEADS:
            if phrase:
                result.append(tuple(phrase))
            phrase = []
        if word not in _SENTENCE_LEADS:
            phrase.append(word)
        end = token.end()
    if phrase:
        result.append(tuple(phrase))
    return result


# The article identifies the start of a named item in prose, e.g. "the
# Ardent sample manifest". A document title or heading may start directly
# with the item. A plain mention of "Ardent" proves no competing identity.
_ITEM_LABEL = re.compile(
    r"(?:^#{1,6}[ \t]+|(?:\b(?i:the|my|our|their|his|her|its)|['’]s)[ \t]+)"
    r"([A-Z][^\W_]*)[ \t]+([a-z][^\W_]*)[ \t]+([a-z][^\W_]*)\b",
    re.MULTILINE,
)


_ITEM_STOP = _QUERY_STOP_WORDS | _SENTENCE_LEADS
_ITEM_OBJECT_FRAME = re.compile(
    r"\b(?:at|for|from|in|into|near|of|on|over|to|under|with|within|\w+(?:ed|ing))\s+$",
    re.I,
)
_ITEM_PREDICATE = re.compile(r"\s+(?:is|are|was|were|has|have|had|can|will)\b", re.I)


def _distinguish_named_items(question, matches):
    by_source = []
    titles = set()
    named_items = set()
    for hit in matches:
        labels = set()
        meta = hit.get("metadata") or {}
        title = str(meta.get("title") or "").strip()
        titles.add(tuple(title.casefold().split()))
        for field in (str(hit.get("text") or ""), "the " + title):
            for mention in _ITEM_LABEL.finditer(field):
                head, first, second = mention.groups()
                label = (head.casefold(), first, second)
                if label[0] in _SENTENCE_LEADS or {first, second} & _ITEM_STOP:
                    continue
                labels.add(label)
                # Establish a rival from a title, heading or noun phrase.
                # A bare subject followed by a verb is ambiguous evidence,
                # e.g. "all the Ardent paperwork stays at the depot".
                if (
                    label in titles
                    or mention.group().startswith("#")
                    or _ITEM_OBJECT_FRAME.search(
                        field, max(0, mention.start() - 40), mention.start()
                    )
                    or _ITEM_PREDICATE.match(field, mention.end())
                ):
                    named_items.add(label)
        by_source.append(labels)

    all_labels = set().union(*by_source)
    tokens = re.findall(r"[^\W_]+|[^\w\s]", question.casefold())
    targets = all_labels.intersection(zip(tokens, tokens[1:], tokens[2:]))
    if not targets:
        return matches
    heads = {label[0] for label in targets}
    # Include abbreviated conjuncts such as "the Ardent sample manifest and
    # survey ledger". Punctuation separates mentions just as it does in prose.
    pairs = set(zip(tokens, tokens[1:]))
    wanted = targets | {
        label for label in all_labels if label[0] in heads and label[1:] in pairs
    }
    # Where only the final word changes, an actual title distinguishes two
    # items from two descriptions of an item ("the Alder survey began/ended").
    rivals = {
        label
        for label in named_items - wanted
        if any(
            label[0] == target[0]
            and (label[1] != target[1] or (label in titles and target in titles))
            for target in wanted
        )
    }
    return [
        hit
        for hit, labels in zip(matches, by_source)
        if labels & wanted or not (labels & rivals) or _linked_evidence(hit)
    ]


def distinguish_named_memories(question, matches):
    """Exclude an explicit competing name only when the requested name has a source."""
    if len(matches) < 2 or _BROAD_OR_NEGATED.search(question):
        return matches
    names_by_match = []
    for match in matches:
        meta = match.get("metadata") or {}
        names = set(_named_phrases(str(match.get("text") or "")))
        names.update(_named_phrases(str(meta.get("title") or "")))
        names_by_match.append(names)
    question_words = " ".join(
        re.findall(r"[^\W_]+(?:[-'][^\W_]+)*", question.casefold())
    )
    confirmed = {
        name
        for name in set().union(*names_by_match)
        if len(name) >= 2
        and re.search(
            r"(?<!\w)" + re.escape(" ".join(name)) + r"(?!\w)", question_words
        )
    }
    if not confirmed:
        return matches

    def competing_name(names):
        for target in confirmed - names:
            for name in names - confirmed:
                # A source can identify the right owner but describe a different
                # named project. Shorter aliases and unrelated labels stay eligible.
                if (
                    len(name) >= 2
                    and (name[0] == target[0] or name[-1] == target[-1])
                    and not (set(name) <= set(target) or set(target) <= set(name))
                ):
                    return True
        return False

    return [
        match
        for match, names in zip(matches, names_by_match)
        if _linked_evidence(match) or not competing_name(names)
    ]


def _word_pairs(text):
    """Adjacent content words only; punctuation and stop words break a phrase."""
    previous = ""
    for token in re.finditer(r"[^\W_]+|[^\w\s]", text.casefold()):
        part = token.group()
        if len(part) < 2 or part in _QUERY_STOP_WORDS:
            previous = ""
            continue
        if previous:
            yield previous, part
        previous = part


def rank_source_evidence(query: str, matches: list[dict]) -> list[dict]:
    """Prefer the more specific of two passages that match the same query phrase."""
    ranked = list(distinguish_named_memories(query, matches))
    query_pairs = set(_word_pairs(query))
    if not query_pairs or len(ranked) < 2 or _BROAD_OR_NEGATED.search(query):
        return ranked

    ranked = _distinguish_named_items(query, ranked)
    evidence = []
    for hit in ranked:
        meta = hit.get("metadata") or {}
        pairs = chain(
            _word_pairs(str(hit.get("text") or "")),
            _word_pairs(str(meta.get("title") or "")),
        )
        evidence.append(
            set() if _linked_evidence(hit) else query_pairs.intersection(pairs)
        )

    # Comparing strict supersets keeps the provider order for paraphrases,
    # independent parts of a question, and equally well identified subjects.
    for index, shared in enumerate(evidence):
        if not shared:
            continue
        best = index
        for later in range(index + 1, len(ranked)):
            if evidence[best] < evidence[later]:
                best = later
        if best != index:
            ranked[index], ranked[best] = ranked[best], ranked[index]
            evidence[index], evidence[best] = evidence[best], shared
    return ranked


def recall_terms(text: str) -> set[str]:
    return {
        token.rstrip("s") if len(token) > 4 and not token.endswith("ss") else token
        for token in re.findall(r"[^\W_]+", text.casefold())
        if len(token) > 1 and token not in _QUERY_STOP_WORDS
    }


def memory_key_from_meta(meta):
    if not isinstance(meta, dict):
        return None
    if key := str(meta.get("memory_key") or "").strip():
        return key
    for field in ("root_source", "source"):
        source = str(meta.get(field) or "").strip()
        if source.startswith("memory:"):
            return source.removeprefix("memory:").split("#chunk:", 1)[0] or None
    return None


def memory_retrieval_value(value):
    """Use the saved wording of a legacy memory.save envelope as search evidence."""
    if (
        isinstance(value, dict)
        and isinstance(value.get("text"), str)
        and any(
            isinstance(value.get(field), list)
            for field in ("graph_nodes", "graph_claims", "graph_triples")
        )
    ):
        return value["text"]
    return value


def recall_word_score(query_terms: set[str], *fields) -> float:
    if not query_terms:
        return 0.0
    terms = recall_terms(" ".join(str(value) for value in fields if value))
    return len(query_terms & terms) / len(query_terms)


def merge_graph_memory_matches(query, matches, graph_matches):
    """Rank additional routes to a source together, keeping its best citation once."""
    if not graph_matches:
        return matches
    graph_keys = {hit["metadata"]["memory_key"] for hit in graph_matches}
    terms = recall_terms(query)

    def rank(hit):
        meta = hit.get("metadata") or {}
        raw = hit.get("score")
        score = float(raw) if isinstance(raw, (int, float)) else 0.0
        wording = recall_word_score(terms, hit.get("text"), memory_key_from_meta(meta))
        # A matching graph label can identify a note whose wording uses an alias.
        evidence = score if meta.get("retrieved_via") == "graph" else wording
        return max(score, evidence), evidence

    candidates = [row for row in matches if isinstance(row, dict)] + graph_matches
    seen = set()
    merged = []
    for hit in sorted(candidates, key=rank, reverse=True):
        key = memory_key_from_meta(hit.get("metadata"))
        if key in graph_keys:
            if key in seen:
                continue
            seen.add(key)
        merged.append(hit)
    return merged


def add_supporting_source(matches, support, top_k, question):
    """Include one current supporting note without displacing its anchor or a better topical hit."""
    if not support or not matches or top_k < 2:
        return matches
    keys = [memory_key_from_meta(hit.get("metadata")) for hit in matches]
    key = support["source_ref"]["key"]
    anchor = support["anchor_ref"]["key"]
    if key in keys or anchor not in keys:
        return matches
    excerpt = support["excerpt"]
    if len(matches) >= top_k:
        terms = recall_terms(question)
        last = matches[-1]
        if keys[-1] == anchor or recall_word_score(
            terms, last.get("text"), keys[-1]
        ) > recall_word_score(terms, excerpt, key):
            return matches
    source = "memory:" + key
    hit = {
        "id": support.get("doc_id"),
        "text": excerpt,
        "metadata": {
            "memory_key": key,
            "source": source,
            "retrieved_via": "supporting_source",
        },
    }
    return [*matches[: top_k - 1], hit]


def rank_lexical_candidates(text: str, matches: list[dict], top_k: int) -> list[dict]:
    """Whole-text hash distance has no semantic meaning. Rank by word evidence."""
    query_terms = recall_terms(text)
    if not query_terms:
        return []
    ranked = []
    for match in matches:
        meta = match["metadata"]
        fields = [
            match["text"],
            meta.get("memory_key"),
            meta.get("hint"),
            meta.get("title"),
        ]
        score = recall_word_score(query_terms, *fields)
        if score:
            ranked.append(
                {
                    **match,
                    "score": score,
                    "metadata": {**meta, "retrieved_via": "lexical"},
                }
            )
    ranked.sort(key=lambda row: (-row["score"], str(row.get("id") or "")))
    return ranked[:top_k]
