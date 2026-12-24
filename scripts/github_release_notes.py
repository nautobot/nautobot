"""Generate the body of a GitHub release (and its release PR) from Nautobot's release notes.

- For a final X.Y.0 release, the body is the release overview from `nautobot/docs/release-notes/version-X.Y.md`,
  meaning everything above the towncrier start string, without the page's title.
- For any other release (patch releases and all prereleases), the body is the `towncrier build --draft` output,
  read from the file given with `--towncrier-draft`. Towncrier links change fragments named after a security advisory
  (`GHSA-xxxx-xxxx-xxxx`) as if they were issues, so the script rewrites those links to point to the advisory.

In both cases, the script rewrites the documentation-relative links (such as `../user-guide/foo.md#bar`) into
absolute links to the version-specific documentation on docs.nautobot.com. It also converts mkdocs admonitions
(`!!! tip`, `??? info`) into Markdown that GitHub can render.

The result is printed to stdout.

Usage:
    python scripts/github_release_notes.py --version 3.4.0 --towncrier-draft ../towncrier_draft.md
"""

import argparse
import html
from pathlib import Path
import posixpath
import re
import sys
import tomllib

from packaging.version import Version

DOCS_BASE_URL = "https://docs.nautobot.com/projects/core/en/v{version}/"

# mkdocs admonition types, mapped to the GitHub alert types that they most closely resemble.
ADMONITION_TO_ALERT = {
    "tip": "TIP",
    "hint": "TIP",
    "success": "TIP",
    "check": "TIP",
    "done": "TIP",
    "important": "IMPORTANT",
    "warning": "WARNING",
    "caution": "WARNING",
    "attention": "WARNING",
    "danger": "CAUTION",
    "error": "CAUTION",
    "failure": "CAUTION",
    "fail": "CAUTION",
    "missing": "CAUTION",
    "bug": "CAUTION",
}
DEFAULT_ALERT = "NOTE"

ADMONITION_RE = re.compile(
    r'^(?P<indent>[ \t]*)(?P<marker>!!!|\?\?\?\+?)[ \t]+(?P<type>\w+)(?:[ \t]+"(?P<title>[^"]*)")?[ \t]*$'
)
FENCE_RE = re.compile(r"^[ \t]*(?:>[ \t]?)*(```|~~~)")
# Matches either an inline code span, which is left unchanged, or an inline link. Because one pattern matches both,
# a link-like string inside a code span is matched as part of the code span, so it is never rewritten as a link.
CODE_OR_INLINE_LINK_RE = re.compile(
    r'(?P<code>(?P<ticks>`+).+?(?P=ticks))|\]\((?P<target>[^)\s<][^)\s]*)(?:[ \t]+"[^"]*")?\)'
)
REFERENCE_LINK_RE = re.compile(r"^[ \t]*\[[^\]]+\]:[ \t]*(?P<target>\S+)")
URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
DATA_TABLE_RE = re.compile(r"^(?P<indent>[ \t]*)\{data-table[ \t]+[^}]+\}[ \t]*$", re.MULTILINE)
COMMENT_LINE_RE = re.compile(r"^[ \t]*<!--[\s\S]*?-->[ \t]*$", re.MULTILINE)
SUMMARY_CODE_RE = re.compile(r"`([^`]+)`")
# A towncrier issue link (per `issue_format` in pyproject.toml) for a change fragment named after a security advisory.
ADVISORY_ISSUE_LINK_RE = re.compile(
    r"\[#(?P<ghsa>GHSA(?:-[0-9a-z]{4}){3})\]\(https://github\.com/nautobot/nautobot/issues/(?P=ghsa)\)"
)
ADVISORY_URL = "https://github.com/nautobot/nautobot/security/advisories/{ghsa}"


def is_overview_release(version):
    """Return True if this version's release notes should be the release overview rather than the towncrier draft.

    That's only the case for final X.Y.0 releases. Prereleases, dev releases, and post releases use the draft.
    """
    return version.micro == 0 and not (version.is_prerelease or version.is_postrelease)


def page_url(page_path, base_url):
    """Return the published URL of a docs page.

    The published docs are built with `--use-directory-urls` (see `.readthedocs.yaml`), so `foo/bar.md` is served
    at `foo/bar/` and `foo/index.md` is served at `foo/`.
    """
    if page_path.endswith(".md"):
        page_path = page_path[: -len(".md")]
        if page_path == "index" or page_path.endswith("/index"):
            page_path = page_path[: -len("index")]
        elif page_path:
            page_path += "/"
    return base_url + page_path


