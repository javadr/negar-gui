"""Joins the two Zir o Zebar fonts, vowels and Latin, into one that draws both.

A text can have only one font, and there is none with both. The two are the same font with different drawing rules
(the GSUB table), so the joined one is the Latin font with a new index over the rules of both. The rules themselves are
only copied: decoding and packing their 23 MB again takes minutes.
"""

import struct
import sys
from array import array

FAMILY = "Combo"  # replaces "Latin" in the font's names; the same length keeps the name table valid
GSUB_EXTENSION, CHAINING = 7, 6  # lookup types
GPOS_EXTENSION, SINGLE = 9, 1
IGNORE_LIGATURES = 4
LOWER = 400  # of 2048 units per em: keeps the Latin letters clear of the vowels under a word


def _u16(data, at, count=1):
    return struct.unpack_from(f">{count}H", data, at)


def _tables(font):
    return {
        tag: font[at : at + size]
        for tag, _, at, size in (struct.unpack_from(">4s3I", font, 12 + 16 * i) for i in range(_u16(font, 4)[0]))
    }


def _lookups(gsub, extension):
    """[flag, mark filtering set, [(type, position in gsub)]] of every lookup."""
    start = _u16(gsub, 8)[0]
    lookups = []
    for offset in _u16(gsub, start + 2, _u16(gsub, start)[0]):
        at = start + offset
        kind, flag, count = _u16(gsub, at, 3)
        subtables = []
        for sub in _u16(gsub, at + 6, count):
            if kind == extension:
                _, real, far = struct.unpack_from(">HHI", gsub, at + sub)
                subtables.append((real, at + sub + far))
            else:
                subtables.append((kind, at + sub))
        lookups.append([flag, _u16(gsub, at + 6 + 2 * count) if flag & 0x10 else (), subtables])
    return lookups


def _features(gsub):
    """[(tag, lookup numbers)] of every feature."""
    start = _u16(gsub, 6)[0]
    features = []
    for i in range(_u16(gsub, start)[0]):
        tag, offset = struct.unpack_from(">4sH", gsub, start + 2 + 6 * i)
        features.append((tag, list(_u16(gsub, start + offset + 4, _u16(gsub, start + offset + 2)[0]))))
    return features


def _references(gsub, at):
    """Positions of the lookup numbers inside a chaining subtable."""
    if _u16(gsub, at)[0] != 2:
        raise ValueError("unknown kind of rule")
    for rule_set in _u16(gsub, at + 12, _u16(gsub, at + 10)[0]):
        if not rule_set:
            continue
        for rule in _u16(gsub, at + rule_set + 2, _u16(gsub, at + rule_set)[0]):
            p = at + rule_set + rule
            p += 2 + 2 * _u16(gsub, p)[0]  # the glyphs before
            p += 2 * _u16(gsub, p)[0]  # the glyphs themselves; the first is not listed
            p += 2 + 2 * _u16(gsub, p)[0]  # the glyphs after
            for i in range(_u16(gsub, p)[0]):
                yield p + 4 + 4 * i


def _join_rules(latin, vowels):
    lookups, extra = _lookups(latin, GSUB_EXTENSION), _lookups(vowels, GSUB_EXTENSION)
    features = _features(latin)
    shared = dict(features)[b"calt"][:1]  # "calt": the rules that look at neighbours; the first is Vazirmatn's, in both
    own = [i for i in dict(_features(vowels))[b"calt"] if i not in shared]
    vowels = bytearray(vowels)
    references = {p for i in own for kind, at in extra[i][2] if kind == CHAINING for p in _references(vowels, at)}
    moved = {}
    for old in [*sorted({_u16(vowels, p)[0] for p in references}), *own]:
        moved[old] = len(lookups)
        flag, marks, subtables = extra[old]
        if old in own:
            flag |= IGNORE_LIGATURES  # what the Latin letters are to the font: the vowel rules must see past them
        lookups.append([flag, marks, [(kind, len(latin) + at) for kind, at in subtables]])
    for p in references:
        struct.pack_into(">H", vowels, p, moved[_u16(vowels, p)[0]])

    for tag, used in features:
        if tag == b"calt":
            used += [moved[i] for i in own]
    return _table(latin, features, lookups, latin + vowels, GSUB_EXTENSION)


