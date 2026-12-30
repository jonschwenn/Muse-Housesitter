"""Version parsing and range comparison (spec section 5.1).

Pure helpers only: no I/O. Every function treats its inputs as
untrusted data and returns a fallback instead of raising.
"""

from __future__ import annotations

# Longest operators first so "<=" wins over "<".
_OPERATORS = ("<=", "≤", ">=", "<", ">", "=")


def parse_version(text):
    """Return a plain version as four ints, or None if it is not plain.

    A plain version is 2 to 4 dot-separated groups of 1 to 9 ASCII
    digits, with nothing else in the string. Missing groups are 0.
    """
    if not isinstance(text, str):
        return None
    if len(text) < 3 or len(text) > 39:
        return None
    parts = text.split(".")
    if not 2 <= len(parts) <= 4:
        return None
    values = []
    for part in parts:
        if not 1 <= len(part) <= 9:
            return None
        for char in part:
            if char < "0" or char > "9":
                return None
        values.append(int(part))
    while len(values) < 4:
        values.append(0)
    return tuple(values)


def _parse_plain_or_beta(text):
    """Return (tuple, plain_text, is_beta) for a plain or beta version.

    A beta is a plain version plus ``b`` and 1 to 4 ASCII digits, as
    in an advisory's range or fixed version (spec coverage section
    5.3). ``parse_version`` itself still refuses a beta, so installed
    versions, ``ack`` fixed versions and CVE records do not accept
    one. Anything else is None.
    """
    plain = parse_version(text)
    if plain is not None:
        return plain, text, False
    if not isinstance(text, str) or len(text) < 5 or len(text) > 44:
        return None
    index = text.find("b")
    if index <= 0:
        return None
    suffix = text[index + 1:]
    if not 1 <= len(suffix) <= 4:
        return None
    for char in suffix:
        if char < "0" or char > "9":
            return None
    base = text[:index]
    base_tuple = parse_version(base)
    if base_tuple is None:
        return None
    return base_tuple, base, True


def parse_fixed(text):
    """Return the plain version named by a fixed-version text, or None.

    Readable forms: ``X``, ``>= X`` (space optional), ``X and newer``,
    ``X and later``, ``X or newer`` and ``X or later``. Outer
    whitespace is ignored. The version text is returned as written,
    except that a beta ``XbN`` is shown as its plain ``X`` (coverage
    section 5.3: fixed in ``Xb2`` means fixed in ``X``).
    """
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.startswith(">="):
        rest = stripped[2:].strip()
        parsed = _parse_plain_or_beta(rest)
        return parsed[1] if parsed is not None else None
    parts = stripped.split()
    if len(parts) == 1:
        parsed = _parse_plain_or_beta(parts[0])
        return parsed[1] if parsed is not None else None
    if (
        len(parts) == 3
        and parts[1] in ("and", "or")
        and parts[2] in ("newer", "later")
    ):
        parsed = _parse_plain_or_beta(parts[0])
        return parsed[1] if parsed is not None else None
    return None


def _range_result(installed, text, allow_beta):
    """Range test shared by advisories (beta-aware) and CVE records.

    With ``allow_beta`` a beta bound compares a plain installed
    version by the coverage section 5.3 table: ``< XbN`` and
    ``<=``/``≤ XbN`` mean below ``X``; ``>``/``>= XbN`` mean ``X``
    or newer; ``= XbN`` or a bare ``XbN`` match no plain version.
    In ``A to B`` the start follows the ``>=`` row and the end the
    ``<=`` row. Without it only plain bounds are readable, which
    keeps CVE record comparison unchanged.
    """
    installed_tuple = parse_version(installed)
    if installed_tuple is None:
        return None
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None

    def parse_bound(value):
        if allow_beta:
            return _parse_plain_or_beta(value)
        plain = parse_version(value)
        return (plain, value, False) if plain is not None else None

    parts = stripped.split()
    if "to" in parts:
        if len(parts) != 3 or parts[1] != "to":
            return None
        low = parse_bound(parts[0])
        high = parse_bound(parts[2])
        if low is None or high is None:
            return None
        if installed_tuple < low[0]:
            return False
        if high[2]:
            return installed_tuple < high[0]
        return installed_tuple <= high[0]
    terms = stripped.split(",")
    results = []
    for raw_term in terms:
        term = raw_term.strip()
        if not term:
            return None
        operator = None
        rest = term
        for candidate in _OPERATORS:
            if term.startswith(candidate):
                operator = candidate
                rest = term[len(candidate):].strip()
                break
        if operator is None:
            if len(terms) != 1:
                return None
            parsed = parse_bound(term)
            if parsed is None:
                return None
            if parsed[2]:
                return False
            return installed_tuple == parsed[0]
        parsed = parse_bound(rest)
        if parsed is None:
            return None
        wanted, _text, is_beta = parsed
        if operator == "<":
            results.append(installed_tuple < wanted)
        elif operator in ("<=", "≤"):
            if is_beta:
                results.append(installed_tuple < wanted)
            else:
                results.append(installed_tuple <= wanted)
        elif operator == ">":
            if is_beta:
                results.append(installed_tuple >= wanted)
            else:
                results.append(installed_tuple > wanted)
        elif operator == ">=":
            results.append(installed_tuple >= wanted)
        else:  # "="
            if is_beta:
                results.append(False)
            else:
                results.append(installed_tuple == wanted)
    return all(results)


