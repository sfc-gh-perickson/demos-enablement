"""One read-only check for every place the app runs SQL it did not write (Cortex Code sessions, expected-answer drafts).

A text check is a backstop, not a sandbox: functions can still have side effects. Run those sessions under a role that
can only read for a hard guarantee (see CODE_REVIEW.md). What it does: one statement, starting with a read verb, with no
write keyword or SYSTEM$ call outside string literals, comments and quoted identifiers.
"""

import re

READ_VERBS = ("SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "LIST")
WRITE_WORDS = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE|GRANT|REVOKE|CALL|COPY|PUT|GET|REMOVE|RM|"
                         r"EXECUTE|UNDROP|USE|BEGIN|COMMIT|ROLLBACK|SET|UNSET)\b", re.I)
SYSTEM_FN = re.compile(r"\bSYSTEM\$", re.I)
_STRIP = re.compile(r"\$\$.*?\$\$|'(?:[^'\\]|\\.|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|//[^\n]*|/\*.*?\*/", re.S)


def code_only(sql):
    """The SQL with string literals, $$ blocks, quoted identifiers and comments blanked out."""
    return _STRIP.sub(" ", sql or "")


def check(sql, verbs=READ_VERBS):
    """None when `sql` is a single read-only statement starting with one of `verbs`, else the reason it is refused."""
    body = (sql or "").strip().rstrip(";").strip()
    bare = code_only(body)
    if ";" in bare:
        return "one statement at a time"
    first = (re.match(r"\s*\(*\s*([A-Za-z]+)", bare) or [None, ""])[1].upper()
    if first not in verbs:
        return f"only {' / '.join(verbs)} statements are allowed"
    w = WRITE_WORDS.search(bare)
    if w and not (first in ("SHOW", "DESCRIBE", "DESC", "LIST") and w.group(1).upper() == "GET"):
        return f"'{w.group(1).upper()}' is not allowed in a read-only session"
    if SYSTEM_FN.search(bare):
        return "SYSTEM$ functions are not allowed in a read-only session"
    return None
