"""Reproduce recipes: turn a metric's query traces into runnable python /
bash / js scripts that re-fetch every trace and re-apply the unification."""

from __future__ import annotations

import json
from typing import Any

from .backends import _AUTHOR_BUCKET_CAP, _AUTHOR_PAGE_SIZE, _TTFA_FIELDS
from .model import QueryTrace

_API_PATH_BY_ENGINE = {
    "cypher": "/api/databases/cypher/query",
    "sparql": "/api/databases/sparql/query",
    "opensearch": "/api/databases/opensearch/query",
}


def _py_pretty_dict(obj: Any, indent: int = 4) -> str:
    """Format a Python dict / list as a clean multi-line literal.

    ``json.dumps`` already produces valid Python (JSON is a strict
    subset of Python's literal syntax for these types), so we use it
    with indent + ensure_ascii=False, then post-process to swap
    JSON's ``true``/``false``/``null`` for Python's ``True``/
    ``False``/``None`` so the script is paste-runnable.
    """
    s = json.dumps(obj, indent=indent, ensure_ascii=False)
    # Word-boundary swaps so we don't touch strings that happen to
    # *contain* ``true`` etc.
    return (
        s.replace(": true,", ": True,")
        .replace(": false,", ": False,")
        .replace(": null,", ": None,")
        .replace(": true\n", ": True\n")
        .replace(": false\n", ": False\n")
        .replace(": null\n", ": None\n")
        .replace(": true}", ": True}")
        .replace(": false}", ": False}")
        .replace(": null}", ": None}")
    )


def _js_pretty_object(obj: Any, indent: int = 2) -> str:
    """Format a Python dict / list as a JSON literal suitable for
    pasting into a JS file. JSON is valid ES6, so ``json.dumps`` with
    indenting is enough.
    """
    return json.dumps(obj, indent=indent, ensure_ascii=False)


def _os_request(trace: QueryTrace) -> tuple[dict[str, Any], bool]:
    """The ``/api/databases/opensearch/query`` body that replays ``trace``,
    and whether its query parsed as JSON (it always does for the DSL traces
    the metrics emit; a non-JSON query is passed through as text).

    The console's DSL mode takes the target index *inside* the query object
    — ``{"mode": "dsl", "query": {"index": "<index>", "size": 0, …}}`` — and
    answers 400 without it; it pops ``index`` and posts the rest to
    ``/<index>/_search``. The trace's ``query`` is only that rest, so the
    index it was sent to is put back in front here.
    """
    mode = trace.mode or "dsl"
    try:
        query = json.loads(trace.query)
    except Exception:  # noqa: BLE001
        return {"mode": mode, "query": trace.query}, False
    if isinstance(query, dict) and trace.index:
        query = {"index": trace.index, **query}
    return {"mode": mode, "query": query}, True


