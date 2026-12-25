"""Prepare a run directory for publication: redact credentials, withhold the answer key.

`scrub` is two gates, and only one of them is about secrets.

Publication is a fail-closed allow, not a deny list. A named media or font
format is copied byte-for-byte; everything else — archives, databases, unknown
binary, non-UTF-8 text, and anything whose leading bytes identify it as a
container — is withheld, and the withholding is recorded so a reader can see
which artifacts are missing and why. Signature checks are anchored at the start
of a file, so a renamed archive is still withheld, while an approved image that
happens to embed archive bytes is not. Embedded media metadata still requires
manual review before publication.

**Credential redaction.** API keys, emails, phone numbers, local filesystem
paths, provider endpoint credentials, and internal hostnames are redacted in
text, JSON, and JSONL. Extend `PATTERNS` with shapes specific to your data.

**Answer-key withholding.** The answer key does not survive a publish. A
benchmark whose key is public has already answered itself: the next run measures
retrieval, not reasoning. So the publish path drops the graded-answer keys listed
in `GRADED_KEYS` at every depth of every published JSON and JSONL file, and
replaces each `llm_call` message body in `events.jsonl` with a size-only record.
The published ledger keeps what makes a run worth reading — cost, latency, token
counts, model identity, the provider's usage block — and drops the prompt (which
carries the task text) and the completion (which is the candidate's answer, and
is already published as `artifact.*`). Every withheld field is named in the run's
manifest entry under `scrub_withheld`; nothing is dropped silently.

The stance is one-way and there is no flag to turn it off. The reason is in
`docs/publishing.md`: keyed hashes were considered and rejected, because the
per-field booleans the reports already carry verify an answer without revealing
it, so a hash buys no verification and costs a key to distribute.

What stays published on purpose: the candidate's own output, the score, the
pass/fail verdict, per-check and per-field booleans, and the row counts. Those
describe what the model did. The key describes what the right answer was.
"""

from __future__ import annotations

import contextlib
import json
import lzma
import re
import shutil
import sys
import unicodedata
import zipfile
import zlib
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

# Extend this list with patterns that match your own sensitive data.
PATTERNS = {
    "api_key": re.compile(
        r"\b(?:"
        r"sk-or-[a-zA-Z0-9_-]{24,}"          # OpenRouter
        r"|sk-ant-[a-zA-Z0-9_-]{20,}"        # Anthropic
        r"|sk-proj-[a-zA-Z0-9_-]{20,}"       # OpenAI project
        r"|sk-[a-zA-Z0-9_-]{20,}"            # generic sk-* (OpenAI, etc.)
        r"|gsk_[a-zA-Z0-9_-]{20,}"           # Groq
        r"|xai-[a-zA-Z0-9_-]{20,}"           # xAI
        r"|AIza[a-zA-Z0-9_-]{30,}"           # Google
        r"|ghp_[a-zA-Z0-9]{30,}"             # GitHub PAT
        r"|github_pat_[a-zA-Z0-9_]{30,}"     # GitHub fine-grained PAT
        r"|AKIA[0-9A-Z]{16}"                 # AWS access key
        r"|Bearer\s+[a-zA-Z0-9_-]{16,}"
        r")\b"
    ),
    "private_key": re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        re.DOTALL,
    ),
    "url_auth": re.compile(r"(https?://)[^\s/@:]+:[^\s/@]+@"),
    "internal_host": re.compile(
        r"\b[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.(?:internal|corp|lan|local|home|intranet)\b"
    ),
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b"),
    "phone": re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"),
    "mac_path": re.compile(r"/Users/[^\s\"'<>]+"),
    "home_path": re.compile(r"/home/[^\s\"'<>]+"),
    "win_path": re.compile(r"\b[A-Za-z]:\\Users\\[^\s\"'<>]+"),
    "ip": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
}

# Filenames the scrubber will copy out of a run directory. Anything else a user
# dropped into a run dir (notes, .env, scratch files) stays behind.
ALLOWED_NAMES = {
    "run.json",
    "events.jsonl",
    "plan.json",
    "cost.json",
    "report.json",
    "metrics.json",
    "manifest.json",
    "review.json",
}
ALLOWED_PREFIXES = ("worker-", "artifact.", "screenshot.", "judge")

BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    ".mp4", ".webm", ".mov",
    ".woff", ".woff2", ".ttf", ".otf",
}

ARCHIVE_EXTS = {
    ".zip", ".gz", ".tar", ".7z", ".bz2", ".xz", ".rar",
}

DATABASE_EXTS = {".db", ".sqlite", ".sqlite3", ".mdb", ".accdb", ".dbf"}

_ARCHIVE_SIGNATURES = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"PK\x07\x08",
    b"\x1f\x8b",
    b"\xfd7zXZ\x00",
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!\x1a\x07",
)
# bzip2 needs its own pattern: the bare `BZh` opening is three ASCII characters,
# and a plain-text log or transcript may legitimately begin with them. The real
# stream header is `BZh` + a 1-9 block-size digit + the `1AY&SY` magic, which no
# prose file starts with by accident.
_BZIP2_SIGNATURE = re.compile(rb"BZh[1-9]1AY&SY")
_SQLITE_SIGNATURE = b"SQLite format 3\x00"

# Filenames that are omitted from published output even though they are
# text-scrubbable: debug.jsonl is internal diagnostics (transport retries,
# poll internals, provider details) whose value is local, and raw/ dirs are
# never traversed (only files are iterated). Omissions are manifested.
OMIT_NAMES = {"debug.jsonl"}

_OMISSION_REASONS = {
    "debug.jsonl": "internal diagnostics — not part of the published record",
    "raw/": "unredacted raw provider payloads",
}

# JSON keys whose values are the benchmark's answer key, dropped from every
# published JSON and JSONL file at every depth. No part of a run file uses any
# of these names for anything else, so the strip cannot cost evidence.
#
# `expected_preview` earned its place the hard way: `sqlexec.run_sql_check`
# wrote the reference rows under that name until this gate landed, so every
# pre-existing run in a `runs/` tree still carries it. `expected` and
# `expected_answer` are the canonical task-spec answer keys, and
# `reference_sql` and `required_content` are the canonical reference-solution
# keys. Nothing emits those two today, which is the point — they are here for
# the writer that has not been written yet.
#
# The report writers already omit the values (see `extract.check_extraction`,
# `sqlexec.run_sql_check`, `apistub.check_api`), so on a current run this set
# finds almost nothing. It is the gate for runs written by an older harness and
# for any writer that slips past those three, not the primary defence.
GRADED_KEYS = frozenset({
    "expected",
    "expected_answer",
    "expected_preview",
    "reference_sql",
    "required_content",
    # Repo-suite (v4-wide) oracle material. `cubeexec.run_repo_suite` echoes the
    # hidden `fail_to_pass` names into its report, and a task spec's `reference`,
    # `reference_text`, `reference_files` and `test_files` are the reference
    # solution and the hidden test sources. No run file uses these names for
    # anything else.
    "fail_to_pass",
    # `member_results` is keyed by the oracle member names and `verify_command`
    # names the hidden test files; the aggregate counts (`members_total`,
    # `members_passed`, the miss counts) are kept.
    "member_results",
    "verify_command",
    "test_files",
    "reference",
    "reference_text",
    "reference_files",
})

# A dict holding any of these is a repo-suite (v4-wide) execution report, whose
# `output_tail` is the hidden suite's own output.
_REPO_SUITE_MARKERS = frozenset({"fail_to_pass", "member_results", "verify_command"})
# Free text in that report which can quote a hidden test; published as a length.
_REPO_SUITE_TEXT_KEYS = frozenset({"output_tail", "error", "member_results_error"})

# Answer-key names that are NOT unique, so they are only stripped inside a task
# `metadata` object, where the name can only be a task-spec key.
#
# `calls` is the case that matters: it is the api task's expected request plan
# (`metadata.calls`), and it is also the llm-call count in `metrics.json` and
# `cost.json`. Stripping it everywhere deleted the per-phase call counts out of
# a real run's published metrics to protect against a leak that has no path —
# `check_api` reports `calls_expected` and `calls_made` as counts, and task
# metadata is never written into a run file. A gate that destroys measurement
# evidence is a worse failure than a leak someone can grep for, so the narrow
# scope is the deliberate trade.
GRADED_METADATA_KEYS = frozenset({
    "calls",
})

