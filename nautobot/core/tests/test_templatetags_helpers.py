import datetime
from unittest import mock

from constance.test import override_config
from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.template import Context, Template
from django.templatetags.static import static, StaticNode
from django.test import override_settings, tag
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy
from social_django.models import UserSocialAuth

from nautobot.core.choices import NautobotEditionChoices
from nautobot.core.constants import NAUTOBOT_EDITION_URLS, NAUTOBOT_STATIC_ASSETS
from nautobot.core.templatetags import helpers
from nautobot.core.testing import TestCase
from nautobot.core.utils.requests import add_nautobot_version_query_param_to_url
from nautobot.dcim import models
from nautobot.ipam.models import VLAN
from nautobot.users.models import User


class NautobotTemplatetagsHelperTest(TestCase):
    def test_hyperlinked_object(self):
        # None gives a placeholder
        self.assertEqual(helpers.hyperlinked_object(None), helpers.placeholder(None))
        # An object without get_absolute_url gives a string
        self.assertEqual(helpers.hyperlinked_object("hello"), "hello")
        # An object with get_absolute_url gives a hyperlink
        location = models.Location.objects.first()
        # Initially remove description if any
        location.description = ""
        location.save()
        self.assertEqual(
            helpers.hyperlinked_object(location), f'<a href="/dcim/locations/{location.pk}/">{location.display}</a>'
        )
        # An object with get_absolute_url and a description gives a titled hyperlink
        location.description = "An important location"
        location.save()
        self.assertEqual(
            helpers.hyperlinked_object(location),
            f'<a href="/dcim/locations/{location.pk}/" title="An important location">{location.display}</a>',
        )
        # Optionally you can request a field other than the object's display string
        self.assertEqual(
            helpers.hyperlinked_object(location, "name"),
            f'<a href="/dcim/locations/{location.pk}/" title="An important location">{location.name}</a>',
        )
        # If you request a nonexistent field, it defaults to the string representation
        self.assertEqual(
            helpers.hyperlinked_object(location, "foo"),
            f'<a href="/dcim/locations/{location.pk}/" title="An important location">{location!s}</a>',
        )

    def test_hyperlinked_field(self):
        self.assertEqual(helpers.hyperlinked_field(None), helpers.placeholder(None))
        for hyperlink in ["https://example.com/a?b=c", "/dcim/locations/", "mailto:admin@example.com"]:
            with self.subTest(hyperlink=hyperlink):
                self.assertEqual(
                    helpers.hyperlinked_field("Text", hyperlink), format_html('<a href="{}">Text</a>', hyperlink)
                )
        self.assertEqual(
            helpers.hyperlinked_field("https://example.com/"),
            '<a href="https://example.com/">https://example.com/</a>',
        )

    def test_hyperlinked_field_disallowed_scheme_renders_text(self):
        for hyperlink in [
            "javascript:alert('xss')",
            "  JavaScript:alert('xss')",
            "\x01javascript:alert('xss')",
            "data:text/html,<script>alert('xss')</script>",
        ]:
            with self.subTest(hyperlink=hyperlink):
                rendered = helpers.hyperlinked_field(hyperlink)
                self.assertNotIn("<a", rendered)
                self.assertNotIn("<script>", rendered)
                self.assertEqual(rendered, format_html("{}", hyperlink))
                self.assertEqual(helpers.hyperlinked_field("Text", hyperlink), "Text")

    def test_hyperlinked_email(self):
        self.assertEqual(
            helpers.hyperlinked_email("admin@example.com"), '<a href="mailto:admin@example.com">admin@example.com</a>'
        )
        self.assertEqual(helpers.hyperlinked_email(None), helpers.HTML_NONE)

    def test_hyperlinked_phone_number(self):
        self.assertEqual(helpers.hyperlinked_phone_number("555-1234"), '<a href="tel:555-1234">555-1234</a>')
        self.assertEqual(helpers.hyperlinked_phone_number(None), helpers.HTML_NONE)

    def test_placeholder(self):
        self.assertEqual(helpers.placeholder(None), helpers.HTML_NONE)
        self.assertEqual(helpers.placeholder([]), helpers.HTML_NONE)
        self.assertEqual(helpers.placeholder("something"), "something")

    def test_pre_tag(self):
        self.assertEqual(helpers.pre_tag(None), helpers.HTML_NONE)
        self.assertEqual(helpers.pre_tag([]), "<pre>[]</pre>")
        self.assertEqual(helpers.pre_tag("something"), "<pre>something</pre>")
        self.assertEqual(helpers.pre_tag("", format_empty_value=False), helpers.HTML_NONE)
        self.assertEqual(helpers.pre_tag([], format_empty_value=False), helpers.HTML_NONE)
        self.assertEqual(helpers.pre_tag("something", format_empty_value=False), "<pre>something</pre>")

    def test_linebreaksbr_exclude_pre(self):
        """Newlines become `<br>` everywhere except inside `<pre>` blocks, and unsafe input is escaped."""
        self.assertEqual(
            helpers.linebreaksbr_exclude_pre(
                mark_safe('Example:\n<pre><code class="language-json">{\n    "a": 1\n}</code></pre>\nDone.')
            ),
            'Example:<br><pre><code class="language-json">{\n    "a": 1\n}</code></pre><br>Done.',
        )
        self.assertEqual(
            helpers.linebreaksbr_exclude_pre("<b>one</b>\ntwo"),
            "&lt;b&gt;one&lt;/b&gt;<br>two",
        )
        # Constance passes help text through gettext, yielding a lazy proxy of the original safe string
        self.assertEqual(
            helpers.linebreaksbr_exclude_pre(gettext_lazy(mark_safe('<a href="#">one</a>\ntwo'))),
            '<a href="#">one</a><br>two',
        )

    def test_add_html_id(self):
        # Case where what we have isn't actually a HTML element but just a bare string
        self.assertEqual(helpers.add_html_id("hello", "my-id"), "hello")
        # Basic success case
        self.assertEqual(helpers.add_html_id("<div></div>", "my-div"), '<div id="my-div" ></div>')
        # Cases of more complex HTML
        self.assertEqual(
            helpers.add_html_id('<a href="..." title="...">Hello!</a>', "my-a"),
            '<a id="my-a" href="..." title="...">Hello!</a>',
        )
        self.assertEqual(
            helpers.add_html_id('Hello\n<div class="...">\nGoodbye\n</div>', "my-div"),
            'Hello\n<div id="my-div" class="...">\nGoodbye\n</div>',
        )

    def test_toast(self):
        buttons = format_html('<button type="button">Confirm</button>')
        self.assertTrue(helpers.toast("Message")["autohide"])
        self.assertFalse(helpers.toast("Message", buttons=buttons)["autohide"])
        self.assertTrue(helpers.toast("Message", autohide=True, buttons=buttons)["autohide"])

        self.assertIn("mdi-lightbulb-on-outline", helpers.toast("Message")["icon"])
        self.assertIn("mdi-check-circle-outline", helpers.toast("Message", status="success")["icon"])
        self.assertIn("nautobot_chevron.svg", helpers.toast("Message", status="primary")["icon"])
        self.assertEqual(helpers.toast("Message", icon=format_html("<i></i>"))["icon"], "<i></i>")

        self.assertEqual(helpers.toast("Message")["delay"], 5000)

        self.assertTrue(helpers.toast("Message")["html_id"].startswith("toast_"))
        self.assertEqual(helpers.toast("Message", html_id="my-toast")["html_id"], "my-toast")

    def test_toast_escapes_unsafe_content(self):
        template = Template("{% load helpers %}{% toast buttons=buttons content=content icon=icon title=title %}")
        unsafe = "<script>alert(1)</script>"

        rendered = template.render(
            Context({"buttons": unsafe, "content": unsafe, "icon": unsafe, "title": "<b>Hi</b>"})
        )
        self.assertNotIn("<script>", rendered)
        self.assertEqual(rendered.count("&lt;script&gt;"), 3)
        self.assertNotIn("<b>Hi</b>", rendered)

        rendered = template.render(
            Context(
                {
                    "buttons": format_html('<button type="button">Confirm</button>'),
                    "content": format_html('<a href="/dcim/devices/">Device</a>'),
                    "icon": format_html('<span class="mdi mdi-check"></span>'),
                    "title": "Created",
                }
            )
        )
        self.assertIn('<button type="button">Confirm</button>', rendered)
        self.assertIn('<a href="/dcim/devices/">Device</a>', rendered)
        self.assertIn('<span class="mdi mdi-check"></span>', rendered)

    def test_render_markdown(self):
        self.assertTrue(callable(helpers.render_markdown))
        # Test common markdown formatting.
        self.assertEqual(helpers.render_markdown("**bold**"), "<p><strong>bold</strong></p>")
        self.assertEqual(helpers.render_markdown("__bold__"), "<p><strong>bold</strong></p>")
        self.assertEqual(helpers.render_markdown("_italics_"), "<p><em>italics</em></p>")
        self.assertEqual(helpers.render_markdown("*italics*"), "<p><em>italics</em></p>")
        self.assertEqual(
            helpers.render_markdown("**bold and _italics_**"), "<p><strong>bold and <em>italics</em></strong></p>"
        )
        self.assertEqual(helpers.render_markdown("* list"), "<ul>\n<li>list</li>\n</ul>")
        self.assertHTMLEqual(
            helpers.render_markdown("[I am a link](https://www.example.com)"),
            '<p><a href="https://www.example.com" rel="noopener noreferrer">I am a link</a></p>',
        )
        self.assertEqual(helpers.render_markdown(None), "")
        self.assertEqual(helpers.render_markdown(""), "")

    def test_render_markdown_security(self):
        self.assertEqual(helpers.render_markdown('<script>alert("XSS")</script>'), "")
        self.assertHTMLEqual(
            helpers.render_markdown('[link](javascript:alert("XSS"))'),
            '<p><a title="XSS" rel="noopener noreferrer">link</a>)</p>',  # the trailing ) seems weird to me, but...
        )
        self.assertHTMLEqual(
            helpers.render_markdown(
                "[link\nJS]"
                "(&#x6A&#x61&#x76&#x61&#x73&#x63&#x72&#x69&#x70&#x74&#x3A"  # '(javascript:'
                "&#x61&#x6C&#x65&#x72&#x74&#x28&#x27&#x58&#x53&#x53&#x27&#x29)"  # 'alert("XSS"))'
            ),
            '<p><a rel="noopener noreferrer">link JS</a></p>',
        )

    def test_render_json(self):
        self.assertEqual(
            helpers.render_json({"syntax": "highlight"}),
            '<code class="language-json">{\n    &quot;syntax&quot;: &quot;highlight&quot;\n}</code>',
        )
        self.assertEqual(
            helpers.render_json({"first": [1, 2, 3]}, False),
            '{\n    "first": [\n        1,\n        2,\n        3\n    ]\n}',
        )
        self.assertEqual('"I am UTF-8! 😀"', helpers.render_json("I am UTF-8! 😀", False))

    def test_render_uptime(self):
        self.assertEqual(helpers.render_uptime(1024768), "11 days 20 hours 39 minutes")
        self.assertEqual(helpers.render_uptime(""), helpers.placeholder(""))
        self.assertEqual(helpers.render_uptime("123456"), "1 day 10 hours 17 minutes")
        self.assertEqual(helpers.render_uptime(0), "0 days 0 hours 0 minutes")
        self.assertEqual(helpers.render_uptime("foo bar"), helpers.placeholder("foo bar"))

    def test_render_yaml(self):
        self.assertEqual(
            helpers.render_yaml({"syntax": "highlight"}), '<code class="language-yaml">syntax: highlight\n</code>'
        )
        self.assertEqual("utf8:\n- 😀😀\n- 😀\n", helpers.render_yaml({"utf8": ["😀😀", "😀"]}, False))

    @tag("example_app")
    def test_meta(self):
        location = models.Location.objects.first()

        self.assertEqual(helpers.meta(location, "app_label"), "dcim")
        self.assertEqual(helpers.meta(models.Location, "app_label"), "dcim")
        self.assertEqual(helpers.meta(location, "not_present"), "")

        from example_app.models import ExampleModel

        self.assertEqual(helpers.meta(ExampleModel, "app_label"), "example_app")

    @tag("example_app")
    def test_viewname(self):
        location = models.Location.objects.first()

        self.assertEqual(helpers.viewname(location, "edit"), "dcim:location_edit")
        self.assertEqual(helpers.viewname(models.Location, "test"), "dcim:location_test")

        from example_app.models import ExampleModel

        self.assertEqual(helpers.viewname(ExampleModel, "edit"), "plugins:example_app:examplemodel_edit")

    @tag("example_app")
    def test_validated_viewname(self):
        location = models.Location.objects.first()

        self.assertEqual(helpers.validated_viewname(location, "list"), "dcim:location_list")
        self.assertIsNone(helpers.validated_viewname(models.Location, "notvalid"))

        from example_app.models import ExampleModel

        self.assertEqual(helpers.validated_viewname(ExampleModel, "list"), "plugins:example_app:examplemodel_list")
        self.assertIsNone(helpers.validated_viewname(ExampleModel, "notvalid"))

    @tag("example_app")
    def test_validated_api_viewname(self):
        location = models.Location.objects.first()

        self.assertEqual(helpers.validated_api_viewname(location, "list"), "dcim-api:location-list")
        self.assertIsNone(helpers.validated_api_viewname(models.Location, "notvalid"))

        from example_app.models import ExampleModel

        self.assertEqual(
            helpers.validated_api_viewname(ExampleModel, "list"), "plugins-api:example_app-api:examplemodel-list"
        )
        self.assertIsNone(helpers.validated_api_viewname(ExampleModel, "notvalid"))

        # Assert detail views get validated as well
        self.assertEqual(helpers.validated_api_viewname(location, "detail"), "dcim-api:location-detail")

    def test_bettertitle(self):
        self.assertEqual(helpers.bettertitle("myTITle"), "MyTITle")
        self.assertEqual(helpers.bettertitle("mytitle"), "Mytitle")
        self.assertEqual(helpers.bettertitle("my title"), "My Title")

    def test_humanize_duration(self):
        self.assertEqual(helpers.humanize_duration(None), "")
        self.assertEqual(helpers.humanize_duration(datetime.timedelta(seconds=0)), "<1s")
        self.assertEqual(helpers.humanize_duration(datetime.timedelta(milliseconds=340)), "<1s")
        self.assertEqual(helpers.humanize_duration(datetime.timedelta(seconds=9)), "9s")
        self.assertEqual(helpers.humanize_duration(datetime.timedelta(seconds=59)), "59s")
        self.assertEqual(helpers.humanize_duration(datetime.timedelta(seconds=60)), "1m 0s")
        self.assertEqual(helpers.humanize_duration(datetime.timedelta(seconds=192)), "3m 12s")
        self.assertEqual(helpers.humanize_duration(datetime.timedelta(seconds=3600)), "1h 0m")
        self.assertEqual(helpers.humanize_duration(datetime.timedelta(seconds=31300)), "8h 41m")
        self.assertEqual(helpers.humanize_duration(datetime.timedelta(days=1, seconds=10800)), "1d 3h")

    def test_humanize_speed(self):
        self.assertEqual(helpers.humanize_speed(1544), "1.544 Mbps")
        self.assertEqual(helpers.humanize_speed(100000), "100 Mbps")
        self.assertEqual(helpers.humanize_speed(2500000), "2.5 Gbps")
        self.assertEqual(helpers.humanize_speed(10000000), "10 Gbps")
        self.assertEqual(helpers.humanize_speed(100000000), "100 Gbps")
        self.assertEqual(helpers.humanize_speed(1000000000), "1 Tbps")
        self.assertEqual(helpers.humanize_speed(1600000000), "1.6 Tbps")
        self.assertEqual(helpers.humanize_speed(10000000000), "10 Tbps")
        self.assertEqual(helpers.humanize_speed(100000000000), "100 Tbps")

    def test_tzoffset(self):
        self.assertTrue(callable(helpers.tzoffset))
        # TODO add unit tests for tzoffset

    def test_fgcolor(self):
        self.assertEqual(helpers.fgcolor("#999999"), "#000000")
        self.assertEqual(helpers.fgcolor("#111111"), "#ffffff")
        self.assertEqual(helpers.fgcolor("#000000"), "#ffffff")
        self.assertEqual(helpers.fgcolor("#ffffff"), "#000000")

    def test_divide(self):
        self.assertEqual(helpers.divide(10, 3), 3)
        self.assertEqual(helpers.divide(12, 4), 3)
        self.assertEqual(helpers.divide(11, 3), 4)

    def test_percentage(self):
        self.assertEqual(helpers.percentage(2, 10), 20)
        self.assertEqual(helpers.percentage(10, 3), 333)

    def test_has_perms(self):
        self.assertTrue(callable(helpers.has_perms))
        # TODO add unit tests for has_perms

    def test_has_one_or_more_perms(self):
        self.assertTrue(callable(helpers.has_one_or_more_perms))
        # TODO add more unit tests for has_one_or_more_perms

    def test_split(self):
        self.assertEqual(helpers.split("nothing"), ["nothing"])
        self.assertEqual(helpers.split("1,2,3"), ["1", "2", "3"])
        self.assertEqual(helpers.split("1,2,3", "|"), ["1,2,3"])
        self.assertEqual(helpers.split("1|2|3", "|"), ["1", "2", "3"])

    def test_as_range(self):
        self.assertEqual(helpers.as_range(2), range(0, 2))
        self.assertEqual(helpers.as_range("3"), range(0, 3))
        self.assertEqual(helpers.as_range("four"), [])

    def test_meters_to_feet(self):
        self.assertEqual(helpers.meters_to_feet(11), 36.08924)
        self.assertEqual(helpers.meters_to_feet("22"), 72.17848)

    def test_get_item(self):
        data = {"first": "1st", "second": "2nd"}
        self.assertEqual(helpers.get_item(data, "first"), "1st")
        self.assertEqual(helpers.get_item(data, "second"), "2nd")

        self.assertEqual(helpers.get_item({}, "first"), None)
        self.assertEqual(helpers.get_item("", "first"), None)

    @override_config(BANNER_TOP="Hello, world!")
    def test_settings_or_config_returns_config_value(self):
        self.assertEqual(helpers.settings_or_config("BANNER_TOP"), "Hello, world!")

    def test_settings_or_config_blocks_non_allowlisted_settings(self):
        """Regression test for GHSA-6jmc-h6f2-46j4: secrets are not readable through the filter.

        A non-allowlisted key is treated as though the setting does not exist, raising `AttributeError`
        instead of returning its value.
        """
        for name in ("SECRET_KEY", "DATABASES", "FAKE_SETTING"):
            with self.subTest(name=name):
                self.assertRaises(AttributeError, helpers.settings_or_config, name)

    def test_render_boolean(self):
        for value in [True, "arbitrary string", 1]:
            self.assertEqual(
                helpers.render_boolean(value),
                '<span class="text-success"><i class="mdi mdi-check-bold" title="Yes"></i></span>',
            )
        for value in [False, "", 0]:
            self.assertEqual(
                helpers.render_boolean(value),
                '<span class="text-danger"><i class="mdi mdi-close-thick" title="No"></i></span>',
            )
        self.assertEqual(helpers.render_boolean(None), helpers.HTML_NONE)

    def test_hyperlinked_object_with_color(self):
        vlan_with_role = VLAN.objects.filter(role__isnull=False).first()
        role = vlan_with_role.role
        color = role.color
        fbcolor = helpers.fgcolor(color)
        display = helpers.hyperlinked_object(role)
        self.assertEqual(
            helpers.hyperlinked_object_with_color(obj=role),
            f'<span class="badge" style="color: {fbcolor}; background-color: #{color}">{display}</span>',
        )
        # Assert when obj is None
        self.assertEqual(helpers.hyperlinked_object_with_color(obj=None), helpers.HTML_NONE)

    @tag("example_app")
    @override_settings(BANNER_TOP="¡Hola, mundo!")
    @override_config(example_app__SAMPLE_VARIABLE="Testing")
    def test_settings_or_config(self):
        self.assertEqual(helpers.settings_or_config("BANNER_TOP"), "¡Hola, mundo!")
        self.assertEqual(helpers.settings_or_config("SAMPLE_VARIABLE", "example_app"), "Testing")

    def test_support_message(self):
        """Test the `support_message` tag with config and settings."""
        with override_settings():
            del settings.SUPPORT_MESSAGE
            with override_config():
                self.assertHTMLEqual(
                    helpers.support_message(),
                    "<p>If further assistance is required, please join the <code>#nautobot</code> channel "
                    'on <a href="https://slack.networktocode.com/" rel="noopener noreferrer">Network to Code\'s '
                    "Slack community</a> and post your question.</p>",
                )

            with override_config(SUPPORT_MESSAGE="Reach out to your support team for assistance."):
                self.assertHTMLEqual(
                    helpers.support_message(),
                    "<p>Reach out to your support team for assistance.</p>",
                )

        with override_settings(SUPPORT_MESSAGE="Settings **support** message:\n\n- Item 1\n- Item 2"):
            with override_config(SUPPORT_MESSAGE="Config support message"):
                self.assertHTMLEqual(
                    helpers.support_message(),
                    "<p>Settings <strong>support</strong> message:</p><ul><li>Item 1</li><li>Item 2</li></ul>",
                )

    @staticmethod
    def _override_edition(edition):
        """Patch the resolved Nautobot edition (from `get_nautobot_edition`) for the duration of a `with` block."""
        return mock.patch("nautobot.core.utils.config.get_nautobot_edition", return_value=edition)

    def test_custom_branding_or_static(self):
        """Test the `custom_branding_or_static` precedence: custom branding -> edition -> Community default."""
        with self._override_edition("community"):
            self.assertEqual(
                helpers.custom_branding_or_static("icon_32"),
                add_nautobot_version_query_param_to_url(StaticNode.handle_simple("img/nautobot_icon_32x32.png")),
            )

        with self._override_edition("professional"):
            self.assertEqual(
                helpers.custom_branding_or_static("icon_32"),
                add_nautobot_version_query_param_to_url(
                    StaticNode.handle_simple("img/professional/nautobot-professional-32x32.png")
                ),
            )
            self.assertEqual(
                helpers.custom_branding_or_static("icon_16"),
                add_nautobot_version_query_param_to_url(
                    StaticNode.handle_simple("img/professional/nautobot-professional-16x16.png")
                ),
            )
            self.assertEqual(
                helpers.custom_branding_or_static("favicon"),
                add_nautobot_version_query_param_to_url(
                    StaticNode.handle_simple("img/professional/nautobot-professional.ico")
                ),
            )
            self.assertEqual(
                helpers.custom_branding_or_static("navbar_icon"),
                add_nautobot_version_query_param_to_url(
                    StaticNode.handle_simple("img/professional/nautobot-professional-navbar-icon.svg")
                ),
            )
            # Assets if the edition does not provide (e.g. logo) fall back to the Community default.
            self.assertEqual(
                helpers.custom_branding_or_static("logo"),
                add_nautobot_version_query_param_to_url(StaticNode.handle_simple("img/nautobot_logo.svg")),
            )

        # Enterprise edition: icon assets resolve to the per-size enterprise image.
        with self._override_edition("enterprise"):
            self.assertEqual(
                helpers.custom_branding_or_static("icon_192"),
                add_nautobot_version_query_param_to_url(
                    StaticNode.handle_simple("img/enterprise/nautobot-enterprise-192x192.png")
                ),
            )

        # Cloud edition: icon assets resolve to the cloud image; logo falls back to the Community default.
        with self._override_edition("cloud"):
            self.assertEqual(
                helpers.custom_branding_or_static("navbar_icon"),
                add_nautobot_version_query_param_to_url(
                    StaticNode.handle_simple("img/cloud/nautobot-cloud-navbar-icon.svg")
                ),
            )
            self.assertEqual(
                helpers.custom_branding_or_static("icon_32"),
                add_nautobot_version_query_param_to_url(StaticNode.handle_simple("img/cloud/nautobot-cloud-32x32.png")),
            )
            self.assertEqual(
                helpers.custom_branding_or_static("favicon"),
                add_nautobot_version_query_param_to_url(StaticNode.handle_simple("img/cloud/nautobot-cloud.ico")),
            )
            self.assertEqual(
                helpers.custom_branding_or_static("logo"),
                add_nautobot_version_query_param_to_url(StaticNode.handle_simple("img/nautobot_logo.svg")),
            )

        # An unrecognized edition value falls back to the Community asset.
        with self._override_edition("not_a_real_edition"):
            self.assertEqual(
                helpers.custom_branding_or_static("icon_32"),
                add_nautobot_version_query_param_to_url(StaticNode.handle_simple("img/nautobot_icon_32x32.png")),
            )

        # Custom branding takes precedence over the edition asset.
        with (
            override_settings(BRANDING_FILEPATHS={"icon_32": "branding/custom_icon.png"}),
            self._override_edition("enterprise"),
        ):
            self.assertEqual(
                helpers.custom_branding_or_static("icon_32"),
                add_nautobot_version_query_param_to_url(f"{settings.MEDIA_URL}branding/custom_icon.png"),
            )
            # TODO: (4.0) Remove this when this functionality is removed.
            # Backward compatibility: a custom `icon_32` still brands the navbar when no `navbar_icon` is set.
            self.assertEqual(
                helpers.custom_branding_or_static("navbar_icon"),
                add_nautobot_version_query_param_to_url(f"{settings.MEDIA_URL}branding/custom_icon.png"),
            )

        # An explicit `navbar_icon` override takes precedence over the legacy `icon_32` fallback.
        with override_settings(
            BRANDING_FILEPATHS={"icon_32": "branding/custom_icon.png", "navbar_icon": "branding/custom_navbar.svg"}
        ):
            self.assertEqual(
                helpers.custom_branding_or_static("navbar_icon"),
                add_nautobot_version_query_param_to_url(f"{settings.MEDIA_URL}branding/custom_navbar.svg"),
            )

        # A caller-provided `static_asset` is used as a backup for keys no edition defines (e.g. app assets).
        with self._override_edition("community"):
            self.assertEqual(
                helpers.custom_branding_or_static("example_app_icon", "example_app/icon.png"),
                add_nautobot_version_query_param_to_url(StaticNode.handle_simple("example_app/icon.png")),
            )

    def test_every_edition_has_complete_static_assets(self):
        """Every defined Nautobot edition must have a complete set of on-disk branding assets and an edition URL."""
        community_asset_keys = set(NAUTOBOT_STATIC_ASSETS[NautobotEditionChoices.COMMUNITY])
        for edition in NautobotEditionChoices.values():
            with self.subTest(edition=edition):
                self.assertIn(edition, NAUTOBOT_STATIC_ASSETS)
                self.assertEqual(set(NAUTOBOT_STATIC_ASSETS[edition]), community_asset_keys)
                for branding_key, path in NAUTOBOT_STATIC_ASSETS[edition].items():
                    self.assertIsNotNone(finders.find(path), f"Static file not found for {branding_key}: {path}")
                self.assertIn(edition, NAUTOBOT_EDITION_URLS)

    def test_hyperlinked_object_target_new_tab(self):
        # None gives a placeholder
        self.assertEqual(helpers.hyperlinked_object_target_new_tab(None), helpers.placeholder(None))
        # An object without get_absolute_url gives a string
        self.assertEqual(helpers.hyperlinked_object_target_new_tab("hello"), "hello")
        # An object with get_absolute_url gives a hyperlink
        location = models.Location.objects.first()
        # Initially remove description if any
        location.description = ""
        location.save()
        self.assertEqual(
            helpers.hyperlinked_object_target_new_tab(location),
            f'<a href="/dcim/locations/{location.pk}/" target="_blank" rel="noreferrer">{location.display}</a>',
        )
        # An object with get_absolute_url and a description gives a titled hyperlink
        location.description = "An important location"
        location.save()
        self.assertEqual(
            helpers.hyperlinked_object_target_new_tab(location),
            f'<a href="/dcim/locations/{location.pk}/" title="An important location" target="_blank" rel="noreferrer">{location.display}</a>',
        )
        # Optionally you can request a field other than the object's display string
        self.assertEqual(
            helpers.hyperlinked_object_target_new_tab(location, "name"),
            f'<a href="/dcim/locations/{location.pk}/" title="An important location" target="_blank" rel="noreferrer">{location.name}</a>',
        )
        # If you request a nonexistent field, it defaults to the string representation
        self.assertEqual(
            helpers.hyperlinked_object_target_new_tab(location, "foo"),
            f'<a href="/dcim/locations/{location.pk}/" title="An important location" target="_blank" rel="noreferrer">{location!s}</a>',
        )

    def test_hyperlink_filters_can_display_objects_of_any_app_outside_jinja(self):
        """Assert Python callers and Django templates can display an object of an app user-authored templates cannot reach.

        Detail panels and tables use these filters for related objects, and an App may relate to a model of any app.
        """
        user = User.objects.create_user(username="hyperlink-any-app-testuser")
        social = UserSocialAuth.objects.create(user=user, provider="test-provider", uid="test-uid")
        for filter_name in ("hyperlinked_object", "hyperlinked_object_target_new_tab"):
            with self.subTest(filter_name=filter_name):
                self.assertEqual(getattr(helpers, filter_name)(social, "uid"), "test-uid")
                template = Template(f"{{% load helpers %}}{{{{ social|{filter_name}:'uid' }}}}")
                self.assertEqual(template.render(Context({"social": social})), "test-uid")

    def test_dbm(self):
        self.assertEqual(
            helpers.dbm(12),
            "12 dBm",
        )
        self.assertEqual(
            helpers.dbm(-85),
            "-85 dBm",
        )
        self.assertEqual(helpers.dbm(None), helpers.placeholder(None))


