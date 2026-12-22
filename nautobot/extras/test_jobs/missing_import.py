from no_such_module import no_such_attribute  # ruff: ignore[unused-import]  # pylint: disable=import-error

from nautobot.core.celery import register_jobs
from nautobot.extras.jobs import Job


class MyJob(Job):
    pass


register_jobs(MyJob)