_GRADED_KEY_REASON = "graded answer key — not publishable"
_CALL_BODY_REASON = (
    "llm_call prompt and completion text — carries the task prompt and the "
    "candidate's response; cost, latency, token counts and model identity are kept"
)


# `artifact.zip` (a v4-wide run's changed files) publishes as text, not as the
# archive: the archive cannot be redacted, but each text member can. Publication
# stays an allowlist, so a member is expanded only when its extension is approved
# and it passes the same text, redaction and answer-key rules as any other file.
ARTIFACT_ZIP = "artifact.zip"
ARTIFACT_DIR = "artifact"
ARTIFACT_TEXT_EXTS = frozenset({
    ".py", ".pyi", ".md", ".rst", ".txt", ".json", ".yaml", ".yml", ".toml", ".cfg",
    ".ini", ".html", ".css", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".sh", ".sql",
    ".csv", ".xml", ".diff", ".patch", ".rs", ".go", ".c", ".h",
})
ARTIFACT_MEMBER_MAX_BYTES = 256 * 1024
ARTIFACT_TOTAL_MAX_BYTES = 2 * 1024 * 1024
ARTIFACT_MAX_MEMBERS = 200
# A member that looks like the answer key or the hidden suite is withheld even
# when its text is clean: its stem or a directory in its path names the oracle,
# or its text carries the harness's hidden-test markers.
_ANSWER_KEY_STEMS = frozenset({
    "reference", "expected", "expected_answer", "solution", "answer", "oracle", "golden",
    "conftest",
})
_ANSWER_KEY_DIRS = frozenset({"tests", "test", "__tests__", "hidden", "oracle"})
_HIDDEN_TEST_MARKERS = ("fail_to_pass", "test_member_")
_ARCHIVE_REASON = (
    "archive contents cannot be redacted as an archive; approved text members are "
    "published as files under artifact/ and every other member is listed by name"
)