def absolute_docs_url(target, page_path, base_url):
    """Return the absolute URL for a link target in the given docs page, or None if the target isn't docs-relative.

    `target` may be a relative path (`../user-guide/foo.md#bar`, `../media/foo.png`) or a same-page anchor (`#bar`).
    """
    if URL_SCHEME_RE.match(target) or target.startswith("/"):
        return None
    path, sep, anchor = target.partition("#")
    if path:
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(page_path), path))
        if resolved.startswith(".."):
            # The target is outside the docs directory, so it has no published URL.
            # Return None to leave the link unchanged.
            return None
    else:
        resolved = page_path
    return page_url(resolved, base_url) + sep + anchor


def _iter_lines_with_fence_state(lines):
    """Yield (line, is_inside_fenced_code) for each line, counting the fence lines themselves as inside."""
    in_fence = None
    for line in lines:
        match = FENCE_RE.match(line)
        if match and in_fence in (None, match.group(1)):
            in_fence = match.group(1) if in_fence is None else None
            yield line, True
        else:
            yield line, in_fence is not None


def rewrite_links(text, page_path, base_url):
    """Rewrite docs-relative links in Markdown `text` (from the docs page `page_path`) into absolute URLs.

    Links inside fenced code blocks and inline code spans are left unchanged.
    """

    def replace_target(match):
        if match.groupdict().get("code"):
            return match.group(0)
        url = absolute_docs_url(match.group("target"), page_path, base_url)
        if url is None:
            return match.group(0)
        return (
            match.string[match.start() : match.start("target")] + url + match.string[match.end("target") : match.end()]
        )

    output = []
    for line, in_fence in _iter_lines_with_fence_state(text.split("\n")):
        if not in_fence:
            line = REFERENCE_LINK_RE.sub(replace_target, line)
            line = CODE_OR_INLINE_LINK_RE.sub(replace_target, line)
        output.append(line)
    return "\n".join(output)


def _summary_html(title):
    """Return the escaped HTML for a `<summary>` title, with backtick code spans converted to `<code>` elements.

    The conversion is needed because GitHub does not render Markdown inside a `<summary>` element.
    """
    return SUMMARY_CODE_RE.sub(r"<code>\1</code>", html.escape(title, quote=False))


def convert_admonitions(text):
    """Convert mkdocs admonitions into Markdown that GitHub renders.

    - `!!! tip "Title"` becomes a GitHub alert (`> [!TIP]`), with the title in bold as its first line.
    - `??? info "Title"` (a collapsible admonition) becomes a `<details>` element.

    The admonition's body is the run of lines after the marker line that are blank or indented at least 4 spaces more
    than the marker line.
    Nested admonitions are converted as well.
    """
    lines = text.split("\n")
    output = []
    inside = [in_fence for _, in_fence in _iter_lines_with_fence_state(lines)]
    index = 0
    while index < len(lines):
        line = lines[index]
        match = None if inside[index] else ADMONITION_RE.match(line)
        if not match:
            output.append(line)
            index += 1
            continue

        indent = match.group("indent")
        body_indent = indent + "    "
        body = []
        index += 1
        while index < len(lines) and (not lines[index].strip() or lines[index].startswith(body_indent)):
            body.append(lines[index][len(body_indent) :] if lines[index].strip() else "")
            index += 1
        # Blank lines at the end of the indented block belong after the admonition, not inside it.
        trailing_blanks = 0
        while body and not body[-1]:
            body.pop()
            trailing_blanks += 1
        while body and not body[0]:
            body.pop(0)
        body = convert_admonitions("\n".join(body)).split("\n") if body else []

        admonition_type = match.group("type").lower()
        title = match.group("title")
        if match.group("marker").startswith("???"):
            summary = _summary_html(title if title else admonition_type.capitalize())
            output.append(f"{indent}<details><summary>{summary}</summary>")
            output.append("")
            output.extend(f"{indent}{body_line}" if body_line else "" for body_line in body)
            output.append("")
            output.append(f"{indent}</details>")
        else:
            alert = ADMONITION_TO_ALERT.get(admonition_type, DEFAULT_ALERT)
            output.append(f"{indent}> [!{alert}]")
            # An empty title ("") means "no title" to mkdocs.
            if title:
                output.append(f"{indent}> **{title}**")
                if body:
                    output.append(f"{indent}>")
            output.extend(f"{indent}> {body_line}" if body_line else f"{indent}>" for body_line in body)
        output.extend([""] * trailing_blanks)
    return "\n".join(output)