def in_range(installed, text):
    """Return True/False if installed is inside/outside a readable range.

    Return None if the installed version is not plain or the range
    cannot be read. Readable ranges are an operator before a plain
    or beta version, several of those separated by commas, a bare
    version (exact match), and ``A to B`` (inclusive, whitespace
    around ``to`` required). Spaces around operators and commas are
    optional; outer whitespace is ignored. Beta bounds follow
    coverage section 5.3; an installed beta still gives None.
    """
    return _range_result(installed, text, True)


def _as_pair_list(value):
    """Copy a list/tuple argument; anything else counts as no pairs."""
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _unpack_pair(item):
    """Return (range_text, fixed_text) for a pair, else (None, None)."""
    if isinstance(item, (list, tuple)) and len(item) == 2:
        return item[0], item[1]
    return None, None


def _lowest_above(candidates, installed_tuple):
    """Lowest (tuple, text) candidate above installed_tuple, or None.

    ``candidates`` holds (tuple, text) pairs. Ties keep the first
    candidate seen. When installed_tuple is None, any candidate wins.
    """
    best = None
    for candidate_tuple, candidate_text in candidates:
        if candidate_tuple is None or candidate_text is None:
            continue
        if installed_tuple is not None and candidate_tuple <= installed_tuple:
            continue
        if best is None or candidate_tuple < best[0]:
            best = (candidate_tuple, candidate_text)
    return best


def _combine(results, installed_tuple):
    """Combine (relation, fix_tuple, fix_text) results, spec section 5.1."""
    if not results:
        return ("unknown", None)
    relations = [relation for relation, _fix_tuple, _fix_text in results]
    if "affected" in relations:
        winning = "affected"
    elif "unknown" in relations:
        winning = "unknown"
    else:
        return ("not_affected", None)
    candidates = [
        (fix_tuple, fix_text)
        for relation, fix_tuple, fix_text in results
        if relation == winning
    ]
    best = _lowest_above(candidates, installed_tuple)
    return (winning, best[1] if best is not None else None)


def _fixed_of(fixed_text):
    """Return (fix_tuple, fix_text) for a fixed-version text."""
    fixed_str = parse_fixed(fixed_text)
    if fixed_str is None:
        return None, None
    return parse_version(fixed_str), fixed_str


def compare_ranges(installed, ranges):
    """Compare an installed version against (range, fixed) pairs.

    Returns (relation, fixed) where relation is ``affected``,
    ``unknown`` or ``not_affected``.
    """
    pairs = _as_pair_list(ranges)
    installed_tuple = parse_version(installed)
    if installed_tuple is None:
        candidates = []
        for item in pairs:
            _range_text, fixed_text = _unpack_pair(item)
            fix_tuple, fix_str = _fixed_of(fixed_text)
            if fix_tuple is not None:
                candidates.append((fix_tuple, fix_str))
        best = _lowest_above(candidates, None)
        return ("unknown", best[1] if best is not None else None)
    results = []
    for item in pairs:
        range_text, fixed_text = _unpack_pair(item)
        fix_tuple, fix_str = _fixed_of(fixed_text)
        if fix_tuple is not None and installed_tuple >= fix_tuple:
            relation = "not_affected"
        else:
            inside = in_range(installed, range_text)
            if inside is None:
                relation = "unknown"
            elif inside:
                relation = "affected"
            else:
                relation = "not_affected"
        results.append((relation, fix_tuple, fix_str))
    return _combine(results, installed_tuple)


def compare_below(installed, fixed):
    """Blog-post rule: below the fix is affected, from the fix onwards not."""
    fix_tuple, fix_str = _fixed_of(fixed)
    if fix_tuple is None:
        return ("unknown", None)
    installed_tuple = parse_version(installed)
    if installed_tuple is None:
        return ("unknown", fix_str)
    if installed_tuple < fix_tuple:
        return ("affected", fix_str)
    return ("not_affected", None)


