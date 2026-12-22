from nautobot.core.celery import register_jobs
from nautobot.extras.jobs import Job, no_such_attribute  # ruff: ignore[unused-import]  # pylint: disable=no-name-in-module


class MyJob(Job):
    pass


register_jobs(MyJob)