def _build_recipes(
    *,
    label: str,
    traces: list[QueryTrace],
    extracts: list[dict[str, str]],
    combine: dict[str, str],
) -> dict[str, str]:
    """Generate ``python``, ``bash``, and ``js`` scripts that reproduce
    the metric end-to-end.

    Parameters
    ----------
    label
        Human-readable name for the printed result (e.g. ``"contributors"``).
    traces
        The same list rendered above; each carries its engine + query.
    extracts
        ``len(extracts) == len(traces)``. Each entry is a dict with
        ``python`` / ``bash`` / ``js`` keys giving the per-language
        expression that pulls a value out of that trace's response
        (referencing ``r1``, ``r2``, … for response objects).
    combine
        Dict with ``python`` / ``bash`` / ``js`` keys giving the final
        unification logic. Each language's expression must end up
        assigning to a local variable named ``headline``.
    """
    # ── Python ────────────────────────────────────────────────────────
    py: list[str] = [
        f'"""Reproduce the CHAOSS \'{label}\' metric. Set OPENPULSE_TOKEN before running."""',
        "import os",
        "import requests",
        "from requests.auth import HTTPBasicAuth",
        "",
        'BASE = "http://openpulse.epfl.ch:7507"',
        'AUTH = HTTPBasicAuth("openpulse", os.environ["OPENPULSE_TOKEN"])',
        "",
        "def post(path, body):",
        "    r = requests.post(BASE + path, json=body, auth=AUTH, timeout=30)",
        "    r.raise_for_status()",
        "    return r.json()",
        "",
    ]
    for i, (t, ex) in enumerate(zip(traces, extracts), start=1):
        path = _API_PATH_BY_ENGINE.get(t.engine, "/api/databases/cypher/query")
        py.append(f"# ── trace {i}: {t.title} ──")
        if t.engine == "opensearch":
            body, _ = _os_request(t)
            py.append(f"body{i} = {_py_pretty_dict(body)}")
            py.append(f"r{i} = post({path!r}, body{i})")
        else:
            # Triple-quoted string literal keeps the query readable.
            triple_q = (
                '"""'
                + t.query.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
                + '"""'
            )
            py.append(f"query{i} = {triple_q}")
            py.append(f'r{i} = post({path!r}, {{"query": query{i}}})')
        py.append(f"v{i} = {ex['python']}")
        py.append("")
    py.append("# ── unification ──")
    py.append(combine["python"])
    py.append(f'print(f"{label} = {{headline}}")')
    python_script = "\n".join(py)

    # ── Bash ──────────────────────────────────────────────────────────
    bash: list[str] = [
        "#!/usr/bin/env bash",
        f"# Reproduce the CHAOSS '{label}' metric (requires curl + jq).",
        "set -euo pipefail",
        "",
        'BASE="http://openpulse.epfl.ch:7507"',
        'AUTH="openpulse:${OPENPULSE_TOKEN:?set OPENPULSE_TOKEN before running}"',
        "",
    ]
    for i, (t, ex) in enumerate(zip(traces, extracts), start=1):
        path = _API_PATH_BY_ENGINE.get(t.engine, "/api/databases/cypher/query")
        if t.engine == "opensearch":
            body, parsed = _os_request(t)
            body_json = json.dumps(body, indent=2 if parsed else None)
        else:
            body_json = json.dumps({"query": t.query}, indent=2)
        # Single-quoted heredoc ``<<'__BODY__'`` prevents shell from
        # touching ``$`` / ``"`` etc inside the JSON.
        bash.append(f"# ── trace {i}: {t.title} ──")
        bash.append(f"body{i}=$(cat <<'__BODY__'")
        bash.append(body_json)
        bash.append("__BODY__")
        bash.append(")")
        bash.append(
            f'r{i}=$(curl -sf -u "$AUTH" -H "content-type: application/json" \\\n'
            f'        -X POST "$BASE{path}" --data "$body{i}")'
        )
        bash.append(f"v{i}=$(echo \"$r{i}\" | jq -r '{ex['bash']}')")
        bash.append("")
    bash.append("# ── unification ──")
    bash.append(combine["bash"])
    bash.append(f'echo "{label} = $headline"')
    bash_script = "\n".join(bash)

    # ── JavaScript (Node 18+ with built-in fetch) ─────────────────────
    js: list[str] = [
        f"// Reproduce the CHAOSS '{label}' metric. Set OPENPULSE_TOKEN.",
        "// Requires Node 18+ (built-in fetch + Buffer).",
        "",
        'const BASE = "http://openpulse.epfl.ch:7507";',
        "const TOKEN = process.env.OPENPULSE_TOKEN;",
        'if (!TOKEN) { console.error("set OPENPULSE_TOKEN"); process.exit(1); }',
        'const AUTH = "Basic " + Buffer.from(`openpulse:${TOKEN}`).toString("base64");',
        "",
        "async function post(path, body) {",
        "  const r = await fetch(BASE + path, {",
        '    method: "POST",',
        '    headers: { "Authorization": AUTH, "Content-Type": "application/json" },',
        "    body: JSON.stringify(body),",
        "  });",
        '  if (!r.ok) throw new Error("HTTP " + r.status);',
        "  return r.json();",
        "}",
        "",
        "(async () => {",
    ]
    for i, (t, ex) in enumerate(zip(traces, extracts), start=1):
        path = _API_PATH_BY_ENGINE.get(t.engine, "/api/databases/cypher/query")
        js.append(f"  // ── trace {i}: {t.title} ──")
        if t.engine == "opensearch":
            body_str = _js_pretty_object(_os_request(t)[0], indent=2)
            # Re-indent so the literal sits inside the IIFE.
            body_str = "\n".join("  " + ln for ln in body_str.splitlines())
            js.append(f"  const r{i} = await post({json.dumps(path)},\n{body_str});")
        else:
            # Backtick template literal handles multi-line + embedded
            # quotes naturally; escape backticks if any appear.
            escaped = t.query.replace("\\", "\\\\").replace("`", "\\`")
            js.append(f"  const r{i} = await post({json.dumps(path)}, {{")
            js.append(f"    query: `{escaped}`,")
            js.append("  });")
        js.append(f"  const v{i} = {ex['js']};")
        js.append("")
    js.append("  // ── unification ──")
    for line in combine["js"].splitlines():
        js.append(f"  {line}")
    js.append(f"  console.log(`{label} = ${{headline}}`);")
    js.append("})();")
    js_script = "\n".join(js)

    return {"python": python_script, "bash": bash_script, "js": js_script}


