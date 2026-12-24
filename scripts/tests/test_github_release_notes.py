import contextlib
import io
from pathlib import Path
import tempfile
import textwrap
import unittest

from packaging.version import Version

from scripts import github_release_notes as grn

BASE_URL = "https://docs.nautobot.com/projects/core/en/v3.4.0/"
PAGE = "release-notes/version-3.4.md"
START_STRING = "<!-- towncrier release notes start -->"


class IsOverviewReleaseTestCase(unittest.TestCase):
    def test_only_final_minor_and_major_releases_use_the_overview(self):
        cases = {
            "3.4.0": True,
            "4.0.0": True,
            "3.4.1": False,
            "3.4.0a1": False,
            "3.4.0b1": False,
            "3.4.0rc1": False,
            "3.4.0.dev1": False,
            "3.4.0.post1": False,
        }
        for version, expected in cases.items():
            with self.subTest(version=version):
                self.assertEqual(grn.is_overview_release(Version(version)), expected)


class RewriteLinksTestCase(unittest.TestCase):
    def test_docs_relative_links_become_absolute_directory_urls(self):
        cases = {
            "[x](../user-guide/foo/bar.md)": f"[x]({BASE_URL}user-guide/foo/bar/)",
            "[x](../user-guide/foo/bar.md#baz)": f"[x]({BASE_URL}user-guide/foo/bar/#baz)",
            "[x](../user-guide/foo/index.md)": f"[x]({BASE_URL}user-guide/foo/)",
            "[x](../index.md)": f"[x]({BASE_URL})",
            "[x](version-3.3.md#qux)": f"[x]({BASE_URL}release-notes/version-3.3/#qux)",
            "[x](#rest-api-maximum-depth-default)": f"[x]({BASE_URL}release-notes/version-3.4/#rest-api-maximum-depth-default)",
            "![img](../media/foo.png)": f"![img]({BASE_URL}media/foo.png)",
            '[x](../foo.md "Title")': f'[x]({BASE_URL}foo/ "Title")',
            "[x]: ../user-guide/foo.md": f"[x]: {BASE_URL}user-guide/foo/",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(grn.rewrite_links(source, PAGE, BASE_URL), expected)

    def test_non_relative_links_are_unchanged(self):
        for source in [
            "[x](https://github.com/nautobot/nautobot/issues/1234)",
            "[x](mailto:someone@example.com)",
            "[x](/absolute/path/)",
            "[x](../../outside-docs.md)",
            "[x](<../angle-brackets.md>)",
        ]:
            with self.subTest(source=source):
                self.assertEqual(grn.rewrite_links(source, PAGE, BASE_URL), source)

    def test_links_in_code_are_unchanged(self):
        source = textwrap.dedent("""\
            See `[x](../foo.md)` and [y](../bar.md).

            ```markdown
            [z](../baz.md)
            ```
        """)
        expected = textwrap.dedent(f"""\
            See `[x](../foo.md)` and [y]({BASE_URL}bar/).

            ```markdown
            [z](../baz.md)
            ```
        """)
        self.assertEqual(grn.rewrite_links(source, PAGE, BASE_URL), expected)


class FixAdvisoryLinksTestCase(unittest.TestCase):
    def test_advisory_issue_links_point_to_the_advisory(self):
        source = (
            "- [#GHSA-37vj-hj5p-776g](https://github.com/nautobot/nautobot/issues/GHSA-37vj-hj5p-776g), "
            "[#1234](https://github.com/nautobot/nautobot/issues/1234) - Fixed a thing."
        )
        expected = (
            "- [GHSA-37vj-hj5p-776g](https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-hj5p-776g), "
            "[#1234](https://github.com/nautobot/nautobot/issues/1234) - Fixed a thing."
        )
        self.assertEqual(grn.fix_advisory_links(source), expected)


class ConvertAdmonitionsTestCase(unittest.TestCase):
    def test_admonition_becomes_github_alert(self):
        source = textwrap.dedent("""\
            Before.

            !!! warning "Impact to Dynamic Groups"
                First paragraph.

                Second paragraph.

            After.
        """)
        expected = textwrap.dedent("""\
            Before.

            > [!WARNING]
            > **Impact to Dynamic Groups**
            >
            > First paragraph.
            >
            > Second paragraph.

            After.
        """)
        self.assertEqual(grn.convert_admonitions(source), expected)

    def test_admonition_types_map_to_alert_types(self):
        cases = {"tip": "TIP", "note": "NOTE", "info": "NOTE", "warning": "WARNING", "danger": "CAUTION"}
        for admonition, alert in cases.items():
            with self.subTest(admonition=admonition):
                self.assertEqual(
                    grn.convert_admonitions(f"!!! {admonition}\n    Body."),
                    f"> [!{alert}]\n> Body.",
                )

    def test_collapsible_admonition_becomes_details(self):
        cases = {
            '??? info "Finding code with `pylint-nautobot`"\n    Body.\n': (
                "<details><summary>Finding code with <code>pylint-nautobot</code></summary>\n\nBody.\n\n</details>\n"
            ),
            "??? info\n    Body.\n": "<details><summary>Info</summary>\n\nBody.\n\n</details>\n",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(grn.convert_admonitions(source), expected)

    def test_admonition_with_empty_title_has_no_title_line(self):
        self.assertEqual(grn.convert_admonitions('!!! note ""\n    Body.'), "> [!NOTE]\n> Body.")

    def test_nested_admonition_is_converted(self):
        source = '!!! warning\n    Outer.\n\n    ??? info "Inner"\n        Inner body.\n'
        expected = "> [!WARNING]\n> Outer.\n>\n> <details><summary>Inner</summary>\n>\n> Inner body.\n>\n> </details>\n"
        self.assertEqual(grn.convert_admonitions(source), expected)

    def test_admonition_body_code_block_is_dedented(self):
        source = "!!! tip\n    Run:\n\n    ```bash\n    nautobot-server migrate\n    ```\n"
        expected = "> [!TIP]\n> Run:\n>\n> ```bash\n> nautobot-server migrate\n> ```\n"
        self.assertEqual(grn.convert_admonitions(source), expected)

    def test_admonition_syntax_in_fenced_code_is_unchanged(self):
        source = "```markdown\n!!! tip\n    Body.\n```"
        self.assertEqual(grn.convert_admonitions(source), source)


class ExtractOverviewTestCase(unittest.TestCase):
    def test_overview_is_content_above_towncrier_section_without_title(self):
        source = textwrap.dedent(f"""\
            # Nautobot v3.4

            This document describes all new features and changes in Nautobot 3.4.

            ## Upgrade Actions

            Do things.

            ## Release Overview

            New stuff.

            <!-- pyml disable-num-lines 2 blanks-around-headers -->

            {START_STRING}

            ## v3.4.0 (2027-01-01)

            ### Added in v3.4.0

            - Lots of changes.
        """)
        expected = "## Upgrade Actions\n\nDo things.\n\n## Release Overview\n\nNew stuff."
        self.assertEqual(grn.extract_overview(source, START_STRING), expected)

    def test_missing_start_string_is_an_error(self):
        with self.assertRaises(ValueError):
            grn.extract_overview("# Nautobot v3.4\n\nNo towncrier section.", START_STRING)


class GenerateTestCase(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.tempdir.cleanup)
        self.docs_dir = Path(self.tempdir.name)
        (self.docs_dir / "release-notes").mkdir()
        (self.docs_dir / PAGE).write_text(
            textwrap.dedent(f"""\
                # Nautobot v3.4

                ## Release Overview

                See [the guide](../user-guide/guide.md).

                ??? info "Full table"
                    {{data-table user-guide/tables/table.yaml}}

                {START_STRING}

                ## v3.4.0 (2027-01-01)

                - Towncrier content from the page.
            """),
            encoding="utf-8",
        )
        self.draft = "## v3.4.0rc1 (2027-01-01)\n\n- See [docs](../user-guide/other.md).\n"

    def test_final_minor_release_uses_overview_with_link_to_full_notes(self):
        notes_url = f"{BASE_URL}release-notes/version-3.4/"
        notes = grn.generate("3.4.0", self.docs_dir, START_STRING, towncrier_draft=self.draft)
        self.assertEqual(
            notes,
            f"## Release Overview\n\nSee [the guide]({BASE_URL}user-guide/guide/).\n\n"
            "<details><summary>Full table</summary>\n\n"
            f"*This table is available in the [documentation]({notes_url}).*\n\n"
            "</details>\n\n"
            f"See the [Nautobot 3.4 release notes]({notes_url}) for the full list of changes.",
        )

    def test_prerelease_uses_towncrier_draft_with_versioned_links(self):
        notes = grn.generate("3.4.0rc1", self.docs_dir, START_STRING, towncrier_draft=self.draft)
        self.assertEqual(
            notes,
            "## v3.4.0rc1 (2027-01-01)\n\n"
            "- See [docs](https://docs.nautobot.com/projects/core/en/v3.4.0rc1/user-guide/other/).",
        )

    def test_patch_release_links_security_advisories(self):
        draft = (
            "## v3.4.1 (2027-02-01)\n\n### Security in v3.4.1\n\n"
            "- [#GHSA-37vj-hj5p-776g](https://github.com/nautobot/nautobot/issues/GHSA-37vj-hj5p-776g) - Fixed it.\n"
        )
        notes = grn.generate("3.4.1", self.docs_dir, START_STRING, towncrier_draft=draft)
        self.assertIn(
            "- [GHSA-37vj-hj5p-776g](https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-hj5p-776g)"
            " - Fixed it.",
            notes,
        )

    def test_patch_release_without_draft_is_an_error(self):
        with self.assertRaises(ValueError):
            grn.generate("3.4.1", self.docs_dir, START_STRING)

    def test_final_minor_release_without_release_notes_file_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            grn.generate("3.5.0", self.docs_dir, START_STRING)


class MainTestCase(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.pyproject = self.root / "pyproject.toml"
        self.pyproject.write_text(f'[tool.towncrier]\nstart_string = "{START_STRING}"\n', encoding="utf-8")
        (self.root / "release-notes").mkdir()

    def run_main(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            exit_code = grn.main(["--pyproject", str(self.pyproject), "--docs-dir", str(self.root), *args])
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def test_prints_overview_using_start_string_from_pyproject(self):
        (self.root / PAGE).write_text(
            f"# Nautobot v3.4\n\nOverview.\n\n{START_STRING}\n\n## v3.4.0\n", encoding="utf-8"
        )
        exit_code, stdout, stderr = self.run_main("--version", "3.4.0")
        self.assertEqual(exit_code, 0)
        self.assertTrue(stdout.startswith("Overview.\n\n"))
        self.assertEqual(stderr, "")

    def test_error_exits_nonzero_with_message_on_stderr(self):
        exit_code, stdout, stderr = self.run_main("--version", "3.4.0")
        self.assertEqual(exit_code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("does not exist", stderr)