@tag("test")
class NautobotStaticDocsTestCase(StaticLiveServerTestCase):
    @tag("example_app")
    def test_get_docs_url(self):
        self.assertTrue(callable(helpers.get_docs_url))
        location_type = models.LocationType.objects.create(name="Some Location Type")
        self.assertEqual(
            helpers.get_docs_url(location_type), static("docs/user-guide/core-data-model/dcim/locationtype.html")
        )

        from example_app.models import AnotherExampleModel, ExampleModel

        example_model = ExampleModel.objects.create(name="test", number=1)
        self.assertEqual(helpers.get_docs_url(example_model), "/docs/example-app/models/examplemodel.html")
        # AnotherExampleModel does not have documentation.
        another_model = AnotherExampleModel.objects.create(name="test", number=1)
        self.assertIsNone(helpers.get_docs_url(another_model))

    @tag("example_app")
    @mock.patch("nautobot.core.templatetags.helpers.find", return_value=False)
    @mock.patch("nautobot.core.templatetags.helpers.resources.files", side_effect=ModuleNotFoundError)
    def test_get_docs_url_module_not_found_and_no_static_file(self, mock_files, mock_find):
        # Force `resources.files()` to raise ModuleNotFoundError to simulate a plugin
        # that is listed in settings.PLUGINS but doesn't actually exist on disk.
        # This ensures the `except ModuleNotFoundError` branch is covered.
        from example_app.models import ExampleModel

        example_model = ExampleModel.objects.create(name="test", number=1)
        result = helpers.get_docs_url(example_model)
        self.assertIsNone(result)

        mock_files.assert_called_once()
        mock_find.assert_called_once()