def _author_recipe_prelude(trace_no: int, trace: QueryTrace) -> dict[str, str]:
    """Recipe snippets (``python`` / ``bash`` / ``js``) that rebuild the
    per-person ``authors`` list from ``trace`` (trace number ``trace_no``)
    the same way :func:`_collect_authors` does: follow ``after_key`` across
    pages, then merge alias rows per ``author_uuid``. Each metric appends its
    own one-line filter over ``authors``.
    """
    n = trace_no
    path = _API_PATH_BY_ENGINE["opensearch"]
    page, cap = _AUTHOR_PAGE_SIZE, _AUTHOR_BUCKET_CAP
    python = (
        "# Read every composite page (follow after_key), then merge alias rows per person.\n"
        f"rows, resp = [], r{n}\n"
        "while True:\n"
        "    agg = (resp.get('raw') or {}).get('aggregations', {}).get('by_author', {})\n"
        "    page = agg.get('buckets', [])\n"
        "    rows.extend(page)\n"
        f"    if len(page) < {page} or not agg.get('after_key') or len(rows) >= {cap}:\n"
        "        break\n"
        f"    body{n}['query']['aggs']['by_author']['composite']['after'] = agg['after_key']\n"
        f"    resp = post({path!r}, body{n})\n"
        "people = {}\n"
        "for b in rows:\n"
        "    key = b['key'].get('uuid') or 'name:' + (b['key'].get('name') or '')\n"
        "    p = people.setdefault(key, {'doc_count': 0, 'first': None, 'last': None})\n"
        "    p['doc_count'] += b['doc_count']\n"
        "    first = (b.get('first') or {}).get('value')\n"
        "    last = (b.get('last') or {}).get('value')\n"
        "    if first is not None:\n"
        "        p['first'] = first if p['first'] is None else min(p['first'], first)\n"
        "    if last is not None:\n"
        "        p['last'] = last if p['last'] is None else max(p['last'], last)\n"
        "authors = sorted(people.values(), key=lambda p: -p['doc_count'])\n"
    )
    bash = (
        "# Read every composite page (follow after_key), then merge alias rows per person.\n"
        f'rows=$(mktemp); resp="$r{n}"; page_body="$body{n}"\n'
        "while :; do\n"
        '  echo "$resp" | jq -c \'.raw.aggregations.by_author.buckets[]?\' >> "$rows"\n'
        "  n_page=$(echo \"$resp\" | jq '.raw.aggregations.by_author.buckets | length')\n"
        "  after=$(echo \"$resp\" | jq -c '.raw.aggregations.by_author.after_key // empty')\n"
        f'  if [ "$n_page" -lt {page} ] || [ -z "$after" ] || [ "$(wc -l < "$rows")" -ge {cap} ]; then break; fi\n'
        '  page_body=$(echo "$page_body" | jq -c --argjson a "$after" '
        "'.query.aggs.by_author.composite.after = $a')\n"
        '  resp=$(curl -sf -u "$AUTH" -H "content-type: application/json" \\\n'
        f'        -X POST "$BASE{path}" --data "$page_body")\n'
        "done\n"
        'authors=$(jq -sc \'[group_by(if (.key.uuid // "") != "" then .key.uuid '
        'else "name:" + (.key.name // "") end)[] | '
        "{doc_count: (map(.doc_count) | add), "
        "first: (map(.first.value | select(. != null)) | min), "
        "last: (map(.last.value | select(. != null)) | max)}] "
        '| sort_by(-.doc_count)\' "$rows")\n'
        'rm -f "$rows"\n'
    )
    js = (
        "// Read every composite page (follow after_key), then merge alias rows per person.\n"
        f"const pageBody = {json.dumps(_os_request(trace)[0])};\n"
        "const rows = [];\n"
        f"let resp = r{n};\n"
        "for (;;) {\n"
        "  const agg = resp.raw?.aggregations?.by_author || {};\n"
        "  const page = agg.buckets || [];\n"
        "  for (const b of page) rows.push(b);\n"
        f"  if (page.length < {page} || !agg.after_key || rows.length >= {cap}) break;\n"
        "  pageBody.query.aggs.by_author.composite.after = agg.after_key;\n"
        f"  resp = await post({json.dumps(path)}, pageBody);\n"
        "}\n"
        "const people = new Map();\n"
        "for (const b of rows) {\n"
        "  const key = b.key.uuid || 'name:' + (b.key.name || '');\n"
        "  const p = people.get(key) || { doc_count: 0, first: null, last: null };\n"
        "  p.doc_count += b.doc_count;\n"
        "  const first = b.first?.value ?? null;\n"
        "  const last = b.last?.value ?? null;\n"
        "  if (first !== null) p.first = p.first === null ? first : Math.min(p.first, first);\n"
        "  if (last !== null) p.last = p.last === null ? last : Math.max(p.last, last);\n"
        "  people.set(key, p);\n"
        "}\n"
        "const authors = [...people.values()].sort((a, b) => b.doc_count - a.doc_count);\n"
    )
    return {"python": python, "bash": bash, "js": js}


