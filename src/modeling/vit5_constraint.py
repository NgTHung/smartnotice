"""Restrict ViT5 quotes to text that occurs in the input window during generation.

After a field key and its colon (``việc:``, ``hạn:`` ...), every generated token must keep
the quote a substring of the window text. Matching follows ``vit5_format.find_quote``:
whitespace runs count as one space, ``…`` equals ``...``, and ``<unk>`` stands for one or
more non-space characters. A quote may begin at any non-space character, so a word
piece with a leading space (``▁nộp``) can start a quote whose source has no space before
it, such as ``(nộp``. Tokens outside quotes (sentinels, keys, occurrence numbers) are not
restricted; the parser still rejects invalid keys. The constraint guarantees that a
quote can be found in the window, not that it is the right evidence.

``QuoteConstraint`` is used through ``prefix_allowed_tokens_fn`` of Hugging Face
``generate``. It needs only token pieces and ids, so it can be tested without torch.
"""

import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from smartnotice.modeling.vit5_format import (
    EVENT_KEYS,
    EVENT_MARK,
    FIELD_MARK,
    OCCURRENCE_MARK,
    SPAN_KEYS,
    SPAN_MARK,
)

SPACE_PIECE = "▁"
KEY_WORDS = frozenset(EVENT_KEYS) | frozenset(SPAN_KEYS)
_MAX_KEY_TOKENS = 4


def normalize_window(text: str) -> str:
    """Return window text with NFC, ``…`` as ``...`` and each whitespace run as one space."""
    text = unicodedata.normalize("NFC", text).replace("…", "...")
    return re.sub(r"\s+", " ", text)


class _Trie:
    """Map token piece strings to ids for prefix walks along window text."""

    def __init__(self) -> None:
        self.children: dict[str, _Trie] = {}
        self.ids: list[int] = []

    def add(self, piece: str, token_id: int) -> None:
        node = self
        for char in piece:
            node = node.children.setdefault(char, _Trie())
        node.ids.append(token_id)


@dataclass(frozen=True)
class _State:
    """Generation state after a prefix: mode and, inside a quote, possible end positions."""

    mode: str  # "free", "key", "quote"
    key: str = ""
    key_tokens: int = 0
    positions: frozenset[int] | None = None  # None: quote not started yet
    loose: bool = False  # after <unk>, the next piece's leading space is optional