class _BlockedPublicationFile(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
class HoldoutRunError(RuntimeError):
    """Raised when a single-run scrub is asked to publish a holdout run."""


def _is_binary(path: Path) -> bool:
    """Binary if a known binary extension or a NUL byte in the first chunk."""
    if path.suffix.lower() in BINARY_EXTS:
        return True
    try:
        with path.open("rb") as fh:
            return b"\0" in fh.read(8192)
    except OSError:
        return False



def _is_allowed(name: str) -> bool:
    return name in ALLOWED_NAMES or name.startswith(ALLOWED_PREFIXES)



def _read_prefix(path: Path) -> bytes:
    if path.is_symlink():
        raise _BlockedPublicationFile("symbolic links are not approved for publication")
    try:
        with path.open("rb") as fh:
            return fh.read(8192)
    except OSError as exc:
        raise _BlockedPublicationFile("file could not be inspected") from exc


def _has_archive_signature(prefix: bytes) -> bool:
    """Does this file's leading bytes identify it as an archive container?

    Every check is anchored at offset 0 (tar's `ustar` at its fixed header
    offset 257). Nothing scans deeper into the file: an approved PNG may embed
    a ZIP local header in a chunk, and a substring scan would withhold it.
    """
    return (
        prefix.startswith(_ARCHIVE_SIGNATURES)
        or prefix[257:262] == b"ustar"
        or _BZIP2_SIGNATURE.match(prefix) is not None
    )


def _publication_block_reason(path: Path, prefix: bytes) -> str | None:
    suffix = path.suffix.lower()
    if suffix in ARCHIVE_EXTS:
        return "archive contents cannot be redacted and are not approved for publication"
    if _has_archive_signature(prefix):
        return "archive contents cannot be redacted and are not approved for publication"
    if suffix in DATABASE_EXTS or prefix.startswith(_SQLITE_SIGNATURE):
        return "database contents are not approved for publication"
    if suffix in BINARY_EXTS:
        return None
    if b"\0" in prefix:
        return "unknown binary content is not approved for publication"
    try:
        prefix.decode("utf-8")
    except UnicodeDecodeError:
        return "non-text content is not approved for publication"
    return None


def _remove_output(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def _truthy_holdout(data: Any) -> bool:
    return isinstance(data, dict) and bool(data.get("holdout"))


def _read_json_object(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None


def run_is_holdout(src: Path, config: Mapping[str, Any] | None = None) -> bool:
    """Does this run belong to the unpublished holdout arm?

    The runner writes the flag in two places, and corpus or real holdout runs can
    carry it in only one, so *any* marker withholds the run: `manifest.json`
    `holdout` (or its `config.holdout`), the `config.holdout` of `run.json`, and
    `config` when the caller already holds the index row (`RunMeta.config`) and
    the on-disk files are missing. A file that is missing or unreadable adds no
    marker, so a malformed manifest alone is not treated as holdout: it is already
    a reason not to publish the run's contents on trust.
    """
    if _truthy_holdout(config):
        return True
    manifest = _read_json_object(src / "manifest.json")
    if _truthy_holdout(manifest) or (
            isinstance(manifest, dict) and _truthy_holdout(manifest.get("config"))):
        return True
    run_json = _read_json_object(src / "run.json")
    return isinstance(run_json, dict) and _truthy_holdout(run_json.get("config"))


def _withhold_reason() -> str:
    # The withheld entry still names the run (id, task id, models, cost) so the
    # published record shows how much evidence was held back and a reader can
    # reconcile it against a local run. Those fields describe the measurement,
    # not the problem: a task id is a slot name and carries no task content, and
    # the prompt and key are what stay unpublished.
    return (
        "holdout arm — this run's task text and answer key must not be published, "
        "because a published key turns every future instance of the problem into a "
        "published problem. This entry names the run for reconciliation; it carries "
        "no task text."
    )



def scrub_text(text: str) -> str:
    """Redact any known patterns in a plain string."""
    for name, pattern in PATTERNS.items():
        if name == "url_auth":
            text = pattern.sub(r"\1[REDACTED_AUTH]@", text)
        else:
            def _redact(m: re.Match[str], n: str = name) -> str:
                return f"[REDACTED_{n}]"
            text = pattern.sub(_redact, text)
    return text


def scrub_dict(obj: Any) -> Any:
    """Recursively scrub all strings in a JSON-serializable structure."""
    if isinstance(obj, str):
        return scrub_text(obj)
    if isinstance(obj, dict):
        out: dict[Any, Any] = {}
        # Next number per redacted key, so many collisions stay linear.
        numbers: dict[Any, int] = {}
        for key, value in obj.items():
            clean = base = scrub_text(key) if isinstance(key, str) else key
            # Two keys can redact to the same text; number them, never drop one.
            while clean in out or (clean != key and clean in obj):
                numbers[base] = numbers.get(base, 1) + 1
                clean = f"{base}#{numbers[base]}"
            out[clean] = scrub_dict(value)
        return out
    if isinstance(obj, list):
        return [scrub_dict(i) for i in obj]
    return obj



_WITHHELD_ERROR = "[withheld: hidden-suite error text]"


def _names_graded_key(text: str) -> bool:
    """Does unparseable JSON text name an answer key? Its value cannot be removed."""
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)
    return any(f'"{key}"' in text for key in GRADED_KEYS | _REPO_SUITE_MARKERS)


def withhold_graded_keys(
    obj: Any, found: set[str] | None = None, in_metadata: bool = False,
    in_suite_report: bool = False,
) -> Any:
    """Drop answer-key keys at every depth. Returns the reduced object.

    `GRADED_KEYS` are dropped wherever they appear. `GRADED_METADATA_KEYS` are
    dropped only inside a `metadata` object, because those names are also used
    for measurement outside one (see `metrics.json`).

    `found` collects the key names that were removed so the caller can record
    them in the manifest. It is a set of names, not of values: the point of the
    manifest entry is to say what was taken out, and a value would republish it.
    """
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        # A repo-suite execution report can quote hidden test names and assertion
        # text in its output tail and error strings; each is replaced by its length.
        repo_suite = bool(_REPO_SUITE_MARKERS & obj.keys())
        # The validator copies `execution.error` into the report's own `errors`, and
        # `revalidate` keeps older copies in `errors_was`, so in a report on a
        # repo suite every entry is withheld rather than matched.
        execution = obj.get("execution")
        in_suite_report = in_suite_report or (
            isinstance(execution, dict) and bool(_REPO_SUITE_MARKERS & execution.keys()))
        for key, value in obj.items():
            if repo_suite and key in _REPO_SUITE_TEXT_KEYS and isinstance(value, str):
                if found is not None:
                    found.add(key)
                out[f"{key}_withheld"] = {"chars": len(value)}
                continue
            if in_suite_report and key in ("errors", "errors_was") and isinstance(value, list):
                if value and found is not None:
                    found.add(key)
                out[key] = [_WITHHELD_ERROR] * len(value)
                continue
            nested = in_metadata or key == "metadata"
            if key in GRADED_KEYS or (nested and key in GRADED_METADATA_KEYS):
                if found is not None:
                    found.add(key)
                continue
            out[key] = withhold_graded_keys(value, found, nested, in_suite_report)
        return out
    if isinstance(obj, list):
        return [withhold_graded_keys(item, found, in_metadata, in_suite_report) for item in obj]
    return obj


def _withhold_call_body(event: dict[str, Any]) -> bool:
    """Strip an `llm_call` event's message bodies, keeping the measurement.

    Returns True when something was withheld. The published event keeps cost,
    latency, token counts, model identity, the provider's usage block and the
    response id; it drops `input.messages` (the task prompt) and
    `output.content` (the completion). The completion is not lost evidence — the
    candidate's own text is published as `artifact.*` — and the prompt is the
    task, which is the thing a published answer key contaminates.
    """
    withheld = False
    request = event.get("input")
    if isinstance(request, dict) and isinstance(request.get("messages"), list):
        messages = request.pop("messages")
        request["messages_withheld"] = {
            "count": len(messages),
            "chars": sum(
                len(str(m.get("content", ""))) for m in messages if isinstance(m, dict)
            ),
        }
        withheld = True
    response = event.get("output")
    if isinstance(response, dict) and isinstance(response.get("content"), str):
        response["content_withheld"] = {"chars": len(response.pop("content"))}
        withheld = True
    return withheld


def _prepare_event(event: Any, found: set[str]) -> tuple[Any, bool]:
    """One published `events.jsonl` record: keys withheld, call body withheld.

    Returns the record and whether an `llm_call` body was stripped from it.
    """
    event = withhold_graded_keys(event, found)
    stripped = (
        isinstance(event, dict)
        and event.get("type") == "llm_call"
        and _withhold_call_body(event)
    )
    return event, stripped


def _scrub_file(src: Path, dst: Path) -> dict[str, Any]:
    """Scrub one file to dst. Returns what was withheld from it.

    `withheld["graded_keys"]` names the answer-key keys dropped,
    `withheld["llm_call_bodies"]` counts the `llm_call` events whose prompt and
    completion were replaced by size-only records. Empty dict means nothing was
    withheld, which is the normal case for a run written by a current harness.
    """
    prefix = _read_prefix(src)
    reason = _publication_block_reason(src, prefix)
    if reason:
        _remove_output(dst)
        raise _BlockedPublicationFile(reason)

    withheld: dict[str, Any] = {}

    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() in BINARY_EXTS:
        shutil.copyfile(src, dst)
        return withheld

    try:
        text = src.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        _remove_output(dst)
        raise _BlockedPublicationFile("text content could not be safely scrubbed") from exc

    try:
        return _write_scrubbed_text(text, src.suffix.lower(), dst)
    except (ValueError, RecursionError) as exc:
        _remove_output(dst)
        raise _BlockedPublicationFile("text content could not be safely scrubbed") from exc


def _write_scrubbed_text(text: str, suffix: str, dst: Path) -> dict[str, Any]:
    """Redact `text` by file type and write it to dst. Returns what was withheld."""
    withheld: dict[str, Any] = {}
    found: set[str] = set()
    call_bodies = 0
    if suffix == ".jsonl":
        out_lines = []
        for line in text.splitlines():
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                if _names_graded_key(line):
                    found.add("unparseable_line")
                    out_lines.append(json.dumps({"line_withheld": {"chars": len(line)}}))
                else:
                    out_lines.append(scrub_text(line))
            else:
                prepared, stripped = _prepare_event(data, found)
                call_bodies += int(stripped)
                out_lines.append(json.dumps(scrub_dict(prepared), default=str))
        dst.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    elif suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            if _names_graded_key(text):
                _remove_output(dst)
                raise _BlockedPublicationFile(
                    "unparseable JSON names an answer key that cannot be removed") from exc
            dst.write_text(scrub_text(text), encoding="utf-8")
        else:
            dst.write_text(
                json.dumps(scrub_dict(withhold_graded_keys(data, found)), indent=2, default=str),
                encoding="utf-8",
            )
    else:
        dst.write_text(scrub_text(text), encoding="utf-8")
    if found:
        withheld["graded_keys"] = sorted(found)
    if call_bodies:
        withheld["llm_call_bodies"] = call_bodies
    return withheld


def _member_block_reason(name: str, info: zipfile.ZipInfo) -> str | None:
    """Why this archive member is not published, or None when it may be expanded."""
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if not name or "\x00" in name or normalized.startswith("/") or ".." in path.parts:
        return "unsafe path"
    if (info.external_attr >> 16) & 0o170000 == 0o120000:
        return "symbolic links are not approved for publication"
    if path.suffix.lower() not in ARTIFACT_TEXT_EXTS:
        return "extension is not an approved text type"
    stem = path.stem.lower()
    if stem in _ANSWER_KEY_STEMS or stem.startswith("test_") or stem.endswith("_test"):
        return "named like an answer key or hidden test"
    if any(part.lower() in _ANSWER_KEY_DIRS for part in path.parts[:-1]):
        return "under a test or answer-key directory"
    return None


def _expand_artifact_zip(src: Path, out_root: Path) -> dict[str, Any] | None:
    """Expand the approved text members of `src` under `out_root`.

    Returns the manifest fields for the archive (`expanded`, `withheld_members`),
    or None when `src` is not a readable zip, in which case the caller treats it
    like any other unreadable archive and blocks it. Each member is read under a
    byte bound (the declared size is not trusted), must pass the same text rules
    as any published file, and goes through the same redaction and answer-key
    withholding. A member that fails any rule is listed by name and not written.
    """
    try:
        archive = zipfile.ZipFile(src)
    except (zipfile.BadZipFile, OSError, NotImplementedError, ValueError):
        return None
    expanded: list[str] = []
    withheld_members: list[dict[str, str]] = []
    graded: set[str] = set()
    total = 0
    root = out_root.resolve()
    # Case-folded and Unicode-normalised, so two members never share a file on a
    # disk that treats their names as equal.
    files: set[tuple[str, ...]] = set()
    dirs: set[tuple[str, ...]] = set()
    with archive:
        infos = sorted((i for i in archive.infolist() if not i.is_dir()), key=lambda i: i.filename)
        for info in infos:
            name = info.filename
            reason = _member_block_reason(name, info)
            parts = tuple(
                unicodedata.normalize("NFC", unicodedata.normalize("NFC", part).casefold())
                for part in PurePosixPath(name.replace("\\", "/")).parts)
            parents = {parts[:i] for i in range(1, len(parts))}
            if reason is None and scrub_text(name) != name:
                reason = "path carries text that must be redacted"
            if reason is None and parts in files:
                reason = "duplicate member name"
            if reason is None and (parts in dirs or parents & files):
                reason = "conflicts with another member path"
            if reason is None and len(expanded) >= ARTIFACT_MAX_MEMBERS:
                reason = "member count cap exceeded"
            data = b""
            if reason is None and info.file_size > ARTIFACT_MEMBER_MAX_BYTES:
                reason = "over the per-file size cap"
            if reason is None:
                try:
                    with archive.open(info) as fh:
                        data = fh.read(ARTIFACT_MEMBER_MAX_BYTES + 1)
                except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, ValueError,
                        zlib.error, lzma.LZMAError):
                    reason = "member could not be read"
            if reason is None and len(data) > ARTIFACT_MEMBER_MAX_BYTES:
                reason = "over the per-file size cap"
            if reason is None and total + len(data) > ARTIFACT_TOTAL_MAX_BYTES:
                reason = "total size cap exceeded"
            if reason is None:
                reason = _publication_block_reason(Path(name), data[:8192])
            text = ""
            if reason is None:
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    reason = "non-text content is not approved for publication"
            if reason is None and any(m in text.lower() for m in _HIDDEN_TEST_MARKERS):
                reason = "carries hidden-test markers"
            dest = (out_root / name.replace("\\", "/")).resolve()
            if reason is None and (not dest.is_relative_to(root) or dest == root):
                reason = "unsafe path"
            found: dict[str, Any] = {}
            if reason is None:
                created = False
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    # Exclusive create: an existing path belongs to another member.
                    dest.open("x").close()
                    created = True
                    found = _write_scrubbed_text(text, PurePosixPath(name).suffix.lower(), dest)
                except (OSError, ValueError, RecursionError, _BlockedPublicationFile):
                    # The model chose this name and content; one bad member must
                    # not stop the rest of the publication.
                    if created:
                        with contextlib.suppress(OSError):
                            dest.unlink(missing_ok=True)
                    reason = "member could not be scrubbed"
            if reason is not None:
                withheld_members.append({"name": scrub_text(name)[:200], "reason": reason})
                continue
            files.add(parts)
            dirs |= parents
            graded.update(found.get("graded_keys", []))
            expanded.append(name)
            total += len(data)
    result: dict[str, Any] = {
        "reason": _ARCHIVE_REASON,
        "expanded": expanded,
        "withheld_members": withheld_members,
    }
    if graded:
        result["graded_keys"] = sorted(graded)
    return result


def _scrub_dir(src: Path, dst: Path) -> tuple[Path, list[dict[str, str]], list[dict[str, Any]]]:
    """Copy the allowlisted files of a run dir to dst, scrubbing text.

    Returns the destination, the omissions, and the answer-key material withheld
    from the files that were published. Withheld and omitted are separate lists:
    an omitted file is absent from the published tree, a withheld field is a
    hole inside a file that was published, and a reader needs to be able to tell
    those apart.
    """
    if src.resolve() == dst.resolve():
        raise ValueError("scrub output must differ from the source run directory")
    _remove_output(dst)
    dst.mkdir(parents=True, exist_ok=True)
    omitted: list[dict[str, str]] = []
    withheld: list[dict[str, Any]] = []
    for f in sorted(src.iterdir(), key=lambda path: path.name):

        if f.is_file() and f.name in OMIT_NAMES:
            _remove_output(dst / f.name)
            omitted.append({
                "file": f.name,
                "reason": _OMISSION_REASONS[f.name],
                "status": "omitted",
            })
            continue
        if f.is_dir() and f.name == "raw":
            _remove_output(dst / f.name)
            omitted.append({
                "file": f.name + "/",
                "reason": _OMISSION_REASONS["raw/"],
                "status": "omitted",
            })
            continue
        if f.is_file() and f.name == ARTIFACT_ZIP and not f.is_symlink():
            archive = _expand_artifact_zip(f, dst / ARTIFACT_DIR)
            if archive is not None:
                withheld.append({"file": f.name, **archive})
                continue
        if f.is_file() and _is_allowed(f.name):
            try:
                found = _scrub_file(f, dst / f.name)
            except _BlockedPublicationFile as exc:
                omitted.append({"file": f.name, "reason": exc.reason, "status": "blocked"})
            else:
                if found:
                    withheld.append({"file": f.name, **found})
    return dst, omitted, withheld



def scrub_run(src: Path, out_dir: Path) -> Path:
    """Scrub a single run directory and write it under out_dir.

    A file that cannot be safely redacted is withheld rather than copied, the
    same fail-closed policy `scrub_all` applies. Single-run scrubbing has no
    manifest, so every withheld file is named on stderr: a file that vanishes
    without a record is an invisible hole in the published record. Use
    `scrub_all` when the reason for each withholding has to be preserved.


    Raises `HoldoutRunError` for a holdout run rather than writing a partial
    directory. There is no subset of a holdout run that is safe to publish — the
    plan carries the prompt and the artifact can be the answer — so "scrub it
    but leave out the key" is not an option this scrubber can honour.
    """
    if run_is_holdout(src):
        raise HoldoutRunError(str(src))
    dst, omitted, withheld_fields = _scrub_dir(src, out_dir / src.name)
    members = sorted(
        m["name"] for item in withheld_fields for m in item.get("withheld_members", []))
    if members:
        print(
            f"warning: {len(members)} archive member(s) withheld from {src.name} "
            f"({', '.join(members)}); use `orchestral scrub` to record the reason for "
            "each in a manifest.",
            file=sys.stderr,
        )
    blocked = sorted(item["file"] for item in omitted if item["status"] == "blocked")
    if blocked:
        print(
            f"warning: {len(blocked)} file(s) withheld from {src.name} because their "
            f"contents cannot be redacted ({', '.join(blocked)}); use `orchestral "
            "scrub` to record the reason for each in a manifest.",
            file=sys.stderr,
        )

    return dst


def _manifest_entry(run_json: Path, runs_dir: Path, out_dir: Path) -> dict[str, Any]:
    rel = run_json.parent.relative_to(runs_dir)
    entry: dict[str, Any] = {"run": str(out_dir / rel)}
    try:
        meta = json.loads(run_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return entry
    for key in ("run_id", "orchestrator", "task_id", "worker", "status",
                "score", "passes", "total_cost_usd",
                "total_input_tokens", "total_output_tokens",
                "started_at", "finished_at"):
        if key in meta:
            entry[key] = meta[key]
    return entry


def scrub_all(runs_dir: Path = Path("runs"), out_dir: Path = Path("runs-pub")) -> list[Path]:
    """Scrub every run in runs_dir into out_dir and write a manifest.json.

    Holdout runs are withheld whole and recorded in the manifest as withheld, so
    the count of runs that were not published is visible in the published output
    rather than being a silent hole in it. Answer-key material withheld from a
    published file is recorded per file under `scrub_withheld`.
    """
    source = runs_dir.resolve()
    destination = out_dir.resolve()
    if destination == source or source.is_relative_to(destination):
        raise ValueError("scrub output must not contain the source runs directory")
    _remove_output(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    manifest: list[dict[str, Any]] = []
    warned: set[str] = set()
    withheld = 0
    for run_json in runs_dir.rglob("run.json"):
        src = run_json.parent
        rel = src.relative_to(runs_dir)
        dst = out_dir / rel
        entry = _manifest_entry(run_json, runs_dir, out_dir)
        if run_is_holdout(src):
            withheld += 1
            # `run` would dangle: nothing was written, so name the source instead.
            entry["run"] = None
            entry["withheld"] = {
                "reason": _withhold_reason(),
                "status": "holdout_not_published",
                "source_run": str(rel),
            }
            manifest.append(entry)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        _, omitted, withheld_fields = _scrub_dir(src, dst)
        entry["scrub_policy"] = "fail_closed"
        entry["publication_review"] = {
            "manual_inspection_required": True,
            "second_scanner_required": True,
            "status": "required",
        }


        if omitted:
            ordered_omissions = sorted(omitted, key=lambda item: item["file"])
            entry["scrub_omissions"] = ordered_omissions
            blocked = [item for item in ordered_omissions if item["status"] == "blocked"]
            if blocked:
                entry["scrub_blocked"] = blocked
            warned.add(str(rel))
        if withheld_fields:
            # Named, not silent: a reader of the published tree has to be able to
            # see that a file is missing fields, and which fields.
            entry["scrub_withheld"] = [
                {
                    "file": item["file"],
                    "reason": _GRADED_KEY_REASON if "graded_keys" in item else _CALL_BODY_REASON,
                    "status": "withheld",
                    # an item that names its own reason (the expanded archive) wins
                    **{k: v for k, v in item.items() if k != "file"},
                }
                for item in sorted(withheld_fields, key=lambda i: i["file"])
            ]
        manifest.append(entry)
        copied.append(dst)
    if warned:
        print(
            "warning: publication review is required for omitted content in "
            f"{len(warned)} run(s) ({', '.join(sorted(warned))}); inspect the output "
            "manually and run a second scanner before publication.",
            file=sys.stderr,
        )
    if withheld:
        print(
            f"withheld: {withheld} holdout run(s) not published — their task text and "
            "answer key stay local. They are listed in manifest.json under `withheld`.",
            file=sys.stderr,
        )
    (out_dir / "manifest.json").write_text(
        json.dumps(scrub_dict(manifest), indent=2, default=str), encoding="utf-8"
    )
    return copied
