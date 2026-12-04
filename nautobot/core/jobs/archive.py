from datetime import timedelta
import math

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import Q
from django.db.models.signals import pre_delete
from django.utils import timezone

from nautobot.core.jobs.deletion_utils import (
    exclude_records_whose_dependents_the_user_cannot_delete,
    exclude_records_whose_relations_block_deletion,
)
from nautobot.core.utils.config import get_settings_or_config
from nautobot.extras.choices import JobResultStatusChoices
from nautobot.extras.jobs import BooleanVar, DryRunVar, IntegerVar, Job, MultiChoiceVar
from nautobot.extras.models import (
    ArchivedJobConsoleEntry,
    ArchivedJobLogEntry,
    ArchivedJobResult,
    ArchivedObjectChange,
    JobConsoleEntry,
    JobLogEntry,
    JobResult,
    ObjectChange,
)
from nautobot.extras.signals import _handle_deleted_object

name = "System Jobs"
JOB_NAME = "Archive Old Records"

FORCE_CASCADE_DELETE_HINT = (
    "To archive the records that were skipped, only because deleting them would also delete related records,"
    " re-run with Force Cascade Delete."
)

# Read from `_meta.label` rather than written out, so that they cannot drift from the model and so that
# one spelling serves every use: the choices a run is given, the keys of the counts `run()` returns, and
# the keys Django hands back from `QuerySet.delete()`. The CamelCase form is also what `LogsCleanup`'s
# `CleanupTypes` uses, so both system jobs name these models the same way.
OBJECT_CHANGE_LABEL = ObjectChange._meta.label
JOB_RESULT_LABEL = JobResult._meta.label
JOB_LOG_ENTRY_LABEL = JobLogEntry._meta.label
JOB_CONSOLE_ENTRY_LABEL = JobConsoleEntry._meta.label

# Archival order matters, used to determine what gets archived first to remove concerns about foreign key
# relationships when archiving
ARCHIVAL_ORDER = (
    OBJECT_CHANGE_LABEL,  # Independent
    # --------------------
    JOB_RESULT_LABEL,  # Parent to JobConsoleEntry, Parent to JobLogEntry
)

# The records that can be archived are displayed in alphabetical order
# But `ARCHIVAL_ORDER` is the actual order that archival occurs in
ARCHIVAL_DISPLAY_ORDER = tuple(sorted(ARCHIVAL_ORDER))


class _UnpermittedArchiveCopies(Exception):
    """Raised to roll back the copies written in a savepoint when the user may not add some of them."""

    def __init__(self, permitted_pks):
        super().__init__()
        self.permitted_pks = permitted_pks


def _iterate_records_by_timestamp(queryset, timestamp_field_name, batch_size):
    """
    A generator to navigate through a query set based on a specific timestamped field with an arbitrarily
    determined batch size.

    Assumes that caller provides a pre-filtered query set.

    Args:
        queryset (QuerySet): The records to slice.
        timestamp_field_name (str): Name of a field the records will be filtered, ordered and paged by.
        batch_size (int): Records per batch, and rows read per slice.

    Returns:
        (generator): Yields lists of up to `batch_size` records per batch.
    """
    # PK is necessary for when a slice is made where there are multiple elements that have the same timestamp.
    # This allows resuming iteration with the next slice at the correct point instead of needing to grab all
    # records at the same timestamp.
    ordered_queryset = queryset.order_by(timestamp_field_name, "pk")

    current_record_batch = list(ordered_queryset[:batch_size])

    while current_record_batch:
        last_record_in_batch = current_record_batch[-1]
        current_timestamp = getattr(last_record_in_batch, timestamp_field_name)

        yield current_record_batch

        # Get next batch
        newer_than_current_timestamp = Q(**{f"{timestamp_field_name}__gt": current_timestamp})
        same_timestamp_later_pk = Q(**{timestamp_field_name: current_timestamp}, pk__gt=last_record_in_batch.pk)
        records_after_current_batch = ordered_queryset.filter(newer_than_current_timestamp | same_timestamp_later_pk)
        next_batch_of_records = records_after_current_batch[:batch_size]
        current_record_batch = list(next_batch_of_records)