class QuoteConstraint:
    """Allowed-token function that keeps quotes inside each example's window text.

    ``pieces`` lists the vocabulary pieces by id (``tokenizer.convert_ids_to_tokens``).
    ``windows`` holds the raw window text of each batch row, without the task prefix.
    With beam search, Hugging Face passes the batch row index, so one window serves all
    beams of a row.
    """

    def __init__(
        self,
        pieces: Sequence[str],
        windows: Sequence[str],
        *,
        eos_id: int,
        unk_id: int,
        pad_id: int,
        special_ids: Sequence[int],
    ) -> None:
        index = {piece: token_id for token_id, piece in enumerate(pieces)}
        self.event_id = index[EVENT_MARK]
        self.field_id = index[FIELD_MARK]
        self.span_id = index[SPAN_MARK]
        self.occurrence_id = index[OCCURRENCE_MARK]
        self.colon_id = index[":"]
        self.space_id = index[SPACE_PIECE]
        self.eos_id, self.unk_id, self.pad_id = eos_id, unk_id, pad_id
        self.pieces = [piece.replace(SPACE_PIECE, " ") for piece in pieces]
        skip = set(special_ids) | {self.space_id}
        self.trie = _Trie()
        for token_id, piece in enumerate(self.pieces):
            if token_id not in skip and piece and not piece.startswith("<"):
                self.trie.add(piece, token_id)
        self.always = sorted(
            {
                self.eos_id,
                self.unk_id,
                self.space_id,
                self.event_id,
                self.field_id,
                self.span_id,
                self.occurrence_id,
            }
        )
        self.everything = list(range(len(pieces)))
        self.bind(windows)

    def bind(self, windows: Sequence[str]) -> "QuoteConstraint":
        """Use new window texts for the next ``generate`` call and clear cached states."""
        self.texts = [normalize_window(text) for text in windows]
        self._first: dict[int, list[int]] = {}
        self._states: dict[tuple[int, tuple[int, ...]], _State] = {}
        return self

    # --- matching -----------------------------------------------------------------

    def _advance(
        self, text: str, positions: frozenset[int] | None, piece_id: int, loose: bool = False
    ) -> set[int]:
        """Return quote end positions after appending one token to the quote."""
        if positions is None:
            starts = [p for p, char in enumerate(text) if char != " "]
            leading = True
        else:
            starts = list(positions)
            leading = False
        result: set[int] = set()
        if piece_id == self.unk_id:
            for p in starts:
                q = p + 1 if not leading and p < len(text) and text[p] == " " else p
                while q < len(text) and text[q] != " ":
                    q += 1
                    result.add(q)
            return result
        piece = self.pieces[piece_id]
        if leading:
            piece = piece.lstrip(" ")
            if not piece:
                return set()
        bare = piece[1:] if loose and piece.startswith(" ") else None
        for p in starts:
            if text.startswith(piece, p):
                result.add(p + len(piece))
            if bare and text.startswith(bare, p):
                result.add(p + len(bare))
        return result

    def _allowed_from(
        self, text: str, positions: frozenset[int] | None, loose: bool = False
    ) -> set[int]:
        """Collect tokens whose piece continues the quote at some end position."""
        allowed: set[int] = set()
        if positions is None:
            for p, char in enumerate(text):
                if char == " ":
                    continue
                self._walk(text, p, allowed)
                # A piece with a leading space may start a quote after punctuation.
                self._walk(" " + text[p : p + 64], 0, allowed)
            return allowed
        for p in positions:
            self._walk(text, p, allowed)
            if loose and p < len(text) and text[p] != " ":
                self._walk(" " + text[p : p + 64], 0, allowed)
        return allowed

    def _walk(self, text: str, start: int, allowed: set[int]) -> None:
        node = self.trie
        for char in text[start : start + 64]:
            node = node.children.get(char)
            if node is None:
                return
            allowed.update(node.ids)

    # --- generation state -----------------------------------------------------------

    def _step(self, row: int, state: _State, token: int) -> _State:
        if token in (self.event_id, self.field_id, self.span_id):
            return _State("key")
        if state.mode == "key":
            if token == self.colon_id:
                return _State("quote") if state.key.strip() in KEY_WORDS else _State("free")
            if state.key_tokens >= _MAX_KEY_TOKENS:
                return _State("free")
            return _State("key", state.key + self.pieces[token], state.key_tokens + 1)
        if state.mode == "quote":
            if token in (self.occurrence_id, self.eos_id, self.pad_id):
                return _State("free")
            if token == self.space_id:
                if state.positions is None:
                    return state
                text = self.texts[row]
                spaced = {p + 1 for p in state.positions if p < len(text) and text[p] == " "}
                return _State("quote", positions=state.positions | frozenset(spaced))
            text = self.texts[row]
            positions = self._advance(text, state.positions, token, state.loose)
            return _State("quote", positions=frozenset(positions), loose=token == self.unk_id)
        return state

    def state(self, row: int, ids: Sequence[int]) -> _State:
        """Return the state after a decoder prefix, reusing cached parent states."""
        key = (row, tuple(ids))
        cached = self._states.get(key)
        if cached is not None:
            return cached
        if len(ids) <= 1:
            state = _State("free")
        else:
            state = self._step(row, self.state(row, ids[:-1]), ids[-1])
        self._states[key] = state
        return state

    def allowed(self, row: int, ids: Sequence[int]) -> list[int]:
        """Return token ids allowed after a decoder prefix (first id is the start token)."""
        state = self.state(row, ids)
        if state.mode != "quote":
            return self.everything
        text = self.texts[row]
        if state.positions is None:
            if row not in self._first:
                self._first[row] = sorted(self._allowed_from(text, None) | set(self.always))
            return self._first[row]
        if not state.positions:
            # The quote has left the window text; only closing it is allowed.
            return self.always
        allowed = self._allowed_from(text, state.positions, state.loose)
        return sorted(allowed | set(self.always))

    def __call__(self, row: int, ids) -> list[int]:
        """Adapter for ``prefix_allowed_tokens_fn``; ``ids`` may be a tensor."""
        return self.allowed(row, ids.tolist() if hasattr(ids, "tolist") else list(ids))


def from_tokenizer(tokenizer, windows: Sequence[str] = ()) -> QuoteConstraint:
    """Build a constraint for a batch of window texts from a Hugging Face tokenizer."""
    pieces = tokenizer.convert_ids_to_tokens(list(range(len(tokenizer))))
    return QuoteConstraint(
        pieces,
        windows,
        eos_id=tokenizer.eos_token_id,
        unk_id=tokenizer.unk_token_id,
        pad_id=tokenizer.pad_token_id,
        special_ids=tokenizer.all_special_ids,
    )


def repeats_segment(ids: Sequence[int], starts: Collection[int]) -> bool:
    """Return whether the open segment equals an earlier complete segment.

    A segment begins at a token in ``starts`` (event or span sentinel) and runs to the
    next one. Reference targets almost never repeat a whole segment (1 of 104
    validation windows), while decoding loops do, so closing such a segment is suspect.
    """
    positions = [index for index, token in enumerate(ids) if token in starts]
    if len(positions) < 2:
        return False
    current = tuple(ids[positions[-1] :])
    bounds = [*positions, len(ids)]
    return any(tuple(ids[bounds[i] : bounds[i + 1]]) == current for i in range(len(positions) - 1))
