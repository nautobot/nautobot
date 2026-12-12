import json
from uuid import uuid4

from celery.app.task import Context

from nautobot.core import celery
from nautobot.core.celery.backends import NautobotDatabaseBackend
from nautobot.core.testing import TestCase
from nautobot.dcim.models import Device


class CeleryTest(TestCase):
    def test__dumps(self):
        self.assertEqual('"I am UTF-8! 😀"', celery._dumps("I am UTF-8! 😀"))

    def test__dumps_and__loads_handle_model_instances_but_warn(self):
        device = Device.objects.first()
        self.assertIsNotNone(device)
        with self.assertWarns(DeprecationWarning):
            json_data = celery._dumps(device)

        self.assertEqual(
            json_data,
            json.dumps(
                {
                    "id": str(device.id),
                    "__nautobot_type__": "nautobot.dcim.models.devices.Device",
                    "display": device.display,
                },
                ensure_ascii=False,
            ),
        )

        with self.assertWarns(DeprecationWarning):
            device_obj = celery._loads(json_data)

        self.assertEqual(device_obj.id, device.id)

    def test__dumps_tags(self):
        device = Device.objects.filter(tags__isnull=False).first()
        self.assertIsNotNone(device)
        with self.assertWarns(DeprecationWarning):
            json_data = celery._dumps(device.tags)

        self.assertEqual(
            json_data, json.dumps([str(val) for val in device.tags.values_list("id", flat=True)], ensure_ascii=False)
        )

    def test__loads_unknown_type(self):
        with self.assertRaises(TypeError):
            celery._loads(
                json.dumps(
                    {
                        "id": str(uuid4()),
                        "__nautobot_type__": "nautobot.invalid.module.path",
                        "display": "ignored",
                    },
                    ensure_ascii=False,
                )
            )


class NautobotDatabaseBackendTest(TestCase):
    def setUp(self):
        super().setUp()
        self.backend = NautobotDatabaseBackend(app=celery.app)

    def _get_request(self, **kwargs):
        """Return a Celery request context like the one the worker has for a Job execution."""
        return Context(
            task="nautobot.extras.jobs.run_job",
            args=["local/test_module/TestJob"],
            kwargs={},
            delivery_info={"routing_key": "custom_queue"},
            properties={"nautobot_job_user_id": str(self.user.pk), "nautobot_job_profile": False},
            hostname="celery@worker",
            **kwargs,
        )

    def test_get_extended_properties_celery_kwargs(self):
        properties = self.backend._get_extended_properties(self._get_request(), None)
        self.assertEqual(
            properties["celery_kwargs"],
            {"queue": "custom_queue", "nautobot_job_user_id": str(self.user.pk), "nautobot_job_profile": False},
        )
        self.assertEqual(properties["task_name"], "local/test_module/TestJob")
        self.assertEqual(properties["user_id"], str(self.user.pk))

    def test_get_extended_properties_celery_kwargs_time_limits(self):
        """Celery-native time limits are carried in the message headers and must be kept in `celery_kwargs`."""
        # https://github.com/nautobot/nautobot/issues/9440
        expected_celery_kwargs = {
            "queue": "custom_queue",
            "nautobot_job_user_id": str(self.user.pk),
            "nautobot_job_profile": False,
        }
        # Celery sends `timelimit` as `[time_limit, soft_time_limit]`
        properties = self.backend._get_extended_properties(self._get_request(timelimit=[60.0, 30.0]), None)
        self.assertEqual(
            properties["celery_kwargs"],
            {**expected_celery_kwargs, "time_limit": 60.0, "soft_time_limit": 30.0},
        )

        properties = self.backend._get_extended_properties(self._get_request(timelimit=[None, 30.0]), None)
        self.assertEqual(properties["celery_kwargs"], {**expected_celery_kwargs, "soft_time_limit": 30.0})

        properties = self.backend._get_extended_properties(self._get_request(timelimit=(None, None)), None)
        self.assertEqual(properties["celery_kwargs"], expected_celery_kwargs)