def replace_data_tables(text, url):
    """Replace `{data-table ...}` macros, which only the docs build can render, with a link to the rendered page."""
    return DATA_TABLE_RE.sub(
        lambda m: f"{m.group('indent')}*This table is available in the [documentation]({url}).*", text
    )


def extract_overview(text, start_string):
    """Return the release overview from the text of a `version-X.Y.md` release notes page.

    That's everything above `start_string`, without the page's `# Title`, the introductory "This document
    describes..." sentence, or HTML comments that occupy a whole line.
    """
    overview_text, found, _ = text.partition(start_string)
    if not found:
        raise ValueError(f"Release notes do not contain the towncrier start string {start_string!r}")
    lines = overview_text.split("\n")

    # Remove every line up to and including the page title, then remove the "This document describes..." sentence
    # after the title, if present.
    for index, line in enumerate(lines):
        if line.startswith("# "):
            lines = lines[index + 1 :]
            break
    for index, line in enumerate(lines):
        if line.strip():
            if line.startswith("This document describes"):
                lines = lines[index + 1 :]
            break

    lines = [line for line in lines if not COMMENT_LINE_RE.match(line)]
    overview = "\n".join(lines).strip()
    # Collapse the runs of blank lines that removing comment lines can leave behind.
    return re.sub(r"\n{3,}", "\n\n", overview)


def fix_advisory_links(text):
    """Rewrite towncrier's issue links for `GHSA-xxxx-xxxx-xxxx` fragments into links to the security advisory."""
    return ADVISORY_ISSUE_LINK_RE.sub(
        lambda m: f"[{m.group('ghsa')}]({ADVISORY_URL.format(ghsa=m.group('ghsa'))})",
        text,
    )


def to_github_markdown(text, page_path, base_url):
    """Convert Markdown from the docs page `page_path` into Markdown for a GitHub release or PR description."""
    text = convert_admonitions(text)
    text = replace_data_tables(text, page_url(page_path, base_url))
    return rewrite_links(text, page_path, base_url)


def generate(version, docs_dir, start_string, towncrier_draft=None):
    """Return the GitHub release notes body for `version`."""
    parsed = Version(version)
    major_minor = f"{parsed.major}.{parsed.minor}"
    page_path = f"release-notes/version-{major_minor}.md"
    base_url = DOCS_BASE_URL.format(version=version)

    if is_overview_release(parsed):
        notes_file = Path(docs_dir) / page_path
        try:
            notes_text = notes_file.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Release notes file {notes_file} does not exist") from exc
        overview = extract_overview(notes_text, start_string)
        if not overview:
            raise ValueError(f"Release notes file {notes_file} has no release overview")
        body = to_github_markdown(overview, page_path, base_url)
        notes_url = page_url(page_path, base_url)
        return f"{body}\n\nSee the [Nautobot {major_minor} release notes]({notes_url}) for the full list of changes."

    if towncrier_draft is None:
        raise ValueError(f"Version {version} is not a final X.Y.0 release, so --towncrier-draft is required")
    return to_github_markdown(fix_advisory_links(towncrier_draft.strip()), page_path, base_url)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--version", required=True, help="Version being released, such as 3.4.0 or 3.4.1")
    parser.add_argument(
        "--towncrier-draft",
        type=Path,
        help="File containing `towncrier build --draft` output; required unless the version is a final X.Y.0 release",
    )
    parser.add_argument("--pyproject", type=Path, default=Path("pyproject.toml"), help="Path to pyproject.toml")
    parser.add_argument("--docs-dir", type=Path, default=Path("nautobot/docs"), help="Path to the docs directory")
    args = parser.parse_args(argv)

    with args.pyproject.open("rb") as pyproject:
        start_string = tomllib.load(pyproject)["tool"]["towncrier"]["start_string"]
    draft = args.towncrier_draft.read_text(encoding="utf-8") if args.towncrier_draft else None

    try:
        print(generate(args.version, args.docs_dir, start_string, towncrier_draft=draft))
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