def _lower_latin(gpos, first, last):
    """GPOS with a rule that moves the glyphs first..last down."""
    lookups, features = _lookups(gpos, GPOS_EXTENSION), _features(gpos)
    move = struct.pack(">3Hh5H", 1, 8, 2, -LOWER, 2, 1, first, last, 0)  # 8: the glyphs follow; 2: vertical
    for tag, used in features:
        if tag == b"mark":
            used.append(len(lookups))
    lookups.append([0, (), [(SINGLE, len(gpos))]])
    return _table(gpos, features, lookups, gpos + move, GPOS_EXTENSION)


def _table(old, features, lookups, rules, extension):
    """A GSUB or GPOS table: a new index over `rules`, which starts with the old table."""
    head, tables = struct.pack(">H", len(features)), b""
    for tag, used in features:
        head += struct.pack(">4sH", tag, 2 + 6 * len(features) + len(tables))
        tables += struct.pack(f">{2 + len(used)}H", 0, len(used), *used)
    feature_list = head + tables

    index_at = 10 + len(feature_list)
    sizes = [6 + 2 * len(marks) + 10 * len(subtables) for _, marks, subtables in lookups]
    offsets = [2 + 2 * len(lookups) + sum(sizes[:i]) for i in range(len(lookups))]
    rules_at = index_at + offsets[-1] + sizes[-1]
    index = bytearray(struct.pack(f">{1 + len(offsets)}H", len(offsets), *offsets))
    for offset, (flag, marks, subtables) in zip(offsets, lookups):
        first = 6 + 2 * len(subtables) + 2 * len(marks)
        near = [first + 8 * i for i in range(len(subtables))]
        index += struct.pack(f">{3 + len(near) + len(marks)}H", extension, flag, len(near), *near, *marks)
        for sub, (kind, at) in zip(near, subtables):
            index += struct.pack(">HHI", 1, kind, rules_at + at - (index_at + offset + sub))
    header = struct.pack(">5H", 1, 0, rules_at + _u16(old, 4)[0], 10, index_at)
    return b"".join((header, feature_list, index, rules))


def _checksum(data):
    words = array("I", data + bytes(-len(data) % 4))
    if sys.byteorder == "little":
        words.byteswap()
    return sum(words) & 0xFFFFFFFF


def join(vowels, latin):
    """The bytes of the joined font. ValueError or struct.error if the fonts are not built the way they were."""
    small, tables = _tables(vowels), _tables(latin)
    letters, glyphs = _u16(small[b"maxp"], 4)[0], _u16(tables[b"maxp"], 4)[0]  # the Latin glyphs come after the letters
    if small[b"cmap"] != tables[b"cmap"] or small[b"hmtx"][: 4 * letters] != tables[b"hmtx"][: 4 * letters]:
        raise ValueError("the two fonts number their letters differently")
    tables[b"GSUB"] = _join_rules(tables[b"GSUB"], small[b"GSUB"])
    tables[b"GPOS"] = _lower_latin(tables[b"GPOS"], letters, glyphs - 1)
    for encoding in ("utf-16-be", "ascii"):
        tables[b"name"] = tables[b"name"].replace("Latin".encode(encoding), FAMILY.encode(encoding))

    at = 12 + 16 * len(tables)
    directory, body = bytearray(latin[:12]), []
    for tag, data in tables.items():
        directory += struct.pack(">4s3I", tag, _checksum(data), at, len(data))
        body.append(data + bytes(-len(data) % 4))
        at += len(body[-1])
    return bytes(directory) + b"".join(body)
