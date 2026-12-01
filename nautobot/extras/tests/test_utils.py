import json
import os
import tempfile
from unittest import mock
import uuid

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import override_settings

from nautobot.core.celery.encoders import NautobotKombuJSONEncoder
from nautobot.core.testing import TestCase
from nautobot.dcim.models import Cable, CableToCableTermination, Device, PowerPort
from nautobot.extras.choices import JobQueueTypeChoices
from nautobot.extras.exceptions import KubernetesJobManifestError
from nautobot.extras.models import DynamicGroupMembership, JobQueue, JobResult, SavedView, TaggedItem
from nautobot.extras.models.models import UserSavedViewAssociation
from nautobot.extras.plugins import NautobotAppConfig
from nautobot.extras.registry import registry
from nautobot.extras.utils import (
    FeatureQuery,
    get_base_template,
    get_celery_queues,
    get_change_logged_m2m_side_field_names,
    get_change_logged_m2m_through_side_field_names,
    get_explicit_m2m_through_side_field_names,
    get_kubernetes_job_manifest,
    get_saved_view_filter_params,
    get_saved_view_or_none,
    get_worker_count,
    populate_model_features_registry,
    run_kubernetes_job_and_return_job_result,
)
from nautobot.ipam.models import IPAddressToInterface, VRF, VRFDeviceAssignment, VRFPrefixAssignment
from nautobot.users.models import Token
from nautobot.wireless.models import ControllerManagedDeviceGroupWirelessNetworkAssignment


class GetExplicitM2MThroughSideFieldNamesTest(TestCase):
    """Tests for the registry of explicit M2M through models used for automatic association change logging."""

    def test_side_field_names(self):
        mapping = get_explicit_m2m_through_side_field_names()

        with self.subTest("through model with multiple M2M relations and nullable sides"):
            self.assertEqual(mapping[IPAddressToInterface], ("interface", "ip_address", "vm_interface"))
            self.assertEqual(
                mapping[VRFDeviceAssignment], ("device", "virtual_device_context", "virtual_machine", "vrf")
            )

        with self.subTest("simple two-sided through model"):
            self.assertEqual(mapping[VRFPrefixAssignment], ("prefix", "vrf"))

        with self.subTest("extra foreign keys that are not M2M sides are excluded"):
            self.assertEqual(
                mapping[ControllerManagedDeviceGroupWirelessNetworkAssignment],
                ("controller_managed_device_group", "wireless_network"),
            )

        with self.subTest("self-referential M2M with through_fields"):
            self.assertEqual(mapping[DynamicGroupMembership], ("group", "parent_group"))

        with self.subTest("OneToOneField sides are included"):
            self.assertEqual(
                mapping[CableToCableTermination],
                (
                    "cable",
                    "circuit_termination",
                    "console_port",
                    "console_server_port",
                    "front_port",
                    "interface",
                    "power_feed",
                    "power_outlet",
                    "power_port",
                    "rear_port",
                ),
            )

    def test_excluded_models(self):
        mapping = get_explicit_m2m_through_side_field_names()

        with self.subTest("taggit through model (GenericForeignKey-based) is excluded"):
            self.assertNotIn(TaggedItem, mapping)

        with self.subTest("auto-created through models are excluded"):
            self.assertNotIn(VRF.import_targets.through, mapping)

    def test_change_logged_variant_respects_opt_out(self):
        base_mapping = get_explicit_m2m_through_side_field_names()
        change_logged_mapping = get_change_logged_m2m_through_side_field_names()

        with self.subTest("is_m2m_change_logged = False models are introspected but not change-logged"):
            self.assertIn(UserSavedViewAssociation, base_mapping)
            self.assertNotIn(UserSavedViewAssociation, change_logged_mapping)

        with self.subTest("all other through models are unaffected by the filtering"):
            expected = dict(base_mapping)
            del expected[UserSavedViewAssociation]
            self.assertEqual(change_logged_mapping, expected)


