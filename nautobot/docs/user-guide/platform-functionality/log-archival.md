# Change Log and Job Result Archiving

+++ 3.3.0

Nautobot writes a [change record](change-logging.md) every time an object is created, updated or deleted, and a [Job result](jobs/models.md#job-results) every time a Job runs. The tables that store those records become the largest tables in most installations. Archiving copies old records into a separate set of archive tables and deletes the originals. The archived records stay readable, through their own views, REST API endpoints and permissions, while the tables Nautobot reads on every page stay small.

The "Archive Old Records" system Job does the archiving. Nautobot archives records each time that Job runs, so schedule the Job to keep archiving on an ongoing basis.

## When to Use Archiving

Archiving keeps the history inside Nautobot. An archived record stays visible in the Nautobot UI, readable through the REST API, and covered by Nautobot's permissions. Use archiving when people need to read that history in Nautobot itself, for an audit or for support work.

If the history only has to be kept somewhere, and nobody reads it in Nautobot, your existing infrastructure may be better suited. A log aggregation system, an object store such as S3, or a data warehouse may fit your organization's retention policies, lifecycle rules and search better. Archiving in Nautobot does not replace any of them.

## Which Records Are Archived

| Live model | Archive model | Selected by |
| --- | --- | --- |
| `ObjectChange` | `ArchivedObjectChange` | `time` older than the age threshold |
| `JobResult` | `ArchivedJobResult` | `date_done` older than the age threshold, and a status of Completed, Failed or Canceled |
| `JobLogEntry` | `ArchivedJobLogEntry` | archived with its Job result |
| `JobConsoleEntry` | `ArchivedJobConsoleEntry` | archived with its Job result |

The age threshold applies to the Job result, and never to its individual log and console entries. When the Job archives a Job result, it archives every log entry and console entry of that Job result at the same time, whatever each entry's own timestamp. An archived Job result therefore shows the same log as it showed before the Job archived it.

A Job result that has not finished is never archived, whatever its age. The Job archives only the Completed, Failed and Canceled statuses, because the worker running a Job in any other status may still write to its Job result.

## Running the Archive Old Records Job

Navigate to **Jobs > Jobs** and run **Archive Old Records**. Nautobot enables the Job when it first creates the Job record, so you do not have to enable it before the first run.

The Job has four options:

* **Models To Archive** selects `extras.ObjectChange`, `extras.JobResult`, or both. Selecting `extras.JobResult` also archives each Job result's log and console entries. This option is required and has no default.
* **Archive Age Threshold** is a number of days. The Job archives records older than that number of days. The default is 365.
* **Archive Batch Size** is the number of records the Job moves per batch. The default is 1000. Lower the batch size if a run runs out of memory.
* **Force Cascade Delete** archives records that the Job would otherwise skip. See [Force Cascade Delete](#force-cascade-delete) below. The default is off, and the `ARCHIVE_OLD_RECORDS_JOB_FORCE_CASCADE_DELETE_ENABLED` setting must be `True` before the option does anything.

**Dry run** is on by default. A dry run reports how many records the Job would archive for each selected model, and in how many batches, without moving anything. Do a dry run first on a production database, because the first real run is the largest one you will ever do.

If you have years of history, work down to your target threshold over several one-off runs instead of archiving all of it in the first run. Start high, run the Job, lower the threshold, and repeat until you reach the threshold you want to schedule.

Raise the Job's time limits on the Job record if a large run does not finish within them. See [Overriding Job metadata](jobs/managing-jobs.md#overriding-job-metadata).

Schedule the Job like any other. See [Job Scheduling and Approvals](jobs/job-scheduling-and-approvals.md).

## Archiving and the Logs Cleanup Job

Once you are archiving, you can usually stop running `Logs Cleanup`. If you keep running it, give it a longer age cutoff than `Archive Old Records`, or it deletes records before they are archived.

!!! warning "The defaults delete before they archive"
    `Logs Cleanup` defaults to 90 days, from [`CHANGELOG_RETENTION`](../administration/configuration/settings.md#changelog_retention). `Archive Old Records` defaults to 365 days. Left at those defaults, `Logs Cleanup` deletes every record at 90 days and nothing is ever archived.

## Viewing Archived Records

Archived records have their own list and detail views:

* **Extensibility > Logging > Archived Change Log**, at `/extras/archived-object-changes/`. The detail view shows a Difference panel with Previous and Next navigation, the same as a live change record.
* **Jobs > Jobs > Archived Job Results**, at `/extras/archived-job-results/`. The detail view shows the result summary, the log entries, and a Console Log tab when the Job result has console output.

!!! note "An object's Change Log tab does not show archived records"
    The Change Log tab lists live change records only, and shows no notice that archived records exist. To read an object's archived history, open **Extensibility > Logging > Archived Change Log** and filter by object type.

### REST API

| Endpoint | Model |
| --- | --- |
| `/api/extras/archived-object-changes/` | `ArchivedObjectChange` |
| `/api/extras/archived-job-results/` | `ArchivedJobResult` |
| `/api/extras/archived-job-logs/` | `ArchivedJobLogEntry` |

All three endpoints are read only and accept the same filters as their live counterparts, other than fields that are different, as described [below](#references-to-other-objects).

`ArchivedJobConsoleEntry` has no REST API endpoint. To read an archived Job result's console output, use the Export Console Logs button on its detail view, or query the `extras_archivedjobconsoleentry` table directly.

## References to Other Objects

An archived record has no foreign keys to the live models. On the archive models, a reference to another object is a plain id column, sometimes with a name column next to it. The database can therefore read an archive table without joining it to any other table, which is also what makes [keeping the archive in a separate database](#keeping-the-archive-in-a-separate-database) possible.

The archived copy keeps the live record's primary key, and every field below that the table does not name keeps its own name and type.

`ObjectChange` to `ArchivedObjectChange`:

| Live field | Archived field | What changed |
| --- | --- | --- |
| `user` (foreign key to `User`) | `user_id` (`UUIDField`) | The foreign key becomes a plain id column. `user_name` is present on both models and is what you filter on. |
| `changed_object_type` (foreign key to `ContentType`) | `changed_object_type_id` (`IntegerField`) | The foreign key becomes a plain id column. |
| `changed_object` (generic foreign key) | removed | `changed_object_id` is still present and keeps its value. |
| `related_object_type` (foreign key to `ContentType`) | `related_object_type_id` (`IntegerField`) | The foreign key becomes a plain id column. |
| `related_object` (generic foreign key) | removed | `related_object_id` is still present and keeps its value. |

`JobResult` to `ArchivedJobResult`:

| Live field | Archived field | What changed |
| --- | --- | --- |
| `job_model` (foreign key to `Job`) | `job_model_id` (`UUIDField`) | The foreign key becomes a plain id column. |
| `user` (foreign key to `User`) | `user_id` (`UUIDField`) | The foreign key becomes a plain id column. |
| none | `user_name` (`CharField`) | Added on the archive model. The Job copies the user's username into it, so the name survives the user being renamed or deleted. |
| `scheduled_job` (foreign key to `ScheduledJob`) | `scheduled_job_id` (`UUIDField`) | The foreign key becomes a plain id column. |
| `canceled_by` (foreign key to `User`) | `canceled_by_id` (`UUIDField`) | The foreign key becomes a plain id column. `canceled_by_user_name` is present on both models. |

`ArchivedJobLogEntry` and `ArchivedJobConsoleEntry` differ from `JobLogEntry` and `JobConsoleEntry` in one field. `job_result` is still a foreign key, and it references `ArchivedJobResult` instead of `JobResult`. The Job archives a Job result before its log and console entries, so that each entry's `job_result` has a row to reference.

Reading `user`, `changed_object` or `related_object` on an archived record returns `None`. Those names are Python properties on the archive models, so code written against the live model does not raise an `AttributeError`, and they are not database columns, so you cannot filter or order by them.

What that means in practice:

* An archived record shows the user name that Nautobot copied into it when the Job archived it. If someone renames or deletes that user afterwards, the archived record still shows the old name.
* An archived Job result has `job_model_id`, `scheduled_job_id` and `canceled_by_id` columns. The detail view prints those values and does not link to the Job, the scheduled Job or the user.
* An archived change record has a `changed_object_id` column and a text representation of the object. The Archived Change Log list links to the changed object while that object still exists, and prints the stored text once someone deletes it.

Deleting a user, a Job or a changed object therefore never changes or removes an archived record.

## Records the Job Skips

The Job archives a record by copying it into the archive table and then deleting the live row. The Job skips a record when the database would refuse that delete, when the delete would also delete other records, or when the user running the Job may not make one of those changes. The Job reports every record it skips in the run log.

The Job skips a record when:

* Another record references it through a `PROTECT`, `RESTRICT` or `DO_NOTHING` relationship, so the database refuses the delete.
* Deleting it would also delete a referencing record that has no archive table. A Job result with an attached file is the common case, because deleting the Job result also deletes the `FileProxy` record that stores the file.
* The user running the Job may not delete one of the records that the delete would also delete.
* The user running the Job may not add the archived copy, because an object permission constrains the archive model.

For each group of skipped records, the run log prints the count, the model and the relationship, so the log says which records the Job skipped and why.

### Force Cascade Delete

Turning on **Force Cascade Delete** deletes the related records that have no archive table, such as the `FileProxy` record for a Job result's attached file. That data is gone. Force Cascade Delete never overrides a `PROTECT`, `RESTRICT` or `DO_NOTHING` relationship.

The [`ARCHIVE_OLD_RECORDS_JOB_FORCE_CASCADE_DELETE_ENABLED`](../administration/configuration/settings.md#archive_old_records_job_force_cascade_delete_enabled) setting controls whether Force Cascade Delete is allowed, and it defaults to `False`. While that setting is `False`, selecting the option makes the Job fail before it archives anything.

Run the Job with Force Cascade Delete off first. Read the skipped records in the run log, then turn Force Cascade Delete on only once you know which records the delete would remove.

## Permissions

Running the Job requires delete permission on every model it archives, and add permission on the matching archive model. The Job checks every permission below before it starts, and fails with a message naming the missing permission.

| To archive | The user running the Job needs |
| --- | --- |
| `extras.ObjectChange` | `extras.delete_objectchange`, `extras.add_archivedobjectchange` |
| `extras.JobResult` | `extras.delete_jobresult`, `extras.add_archivedjobresult`, `extras.delete_joblogentry`, `extras.add_archivedjoblogentry`, `extras.delete_jobconsoleentry`, `extras.add_archivedjobconsoleentry` |

Reading archived records requires the four matching view permissions: `extras.view_archivedobjectchange`, `extras.view_archivedjobresult`, `extras.view_archivedjoblogentry` and `extras.view_archivedjobconsoleentry`.

The archive permissions are separate from the live ones. Granting a user `extras.view_archivedobjectchange` without `extras.view_objectchange` gives that user the archived history and not the recent history. Granting the reverse gives the recent history only.

A constraint on an archive model that excludes a record stops the Job archiving that record, and the Job reports that record as skipped.

!!! warning "Object permission constraints on archive models can only test the model's own columns"
    An archive model has no foreign keys, so a constraint cannot follow a relationship the way one on the live model can. `{"user_name": "alice"}` and `{"action": "update"}` work. `{"changed_object_type__app_label": "dcim"}` raises a `FieldError` when a user opens the list view, because `changed_object_type` is not a field on `ArchivedObjectChange`. `$user` cannot be used at all, because Nautobot replaces it with the User object and `user_id` is a plain UUID column.

## Removing Archived Records

The "Logs Cleanup" Job lists only "Job results" (`extras.JobResult`) and "Change logs" (`extras.ObjectChange`) as choices for its Cleanup Types field, so `Logs Cleanup` does not delete anything from the archive tables.

The archive tables therefore grow for as long as you keep running the Job. Plan for that growth, and delete archived records with a database query or a custom Job when you need to.

!!! note "Archiving does not immediately reduce the database size on disk"
    The databases do not return the space a deleted row occupied to the filesystem, so the live tables do not shrink on disk. Only `VACUUM FULL` on PostgreSQL or `OPTIMIZE TABLE` on MySQL returns that space. Both are disruptive, so run either one in a maintenance window.

## Effect on Performance

Archiving makes the live tables smaller. Queries that scan or sort a large part of `extras_objectchange` or `extras_jobresult` then read fewer rows, each index on those tables is smaller, so more of it fits in the database's buffer cache, and the database's own maintenance work on those tables finishes faster.

A single indexed lookup, such as opening one change record by id, does not change much. The gain is in the queries that scan or sort a large part of a table, and it grows with the number of rows archiving removes.

Keeping the archive tables in the same database leaves three things unchanged:

* The database's total size on disk does not go down.
* Backup size, backup time and restore time do not go down, because a dump of the database includes the archive tables.
* The archive tables compete with the live tables for the database's buffer cache, its disk I/O and its background maintenance workers.

[Keeping the Archive in a Separate Database](#keeping-the-archive-in-a-separate-database) addresses all three, with the limitations described there.

## Keeping the Archive in a Separate Database

The archive models do not have foreign keys to the live models. Nautobot stores every reference to a live object as a plain identifier column, as described in [References to Other Objects](#references-to-other-objects). `ArchivedJobLogEntry` and `ArchivedJobConsoleEntry` define foreign keys to `ArchivedJobResult`, and those are the only foreign keys among the archive models, so a router must send all four archive models to the same database.

The archive models are defined that way so that a deployment can keep the archive tables in a separate database, using a [Django database router](https://docs.djangoproject.com/en/stable/topics/db/multi-db/#automatic-database-routing) that you write and name in `DATABASE_ROUTERS`. Nautobot does not provide a router or a setting for a second database. The router is ordinary Django configuration, and it will be specific to your environment.

!!! info "The Archive Old Records Job opens its transactions on the default database"
    The Job copies a batch into the archive table and deletes the live rows in one transaction on the `default` database. If a router sends the archive models to a second database, the Job writes the copy outside that transaction. This could temporarily leave records in both databases, but simply re-run the job to address.

    Object permission constraints on the archive models do not work on archived models.