# ── Recurring recipe fragments ───────────────────────────────────────────
# ``_build_recipes`` takes, per trace, the expression that pulls a value out
# of the response (``extracts``) and the final unification (``combine``),
# each spelled in python / bash (jq) / js. The same handful of shapes recur
# across metrics; they are written once here. ``n`` is the 1-based trace
# number (``r1``, ``r2``, …).


def _whole_response(n: int = 1) -> dict[str, str]:
    """Hand the whole response to ``combine``, which destructures it."""
    return {"python": f"r{n}", "bash": ".", "js": f"r{n}"}


def _first_column(n: int = 1) -> dict[str, str]:
    """First column of every row of a SPARQL / Cypher result, as a list."""
    return {
        "python": f"[row[0] for row in r{n}.get('rows', [])]",
        "bash": "[.rows[][0]]",
        "js": f"(r{n}.rows || []).map(row => row[0])",
    }


def _row_count(n: int = 1) -> dict[str, str]:
    """Number of rows of a SPARQL / Cypher result."""
    return {
        "python": f"len(r{n}.get('rows', []))",
        "bash": "[.rows[]] | length",
        "js": f"(r{n}.rows || []).length",
    }


def _cypher_scalar(n: int = 1) -> dict[str, str]:
    """The single number a Cypher ``RETURN count(…)`` yields (0 if no row)."""
    return {
        "python": f"r{n}['rows'][0][0] if r{n}.get('rows') else 0",
        "bash": ".rows[0][0] // 0",
        "js": f"(r{n}.rows && r{n}.rows[0]) ? r{n}.rows[0][0] : 0",
    }


def _sparql_int(n: int = 1) -> dict[str, str]:
    """The single integer literal a SPARQL ``SELECT`` yields (0 if no row)."""
    return {
        "python": f"int(r{n}['rows'][0][0]) if r{n}.get('rows') else 0",
        "bash": ".rows[0][0] | tonumber? // 0",
        "js": f"(r{n}.rows && r{n}.rows[0]) ? Number(r{n}.rows[0][0]) : 0",
    }