class GetChangeLoggedM2MSideFieldNamesTest(TestCase):
    """Tests for the `CHANGELOG_M2M_EXCLUDED_ASSOCIATIONS`-aware lookup of change-logged M2M through model sides."""

    def test_excluded_associations(self):
        vrf_device_sides = ("device", "virtual_device_context", "virtual_machine", "vrf")
        cases = [
            ("no exclusions configured", {}, VRFPrefixAssignment, ("prefix", "vrf")),
            (
                "an empty list excludes nothing",
                {"ipam.vrfprefixassignment": []},
                VRFPrefixAssignment,
                ("prefix", "vrf"),
            ),
            ("a listed side is excluded", {"ipam.vrfprefixassignment": ["vrf"]}, VRFPrefixAssignment, ("prefix",)),
            (
                "all listed sides are excluded",
                {"ipam.vrfprefixassignment": ["prefix", "vrf"]},
                VRFPrefixAssignment,
                (),
            ),
            ("labels are case-insensitive", {"ipam.VRFPrefixAssignment": ["vrf"]}, VRFPrefixAssignment, ("prefix",)),
            (
                "other through models are unaffected",
                {"ipam.vrfprefixassignment": ["prefix", "vrf"]},
                VRFDeviceAssignment,
                vrf_device_sides,
            ),
            (
                "unknown models and sides are ignored",
                {"ipam.vrfprefixassignment": ["nonexistent"], "nonexistent.model": ["nonexistent"]},
                VRFPrefixAssignment,
                ("prefix", "vrf"),
            ),
            ("a model that is not a through model has no sides", {}, VRF, ()),
            ("a through model with is_m2m_change_logged = False has no sides", {}, UserSavedViewAssociation, ()),
        ]
        for description, excluded_associations, through, expected in cases:
            with (
                self.subTest(description),
                override_settings(CHANGELOG_M2M_EXCLUDED_ASSOCIATIONS=excluded_associations),
            ):
                self.assertEqual(get_change_logged_m2m_side_field_names(through), expected)

        with self.subTest("a value that is not a dict is ignored with a warning"):
            with override_settings(CHANGELOG_M2M_EXCLUDED_ASSOCIATIONS=["ipam.vrfprefixassignment"]):
                with self.assertLogs("nautobot.extras.utils", level="WARNING"):
                    self.assertEqual(get_change_logged_m2m_side_field_names(VRFPrefixAssignment), ("prefix", "vrf"))


