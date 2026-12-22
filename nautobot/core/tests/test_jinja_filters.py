from datetime import timedelta
import types

from constance.models import Constance
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import connections
from django.db.models import Case, Count, IntegerField, Max, Min, Q, Subquery, Sum, Value, When
from django.db.models.expressions import RawSQL
from django.db.models.functions import Coalesce
from django.test import override_settings, TestCase
from django.utils.timezone import now
from jinja2.exceptions import SecurityError, TemplateAssertionError
from netutils.utils import jinja2_convenience_function
import regex
from social_django.models import UserSocialAuth

from nautobot.core.exceptions import SensitiveFieldError
from nautobot.core.templating import (
    deny_caller_supplied_sql,
    NautobotSandboxedContext,
    NautobotSandboxedEnvironment,
)
from nautobot.core.testing.utils import temporarily_sensitive_fields
from nautobot.core.utils import data
from nautobot.dcim import models as dcim_models
from nautobot.extras import models as extras_models
from nautobot.extras.choices import ApprovalWorkflowStateChoices, DynamicGroupTypeChoices, JobExecutionType
from nautobot.ipam import models as ipam_models
from nautobot.users import models as users_models


class NautobotJinjaFilterTest(TestCase):
    def test_invalid_templatetags_raise_exception(self):
        """Validate that executing render_jinja2 with an invalid filter will raise TemplateAssertionError."""
        helpers_not_valid = ["notvalid"]

        for helper in helpers_not_valid:
            with self.assertRaises(TemplateAssertionError):
                data.render_jinja2("{{ data | " + helper + " }}", {"data": None})

    def test_templatetags_helpers_in_jinja(self):
        """
        Only validate that all templatetags helpers have been properly registered as Django Jinja
        no need to check the returned value since we already have some unit tests for that
        """

        helpers_to_validate = [
            "placeholder",
            "render_json",
            "render_yaml",
            "render_markdown",
            "meta",
            "viewname",
            "validated_viewname",
            "validated_api_viewname",
            "bettertitle",
            "humanize_speed",
            "tzoffset",
            "fgcolor",
            "divide",
            "percentage",
            "get_docs_url",
            "has_perms",
            "has_one_or_more_perms",
            "split",
            "as_range",
            "meters_to_feet",
            "get_item",
            "settings_or_config",
            "slugify",
            "dbm",
        ]

        # For each helper, try to render jinja template with render_jinja2 and fail if TemplateAssertionError is raised
        for helper in helpers_to_validate:
            try:
                data.render_jinja2("{{ data | " + helper + " }}", {"data": None})
            except TemplateAssertionError:
                raise
            except Exception:  # ruff: ignore[try-except-pass]  # an antipattern in general, but OK here
                pass

    def test_netutils_filters_in_jinja(self):
        """Import all Jinja filters from Netutils and validate that all have been properly loaded in Django Jinja."""
        filters = jinja2_convenience_function()

        for filter_ in filters.keys():
            try:
                data.render_jinja2("{{ data | " + filter_ + " }}", {"data": None})
            except TemplateAssertionError:
                raise
            except Exception:  # ruff: ignore[try-except-pass]  # an antipattern in general, but OK here
                pass

    def test_settings_or_config_app_name_not_supported_in_jinja(self):
        """Regression test for GHSA-6jmc-h6f2-46j4: the Jinja filter must not read app PLUGINS_CONFIG values."""
        with self.assertRaises(ValueError):
            data.render_jinja2("{{ 'SAMPLE_VARIABLE' | settings_or_config('example_app') }}", {})

    def test_sandboxed_render(self):
        """Assert that Jinja template rendering is sandboxed."""
        template_code = "{{ ''.__class__.__name__ }}"
        with self.assertRaises(SecurityError):
            data.render_jinja2(template_code=template_code, context={})

    def test_safe_render(self):
        """Assert that safe Jinja rendering still works."""
        location = dcim_models.Location.objects.filter(parent__isnull=False).first()
        template_code = "{{ obj.parent.name }}"
        try:
            value = data.render_jinja2(template_code=template_code, context={"obj": location})
        except SecurityError:
            self.fail("SecurityError raised on safe Jinja template render")
        else:
            self.assertEqual(value, location.parent.name)

    def test_render_blocks_various_unsafe_methods(self):
        """Assert that Jinja template rendering correctly blocks various unsafe Nautobot APIs."""
        device = dcim_models.Device.objects.first()
        dynamic_group = extras_models.DynamicGroup.objects.first()
        git_repository = extras_models.GitRepository.objects.create(
            name="repo", slug="repo", remote_url="file:///", branch="main"
        )
        interface = dcim_models.Interface.objects.first()
        interface_template = dcim_models.InterfaceTemplate.objects.first()
        location = dcim_models.Location.objects.first()
        module = dcim_models.Module.objects.first()
        prefix = ipam_models.Prefix.objects.first()
        secret = extras_models.Secret.objects.create(name="secret", provider="environment-variable")
        vrf = ipam_models.VRF.objects.first()

        context = {
            "device": device,
            "dynamic_group": dynamic_group,
            "git_repository": git_repository,
            "interface": interface,
            "interface_template": interface_template,
            "location": location,
            "module": module,
            "prefix": prefix,
            "secret": secret,
            "vrf": vrf,
            "JobResult": extras_models.JobResult,
            "ScheduledJob": extras_models.ScheduledJob,
        }

        for call in [
            "device.assign_cluster(None)",
            "device.create_components()",
            "dynamic_group.add_members([])",
            "dynamic_group.remove_members([])",
            "git_repository.sync(None)",
            "git_repository.clone_to_directory()",
            "git_repository.cleanup_cloned_directory('/tmp/')",
            "interface.render_name_template()",
            "interface.add_ip_addresses([])",
            "interface_template.instantiate(device)",
            "interface_template.instantiate_model(interface_template, device)",
            "location.validated_save()",
            "module.create_components()",
            "module.render_component_names()",
            "prefix.reparent_ips()",
            "prefix.reparent_subnets()",
            "secret.get_value()",
            "vrf.add_device(device)",
            "vrf.add_prefix(prefix)",
            "JobResult.enqueue_job(None, None)",
            "JobResult.log('hello world')",
            "ScheduledJob.create_schedule(None, None)",
        ]:
            with self.subTest(call=call):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code="{{ " + call + " }}", context=context)

    def test_render_blocks_approval_workflow_mutators(self):
        """Assert approval-workflow state-changing methods cannot be invoked from a template."""
        scheduled_job = extras_models.ScheduledJob.objects.create(
            name="SSTI Scheduled Job",
            task="pass_job.TestPassJob",
            job_model=extras_models.Job.objects.get_for_class_path("pass_job.TestPassJob"),
            interval=JobExecutionType.TYPE_IMMEDIATELY,
            user=get_user_model().objects.first(),
            start_time=now(),
        )
        scheduled_job_ct = ContentType.objects.get_for_model(extras_models.ScheduledJob)
        approval_workflow = extras_models.ApprovalWorkflow.objects.create(
            approval_workflow_definition=extras_models.ApprovalWorkflowDefinition.objects.create(
                name="SSTI Workflow Definition",
                model_content_type=scheduled_job_ct,
                weight=0,
            ),
            object_under_review_content_type=scheduled_job_ct,
            object_under_review_object_id=scheduled_job.pk,
            current_state=ApprovalWorkflowStateChoices.PENDING,
        )
        context = {"scheduled_job": scheduled_job, "approval_workflow": approval_workflow}

        for call in [
            "scheduled_job.begin_approval_workflow()",
            "scheduled_job.on_workflow_initiated(None)",
            "scheduled_job.on_workflow_approved(None)",
            "scheduled_job.on_workflow_denied(None)",
            "scheduled_job.on_workflow_canceled(None)",
            "approval_workflow.cancel()",
        ]:
            with self.subTest(call=call):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code="{{ " + call + " }}", context=context)

    def test_render_blocks_orm_cursor_gadget_chain(self):
        """Assert the Django ORM -> raw database cursor SSTI gadget chain is blocked."""
        location = dcim_models.Location.objects.first()
        context = {
            "obj": location,
            # A live Query and database connection placed directly in context to prove the
            # "allow-nothing" container blocking, independent of how they were reached.
            "query": dcim_models.Location.objects.all().query,
            "connection": connections["default"],
        }

        # Using a blocked object any further (attribute access or call) raises SecurityError.
        for template_code in [
            # The full cursor chain and intermediate reaches into it.
            "{{ obj.tags.all().query.get_compiler('default').connection.cursor() }}",
            "{{ obj.tags.all().query.get_compiler('default') }}",
            "{{ obj.tags.all().query.get_compiler('default').connection.cursor().execute('SELECT 1') }}",
            # App-registry reach to arbitrary models, via both `get_meta()` and the `meta` filter.
            "{{ obj.tags.all().query.get_meta().apps.get_model('extras', 'tag') }}",
            "{{ (obj | meta('apps')).get_model('extras', 'tag') }}",
            # Alternate raw-SQL path via the model class and manager.
            "{{ obj.tags.model.objects.raw('SELECT 1') }}",
            # Container allow-nothing: DB/ORM internals expose nothing, including driver-specific and
            # credential-bearing attributes a name-only deny-list would miss.
            "{{ query.get_compiler('default') }}",
            "{{ connection.cursor() }}",
            # The `attr` filter routes through is_safe_attribute (see CVE-2025-27516), so it cannot be
            # used to sidestep the ORM blocks either.
            "{{ obj.tags.all() | attr('query') | attr('get_compiler')('default') }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

        # Terminal access to a blocked attribute yields empty output; the internal object never
        # escapes into the template (rendering the object directly would leak SQL or DB credentials).
        for template_code in [
            "{{ obj.tags.all().query }}",
            "{{ obj.tags.all() | attr('query') }}",
            "{{ query.get_compiler }}",
            "{{ connection.settings_dict }}",
            "{{ connection.cursor }}",
        ]:
            with self.subTest(template_code=template_code):
                self.assertEqual(data.render_jinja2(template_code=template_code, context=context), "")

    def test_render_allows_safe_orm_access(self):
        """Assert legitimate model/manager/queryset access is not over-blocked by the sandbox."""
        location = dcim_models.Location.objects.first()
        # A plain object whose attribute names collide with the Manager/QuerySet deny-list, proving
        # that block is scoped to Manager/QuerySet containers and not applied to ordinary objects.
        namespace = types.SimpleNamespace(query="safe-query", raw="safe-raw", model="safe-model", db="safe-db")
        context = {"obj": location, "ns": namespace}
        for template_code in [
            "{{ obj.name }}",
            "{{ obj.tags.all() | length }}",
            "{% for tag in obj.tags.all() %}{{ tag.name }}{% endfor %}",
            "{{ obj.tags.all().count() }}",
            "{{ obj.tags.filter(name='does-not-exist').first() }}",
            "{{ ns.query }}{{ ns.raw }}{{ ns.model }}{{ ns.db }}",
        ]:
            with self.subTest(template_code=template_code):
                try:
                    data.render_jinja2(template_code=template_code, context=context)
                except SecurityError:
                    self.fail(f"SecurityError raised on safe Jinja template render: {template_code}")

    def test_render_cannot_retrieve_a_sensitive_model_field(self):
        """Assert a user-authored template cannot read a field declared in a model's `sensitive_fields`.

        Templates are denied regardless of `STRICT_SENSITIVE_FIELDS`, which is why both values of the
        setting are exercised here. That setting exists so first-party code and Apps can migrate to the
        explicit opt-in methods over time; a user-authored template is untrusted input with no legitimate
        need for a credential, so it gets no such grace period.
        """
        user = users_models.User.objects.create_user(username="jinja-sensitive-fields-testuser")
        users_models.Token.objects.create(user=user)
        context = {"obj": user}
        for strict in (True, False):
            for template_code in [
                "{{ obj.tokens.first().key }}",
                "{{ obj.tokens.values_list('key', flat=True) | list }}",
                "{{ obj.tokens.values('key') | list }}",
                "{{ obj.tokens.all().values_list('key') | list }}",
                "{% for t in obj.tokens.all() %}{{ t.key }}{% endfor %}",
                # Subscript syntax reaches `Environment.getitem()` rather than `getattr()`.
                "{% for t in obj.tokens.all() %}{{ t['key'] }}{% endfor %}",
                # The explicit opt-in API must not be reachable from a template, or it would sidestep
                # every other check, including the annotation alias it stores the value under.
                "{{ obj.tokens.first().get_sensitive_field('key') }}",
                "{{ obj.tokens.with_sensitive_fields('key').first().key }}",
                "{{ obj.tokens.with_sensitive_fields('key').values_list('_sensitive_field_key') | list }}",
            ]:
                with self.subTest(strict=strict, template_code=template_code):
                    with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                        with self.assertRaises((SecurityError, SensitiveFieldError)):
                            data.render_jinja2(template_code=template_code, context=context)

    def test_render_cannot_retrieve_a_sensitive_field_via_in_bulk(self):
        """Assert `in_bulk()` cannot be used to return sensitive values as the keys of its result.

        `in_bulk(field_name=...)` takes the field to key its result by as a keyword-only argument, so it
        is not visible to the positional-argument check that covers the other projection methods, and its
        return value puts the field's values in the dict keys. It is therefore excluded from the sandbox's
        allowed Manager/QuerySet methods rather than argument-checked.
        """
        user = users_models.User.objects.create_user(username="jinja-in-bulk-testuser")
        users_models.Token.objects.create(user=user)
        context = {"obj": user}
        for strict in (True, False):
            for template_code in [
                "{{ obj.tokens.in_bulk(field_name='key') }}",
                "{{ obj.tokens.all().in_bulk(field_name='key') }}",
            ]:
                with self.subTest(strict=strict, template_code=template_code):
                    with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                        with self.assertRaises((SecurityError, SensitiveFieldError)):
                            data.render_jinja2(template_code=template_code, context=context)

    def test_render_cannot_retrieve_a_sensitive_field_via_attribute_filters(self):
        """Assert the `attr` and `map` filters cannot read a sensitive field.

        Both call `is_safe_attribute()` directly rather than going through `Environment.getattr()`, so
        they are enforced by a different branch of the sandbox than plain attribute access and would
        regress independently of it.
        """
        user = users_models.User.objects.create_user(username="jinja-attr-filter-testuser")
        users_models.Token.objects.create(user=user)
        context = {"obj": user}
        for strict in (True, False):
            for template_code in [
                "{{ obj.tokens.first()|attr('key') }}",
                "{{ obj.tokens.all()|map(attribute='key')|list }}",
                "{{ obj.tokens.all()|map('attr', 'key')|list }}",
            ]:
                with self.subTest(strict=strict, template_code=template_code):
                    with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                        with self.assertRaises((SecurityError, SensitiveFieldError)):
                            data.render_jinja2(template_code=template_code, context=context)

    def test_render_cannot_retrieve_a_user_password_hash(self):
        """Assert a template cannot read a viewer's password hash.

        Custom Links and Job Buttons render an author's template against the viewing user's own `User`
        object, so a readable password hash would be disclosed to whoever authored the template.
        """
        user = users_models.User.objects.create_user(
            username="jinja-password-testuser",
            password="probe-password-value",
        )
        context = {"user": user, "obj": user}
        for strict in (True, False):
            for template_code in [
                "{{ user.password }}",
                "{{ user.password[:28] }}",
                "{{ user['password'] }}",
                "{{ user|attr('password') }}",
                "{{ [user]|map(attribute='password')|list }}",
            ]:
                with self.subTest(strict=strict, template_code=template_code):
                    with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                        with self.assertRaises((SecurityError, SensitiveFieldError)):
                            data.render_jinja2(template_code=template_code, context=context)

    def test_render_cannot_retrieve_a_sensitive_field_via_hyperlink_filters(self):
        """Assert the hyperlink filters cannot be used to display a sensitive field or a private attribute.

        These filters take the name of the attribute to display and read it themselves, outside the
        sandbox's attribute hook, so they are enforced separately from plain attribute access. A private
        attribute such as `__dict__` holds every loaded column, sensitive ones included.
        """
        user = users_models.User.objects.create_user(
            username="jinja-hyperlink-filter-testuser",
            password="probe-password-value",
        )
        token = users_models.Token.objects.create(user=user, description="hyperlink filter regression")
        context = {"user": user, "token": token}
        for strict in (True, False):
            for filter_name in ("hyperlinked_object", "hyperlinked_object_target_new_tab"):
                for template_code in [
                    f"{{{{ user|{filter_name}('password') }}}}",
                    f"{{{{ token|{filter_name}('key') }}}}",
                    f"{{% for t in user.tokens.all() %}}{{{{ t|{filter_name}('key') }}}}{{% endfor %}}",
                    f"{{{{ user|{filter_name}('__dict__') }}}}",
                    f"{{{{ token|{filter_name}('__dict__') }}}}",
                ]:
                    with self.subTest(strict=strict, template_code=template_code):
                        with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                            with self.assertRaises((SecurityError, SensitiveFieldError)):
                                data.render_jinja2(template_code=template_code, context=context)

    def test_render_cannot_retrieve_a_sensitive_field_via_a_method_that_reads_it_by_name(self):
        """Assert model and field methods that read a field off an instance by name cannot read a sensitive one.

        `Model.serializable_value()` and the `Field` methods that take an instance read the value themselves,
        outside the sandbox's attribute hook. A `Field` reads its own name off whatever instance it is given, so
        a non-sensitive field of another model that shares a sensitive field's name reaches it too. The fields
        are supplied in the context here, as an App's context or filter could supply one.
        """
        user = users_models.User.objects.create_user(
            username="jinja-read-by-name-testuser",
            password="probe-password-value",
        )
        token = users_models.Token.objects.create(user=user, description="read by name regression")
        context = {
            "user": user,
            "token": token,
            "password_field": users_models.User._meta.get_field("password"),
            "key_field": users_models.Token._meta.get_field("key"),
            "custom_field_key_field": extras_models.CustomField._meta.get_field("key"),
        }
        for strict in (True, False):
            for template_code in [
                "{{ user.serializable_value('password') }}",
                "{{ token.serializable_value('key') }}",
                "{{ token.serializable_value(field_name='key') }}",
                "{% for t in user.tokens.all() %}{{ t.serializable_value('key') }}{% endfor %}",
                "{{ password_field.value_from_object(user) }}",
                "{{ key_field.value_to_string(token) }}",
                # `CustomField.key` is not sensitive, but it reads `key` off the token it is given.
                "{{ custom_field_key_field.value_from_object(token) }}",
            ]:
                with self.subTest(strict=strict, template_code=template_code):
                    with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                        with self.assertRaises((SecurityError, SensitiveFieldError)):
                            data.render_jinja2(template_code=template_code, context=context)

    def test_render_cannot_reach_social_auth_records(self):
        """Assert a template cannot reach the records the single sign-on integration stores for a user.

        These records hold the identity provider's access, refresh and ID tokens. They belong to a third-party
        app and cannot declare `sensitive_fields`, so the sandbox refuses the model outright: as an object, as a
        related manager or queryset, and as a step in a lookup path from another model.
        """
        user = users_models.User.objects.create_user(username="jinja-social-auth-testuser")
        social = UserSocialAuth.objects.create(
            user=user, provider="test-provider", uid="test-uid", extra_data={"access_token": "placeholder"}
        )
        note = extras_models.Note.objects.create(assigned_object=social, user=user, note="placeholder")
        context = {
            "user": user,
            "social": social,
            "note": note,
            "location": dcim_models.Location.objects.first(),
            "users": users_models.User.objects.all(),
            # A bound method of an instance, as an App's context could supply one.
            "social_value": social.serializable_value,
        }
        for template_code in [
            # Through the relation from a user.
            "{{ user.social_auth.first().extra_data }}",
            "{{ user.social_auth.first().access_token }}",
            "{% for s in user.social_auth.all() %}{{ s.uid }}{% endfor %}",
            "{{ user.social_auth.values_list('uid') | list }}",
            "{{ user['social_auth'].first() }}",
            "{{ (user|attr('social_auth')).first() }}",
            # On an instance that reaches the template some other way, such as an App's context.
            "{{ social.extra_data['access_token'] }}",
            "{{ social.extra_data.get('access_token') }}",
            "{{ social.user.username }}",
            # As a step in a lookup path from another model.
            "{{ users.filter(social_auth__uid__startswith='t').exists() }}",
            "{{ users.exclude(social_auth__uid__startswith='t').exists() }}",
            "{{ users.values_list('social_auth__uid') | list }}",
            "{{ users.order_by('social_auth__uid') | list }}",
            # `dates()` and `datetimes()` take their field path as a positional argument or by keyword.
            "{{ users.dates('social_auth__created', 'day') | list }}",
            "{{ users.dates(field_name='social_auth__created', kind='day') | list }}",
            "{{ users.datetimes(field_name='social_auth__modified', kind='second') | list }}",
            # Django's `get_next_by_<field>()` and `get_previous_by_<field>()` pass keyword arguments to a filter.
            "{{ user.get_next_by_date_joined(social_auth__uid__startswith='t') }}",
            "{{ user.get_previous_by_date_joined(social_auth__uid__startswith='t') }}",
            "{{ user.serializable_value('get_next_by_date_joined')(social_auth__uid__startswith='t') }}",
            # A manager method that takes its lookups as a dictionary rather than as keyword arguments.
            "{{ location.tags.most_common(extra_filters={'content_types__object_permissions__users__social_auth__uid__startswith': 't'}) | list }}",
            # As the return value of a call, such as reading a generic foreign key by name.
            "{{ note.serializable_value('assigned_object') }}",
            # Through a bound method of an instance handed to the template.
            "{{ social_value('extra_data') }}",
            # Through the hyperlink filters, which read the named attribute themselves.
            "{{ social|hyperlinked_object('extra_data') }}",
            "{{ social|hyperlinked_object_target_new_tab('extra_data') }}",
            "{{ note|hyperlinked_object('assigned_object') }}",
            "{{ note|hyperlinked_object_target_new_tab('assigned_object') }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

        # Terminal access to a blocked attribute yields empty output, as for the other blocked types.
        for template_code in [
            "{{ user.social_auth }}",
            "{{ user|attr('social_auth') }}",
            "{{ social.extra_data }}",
            "{{ social.access_token }}",
            "{{ social|attr('extra_data') }}",
        ]:
            with self.subTest(template_code=template_code):
                self.assertEqual(data.render_jinja2(template_code=template_code, context=context), "")

        # The user itself, and lookups that do not pass through the denied model, keep working.
        self.assertEqual(data.render_jinja2(template_code="{{ user.username }}", context=context), user.username)
        self.assertEqual(
            data.render_jinja2(
                template_code="{{ users.filter(username=user.username).count() }}",
                context=context,
            ),
            "1",
        )

    def test_render_cannot_reach_models_of_apps_outside_the_allowlist(self):
        """Assert a template can reach only the models of Nautobot, its Apps, and Django's `auth` and `contenttypes`.

        Any other installed app is refused outright, the same way as the single sign-on records, so a third-party app
        added later is not exposed by default.
        """
        user = users_models.User.objects.create_user(username="jinja-allowlist-testuser")
        user_content_type = ContentType.objects.get_for_model(users_models.User)
        example_model = apps.get_model("example_app", "ExampleModel")
        example_model.objects.create(name="jinja-allowlist-example")
        context = {
            "user": user,
            "ct": user_content_type,
            # A Constance instance can't be reached through any relation, but an App could hand one to a template.
            "setting": Constance(key="JINJA_ALLOWLIST_TEST", value="placeholder"),
            "users": users_models.User.objects.all(),
            "scheduled_jobs": extras_models.ScheduledJob.objects.all(),
            "examples": example_model.objects.all(),
        }
        for template_code in [
            "{{ user.logentry_set.count() }}",
            "{{ ct.logentry_set.count() }}",
            "{{ setting.value.upper() }}",
            "{{ users.filter(logentry__action_flag=1).exists() }}",
            "{{ scheduled_jobs.filter(clocked__clocked_time__isnull=False).exists() }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

        self.assertEqual(data.render_jinja2(template_code="{{ setting.value }}", context=context), "")

        # Models of Nautobot's own apps, of an installed App, and of `auth` and `contenttypes` stay reachable.
        for template_code, expected in [
            ("{{ user.username }}", user.username),
            ("{{ user.groups.count() }}", "0"),
            ("{{ ct.model }}", "user"),
            ("{{ examples.filter(name='jinja-allowlist-example').count() }}", "1"),
        ]:
            with self.subTest(template_code=template_code):
                self.assertEqual(data.render_jinja2(template_code=template_code, context=context), expected)

    @override_settings(TEMPLATE_ALLOWED_APP_LABELS=["admin"])
    def test_render_can_reach_models_of_additionally_allowed_apps(self):
        """Assert `TEMPLATE_ALLOWED_APP_LABELS` makes an app's models reachable from a template."""
        user = users_models.User.objects.create_user(username="jinja-additional-allowlist-testuser")
        context = {"user": user, "users": users_models.User.objects.all()}
        for template_code, expected in [
            ("{{ user.logentry_set.count() }}", "0"),
            ("{{ users.filter(logentry__action_flag=1).exists() }}", "False"),
        ]:
            with self.subTest(template_code=template_code):
                self.assertEqual(data.render_jinja2(template_code=template_code, context=context), expected)

    def test_render_cannot_call_user_password_methods(self):
        """Assert a template cannot call the methods of a user object that operate on the stored password hash.

        `User.password` itself is a sensitive field, but these are ordinary public methods: one would let a template
        test password guesses against any user it can reach, others report on or derive a value from the stored
        hash, and the rest change it.
        """
        password = "probe-password-value"
        user = users_models.User.objects.create_user(username="jinja-password-methods-testuser", password=password)
        context = {"user": user}
        for template_code in [
            "{{ user.check_password('guess') }}",
            "{{ user.acheck_password('guess') }}",
            "{{ user.set_password('replacement') }}",
            "{{ user.set_unusable_password() }}",
            "{{ user.has_usable_password() }}",
            "{{ user.get_session_auth_hash() }}",
            "{{ user.get_session_auth_fallback_hash() | list }}",
            # Subscript syntax reaches `Environment.getitem()` rather than `getattr()`.
            "{{ user['check_password']('guess') }}",
            "{{ (user|attr('check_password'))('guess') }}",
            # `serializable_value()` falls back to a plain `getattr()` for a name that is not a field, handing the
            # bound method back without passing through the sandbox's attribute check.
            "{{ user.serializable_value('check_password')('guess') }}",
            "{{ user.serializable_value('set_password')('replacement') }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

        # None of the refused calls ran, so the password is unchanged.
        self.assertTrue(user.check_password(password))
        self.assertTrue(user.has_usable_password())
        # Other user methods keep working.
        self.assertEqual(
            data.render_jinja2(template_code="{{ user.get_username() }}", context=context),
            user.username,
        )

    def test_render_allows_reading_a_non_sensitive_field_by_name(self):
        """Assert the read-by-name denial is scoped to sensitive fields, so field introspection keeps working."""
        user = users_models.User.objects.create_user(username="jinja-read-by-name-allowed-testuser")
        context = {
            "user": user,
            "username_field": users_models.User._meta.get_field("username"),
            "password_field": users_models.User._meta.get_field("password"),
        }
        for template_code, expected in [
            ("{{ user.serializable_value('username') }}", user.username),
            ("{{ username_field.value_from_object(user) }}", user.username),
            # A sensitive field's own metadata is not its value.
            ("{{ password_field.name }}", "password"),
        ]:
            with self.subTest(template_code=template_code):
                self.assertIn(expected, data.render_jinja2(template_code=template_code, context=context))

    def test_render_meta_filter_returns_only_identifying_metadata(self):
        """Assert the Jinja `meta` filter returns a model's identifying names and refuses the rest of `_meta`.

        `_meta` holds the model's managers, fields and app registry, each of which leads back into the ORM, so the
        Jinja filter allows only plain-string attributes that name the model. The Django filter is unaffected.
        """
        location = dcim_models.Location.objects.first()
        context = {"obj": location}
        for attr, expected in [
            ("app_label", "dcim"),
            ("model_name", "location"),
            ("object_name", "Location"),
            ("label", "dcim.Location"),
            ("label_lower", "dcim.location"),
            ("verbose_name", "location"),
            ("verbose_name_plural", "locations"),
        ]:
            with self.subTest(attr=attr):
                rendered = data.render_jinja2(template_code=f"{{{{ obj | meta('{attr}') }}}}", context=context)
                self.assertEqual(rendered, expected)
        for attr in ["fields", "pk", "db_table", "concrete_fields", "get_field", "__dict__", "not_present"]:
            with self.subTest(attr=attr):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=f"{{{{ obj | meta('{attr}') }}}}", context=context)

    def test_render_checks_a_named_projection_against_the_querysets_model(self):
        """Assert the projection check resolves the model from the queryset, not the manager's attribute.

        django-taggit's manager sets its `model` attribute to the model the tags are attached to, while
        its queryset yields `Tag`. Reading the attribute would check `Location.sensitive_fields` for a
        projection that actually selects `Tag` columns, and `Location` has a `description` field of its
        own, so the mismatch would go unnoticed rather than erroring.
        """
        location = dcim_models.Location.objects.first()
        location.tags.add(
            extras_models.Tag.objects.create(name="jinja-projection-model-tag", description="withheld-value")
        )
        context = {"obj": location}
        for template_code in [
            "{{ obj.tags.values('description') | list }}",
            "{{ obj.tags.values_list('description') | list }}",
        ]:
            with self.subTest(template_code=template_code):
                with temporarily_sensitive_fields(extras_models.Tag, "description"):
                    with self.assertRaises((SecurityError, SensitiveFieldError)):
                        data.render_jinja2(template_code=template_code, context=context)

    def test_render_narrows_a_bare_projection_to_non_sensitive_fields(self):
        """Assert a projection naming no fields returns the model's non-sensitive fields and nothing more.

        `values()`/`values_list()` with no field names select every concrete column, so there is no
        argument for the lookup-path check to inspect, and each row comes back as a plain dict or tuple
        rather than a model instance, which is what the attribute check is keyed on.
        """
        location = dcim_models.Location.objects.first()
        tag = extras_models.Tag.objects.create(name="jinja-bare-projection-tag", description="withheld-value")
        location.tags.add(tag)
        context = {"obj": location}
        for strict in (True, False):
            for template_code in [
                "{{ obj.tags.values() | list }}",
                "{{ obj.tags.values_list() | list }}",
                "{{ obj.tags.all().values() | list }}",
                "{{ obj.tags.all().values_list() | list }}",
                # A Nautobot-defined (non-stock) wrapper, so the Manager/QuerySet allowlist passes it through.
                "{{ obj.tags.all().distinct_values_list() | list }}",
            ]:
                with self.subTest(strict=strict, template_code=template_code):
                    with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                        with temporarily_sensitive_fields(extras_models.Tag, "description"):
                            rendered = data.render_jinja2(template_code=template_code, context=context)
                    self.assertNotIn("withheld-value", rendered)
                    # Narrowed, not emptied: the rest of the row is still projected.
                    self.assertIn(tag.name, rendered)

    def test_render_cannot_retrieve_a_credential_via_a_bare_projection(self):
        """Assert an argument-less projection cannot be used to read an API token or a password hash.

        The same denial as the tests above, stated against the fields that actually hold a credential,
        since those are what a regression here would disclose.
        """
        user = users_models.User.objects.create_user(
            username="jinja-bare-projection-testuser",
            password="probe-password-value",
        )
        token = users_models.Token.objects.create(user=user, description="bare projection regression")
        permission = users_models.ObjectPermission.objects.create(
            name="jinja-bare-projection-permission", actions=["view"]
        )
        permission.users.add(user)
        context = {"obj": user}
        for strict in (True, False):
            for template_code in [
                "{{ obj.tokens.values() | list }}",
                "{{ obj.tokens.values_list() | list }}",
                "{{ obj.tokens.all().values() | list }}",
                "{{ obj.tokens.all().values_list() | list }}",
                "{{ obj.tokens.all().distinct_values_list() | list }}",
                # A User queryset, reached by traversing a shared object permission.
                "{{ obj.object_permissions.first().users.values() | list }}",
            ]:
                with self.subTest(strict=strict, template_code=template_code):
                    with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                        rendered = data.render_jinja2(template_code=template_code, context=context)
                    self.assertNotIn(token.key, rendered)
                    self.assertNotIn(user.password, rendered)
                    self.assertNotEqual(rendered.strip(), "")

    def test_render_allows_a_bare_projection_on_a_model_without_sensitive_fields(self):
        """Assert the narrowing is scoped to models that actually declare sensitive fields.

        Almost no model declares any, and bare projections are used routinely by App-authored templates,
        so the overwhelmingly common case has to pass through to Django untouched.
        """
        location = dcim_models.Location.objects.first()
        tag = extras_models.Tag.objects.create(name="jinja-bare-projection-allowed-tag", description="visible-value")
        location.tags.add(tag)
        context = {"obj": location}
        for template_code in [
            "{{ obj.tags.values() | list }}",
            "{{ obj.tags.values_list() | list }}",
            "{{ obj.tags.all().distinct_values_list() | list }}",
        ]:
            with self.subTest(template_code=template_code):
                self.assertIn("visible-value", data.render_jinja2(template_code=template_code, context=context))

    def test_render_cannot_filter_on_a_sensitive_field(self):
        """Assert a template cannot filter, exclude or look up by a sensitive field.

        A prefix or pattern lookup answers whether any row matches, so repeated lookups rebuild the value
        one character at a time without it ever being returned. This holds whether the lookup is a keyword
        argument, sits inside a `Q` object, or reaches the field through a relation from another model.
        """
        user = users_models.User.objects.create_user(
            username="jinja-sensitive-filter-testuser",
            password="probe-password-value",
        )
        users_models.Token.objects.create(user=user)
        permission = users_models.ObjectPermission.objects.create(
            name="jinja-sensitive-filter-permission", actions=["view"]
        )
        permission.users.add(user)
        context = {
            "obj": user,
            "q": Q(key__startswith="a"),
            "nested_q": Q(description="unrelated") | ~Q(key__startswith="a"),
            "password_field": users_models.User._meta.get_field("password"),
            "location": dcim_models.Location.objects.first(),
        }
        for strict in (True, False):
            for template_code in [
                "{{ obj.tokens.filter(key='not-a-real-key').count() }}",
                "{{ obj.tokens.filter(key__startswith='a').exists() }}",
                "{{ obj.tokens.all().filter(key__istartswith='a').exists() }}",
                "{{ obj.tokens.exclude(key__regex='^a').count() }}",
                "{{ obj.tokens.get(key__startswith='') }}",
                "{{ obj.tokens.filter(**{'key__startswith': 'a'}).exists() }}",
                "{{ obj.tokens.filter(q).exists() }}",
                "{{ obj.tokens.exclude(nested_q).count() }}",
                # A User queryset, reached by traversing a shared object permission.
                "{{ obj.object_permissions.first().users.filter(tokens__key__startswith='a').exists() }}",
                "{{ obj.object_permissions.first().users.filter(password__startswith='p').exists() }}",
                # Django's `get_next_by_<field>()` and `get_previous_by_<field>()` pass keyword arguments to a
                # filter.
                "{{ obj.get_next_by_date_joined(password__startswith='p') }}",
                "{{ obj.get_previous_by_date_joined(tokens__key__startswith='a') }}",
                # Methods built for one field would act on another field passed in place of the one they were built for.
                "{{ obj.get_next_by_date_joined(field=password_field) }}",
                "{{ obj.get_previous_by_date_joined(field=password_field) }}",
                "{{ obj.get_next_by_date_joined(is_next=False) }}",
                # The parts of such a method would let a template call what it wraps with arguments of its own.
                "{{ obj.get_next_by_date_joined.func() }}",
                "{{ obj.get_next_by_date_joined.keywords['field'] }}",
                "{{ location.get_status_display(field=password_field) }}",
                "{{ location.get_status_color(field=password_field) }}",
                # A manager method that takes its lookups as a dictionary, positionally or as a keyword.
                "{{ location.tags.most_common(extra_filters={'content_types__object_permissions__users__password__startswith': 'p'}) | list }}",
                "{{ location.tags.most_common(None, {'content_types__object_permissions__users__password__startswith': 'p'}) | list }}",
            ]:
                with self.subTest(strict=strict, template_code=template_code):
                    with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                        with self.assertRaises((SecurityError, SensitiveFieldError)):
                            data.render_jinja2(template_code=template_code, context=context)

    def test_render_cannot_point_a_per_field_method_at_another_field(self):
        """Assert a per-field method refuses a different `field`, passed directly or through the method's parts.

        Django's `get_<field>_display()` returns the raw value of a field without choices, so another field would leak.
        """
        webhook = extras_models.Webhook.objects.create(
            name="jinja-per-field-method-webhook",
            type_create=True,
            payload_url="http://example.com/",
            http_method="POST",
            secret="jinja-per-field-method-secret",
        )
        context = {"webhook": webhook, "secret_field": extras_models.Webhook._meta.get_field("secret")}
        self.assertEqual(
            data.render_jinja2(template_code="{{ webhook.get_http_method_display() }}", context=context), "POST"
        )
        for template_code in [
            "{{ webhook.get_http_method_display(field=secret_field) }}",
            "{{ webhook.get_http_method_display.func(secret_field) }}",
            "{{ webhook.get_http_method_display.keywords['field'] }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

    def test_render_cannot_truncate_a_sensitive_date_field(self):
        """Assert `dates()` and `datetimes()` refuse a sensitive field, whether it is named positionally or by keyword.

        Each returns the field's distinct values at the given precision, so `second` precision discloses it in full.
        """
        extras_models.Tag.objects.create(name="jinja-sensitive-dates-probe")
        context = {"tags": extras_models.Tag.objects.all()}
        for strict in (True, False):
            for template_code in [
                "{{ tags.dates('created', 'day') | list }}",
                "{{ tags.dates(field_name='created', kind='day') | list }}",
                "{{ tags.datetimes(field_name='created', kind='second') | list }}",
            ]:
                with self.subTest(strict=strict, template_code=template_code):
                    with override_settings(STRICT_SENSITIVE_FIELDS=strict):
                        with temporarily_sensitive_fields(extras_models.Tag, "created"):
                            with self.assertRaises((SecurityError, SensitiveFieldError)):
                                data.render_jinja2(template_code=template_code, context=context)

    def test_render_allows_filtering_on_non_sensitive_fields(self):
        """Assert the filtering denial is scoped to sensitive lookups, not to the values a template filters by."""
        user = users_models.User.objects.create_user(username="jinja-non-sensitive-filter-testuser")
        users_models.Token.objects.create(user=user, description="key")
        later = users_models.User.objects.create_user(
            username="jinja-non-sensitive-filter-later-testuser", date_joined=user.date_joined + timedelta(days=1)
        )
        location = dcim_models.Location.objects.first()
        context = {
            "obj": user,
            "q": Q(description="key"),
            "later_username": later.username,
            "location": location,
            "users": users_models.User.objects.filter(pk=user.pk),
        }
        for template_code, expected in [
            ("{{ obj.get_next_by_date_joined(username=later_username).username }}", later.username),
            ("{{ location.get_status_display() }}", str(location.get_status_display())),
            ("{{ obj.tokens.dates(field_name='created', kind='year') | length }}", "1"),
            # Dictionary keys that are lookups are checked, and keys that are data are left alone.
            ("{{ location.tags.most_common(extra_filters={'name': 'jinja-no-such-tag'}) | list | length }}", "0"),
            ("{{ users.filter(config_data__contains={'jinja': 1}).count() }}", "0"),
            # A filter value that happens to name a sensitive field is only a value.
            ("{{ obj.tokens.filter(description='key').count() }}", "1"),
            ("{{ obj.tokens.exclude(description__startswith='k').count() }}", "0"),
            ("{{ obj.tokens.filter(q).count() }}", "1"),
            ("{{ obj.tokens.all().count() }}", "1"),
            ("{{ obj.tokens.values_list('description', flat=True) | join(',') }}", "key"),
        ]:
            with self.subTest(template_code=template_code):
                self.assertEqual(data.render_jinja2(template_code=template_code, context=context), expected)

    def test_context_call_enforces_callable_safety(self):
        """Assert callables invoked through Context.call are subject to the sandbox's is_safe_callable check."""
        environment = NautobotSandboxedEnvironment()
        context = environment.from_string("").new_context()
        self.assertIsInstance(context, NautobotSandboxedContext)

        location = dcim_models.Location.objects.first()
        # An `alters_data` method must be rejected on this path, not silently invoked.
        with self.assertRaises(SecurityError):
            context.call(location.delete)
        # The object is untouched and ordinary safe callables still work.
        self.assertTrue(dcim_models.Location.objects.filter(pk=location.pk).exists())
        self.assertEqual(context.call(str, location.name), str(location.name))

    def test_expression_guard_ignores_a_class_given_where_an_instance_belongs(self):
        """Assert the expression check passes over a class rather than inspecting it as an instance.

        Only an instance can carry SQL, so a class handed to a queryset method is Django's to reject.
        Inspecting one here would call `get_source_expressions()` unbound and surface a `TypeError` from
        the sandbox for a template that is merely wrong.
        """
        queryset = dcim_models.Location.objects.all()
        # Neither call may raise here. What Django then makes of the class is Django's business; these
        # assert only that the sandbox hands it over rather than failing on it.
        deny_caller_supplied_sql(queryset.order_by, (Count,), {})
        deny_caller_supplied_sql(queryset.annotate, (), {"x": RawSQL})

    def test_render_allows_tree_model_navigation(self):
        """Assert tree models stay usable in templates, including the parts that use raw SQL internally.

        `TreeQuerySet` methods are not stock `QuerySet` attributes, so the Manager/QuerySet allowlist
        passes them through. `max_tree_depth()` matters most here: it calls `extra()` itself
        (`nautobot/core/models/tree_queries.py`), which shows that denying `extra` to templates does not
        reach into Nautobot's own queries.
        """
        location = dcim_models.Location.objects.filter(parent__isnull=False).first()
        context = {"obj": location, "qs": dcim_models.Location.objects.all()}
        for template_code in [
            "{{ obj.ancestors() | list | length }}",
            "{{ obj.descendants() | list | length }}",
            "{{ obj.siblings | list | length }}",
            "{{ obj.parent.name }}",
            "{{ obj.children.all() | list | length }}",
            "{{ qs.with_tree_fields() | list | length }}",
            "{{ qs.ancestors(obj) | list | length }}",
            "{{ qs.max_tree_depth() }}",
            "{% for o in qs.with_tree_fields()[:3] %}{{ o.tree_depth }}{% endfor %}",
        ]:
            with self.subTest(template_code=template_code):
                try:
                    data.render_jinja2(template_code=template_code, context=context)
                except SecurityError:
                    self.fail(f"SecurityError raised on safe tree model render: {template_code}")

        # Reaching for raw SQL stays denied, on a tree queryset as on any other.
        for template_code in [
            "{{ qs.extra(order_by=['-id']) | list }}",
            "{{ qs.with_tree_fields().extra(order_by=['-id']) | list }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

    def test_render_allows_safe_template_helpers(self):
        """Assert the Context.call guard does not break ordinary template helpers such as translation."""
        context = {"obj": dcim_models.Location.objects.first()}
        for template_code, expected in [
            ("{{ _('Search') }}", "Search"),
            ("{{ _('Home') }}", "Home"),
        ]:
            with self.subTest(template_code=template_code):
                try:
                    self.assertEqual(data.render_jinja2(template_code=template_code, context=context), expected)
                except SecurityError:
                    self.fail(f"SecurityError raised on safe template render: {template_code}")

    def test_render_blocks_arbitrary_sql_and_model_pivot(self):
        """Assert the QuerySet.extra() SQL-injection and ContentType model-pivot gadget classes are blocked.

        Regression for GHSA-2v7j-x3g6-qj94 (incomplete fix for GHSA-p99c-c9qx-34fw). Covers the vulnerability
        class, not only the two published PoCs: the ContentType instance-method siblings that reach an
        unrestricted arbitrary-model queryset without ever exposing the model class to the sandbox.
        """
        location = dcim_models.Location.objects.first()
        content_type = ContentType.objects.get_for_model(dcim_models.Location)
        context = {"obj": location, "ct": content_type}

        # Calling or further-traversing a blocked attribute raises SecurityError.
        for template_code in [
            # extra() raw-SQL injection.
            "{{ obj.status.content_types.all().extra(select={'zz': '(SELECT 1)'}).values('zz')[:1]|list }}",
            # model_class() pivot to an arbitrary model's unrestricted manager.
            "{{ obj.status.content_types.all().first().model_class().objects.values('id')[:1]|list }}",
            "{{ obj.status.content_types.all().first().model_class().objects.count() }}",
            # ContentType instance-method pivots: build the model class and its _base_manager internally,
            # so the model-class guard never sees it; must be blocked by name on the ContentType instance.
            "{{ ct.get_all_objects_for_this_type().values('id')[:1]|list }}",
            # `meta` filter routes to a model class / default manager, then onward to a blocked gadget.
            "{{ (obj | meta('model')).objects.count() }}",
            "{{ (obj | meta('default_manager')).all().extra(select={'z': '(SELECT 1)'})|list }}",
            # The `attr`/`map` filters route through is_safe_attribute (CVE-2025-27516) and must not
            # hand back a working `extra`.
            "{{ (obj.tags.all() | attr('extra'))(select={'z': '(SELECT 1)'})|list }}",
            "{{ ([obj.tags.all()] | map('attr', 'extra') | list)[0](select={'z': '(SELECT 1)'})|list }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

        # Terminal access to a blocked attribute yields empty output; the gadget never escapes into the
        # template. These render a bound-method repr (non-empty) before the fix, i.e. the escape is open.
        for template_code in [
            "{{ ct.model_class }}",
            "{{ ct.get_all_objects_for_this_type }}",
            "{{ ct.get_object_for_this_type }}",
            "{{ obj.tags.all().extra }}",
            "{{ obj.tags.all().select_for_update }}",
            "{{ obj.tags.all().using }}",
        ]:
            with self.subTest(template_code=template_code):
                self.assertEqual(data.render_jinja2(template_code=template_code, context=context), "")

    def test_render_allows_custom_manager_methods(self):
        """Assert app/Nautobot custom (non-stock) manager/queryset methods still pass the sandbox.

        The hybrid allowlist gates only stock Django Manager/QuerySet attributes; custom methods such as
        Nautobot's `restrict` and `distinct_values_list` (defined on RestrictedQuerySet) must remain usable.
        """
        location = dcim_models.Location.objects.first()
        user = get_user_model().objects.first() or get_user_model().objects.create(username="jinja-sandbox-test")
        context = {"obj": location, "user": user}
        for template_code in [
            "{{ obj.tags.all().restrict(user) | list }}",
            "{{ obj.tags.all().restrict(user).count() }}",
            "{{ obj.tags.all().distinct_values_list('name', flat=True) | list }}",
        ]:
            with self.subTest(template_code=template_code):
                try:
                    data.render_jinja2(template_code=template_code, context=context)
                except SecurityError:
                    self.fail(f"SecurityError raised on safe custom-method render: {template_code}")

    def test_render_allows_analytics_queryset_methods(self):
        """Assert the read/analytics queryset surface real apps render through the sandbox is not over-blocked."""
        location = dcim_models.Location.objects.first()
        # `Count` mirrors how analytics apps inject expression helpers into their own render context.
        context = {"obj": location, "Count": Count, "Max": Max, "Min": Min}
        for template_code in [
            # Expressions composed from a field reference disclose nothing on their own and stay allowed,
            # unlike one carrying a caller-supplied SQL string.
            "{{ obj.tags.all().annotate(n=Max('name')).values('n') | list }}",
            "{{ obj.tags.all().aggregate(n=Min('name')) }}",
            "{{ obj.tags.all().values('name') | list }}",
            "{{ obj.tags.all().values_list('name', flat=True) | list }}",
            "{{ obj.tags.all().distinct().count() }}",
            "{{ obj.tags.all().exclude(name='does-not-exist').count() }}",
            "{{ obj.tags.all().order_by('name') | list }}",
            "{{ obj.tags.all().exists() }}",
            "{{ obj.tags.all().only('name') | list }}",
            "{{ obj.tags.all().defer('description') | list }}",
            "{{ obj.tags.all().annotate(n=Count('pk')).values('n') | list }}",
            "{{ obj.tags.all().aggregate(n=Count('pk')) }}",
        ]:
            with self.subTest(template_code=template_code):
                try:
                    data.render_jinja2(template_code=template_code, context=context)
                except SecurityError:
                    self.fail(f"SecurityError raised on safe analytics render: {template_code}")

    def test_render_allows_queryset_iterator(self):
        """Assert `iterator()` remains usable in templates, on both querysets and managers."""
        location = dcim_models.Location.objects.first()
        location_ct = ContentType.objects.get_for_model(dcim_models.Location)
        tag = extras_models.Tag.objects.create(name="jinja-sandbox-iterator-probe")
        tag.content_types.add(location_ct)
        location.tags.add(tag)

        queryset = dcim_models.Device.objects.all()
        device_count = queryset.count()
        self.assertNotEqual(device_count, 0)
        tag_count = location.tags.count()
        context = {"obj": location, "queryset": queryset}

        for template_code, expected in [
            # On a QuerySet, as an Export Template receives it.
            ("{{ queryset.iterator() | list | length }}", str(device_count)),
            ("{% for device in queryset.iterator() %}x{% endfor %}", "x" * device_count),
            # On a Manager, which is how every related-object accessor reaches the template.
            ("{{ obj.tags.iterator() | list | length }}", str(tag_count)),
            ("{{ obj.tags.all().iterator() | list | length }}", str(tag_count)),
        ]:
            with self.subTest(template_code=template_code):
                try:
                    rendered = data.render_jinja2(template_code=template_code, context=context)
                except SecurityError:
                    self.fail(f"SecurityError raised on read-only streaming render: {template_code}")
                self.assertEqual(rendered, expected)

    def test_render_allows_readonly_queryset_introspection(self):
        """Assert read-only queryset introspection is not over-blocked."""
        context = {"queryset": dcim_models.Device.objects.order_by("name")}

        # `ordered` is a property, so a denial renders as empty output rather than raising; assert the real value.
        with self.subTest(template_code="{{ queryset.ordered }}"):
            self.assertEqual(data.render_jinja2(template_code="{{ queryset.ordered }}", context=context), "True")

        with self.subTest(template_code="{{ queryset.explain() }}"):
            try:
                explained = data.render_jinja2(template_code="{{ queryset.explain() }}", context=context)
            except SecurityError:
                self.fail("SecurityError raised on read-only render: {{ queryset.explain() }}")
            self.assertNotEqual(explained, "")

    def test_render_denies_stock_queryset_attrs_inventory(self):
        """Lock the denied-on-purpose stock Manager/QuerySet attribute inventory (prevents accidental allowlisting)."""
        # A real RestrictedQuerySet placed directly in context so both stock reads and stock gadgets are present.
        context = {"qs": dcim_models.Location.objects.all()}
        for attr in [
            "extra",
            "using",
            "select_for_update",
            "query",
            "db",
            "model",
            "get_queryset",
            "get_or_create",
            "update_or_create",
        ]:
            template_code = "{{ qs." + attr + " }}"
            with self.subTest(attr=attr):
                self.assertEqual(data.render_jinja2(template_code=template_code, context=context), "")

    def test_render_blocks_tags_manager_writes(self):
        """Assert a user-authored template cannot write to the database through the `tags` manager."""
        location = dcim_models.Location.objects.first()
        location_ct = ContentType.objects.get_for_model(dcim_models.Location)
        tag = extras_models.Tag.objects.create(name="jinja-sandbox-write-probe")
        tag.content_types.add(location_ct)
        location.tags.add(tag)
        baseline_tag_names = set(location.tags.values_list("name", flat=True))
        self.assertIn("jinja-sandbox-write-probe", baseline_tag_names)

        context = {"obj": location}
        for template_code in [
            "{{ obj.tags.clear() }}",
            "{{ obj.tags.remove('jinja-sandbox-write-probe') }}",
            "{{ obj.tags.set([]) }}",
            "{{ obj.tags.add('jinja-sandbox-write-injected') }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

        # The rendered object's data must be untouched by the render.
        self.assertEqual(set(location.tags.values_list("name", flat=True)), baseline_tag_names)
        self.assertFalse(extras_models.Tag.objects.filter(name="jinja-sandbox-write-injected").exists())

    def test_render_allows_dynamic_group_members_object_permission_residual(self):
        """Document that DynamicGroup.members is allowed, and is the accepted object-permission residual."""
        location = dcim_models.Location.objects.first()
        device = dcim_models.Device.objects.first()
        self.assertIsNotNone(device)
        device_ct = ContentType.objects.get_for_model(dcim_models.Device)
        location.status.content_types.add(device_ct)

        device_group = extras_models.DynamicGroup.objects.create(
            name="jinja-sandbox-device-members-probe",
            content_type=device_ct,
            group_type=DynamicGroupTypeChoices.TYPE_STATIC,
        )
        device_group.add_members([device])

        context = {"obj": location}
        template_code = (
            "{{ obj.status.content_types.filter(app_label='dcim', model='device').first()"
            ".dynamic_groups.get(name='jinja-sandbox-device-members-probe')"
            ".members.values_list('name', flat=True)|list }}"
        )
        try:
            rendered = data.render_jinja2(template_code=template_code, context=context)
        except SecurityError:
            self.fail("DynamicGroup.members should be allowed; this is not a sandbox escape.")
        self.assertIn(device.name, rendered)

    def test_render_blocks_meta_default_manager_unrestricted_manager(self):
        """Assert the `meta` filter cannot hand back an unrestricted manager."""
        context = {"obj": dcim_models.Location.objects.first()}
        for template_code in [
            "{{ (obj | meta('default_manager')).values_list('name', flat=True)|list }}",
            "{{ (obj | meta('base_manager')).values_list('name', flat=True)|list }}",
            "{{ (obj | meta('managers'))|list }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

    def test_render_blocks_meta_managers_map_unrestricted_manager(self):
        """Assert the `meta` filter cannot hand back an unrestricted manager via `_meta.managers_map`."""
        context = {"obj": dcim_models.Location.objects.first()}
        template_code = "{{ (obj | meta('managers_map'))['objects'].values_list('name', flat=True)|list }}"
        with self.assertRaises(SecurityError):
            data.render_jinja2(template_code=template_code, context=context)

    def test_render_blocks_module_and_app_config_traversal(self):
        """Assert a template cannot reach a Python module or an application config object.

        An `AppConfig` is a live handle on an installed app, exposing module objects, a dict of model
        classes and `get_model()`; a module object in turn reaches arbitrary importable code. `_meta`
        exposes an `AppConfig`, and the `meta` filter reads `_meta` in Python rather than through
        `is_safe_attribute`, so both types have to be refused on their own account.
        """
        location = dcim_models.Location.objects.first()
        # Injected directly so each denial is exercised on its own, rather than only through whichever
        # route happens to reach it today.
        context = {
            "obj": location,
            "module": dcim_models,
            "app_config": location._meta.app_config,
        }
        # The `meta` filter raises directly, and traversing or subscripting a blocked value raises too.
        for template_code in [
            "{{ obj | meta('app_config') }}",
            "{{ (obj | meta('app_config')).verbose_name }}",
            "{{ (obj | meta('app_config')).module }}",
            "{{ (obj | meta('app_config')).models_module }}",
            "{{ app_config.models['location'] }}",
            # Traversing onward through a blocked module, which is how the escape reached `django.db.models`.
            "{{ module.devices.models }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)

        # Terminal access to a blocked attribute yields empty output; the object never escapes into the
        # template. These render a module or AppConfig repr (non-empty) before the fix.
        for template_code in [
            "{{ app_config.module }}",
            "{{ app_config.models_module }}",
            # Module-to-module traversal, which no other guard covers: a submodule is not a model class.
            "{{ module.devices }}",
        ]:
            with self.subTest(template_code=template_code):
                self.assertEqual(data.render_jinja2(template_code=template_code, context=context), "")

    def test_render_blocks_caller_supplied_sql_expressions(self):
        """Assert a query expression carrying SQL the template author wrote is refused (GHSA-9fgc-m542-2g84).

        `annotate()` and friends are allowed in templates for composed aggregates, and the argument
        check covers positional field names only, so an expression passed by keyword is otherwise
        evaluated with the application database connection's authority.

        The refusal is on the expression's shape, not its class: Django lets a caller supply the SQL
        format string on many expressions through unrecognized constructor keywords, which `Func` and
        its subclasses, `Case` and `Subquery` all interpolate when generating SQL.
        """
        location = dcim_models.Location.objects.first()
        # Injected directly, for the same reason as the traversal test above: the sink must refuse
        # regardless of whether the attribute policy currently lets a template reach the class.
        context = {
            "obj": location,
            "RawSQL": RawSQL,
            "Coalesce": Coalesce,
            "IntegerField": IntegerField,
            "Count": Count,
            "Sum": Sum,
            "Case": Case,
            "When": When,
            "Value": Value,
            "Subquery": Subquery,
        }
        for template_code in [
            # An expression built from a SQL string outright, constructed at all.
            "{{ RawSQL('(SELECT 1)', []) }}",
            # Passed by keyword, which the positional-argument check does not see.
            "{{ obj.tags.all().annotate(x=RawSQL('(SELECT 1)', [])).values('x') | list }}",
            "{{ obj.tags.all().alias(x=RawSQL('(SELECT 1)', [])) | list }}",
            "{{ obj.tags.all().order_by(RawSQL('(SELECT 1)', [])) | list }}",
            # Nested one level inside another expression, to pin the recursive walk.
            "{{ obj.tags.all().annotate(x=Coalesce(RawSQL('(SELECT 1)', [], output_field=IntegerField()), 1)).values('x') | list }}",
            # An otherwise-permitted aggregate handed the SQL format string it generates.
            "{{ Count('pk', template='(SELECT 1)') }}",
            "{{ obj.tags.all().annotate(x=Count('pk', template='(SELECT 1)')).values('x') | list }}",
            "{{ obj.tags.all().annotate(x=Sum('pk', function='(SELECT 1) -- ')).values('x') | list }}",
            "{{ obj.tags.all().annotate(x=Count('pk', arg_joiner='), (')).values('x') | list }}",
            # The same keyword on the other expression families that interpolate it.
            "{{ obj.tags.all().annotate(x=Case(When(name='zz', then=Value(1)), default=Value(2), template='(SELECT 1)')).values('x') | list }}",
            "{{ obj.tags.all().annotate(x=Subquery(obj.tags.all().values('pk')[:1], template='(SELECT 1)')).values('x') | list }}",
            # Carried in as a filter value rather than a projection.
            "{{ obj.tags.all().filter(pk__in=obj.tags.all().annotate(y=Count('pk', template='(SELECT 1)')).values('y')) | list }}",
        ]:
            with self.subTest(template_code=template_code):
                with self.assertRaises(SecurityError):
                    data.render_jinja2(template_code=template_code, context=context)


class RenderJinja2ForRegexTest(TestCase):
    """Tests for rendering a Jinja2 template whose output is used as a regular expression."""

    def test_interpolated_metacharacters_are_escaped(self):
        rendered = data.render_jinja2_for_regex("^{{ v }}$", {"v": "a.b"})
        self.assertEqual(rendered, r"^a\.b$")

    def test_literal_template_text_is_not_escaped(self):
        """The template author keeps full control of the pattern's own syntax."""
        self.assertEqual(data.render_jinja2_for_regex("^[a-z]+$", {}), "^[a-z]+$")

    def test_interpolated_value_cannot_change_the_pattern_structure(self):
        """A value of `.*` must become a literal, not a wildcard that defeats the rule."""
        rendered = data.render_jinja2_for_regex("^{{ v }}$", {"v": ".*"})
        self.assertEqual(rendered, r"^\.\*$")
        self.assertIsNone(regex.match(rendered, "anything else"))

    def test_interpolated_value_is_not_html_escaped(self):
        rendered = data.render_jinja2_for_regex("^{{ v }}$", {"v": "a&b"})
        self.assertIsNotNone(regex.match(rendered, "a&b"))

    def test_escaping_applies_through_filters_and_safe(self):
        for template_code, expected in [
            ("{{ v|safe }}", r"a\.b"),
            ("{{ v|upper }}", r"A\.B"),
            ("{% set x = v %}{{ x }}", r"a\.b"),
        ]:
            with self.subTest(template_code=template_code):
                self.assertEqual(data.render_jinja2_for_regex(template_code, {"v": "a.b"}), expected)

    def test_non_string_values_are_coerced(self):
        self.assertEqual(data.render_jinja2_for_regex("{{ v }}", {"v": 42}), "42")

    def test_undefined_variables_render_empty(self):
        self.assertEqual(data.render_jinja2_for_regex("{{ nope }}", {}), "")

    def test_context_is_passed_through_to_the_template(self):
        """Regression guard: a mis-wired context would silently render every variable empty."""
        location = dcim_models.Location.objects.first()
        self.assertEqual(data.render_jinja2_for_regex("{{ obj.name }}", {"obj": location}), regex.escape(location.name))

    def test_rendering_is_still_sandboxed(self):
        with self.assertRaises(SecurityError):
            data.render_jinja2_for_regex("{{ ''.__class__.__name__ }}", {})

    def test_registered_filters_are_still_available(self):
        self.assertEqual(data.render_jinja2_for_regex("{{ v|upper }}", {"v": "abc"}), "ABC")

    def test_standard_rendering_is_unaffected(self):
        """The regex environment is an overlay; it must not change `render_jinja2()`."""
        self.assertEqual(data.render_jinja2("{{ v }}", {"v": "a&b"}), "a&amp;b")