def _sparql_optional_int(n: int = 1, col: int = 0) -> dict[str, str]:
    """Column ``col`` of the first row of a SPARQL result as an integer, or
    ``None`` / ``null`` when there is no row or the variable is unbound — for
    the metrics that tell a reported 0 from "not reported"."""
    cell = f"r{n}['rows'][0][{col}]"
    return {
        "python": f"int({cell}) if r{n}.get('rows') and {cell} is not None else None",
        "bash": f"(.rows[0][{col}] | if . == null then null else tonumber end)",
        "js": f"r{n}.rows?.[0]?.[{col}] != null ? Number(r{n}.rows[0][{col}]) : null",
    }


def _os_field(n: int, *path: str) -> dict[str, str]:
    """One number out of an OpenSearch response, by its path under ``raw``
    (``"aggregations", "reviewed", "doc_count"``); 0 when absent."""
    *parents, leaf = path
    return {
        "python": f"r{n}.get('raw', {{}})"
        + "".join(f".get('{p}', {{}})" for p in parents)
        + f".get('{leaf}', 0)",
        "bash": ".raw." + ".".join(path) + " // 0",
        "js": f"r{n}.raw?." + "?.".join(path) + " ?? 0",
    }


def _os_median(agg: str) -> dict[str, str]:
    """The P50 of the ``percentiles`` aggregation ``agg`` in trace 1."""
    return {
        "python": f"r1.get('raw', {{}}).get('aggregations', {{}}).get('{agg}', {{}}).get('values', {{}}).get('50.0')",
        "bash": f'.raw.aggregations.{agg}.values."50.0" // 0',
        "js": f"r1.raw?.aggregations?.{agg}?.values?.['50.0'] ?? 0",
    }


def _os_ttfa_median() -> dict[str, str]:
    """The response-time P50 in trace 1, read the way ``_ttfa_read`` reads it:
    from the first ``_TTFA_FIELDS`` name that has documents (``count_<i>`` >
    0), not unconditionally from ``median_0``."""
    k = len(_TTFA_FIELDS)
    return {
        "python": "next((aggs.get(f'median_{i}', {}).get('values', {}).get('50.0')"
        " for aggs in [r1.get('raw', {}).get('aggregations', {})]"
        f" for i in range({k}) if aggs.get(f'count_{{i}}', {{}}).get('doc_count')), None)",
        "bash": f".raw.aggregations as $a | first(range({k}) as $i"
        ' | select(($a["count_\\($i)"].doc_count // 0) > 0)'
        ' | $a["median_\\($i)"].values."50.0") // 0',
        "js": "(() => { const aggs = r1.raw?.aggregations ?? {};"
        f" for (let i = 0; i < {k}; i++)"
        " if (aggs[`count_${i}`]?.doc_count) return aggs[`median_${i}`]?.values?.['50.0'] ?? 0;"
        " return 0; })()",
    }


def _duration_headline(unit: str) -> dict[str, str]:
    """``combine`` for a median duration: ``"<v1> <unit>"`` to one decimal,
    or ``—`` when there is no value."""
    return {
        "python": f"headline = f'{{v1:.1f}} {unit}' if v1 else '—'",
        "bash": f'if [ "$v1" != "null" ] && [ "$v1" != "0" ]; then headline=$(awk -v v="$v1" \'BEGIN {{ printf("%.1f {unit}", v) }}\'); else headline="—"; fi',
        "js": f"const headline = v1 ? `${{v1.toFixed(1)}} {unit}` : '—';",
    }


# ``combine`` when the headline is the one extracted value / its length.
_HEADLINE_IS_V1 = {
    "python": "headline = v1",
    "bash": "headline=$v1",
    "js": "const headline = v1;",
}
_HEADLINE_IS_LEN_V1 = {
    "python": "headline = len(v1)",
    "bash": 'headline=$(echo "$v1" | jq length)',
    "js": "const headline = v1.length;",
}