class UtilsTestCase(TestCase):
    databases = ("default", "job_logs")

    def test_get_base_template(self):
        with self.subTest("explicitly specified base_template always wins"):
            self.assertEqual(get_base_template("dcim/device/base.html", Device), "dcim/device/base.html")

        with self.subTest("<model>.html wins over <model>_retrieve.html"):
            self.assertEqual(get_base_template(None, PowerPort), "dcim/powerport.html")

        with self.subTest("<model>_retrieve.html is used if present"):
            self.assertEqual(get_base_template(None, Cable), "dcim/cable_retrieve.html")

        with self.subTest("generic/object_retrieve.html is used as a fallback"):
            self.assertEqual(get_base_template(None, Token), "generic/object_retrieve.html")

    @mock.patch("celery.app.control.Inspect.active_queues")
    def test_get_celery_queues(self, mock_active_queues):
        with self.subTest("No queues"):
            cache.clear()
            mock_active_queues.return_value = None
            self.assertDictEqual(get_celery_queues(), {})

        with self.subTest("1 worker 1 queue"):
            cache.clear()
            mock_active_queues.return_value = {"celery@worker": [{"name": "queue1"}]}
            self.assertDictEqual(get_celery_queues(), {"queue1": 1})

        with self.subTest("2 workers 2 shared queues"):
            cache.clear()
            mock_active_queues.return_value = {
                "celery@worker1": [{"name": "queue1"}, {"name": "queue2"}],
                "celery@worker2": [{"name": "queue1"}, {"name": "queue2"}],
            }
            self.assertDictEqual(get_celery_queues(), {"queue1": 2, "queue2": 2})

        with self.subTest("2 workers 2 individual queues"):
            cache.clear()
            mock_active_queues.return_value = {
                "celery@worker1": [{"name": "queue1"}],
                "celery@worker2": [{"name": "queue2"}],
            }
            self.assertDictEqual(get_celery_queues(), {"queue1": 1, "queue2": 1})

        with self.subTest("2 workers 3 queues"):
            cache.clear()
            mock_active_queues.return_value = {
                "celery@worker1": [{"name": "queue1"}, {"name": "queue3"}],
                "celery@worker2": [{"name": "queue2"}],
            }
            self.assertDictEqual(get_celery_queues(), {"queue1": 1, "queue2": 1, "queue3": 1})

    @mock.patch("nautobot.extras.utils.get_celery_queues")
    def test_get_worker_count(self, mock_get_celery_queues):
        mock_get_celery_queues.return_value = {"default": 12, "priority": 2, "bulk": 4, "nobody": 0}
        JobQueue.objects.get_or_create(name="default", defaults={"queue_type": JobQueueTypeChoices.TYPE_CELERY})
        priority_job_queue, _ = JobQueue.objects.get_or_create(
            name="priority", defaults={"queue_type": JobQueueTypeChoices.TYPE_CELERY}
        )
        bulk_job_queue, _ = JobQueue.objects.get_or_create(
            name="bulk", defaults={"queue_type": JobQueueTypeChoices.TYPE_CELERY}
        )
        empty_job_queue, _ = JobQueue.objects.get_or_create(
            name="nobody", defaults={"queue_type": JobQueueTypeChoices.TYPE_CELERY}
        )
        with self.subTest("Nonexistent queue"):
            self.assertEqual(get_worker_count(queue="invalid"), 0)
        with self.subTest("Default queue"):
            self.assertEqual(get_worker_count(), 12)
        with self.subTest("Priority queue"):
            self.assertEqual(get_worker_count(queue=priority_job_queue.name), 2)
        with self.subTest("Bulk queue"):
            self.assertEqual(get_worker_count(queue=bulk_job_queue.name), 4)
        with self.subTest("Empty queue"):
            self.assertEqual(get_worker_count(queue=empty_job_queue.name), 0)
        with self.subTest("Passing a job queue instance"):
            self.assertEqual(get_worker_count(queue=bulk_job_queue), 4)
        with self.subTest("Passing a job queue pk"):
            self.assertEqual(get_worker_count(queue=str(bulk_job_queue.pk)), 4)
        with self.subTest("Passing a random uuid"):
            self.assertEqual(get_worker_count(queue=str(uuid.uuid4())), 0)

    def test_populate_model_features_registry(self):
        original_custom_fields_registry = registry["model_features"]["custom_fields"].copy()

        self.assertIn(
            "circuit", registry["model_features"]["custom_fields"]["circuits"], "Registry should already be populated"
        )

        populate_model_features_registry()
        self.assertDictEqual(
            registry["model_features"]["custom_fields"],
            original_custom_fields_registry,
            "Registry should not be modified if refresh flag not set",
        )

        registry["model_features"]["custom_fields"].pop("circuits")
        self.assertNotEqual(
            registry["model_features"]["custom_fields"],
            original_custom_fields_registry,
            "Registry should be successfully modified",
        )

        # Make sure we return to the original state
        populate_model_features_registry(refresh=True)
        self.assertDictEqual(
            registry["model_features"]["custom_fields"],
            original_custom_fields_registry,
            "Registry should be restored to original state",
        )

    def test_import_feature_is_not_empty(self):
        self.assertTrue(FeatureQuery("import").includes(Device))

    def test_export_feature_is_not_empty(self):
        self.assertTrue(FeatureQuery("export").includes(Device))

    def test_export_and_import_features_exclude_third_party_models(self):
        """Neither feature includes any model of a third-party Django app, except as listed below.

        `auth.Group` supports both features, and `contenttypes.ContentType` supports export only. A third-party app
        is any installed app that is neither part of Nautobot nor a Nautobot App, which includes Django's own
        `contrib` apps.
        """
        supported_features = {Group: ("export", "import"), ContentType: ("export",)}
        checked_app_labels = set()
        for app_config in apps.get_app_configs():
            if app_config.name.startswith("nautobot.") or isinstance(app_config, NautobotAppConfig):
                continue
            checked_app_labels.add(app_config.label)
            for model in app_config.get_models():
                for feature in ("export", "import"):
                    with self.subTest(feature=feature, model=model._meta.label_lower):
                        self.assertEqual(
                            FeatureQuery(feature).includes(model), feature in supported_features.get(model, ())
                        )
        # Fail if the app filter above skipped every app, which would leave the loop nothing to check
        self.assertLessEqual(
            {"admin", "auth", "constance", "contenttypes", "django_celery_beat", "social_django"}, checked_app_labels
        )

    def test_export_and_import_features_opt_out_separately(self):
        """A model that sets `is_exportable_model` or `is_importable_model` to `False` is excluded from that feature
        only."""
        self.addCleanup(populate_model_features_registry, refresh=True)
        for attribute, excluded, included in (
            ("is_exportable_model", "export", "import"),
            ("is_importable_model", "import", "export"),
        ):
            with self.subTest(attribute=attribute):
                with mock.patch.object(Device, attribute, False):
                    populate_model_features_registry(refresh=True)
                self.assertFalse(FeatureQuery(excluded).includes(Device))
                self.assertTrue(FeatureQuery(included).includes(Device))

    def test_export_templates_models_support_export(self):
        """Check that every model that declares the `export_templates` feature also supports export.

        The `ExportObjectList` Job renders Export Templates, and it rejects any model that the `export` feature doesn't
        include.
        """
        export = FeatureQuery("export")
        for app_label, model_names in FeatureQuery("export_templates").as_dict():
            for model_name in model_names:
                with self.subTest(model=f"{app_label}.{model_name}"):
                    model_class = apps.get_model(app_label, model_name)
                    self.assertTrue(export.includes(model_class))

    def test_get_kubernetes_job_manifest_from_file(self):
        """Manifest from JOB_QUEUE_PATH/{queue_name}/manifest.json is returned."""
        with tempfile.TemporaryDirectory() as tmpdir:
            queue_name = "my-k8s-queue"
            queue_dir = os.path.join(tmpdir, queue_name)
            os.makedirs(queue_dir, exist_ok=True)
            manifest = {"metadata": {"name": "from-file"}, "spec": {}}
            with open(os.path.join(queue_dir, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(manifest, f)
            job_queue = JobQueue.objects.create(
                name=queue_name,
                queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
            )
            with override_settings(JOB_QUEUE_PATH=tmpdir):
                result = get_kubernetes_job_manifest(job_queue.name)
            self.assertEqual(result, manifest)

    def test_get_kubernetes_job_manifest_fallback_to_settings(self):
        """When no file exists, fallback to settings.KUBERNETES_JOB_MANIFEST (deep copy)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            job_queue = JobQueue.objects.create(
                name="fallback-queue",
                queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
            )
            default_manifest = {"metadata": {"name": "default"}}
            with override_settings(JOB_QUEUE_PATH=tmpdir, KUBERNETES_JOB_MANIFEST=default_manifest):
                result = get_kubernetes_job_manifest(job_queue.name)
            self.assertIsNotNone(result)
            self.assertEqual(result, default_manifest)
            # Mutating the result must not affect the original (returned value is a deep copy)
            result["metadata"]["name"] = "mutated"
            self.assertEqual(default_manifest["metadata"]["name"], "default")

    def test_get_kubernetes_job_manifest_returns_none_when_no_manifest(self):
        """When no file and no default manifest, return None."""
        with tempfile.TemporaryDirectory() as tmpdir:
            job_queue = JobQueue.objects.create(
                name="no-manifest-queue",
                queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
            )
            with override_settings(JOB_QUEUE_PATH=tmpdir, KUBERNETES_JOB_MANIFEST={}):
                result = get_kubernetes_job_manifest(job_queue.name)
            self.assertIsNone(result)

    def test_get_kubernetes_job_manifest_rejects_path_traversal_queue_names(self):
        """Queue names that would resolve outside JOB_QUEUE_PATH must not read files."""
        default_manifest = {"metadata": {"name": "default"}}
        with tempfile.TemporaryDirectory() as tmpdir:
            base = os.path.join(tmpdir, "base")
            os.makedirs(base, exist_ok=True)
            # Place a manifest in parent of base (would be read if ".." were allowed)
            escape_manifest_path = os.path.join(tmpdir, "manifest.json")
            escape_manifest = {"metadata": {"name": "escaped"}}
            with open(escape_manifest_path, "w", encoding="utf-8") as f:
                json.dump(escape_manifest, f)
            try:
                with override_settings(JOB_QUEUE_PATH=base, KUBERNETES_JOB_MANIFEST=default_manifest):
                    with self.subTest(queue_name=".."):
                        job_queue = JobQueue.objects.create(
                            name="..",
                            queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
                        )
                        result = get_kubernetes_job_manifest(job_queue.name)
                        self.assertEqual(result, default_manifest, "Must not read manifest from parent dir")

                    with self.subTest(queue_name="../../escape"):
                        job_queue = JobQueue.objects.create(
                            name="../../escape",
                            queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
                        )
                        result = get_kubernetes_job_manifest(job_queue.name)
                        self.assertEqual(result, default_manifest, "Must not read via path traversal")

                    with self.subTest(queue_name="../../../etc"):
                        job_queue = JobQueue.objects.create(
                            name="../../../etc",
                            queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
                        )
                        result = get_kubernetes_job_manifest(job_queue.name)
                        self.assertEqual(result, default_manifest, "Must not escape to arbitrary paths")
            finally:
                if os.path.exists(escape_manifest_path):
                    os.remove(escape_manifest_path)

    def test_get_kubernetes_job_manifest_slash_in_queue_name_stays_under_base(self):
        """Queue names with slashes (e.g. My/Job/Queue) are allowed when path stays under base."""
        with tempfile.TemporaryDirectory() as tmpdir:
            queue_name = "My/Job/Queue"
            queue_dir = os.path.join(tmpdir, "My", "Job", "Queue")
            os.makedirs(queue_dir, exist_ok=True)
            manifest = {"metadata": {"name": "from-nested-dir"}, "spec": {}}
            with open(os.path.join(queue_dir, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(manifest, f)
            job_queue = JobQueue.objects.create(
                name=queue_name,
                queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
            )
            with override_settings(JOB_QUEUE_PATH=tmpdir):
                result = get_kubernetes_job_manifest(job_queue.name)
            self.assertEqual(result, manifest)

    def test_get_kubernetes_job_manifest_path_traversal_returns_default_or_none(self):
        """Path traversal queue names with no default manifest return None (no file read)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with override_settings(JOB_QUEUE_PATH=tmpdir, KUBERNETES_JOB_MANIFEST=None):
                job_queue = JobQueue.objects.create(
                    name="../../outside",
                    queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
                )
                result = get_kubernetes_job_manifest(job_queue.name)
                self.assertIsNone(result)

    @override_settings(
        JOB_QUEUE_PATH="/nonexistent/job-queues",
        KUBERNETES_JOB_POD_NAME="test-pod",
        KUBERNETES_JOB_POD_NAMESPACE="test-namespace",
        KUBERNETES_JOB_MANIFEST={
            "metadata": {"name": "test-job"},
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {
                                "command": [],
                            }
                        ]
                    }
                }
            },
        },
        KUBERNETES_SSL_CA_CERT_PATH="/path/to/ca.crt",
        KUBERNETES_TOKEN_PATH="/path/to/token",  # ruff: ignore[hardcoded-password-func-arg]
        KUBERNETES_DEFAULT_SERVICE_ADDRESS="https://kubernetes.default.svc",
    )
    @mock.patch("nautobot.extras.utils.transaction.on_commit")
    @mock.patch("builtins.open", new_callable=mock.mock_open, read_data="test-token\n")
    @mock.patch("nautobot.extras.utils.kubernetes.client.BatchV1Api")
    @mock.patch("nautobot.extras.utils.kubernetes.client.ApiClient")
    @mock.patch("nautobot.extras.utils.kubernetes.client.Configuration")
    def test_run_kubernetes_job_and_return_job_result(
        self,
        mock_configuration,
        mock_api_client,
        mock_batch_api,
        mock_open,
        mock_on_commit,
    ):
        """Test run_kubernetes_job_and_return_job_result function."""
        # Setup test data
        job_queue = JobQueue.objects.create(
            name="k8s-queue",
            queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
        )
        job_result = JobResult.objects.create(
            name="Test Job",
            user=self.user,
            celery_kwargs={"queue": job_queue.name},
        )
        # Mock the log method to avoid database writes during test
        job_result.log = mock.Mock()
        job_kwargs = '{"key": "value"}'

        # Setup kubernetes client mocks
        mock_config_instance = mock.MagicMock()
        mock_config_instance.api_key_prefix = {}
        mock_config_instance.api_key = {}
        mock_configuration.return_value = mock_config_instance

        mock_api_client_instance = mock.Mock()
        mock_api_client.return_value.__enter__.return_value = mock_api_client_instance
        mock_api_client.return_value.__exit__.return_value = None

        mock_api_instance = mock.Mock()
        mock_batch_api.return_value = mock_api_instance

        # Capture the callback passed to transaction.on_commit
        commit_callback = None

        def capture_callback(callback):
            nonlocal commit_callback
            commit_callback = callback
            # Execute immediately for testing
            callback()

        mock_on_commit.side_effect = capture_callback

        # Execute the function
        result = run_kubernetes_job_and_return_job_result(job_result, job_kwargs)

        # Verify job_result was updated and saved
        job_result.refresh_from_db()
        self.assertEqual(job_result.task_kwargs, job_kwargs)
        self.assertEqual(result, job_result)

        # Verify transaction.on_commit was called
        mock_on_commit.assert_called_once()
        self.assertIsNotNone(commit_callback)

        # Verify kubernetes configuration was set up correctly
        mock_configuration.assert_called_once()
        self.assertEqual(mock_config_instance.host, "https://kubernetes.default.svc")
        self.assertEqual(mock_config_instance.ssl_ca_cert, "/path/to/ca.crt")
        self.assertEqual(mock_config_instance.api_key_prefix["BearerToken"], "Bearer")
        self.assertEqual(mock_config_instance.api_key["BearerToken"], "test-token")

        # Verify ApiClient was used as context manager
        mock_api_client.assert_called_once_with(mock_config_instance)

        # Verify BatchV1Api was created with the api_client_instance
        mock_batch_api.assert_called_once_with(mock_api_client_instance)

        # Verify the pod manifest was modified correctly
        mock_api_instance.create_namespaced_job.assert_called_once()
        create_call = mock_api_instance.create_namespaced_job.call_args
        body = create_call[1]["body"]
        self.assertEqual(create_call[1]["_headers"], {"Content-Type": "application/json"})
        self.assertEqual(body["metadata"]["name"], f"test-pod-{job_result.pk}")
        self.assertEqual(
            body["spec"]["template"]["spec"]["containers"][0]["command"],
            [
                "nautobot-server",
                "runjob_with_job_result",
                str(job_result.pk),
                f"--config={settings.SETTINGS_PATH}",
                "--data",
                NautobotKombuJSONEncoder(ensure_ascii=False).encode(job_kwargs),
            ],
        )
        self.assertEqual(create_call[1]["namespace"], "test-namespace")

        # Verify token file was opened
        mock_open.assert_called_once_with("/path/to/token", "r", encoding="utf-8")

        # Verify job_result.log was called (checking for log messages)
        self.assertEqual(job_result.log.call_count, 1)
        self.assertIn("Creating job pod", str(job_result.log.call_args_list[0]))
        self.assertIn("test-pod", str(job_result.log.call_args_list[0]))

    def test_run_kubernetes_job_and_return_job_result_raises_when_no_manifest(self):
        """run_kubernetes_job_and_return_job_result raises KubernetesJobManifestError when no manifest."""
        from django.core.exceptions import ValidationError

        with tempfile.TemporaryDirectory() as tmpdir:
            job_queue = JobQueue.objects.create(
                name="no-manifest-k8s",
                queue_type=JobQueueTypeChoices.TYPE_KUBERNETES,
            )
            job_result = JobResult.objects.create(
                name="Test Job",
                user=self.user,
                celery_kwargs={"queue": job_queue.name},
            )
            job_kwargs = "{}"
            with override_settings(JOB_QUEUE_PATH=tmpdir, KUBERNETES_JOB_MANIFEST={}):
                with self.assertRaises(KubernetesJobManifestError) as cm:
                    run_kubernetes_job_and_return_job_result(job_result, job_kwargs)
                self.assertIn("Unable to retrieve a kubernetes job manifest.", str(cm.exception))
                self.assertTrue(issubclass(KubernetesJobManifestError, ValidationError))

    def test_kubernetes_job_kwargs_encoder_handles_uuid(self):
        """Test that NautobotKombuJSONEncoder encodes UUID values correctly."""
        test_uuid = uuid.uuid4()
        encoded = NautobotKombuJSONEncoder().encode({"object_id": test_uuid})
        self.assertIn(str(test_uuid), encoded)