def _entry_fields(entry):
    """Return (version, less_than, less_than_or_equal), tolerating odd dicts."""
    try:
        return (
            entry.get("version"),
            entry.get("lessThan"),
            entry.get("lessThanOrEqual"),
        )
    except Exception:
        return None, None, None


def _group_result(group, installed_tuple):
    """Result for the "same start and end" group, spec section 5.1."""
    line = installed_tuple[:2]
    same_line = [(fix_tuple, fix_text) for fix_tuple, fix_text in group
                 if fix_tuple[:2] == line]
    if same_line:
        best_tuple, best_text = same_line[0]
        for fix_tuple, fix_text in same_line[1:]:
            if fix_tuple > best_tuple:
                best_tuple, best_text = fix_tuple, fix_text
        relation = "affected" if installed_tuple < best_tuple else "not_affected"
        return relation, best_tuple, best_text
    if all(installed_tuple < fix_tuple for fix_tuple, _text in group):
        best = _lowest_above(group, None)
        return "affected", best[0], best[1]
    if all(installed_tuple > fix_tuple for fix_tuple, _text in group):
        return "not_affected", None, None
    best = _lowest_above(group, installed_tuple)
    fix_tuple = best[0] if best is not None else None
    fix_text = best[1] if best is not None else None
    return "unknown", fix_tuple, fix_text


def _normal_entry_result(installed, installed_tuple, fields):
    """Result for one CVE entry that is not in the same-start-and-end group."""
    version, less_than, less_than_or_equal = fields
    has_less = less_than is not None
    has_lte = less_than_or_equal is not None
    version_tuple = parse_version(version)
    less_tuple = parse_version(less_than) if has_less else None
    lte_tuple = parse_version(less_than_or_equal) if has_lte else None
    less_text = less_than if less_tuple is not None else None

    if has_less and has_lte:
        if less_tuple is not None and installed_tuple >= less_tuple:
            return "not_affected", less_tuple, less_text
        return "unknown", less_tuple, less_text
    if has_less:
        if less_tuple is not None and installed_tuple >= less_tuple:
            return "not_affected", less_tuple, less_text
        if less_tuple is None:
            return "unknown", None, None
        if version == "0":
            return "affected", less_tuple, less_text
        if version_tuple is None:
            return "unknown", less_tuple, less_text
        if version_tuple <= installed_tuple < less_tuple:
            return "affected", less_tuple, less_text
        return "not_affected", less_tuple, less_text
    if has_lte:
        if lte_tuple is None:
            return "unknown", None, None
        if version == "0":
            if installed_tuple <= lte_tuple:
                return "affected", None, None
            return "not_affected", None, None
        if version_tuple is None:
            return "unknown", None, None
        if version_tuple <= installed_tuple <= lte_tuple:
            return "affected", None, None
        return "not_affected", None, None
    # CVE records keep plain-only bounds (coverage section 5.3 is
    # for advisory ranges and fixed versions).
    inside = _range_result(installed, version, False)
    if inside is None:
        return "unknown", None, None
    if inside:
        return "affected", None, None
    return "not_affected", None, None


def compare_cve(installed, entries):
    """Compare an installed version against one CVE product's entries.

    ``entries`` is the ``versions`` list of one ``affected`` product
    in a CVE JSON record. Returns (relation, fixed).
    """
    kept = []
    for entry in _as_pair_list(entries):
        if not isinstance(entry, dict):
            continue
        try:
            status = entry.get("status")
        except Exception:
            continue
        if status != "affected":
            continue
        kept.append(entry)
    if not kept:
        return ("unknown", None)

    installed_tuple = parse_version(installed)
    if installed_tuple is None:
        candidates = []
        for entry in kept:
            _version, less_than, _lte = _entry_fields(entry)
            less_tuple = parse_version(less_than)
            if less_tuple is not None:
                candidates.append((less_tuple, less_than))
        best = _lowest_above(candidates, None)
        return ("unknown", best[1] if best is not None else None)

    group = []
    normal_fields = []
    for entry in kept:
        fields = _entry_fields(entry)
        version, less_than, less_than_or_equal = fields
        version_tuple = parse_version(version)
        less_tuple = parse_version(less_than)
        if (
            less_than_or_equal is None
            and version_tuple is not None
            and less_tuple is not None
            and version_tuple == less_tuple
        ):
            group.append((less_tuple, less_than))
        else:
            normal_fields.append(fields)

    results = []
    for fields in normal_fields:
        results.append(_normal_entry_result(installed, installed_tuple, fields))
    if group:
        results.append(_group_result(group, installed_tuple))
    return _combine(results, installed_tuple)