class ArchiveOldRecords(Job):
    """
    Move database records that are past specific age threshold into a warm table.

    This job helps migrate old database records to a separate table in order to help optimize performance of database queries.
    """

    selected_models_to_archive = MultiChoiceVar(
        choices=[(label, label) for label in ARCHIVAL_DISPLAY_ORDER],
        description="The models whose records are archived.",
        label="Models To Archive",
        required=True,
    )
    archive_age_threshold = IntegerVar(
        description="Records older than this many days are archived.",
        label="Archive Age Threshold",
        default=365,
        min_value=1,
        required=True,
    )
    archive_batch_size = IntegerVar(
        description=(
            "Number of records to move for each batch in the archival step. "
            "Lower it if the archival task runs out of memory."
        ),
        label="Archive Batch Size",
        default=1000,
        min_value=1,
        required=True,
    )
    force_cascade_delete = BooleanVar(
        description=(
            "Allows the archival of records that will result in automatic `cascading` deletion"
            " of related records that are not archivable. This may result in data loss! It is"
            " recommended to run the job initially without enabling this option, and then"
            " carefully review any records that the initial run skipped."
        ),
        label="Force Cascade Delete",
        default=False,
        required=False,
    )
    dryrun = DryRunVar(description="Report what would be archived without moving anything.")

    class Meta:
        name = JOB_NAME
        description = "This job will migrate the specified Model records to a separate table in order to enhance performance of the existing database."
        has_sensitive_variables = False
        dryrun_default = True
        soft_time_limit = 600
        time_limit = 660

    def run(  # pylint: disable=arguments-differ
        self,
        *,
        selected_models_to_archive=None,
        archive_age_threshold=None,
        archive_batch_size=None,
        force_cascade_delete=False,
        dryrun=True,
    ):
        """
        Archive the selected models' records that are older than the age threshold.

        Returns:
            (dict): Archived record count keyed by model label, for example
                `{"extras.ObjectChange": 12, "extras.JobResult": 3, "extras.JobLogEntry": 40,
                "extras.JobConsoleEntry": 7}`. Every archivable model is present, so a model that this run
                was not asked to archive reports 0 rather than being absent.
        """
        selected_models = set(selected_models_to_archive or ARCHIVAL_ORDER)

        # Every check below asks whether a label is in `selected_models`, so a name this job does not
        # recognise matches nothing, archives nothing, and reports success. Callers that bypass the form,
        # such as the REST API, can supply one, so it is named here instead.
        unrecognized_models = selected_models - set(ARCHIVAL_ORDER)
        if unrecognized_models:
            raise ValueError(
                f"{JOB_NAME} cannot archive {', '.join(sorted(unrecognized_models))}. "
                f"Choose from: {', '.join(ARCHIVAL_DISPLAY_ORDER)}."
            )

        # `restrict()` is used in object select during the run of this job, however it only narrows
        # each queryset to the records this user may delete. And, it does this silently. A user with
        # no delete permission gets an empty queryset and would be a successful run.
        # Permissions are checked up front in order to loudly fail for a clearer user experience
        if self.user is None:
            raise PermissionDenied(f"{JOB_NAME} deletes records and requires a user, but this run has none")
        if force_cascade_delete and not get_settings_or_config(
            "ARCHIVE_OLD_RECORDS_JOB_FORCE_CASCADE_DELETE_ENABLED", fallback=False
        ):
            self.logger.error(
                "Force Cascade Delete is disabled. Set the ARCHIVE_OLD_RECORDS_JOB_FORCE_CASCADE_DELETE_ENABLED "
                "setting to True to allow it."
            )
            raise RuntimeError(
                "Force Cascade Delete is disabled by the ARCHIVE_OLD_RECORDS_JOB_FORCE_CASCADE_DELETE_ENABLED setting"
            )
        # ----------------------------------------
        # ObjectChange
        if OBJECT_CHANGE_LABEL in selected_models and not self.user.has_perm("extras.delete_objectchange"):
            self.logger.error('User "%s" does not have permission to delete ObjectChange records', self.user)
            raise PermissionDenied("User does not have delete permissions for ObjectChange records")
        if OBJECT_CHANGE_LABEL in selected_models and not self.user.has_perm("extras.add_archivedobjectchange"):
            self.logger.error('User "%s" does not have permission to add ArchivedObjectChange records', self.user)
            raise PermissionDenied("User does not have add permissions for ArchivedObjectChange records")
        # ----------------------------------------
        # JobResult/JobConsoleEntry/JobLogEntry
        if JOB_RESULT_LABEL in selected_models and not self.user.has_perm("extras.delete_jobresult"):
            self.logger.error('User "%s" does not have permission to delete JobResult records', self.user)
            raise PermissionDenied("User does not have delete permissions for JobResult records")
        if JOB_RESULT_LABEL in selected_models and not self.user.has_perm("extras.add_archivedjobresult"):
            self.logger.error('User "%s" does not have permission to add ArchivedJobResult records', self.user)
            raise PermissionDenied("User does not have add permissions for ArchivedJobResult records")
        # Cannot select JobConsoleEntry or JobLogEntry in the UI. These are derived from the selection
        # of JobResult
        if JOB_RESULT_LABEL in selected_models and not self.user.has_perm("extras.delete_jobconsoleentry"):
            self.logger.error('User "%s" does not have permission to delete JobConsoleEntry records', self.user)
            raise PermissionDenied("User does not have delete permissions for JobConsoleEntry records")
        if JOB_RESULT_LABEL in selected_models and not self.user.has_perm("extras.add_archivedjobconsoleentry"):
            self.logger.error('User "%s" does not have permission to add ArchivedJobConsoleEntry records', self.user)
            raise PermissionDenied("User does not have add permissions for ArchivedJobConsoleEntry records")
        # -----
        if JOB_RESULT_LABEL in selected_models and not self.user.has_perm("extras.delete_joblogentry"):
            self.logger.error('User "%s" does not have permission to delete JobLogEntry records', self.user)
            raise PermissionDenied("User does not have delete permissions for JobLogEntry records")
        if JOB_RESULT_LABEL in selected_models and not self.user.has_perm("extras.add_archivedjoblogentry"):
            self.logger.error('User "%s" does not have permission to add ArchivedJobLogEntry records', self.user)
            raise PermissionDenied("User does not have add permissions for ArchivedJobLogEntry records")

        archived_record_counts = {
            OBJECT_CHANGE_LABEL: 0,
            JOB_RESULT_LABEL: 0,
            JOB_LOG_ENTRY_LABEL: 0,
            JOB_CONSOLE_ENTRY_LABEL: 0,
        }

        # Calculated once so that every model is archived against the same instant
        archive_model_threshold_timestamp = timezone.now() - timedelta(days=archive_age_threshold)

        # Nautobot has a global `_handle_deleted_object` registered to the pre_delete signal
        # We disable it here because deletions that occur with an archival job do not need it
        # resulting in better performance
        self.logger.debug("Temporarily disconnecting the `_handle_deleted_object` signal for performance")
        pre_delete.disconnect(_handle_deleted_object)
        try:
            if OBJECT_CHANGE_LABEL in selected_models:
                archived_object_change_counts = self._archive_object_changes(
                    archive_model_threshold_timestamp, archive_batch_size, dryrun, force_cascade_delete
                )
                archived_record_counts.update(archived_object_change_counts)
            if JOB_RESULT_LABEL in selected_models:
                archived_job_result_counts = self._archive_job_results(
                    archive_model_threshold_timestamp, archive_batch_size, dryrun, force_cascade_delete
                )
                archived_record_counts.update(archived_job_result_counts)
        finally:
            self.logger.debug("Re-connecting the _handle_deleted_object signal")
            pre_delete.connect(_handle_deleted_object)

        return archived_record_counts

    # --------------------------------------------------------------------------
    # Object Change
    # --------------------------------------------------------------------------
    def _archive_object_changes(self, threshold_timestamp, batch_size, dryrun, force_cascade_delete=False):
        """
        Archive `ObjectChange` records older than `threshold_timestamp`, one batch at a time.

        No other archivable model has a foreign key to `ObjectChange`, so it can be archived on its own, in any
        order relative to the other models.

        Args:
            threshold_timestamp (datetime): Records older than this are archived.
            batch_size (int): Records to move per batch.
            dryrun (bool): Report what would move without moving anything.
            force_cascade_delete (bool): Archive records even when deleting them cascades into related objects.

        Returns:
            (dict): Archived record count keyed by model label, or on a dry run the count a real run
                would archive. Always carries the `extras.ObjectChange` key.
        """
        archival_candidate_object_changes = ObjectChange.objects.restrict(self.user, "delete").filter(
            time__lt=threshold_timestamp
        )
        object_changes_to_archive = exclude_records_whose_relations_block_deletion(
            archival_candidate_object_changes,
            ObjectChange,
            (),
            force_cascade_delete,
            self.logger,
        )
        object_changes_to_archive = exclude_records_whose_dependents_the_user_cannot_delete(
            object_changes_to_archive, ObjectChange, (), force_cascade_delete, self.user, self.logger
        )

        omitted_object_change_count = archival_candidate_object_changes.count() - object_changes_to_archive.count()
        if omitted_object_change_count:
            self.logger.warning(
                "Omitting %d ObjectChange records because related records prevent their deletion,"
                " or would be deleted with them, or may not be deleted by this user.",
                omitted_object_change_count,
            )
            if not force_cascade_delete:
                self.logger.info(FORCE_CASCADE_DELETE_HINT)

        if dryrun:
            object_change_count = object_changes_to_archive.count()
            total_batch_count = math.ceil(object_change_count / batch_size)
            self.logger.warning(
                "%s Dry Run: %d ObjectChange records in batches of %d for a total of %d operations would be archived.",
                JOB_NAME,
                object_change_count,
                batch_size,
                total_batch_count,
            )
            return {OBJECT_CHANGE_LABEL: object_change_count}

        total_archived_object_change_count = 0
        current_batch = 0

        for object_change_batch in _iterate_records_by_timestamp(object_changes_to_archive, "time", batch_size):
            try:
                current_archived_object_change_count = self._process_archive_object_change_batch(object_change_batch)
            except Exception as exception:
                self.fail(
                    "Stopping at batch %d: %s. Archived %d ObjectChange records before stopping.",
                    current_batch,
                    exception,
                    total_archived_object_change_count,
                )
                return {OBJECT_CHANGE_LABEL: total_archived_object_change_count}

            total_archived_object_change_count += current_archived_object_change_count
            self.logger.info(
                "Batch %d: archived %d ObjectChange records",
                current_batch,
                current_archived_object_change_count,
            )

            current_batch += 1

        if not total_archived_object_change_count:
            self.logger.info("No ObjectChange records older than %s", threshold_timestamp)
            return {OBJECT_CHANGE_LABEL: 0}

        self.logger.success(
            "Archived %d ObjectChange records across %d batches.",
            total_archived_object_change_count,
            current_batch,
        )

        return {OBJECT_CHANGE_LABEL: total_archived_object_change_count}

    def _process_archive_object_change_batch(self, object_change_batch):
        """
        Copy one batch into the archive and delete the live rows it covers, both in one transaction.

        Args:
            object_change_batch (list of ObjectChange): Live `ObjectChange` records to archive.

        Returns:
            (int): Records archived and removed from the live table.
        """
        new_archived_object_changes = [
            ArchivedObjectChange.from_object_change(object_change) for object_change in object_change_batch
        ]

        with transaction.atomic():
            archived_object_change_pks = self._copy_into_archive(ArchivedObjectChange, new_archived_object_changes)
            _, deleted_counts_by_model = (
                ObjectChange.objects.restrict(self.user, "delete").filter(pk__in=archived_object_change_pks).delete()
            )

        archived_object_change_count = len(archived_object_change_pks)
        # Django's QuerySet.delete() returns a 2-tuple
        # (total_rows_deleted, {model_label: rows_deleted_for_that_model})
        # Instead of checking rows deleted we confirm the model count deleted
        object_change_deleted_count = deleted_counts_by_model.get(OBJECT_CHANGE_LABEL, 0)

        self.logger.debug(
            "Archived %d and deleted %d live ObjectChange rows",
            archived_object_change_count,
            object_change_deleted_count,
        )
        if archived_object_change_count != object_change_deleted_count:
            self.logger.error(
                "%d ObjectChange models were archived, but only %d were deleted.",
                archived_object_change_count,
                object_change_deleted_count,
            )

        return archived_object_change_count

    def _copy_into_archive(self, archived_model, archived_records):
        """
        Write the archived copies that the user is permitted to add, and return their primary keys.

        An object permission can constrain `add` to records with particular field values, and such a constraint can
        only be checked against a written record. The copies are therefore written in a savepoint and checked with
        `restrict()`; if any is not permitted, the savepoint is rolled back and only the permitted copies are
        written. The caller must delete only the live records whose copies were written.

        A copy overwrites any earlier copy with the same primary key, rather than duplicating it. The live and
        archived records are not modified after they are written, so an earlier copy can differ only if it was left
        incomplete by an interrupted run.

        Args:
            archived_model (Model): The archive model to write to.
            archived_records (list): Unsaved `archived_model` instances, each with the primary key of its live record.

        Returns:
            (set): Primary keys of the copies written.
        """
        record_pks = {archived_record.pk for archived_record in archived_records}
        bulk_create_kwargs = {
            "update_conflicts": True,
            "update_fields": [field.name for field in archived_model._meta.fields if field.name != "id"],
            # PostgreSQL requires the conflict column to be named. MySQL's ON DUPLICATE KEY UPDATE cannot name one, so
            # unique_fields must be empty there.
            "unique_fields": ["id"] if connection.features.supports_update_conflicts_with_target else [],
        }

        permitted_records = archived_model.objects.restrict(self.user, "add")
        # Performance optimization for the likely common case, where the user has an unrestricted
        # (no constraints) `add` permission for this model. We can detect this case by checking
        # whether the queryset returned by `restrict_queryset()` has a `where` filter - if not,
        # the permission is unrestricted, so we don't need to do the potentially expensive checking
        # of individual created records below, and can simply bulk_create the records and return.
        if not permitted_records.query.where:
            archived_model.objects.bulk_create(archived_records, **bulk_create_kwargs)
            return record_pks

        try:
            with transaction.atomic():
                archived_model.objects.bulk_create(archived_records, **bulk_create_kwargs)
                permitted_pks = set(permitted_records.filter(pk__in=record_pks).values_list("pk", flat=True))
                if permitted_pks != record_pks:
                    raise _UnpermittedArchiveCopies(permitted_pks)
        except _UnpermittedArchiveCopies as unpermitted:
            permitted_pks = unpermitted.permitted_pks
            self.logger.info(
                "Not archiving %d records, because user %s is not permitted to add them to %s.",
                len(record_pks) - len(permitted_pks),
                self.user,
                archived_model._meta.label,
            )
            archived_model.objects.bulk_create(
                [archived_record for archived_record in archived_records if archived_record.pk in permitted_pks],
                **bulk_create_kwargs,
            )

        return permitted_pks

    # --------------------------------------------------------------------------
    # Job Results
    # --------------------------------------------------------------------------
    def _archive_job_results(self, threshold_timestamp, batch_size, dryrun, force_cascade_delete=False):
        """
        Archive `JobResult` records older than `threshold_timestamp`, together with their log and console
        entries, one batch at a time.

        `ArchivedJobResult` is a dependency (ForeignKey) of `ArchivedJobLogEntry` and `ArchivedJobConsoleEntry`.
        This means that `ArchivedJobResult` must be archived first in order for the `ArchivedJobLogEntry`
        and `ArchivedJobConsoleEntry` references to be valid.

        `JobResult` status is a wrapper around Celery states. Celery indicates lifecycle complete states as `READY_STATES`.
        `READY_STATES` is comprised of `SUCCESS`, `FAILURE`, and `REVOKED`.
        Only lifecycle complete `JobResult`s will be archived.
        Subsequently `JobResult` time for determining archival is selected by `date_done`

        Args:
            threshold_timestamp (datetime): Job results that finished before this are archived.
            batch_size (int): Job results to move per batch, and the chunk size used for their children.
            dryrun (bool): Report what would move without moving anything.
            force_cascade_delete (bool): Archive records even when deleting them cascades into related objects.

        Returns:
            (dict): Archived record counts keyed by model label, or on a dry run the counts a real run
                would archive. Always carries the `extras.JobResult`, `extras.JobLogEntry` and
                `extras.JobConsoleEntry` keys.
        """
        # Only job results that are done can be archived
        archival_candidate_job_results = (
            JobResult.objects.restrict(self.user, "delete")
            .filter(
                date_done__lt=threshold_timestamp,
                status__in=JobResultStatusChoices.READY_STATES,
            )
            .select_related("user")
        )
        job_results_to_archive = exclude_records_whose_relations_block_deletion(
            archival_candidate_job_results,
            JobResult,
            (JobLogEntry, JobConsoleEntry),
            force_cascade_delete,
            self.logger,
        )
        job_results_to_archive = exclude_records_whose_dependents_the_user_cannot_delete(
            job_results_to_archive,
            JobResult,
            (JobLogEntry, JobConsoleEntry),
            force_cascade_delete,
            self.user,
            self.logger,
        )

        omitted_job_result_count = archival_candidate_job_results.count() - job_results_to_archive.count()
        if omitted_job_result_count:
            self.logger.warning(
                "Omitting %d JobResult records because related records prevent their deletion,"
                " would be deleted with them, or may not be deleted by this user.",
                omitted_job_result_count,
            )
            if not force_cascade_delete:
                self.logger.info(FORCE_CASCADE_DELETE_HINT)

        if dryrun:
            job_result_count = job_results_to_archive.count()
            # The children are counted too, so that a dry run names the same models a real run moves
            # instead of reporting zero for records it would in fact archive.
            # Restricted like the real path below, so the dry run does not promise to archive entries that
            # a real run would not be allowed to see.
            job_log_entry_count = (
                JobLogEntry.objects.restrict(self.user, "delete").filter(job_result__in=job_results_to_archive).count()
            )
            job_console_entry_count = (
                JobConsoleEntry.objects.restrict(self.user, "delete")
                .filter(job_result__in=job_results_to_archive)
                .count()
            )
            total_batch_count = math.ceil(job_result_count / batch_size)
            self.logger.warning(
                "%s Dry Run: %d JobResult records in batches of %d for a total of %d operations would be archived, "
                "along with %d JobLogEntry and %d JobConsoleEntry records.",
                JOB_NAME,
                job_result_count,
                batch_size,
                total_batch_count,
                job_log_entry_count,
                job_console_entry_count,
            )
            return {
                JOB_RESULT_LABEL: job_result_count,
                JOB_LOG_ENTRY_LABEL: job_log_entry_count,
                JOB_CONSOLE_ENTRY_LABEL: job_console_entry_count,
            }

        archived_job_result_counts = {
            JOB_RESULT_LABEL: 0,
            JOB_LOG_ENTRY_LABEL: 0,
            JOB_CONSOLE_ENTRY_LABEL: 0,
        }
        current_batch = 0

        for job_result_batch in _iterate_records_by_timestamp(job_results_to_archive, "date_done", batch_size):
            try:
                current_batch_counts = self._process_archive_job_result_batch(job_result_batch, batch_size)
            except Exception as exception:
                self.fail(
                    "Stopping at batch %d: %s. Archived %d JobResult records before stopping.",
                    current_batch,
                    exception,
                    archived_job_result_counts[JOB_RESULT_LABEL],
                )
                return archived_job_result_counts

            archived_job_result_counts[JOB_RESULT_LABEL] += current_batch_counts[JOB_RESULT_LABEL]
            archived_job_result_counts[JOB_LOG_ENTRY_LABEL] += current_batch_counts[JOB_LOG_ENTRY_LABEL]
            archived_job_result_counts[JOB_CONSOLE_ENTRY_LABEL] += current_batch_counts[JOB_CONSOLE_ENTRY_LABEL]

            self.logger.info(
                "Batch %d: archived %d JobResult records",
                current_batch,
                current_batch_counts[JOB_RESULT_LABEL],
            )

            current_batch += 1

        if not archived_job_result_counts[JOB_RESULT_LABEL]:
            self.logger.info("No JobResult records older than %s", threshold_timestamp)
            return archived_job_result_counts

        self.logger.success(
            "Archived %d JobResult records across %d batches.",
            archived_job_result_counts[JOB_RESULT_LABEL],
            current_batch,
        )

        return archived_job_result_counts

    def _process_archive_job_result_batch(self, job_result_batch, batch_size):
        """
        Copy one batch of job results and their children into the archive, then delete the live parents.

        The order is forced by the schema. An archived child's foreign key needs its archived parent to
        exist already, so the parents are copied first. The children are then moved a chunk at a time,
        and the live parents are deleted last, once their children are already gone.

        No step spans the whole batch. The parent copy, each chunk of children, and the parent delete
        each commit on their own, which is what makes an interrupted run resumable: whatever was archived
        has already left the live table, so the next run starts from the first chunk that did not make it
        rather than working through the job result again. Re-copying a parent costs nothing, because the
        archived copy keeps the primary key it had live and is overwritten rather than duplicated.

        The children are chunked because one job result can carry tens of thousands of entries, so the
        parent batch size says nothing about how much work a batch is. Committing per chunk bounds the
        transaction as well as the memory.

        Deleting a job result deletes any entry left behind, so an entry that is not archived would be lost rather
        than kept. `_archive_job_results` has already left out the job results whose entries cannot be deleted
        safely. A job result is still not deleted while any of its entries remains live, for example because the
        user is not permitted to add its archived copy. Its own archived copy is kept, and a later run continues
        from the entries that remain.

        Args:
            job_result_batch (list of JobResult): Live `JobResult` records to archive.
            batch_size (int): Chunk size for copying the children, which are unbounded per parent.

        Returns:
            (dict): Archived record counts for this batch, keyed by model label.
        """
        archived_job_results = [ArchivedJobResult.from_job_result(job_result) for job_result in job_result_batch]

        # Copy the parents first so that the archived children's foreign keys resolve. Each step commits on its own.
        archived_job_result_pks = self._copy_into_archive(ArchivedJobResult, archived_job_results)

        archived_job_log_entry_count = self._archive_job_log_entry(archived_job_result_pks, batch_size)
        archived_job_console_entry_count = self._archive_job_console_entry(archived_job_result_pks, batch_size)

        job_results_to_delete = (
            JobResult.objects.restrict(self.user, "delete")
            .filter(pk__in=archived_job_result_pks)
            .exclude(job_log_entries__isnull=False)
            .exclude(job_console_entries__isnull=False)
        )
        job_results_to_delete_count = job_results_to_delete.count()
        if job_results_to_delete_count < len(archived_job_result_pks):
            self.logger.warning(
                "Not deleting %d JobResult records whose log or console entries were not all archived."
                " Their archived copies are kept, and a later run will continue with the remaining entries.",
                len(archived_job_result_pks) - job_results_to_delete_count,
            )

        _, deleted_counts_by_model = job_results_to_delete.delete()
        # Django's QuerySet.delete() returns a 2-tuple
        # (total_rows_deleted, {model_label: rows_deleted_for_that_model})
        # Instead of checking rows deleted we confirm the model count deleted
        job_result_deleted_count = deleted_counts_by_model.get(JOB_RESULT_LABEL, 0)

        self.logger.debug(
            "Archived %d job results with %d log entries and %d console entries, and deleted %d live rows",
            job_results_to_delete_count,
            archived_job_log_entry_count,
            archived_job_console_entry_count,
            job_result_deleted_count,
        )
        if job_results_to_delete_count != job_result_deleted_count:
            self.logger.error(
                "%d JobResult models were archived, but only %d were deleted.",
                job_results_to_delete_count,
                job_result_deleted_count,
            )

        archived_job_result_count = {
            JOB_RESULT_LABEL: job_result_deleted_count,
            JOB_LOG_ENTRY_LABEL: archived_job_log_entry_count,
            JOB_CONSOLE_ENTRY_LABEL: archived_job_console_entry_count,
        }

        return archived_job_result_count

    # --------------------------------------------------------------------------
    # Job Log Entry
    # --------------------------------------------------------------------------
    def _archive_job_log_entry(self, job_result_pks, batch_size):
        """
        Move the job results' `JobLogEntry` records into the archive, a bounded chunk at a time.

        Chunked separately from the parent batch because the log entries are unbounded: a single job
        result can carry tens of thousands of them, so a batch of parents says nothing about how many
        log entries come with it.

        Each chunk is copied and deleted in one transaction, which commits before the next chunk is read.
        If a run stops part way through, the chunks that it finished are already in the archive and no
        longer in the live table, so the next run reads only the log entries that are still live instead
        of processing entries that it has already moved.

        Args:
            job_result_pks (list of uuid.UUID): Primary keys of the job results whose log entries are archived.
            batch_size (int): Number of log entries to load into memory, copy into the archive, and delete per chunk.

        Returns:
            (int): Job log entries archived and removed from the live table.
        """
        job_log_entries = JobLogEntry.objects.restrict(self.user, "delete").filter(job_result_id__in=job_result_pks)

        archived_job_log_entry_count = 0

        for job_log_entry_chunk in _iterate_records_by_timestamp(job_log_entries, "created", batch_size):
            with transaction.atomic():
                archived_job_log_entry_pks = self._copy_into_archive(
                    ArchivedJobLogEntry,
                    [ArchivedJobLogEntry.from_job_log_entry(job_log_entry) for job_log_entry in job_log_entry_chunk],
                )
                JobLogEntry.objects.restrict(self.user, "delete").filter(pk__in=archived_job_log_entry_pks).delete()

            archived_job_log_entry_count += len(archived_job_log_entry_pks)

        return archived_job_log_entry_count

    # --------------------------------------------------------------------------
    # Job Console Entry
    # --------------------------------------------------------------------------
    def _archive_job_console_entry(self, job_result_pks, batch_size):
        """
        Move the job results' `JobConsoleEntry` records into the archive, a bounded chunk at a time.

        Chunked separately from the parent batch because the console entries are unbounded: a single job
        result can carry tens of thousands of them, so a batch of parents says nothing about how many
        console entries come with it.

        Each chunk is copied and deleted in one transaction, which commits before the next chunk is read.
        If a run stops part way through, the chunks that it finished are already in the archive and no
        longer in the live table, so the next run reads only the console entries that are still live
        instead of processing entries that it has already moved.

        Args:
            job_result_pks (list of uuid.UUID): Primary keys of the job results whose console entries are archived.
            batch_size (int): Records to hold in memory, insert and delete at a time.

        Returns:
            (int): Job console entries archived and removed from the live table.
        """
        job_console_entries = JobConsoleEntry.objects.restrict(self.user, "delete").filter(
            job_result_id__in=job_result_pks
        )

        archived_job_console_entry_count = 0

        for job_console_entry_chunk in _iterate_records_by_timestamp(job_console_entries, "timestamp", batch_size):
            with transaction.atomic():
                archived_job_console_entry_pks = self._copy_into_archive(
                    ArchivedJobConsoleEntry,
                    [
                        ArchivedJobConsoleEntry.from_job_console_entry(job_console_entry)
                        for job_console_entry in job_console_entry_chunk
                    ],
                )
                JobConsoleEntry.objects.restrict(self.user, "delete").filter(
                    pk__in=archived_job_console_entry_pks
                ).delete()

            archived_job_console_entry_count += len(archived_job_console_entry_pks)

        return archived_job_console_entry_count