class SavedViewLookupTestCase(TestCase):
    """Tests for get_saved_view_or_none() and get_saved_view_filter_params()."""

    @classmethod
    def setUpTestData(cls):
        cls.filter_params = {"status": ["active"], "name": ["test-location"]}
        # Deliberately owned by someone other than the requesting user, and not shared.
        cls.other_user = get_user_model().objects.create_user(username="saved-view-lookup-other-user")
        cls.saved_view = SavedView.objects.create(
            owner=cls.other_user,
            name="Saved View Lookup Test View",
            view="dcim:location_list",
            is_shared=False,
            config={"filter_params": cls.filter_params, "pagination_count": 50},
        )
        # A Saved View pk always comes from a user-supplied query parameter, so it may be absent or malformed.
        cls.unresolvable_pks = [None, "", "not-a-uuid", uuid.uuid4(), str(uuid.uuid4())]

    def test_get_saved_view_or_none_returns_saved_view(self):
        for pk in (self.saved_view.pk, str(self.saved_view.pk)):
            with self.subTest(pk=pk):
                self.assertEqual(get_saved_view_or_none(pk), self.saved_view)

    def test_get_saved_view_or_none_ignores_owner_and_sharing(self):
        """A Saved View is resolved by UUID alone, making its link privately shareable."""
        self.assertNotEqual(self.saved_view.owner, self.user)
        self.assertFalse(self.saved_view.is_shared)
        self.assertFalse(self.user.has_perms(["extras.view_savedview"]))
        self.assertEqual(get_saved_view_or_none(self.saved_view.pk), self.saved_view)

    def test_get_saved_view_or_none_unresolvable_pk(self):
        for pk in self.unresolvable_pks:
            with self.subTest(pk=pk):
                self.assertIsNone(get_saved_view_or_none(pk))

    def test_get_saved_view_or_none_view_argument(self):
        self.assertEqual(
            get_saved_view_or_none(self.saved_view.pk, view=self.saved_view.view),
            self.saved_view,
        )
        self.assertIsNone(get_saved_view_or_none(self.saved_view.pk, view="dcim:device_list"))

    def test_get_saved_view_filter_params_returns_filter_params(self):
        self.assertEqual(get_saved_view_filter_params(self.saved_view.pk), self.filter_params)

    def test_get_saved_view_filter_params_without_filter_params(self):
        for index, config in enumerate([{}, {"pagination_count": 50}]):
            with self.subTest(config=config):
                saved_view = SavedView.objects.create(
                    owner=self.other_user,
                    name=f"Saved View Without Filter Params {index}",
                    view="dcim:device_list",
                    config=config,
                )
                self.assertEqual(get_saved_view_filter_params(saved_view.pk), {})

    def test_get_saved_view_filter_params_unresolvable_pk(self):
        for pk in self.unresolvable_pks:
            with self.subTest(pk=pk):
                self.assertEqual(get_saved_view_filter_params(pk), {})
