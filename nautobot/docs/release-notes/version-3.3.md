# Nautobot v3.3

This document describes all new features and changes in Nautobot 3.3.

## Upgrade Actions

### Administrators

#### Change Records Are Created Only When a Field Value Changes

Saving an object without changing any of its field values no longer creates a change record or triggers webhooks, job hooks, or events. If an integration depends on these, set [`CHANGELOG_SKIP_UNCHANGED_SAVES`](../user-guide/administration/configuration/settings.md#changelog_skip_unchanged_saves) to `False`.

#### Configure `REST_API_MAX_DEPTH` If Needed

You may wish to audit your logs of existing REST API `GET` requests to see what values of the `depth` query parameter are being used, as the default maximum value of this parameter has been decreased ([see below](#rest-api-maximum-depth-default)).

If the new default maximum of 5 is too restrictive for your clients' usage, you can configure [`REST_API_MAX_DEPTH`](../user-guide/administration/configuration/settings.md#rest_api_max_depth) to a higher value. Conversely, you may wish to configure a lower maximum value to limit clients' abilities to perform highly expensive REST queries.

#### Audit Saved GraphQL Queries and Configure GraphQL Query Limits If Needed

Nautobot v3.3.1 and later reject any GraphQL query that nests fields more than 10 levels deep or contains more than 50 aliased fields ([see below](#graphql-query-limits)). This applies to queries sent to GraphiQL and the GraphQL REST API, to saved queries, and to queries run by Jobs and Apps. Most queries are well within these limits.

After upgrading, run [`nautobot-server audit_graphql_queries`](../user-guide/administration/tools/nautobot-server.md#audit_graphql_queries) to find any saved GraphQL queries that exceed the limits, or that are otherwise invalid. Such queries return an error when run, and can no longer be edited without being brought within the limits. If your deployment needs more permissive limits, configure [`GRAPHQL_MAX_DEPTH`](../user-guide/administration/configuration/settings.md#graphql_max_depth) and [`GRAPHQL_MAX_ALIASES`](../user-guide/administration/configuration/settings.md#graphql_max_aliases) to higher values. Conversely, you may wish to configure lower values to further limit the cost of the GraphQL queries that users can run.

### App Developers

`Webhook.check_for_conflicts()`, `JobHook.check_for_conflicts()`, and `SeleniumTestCase.assertNoAccessibilityViolations()` have been removed, and static files under `drf_spectacular_sidecar/` are no longer available. Models can opt out of the import and export Jobs by setting `is_importable_model` or `is_exportable_model` to `False`.

#### Check Handling of GraphQL Validation Errors

In Nautobot v3.3.1 and later, `execute_query()` and `execute_saved_query()` [validate a query before running it](../development/apps/api/models/graphql.md#using-graphql-orm-utilities), as GraphiQL and the GraphQL REST API already did. A query that fails validation, including one that exceeds the [GraphQL query limits](#graphql-query-limits), is not run: the returned object has a `data` of `None` and the validation errors in `errors`. Previously, these functions ran an invalid query anyway, and could return partial data. If your App or Job calls either function, make sure it checks `errors` and handles a `data` of `None`.

## Release Overview

### Added

#### Enhanced Import and Export

Import and export now support JSON and YAML in addition to CSV. Users can choose which fields to export and in what order, and an import can update (commonly referred to as upsert) existing records as well as create new ones, matching rows on fields such as a device's name. Both actions now run in a job modal from the object list view. For details, see [Importing and Exporting Objects](../user-guide/feature-guides/import-and-export.md).

#### Conditions on Webhooks and Job Hooks

Webhooks and job hooks can now have [conditions](../user-guide/feature-guides/conditions.md), so a hook runs only for the changes you care about, such as a device status changing from "Staged" to "Active". Conditions are built from presets or written as raw Jinja2 expressions.

#### UI Updates

Continous UI improvements include:

- Django Messages now appear as toasts that close on their own.
- Object list rows can be expanded to show an overview of the object.
- Any page can be added to the navbar favorites.
- Favorites can be ordered.
- Sticky headers on Object list views.
- Multiple custom links are grouped into a single dropdown.

#### Change Log and Job Result Archiving

The new "Archive Old Records" system Job finds change records and Job results that are older than a given number of days. It moves them, together with the Job results' log and console entries, out of the main tables and into separate archive tables, which are designed so they can later be moved to a separate database. [Archiving](../user-guide/platform-functionality/log-archival.md) keeps the main tables small and fast while preserving the full history for audits. Archived records have their own views, APIs, and permissions.

#### REST API Rate Limiting

Nautobot can now [rate limit REST API requests](../user-guide/administration/configuration/rate-limiting.md) per API token, based on a user definable cost of each request. Rate limiting is disabled by default and supports report mode to get started or track.

#### Request Performance Measurements

Nautobot can now report request and database query durations in a `Server-Timing` response header and in Prometheus metrics. See [Request Performance Measurements](../user-guide/administration/configuration/request-performance-measurements.md).

#### `IPAddressAssignment` Records Can No Longer Be Edited

An existing "IP Address Assignment" record can no longer be changed in place, including through the REST API. Delete the assignment and create a new one instead. Assigning IP addresses through the UI is unaffected by this change.

#### Other Additions

- Device Types have optional depth and weight fields, and Module Types have an optional weight field.
- A [Playwright](../development/core/playwright-testing.md)-based framework for browser tests is now included.

### Changed

#### Unchanged Saves Are No Longer Logged

A save that changes none of an object's field values no longer creates a change record or triggers webhooks, job hooks, or events. See [Saves That Change Nothing](../user-guide/platform-functionality/change-logging.md#saves-that-change-nothing).

#### IP Address Assignments Can No Longer Be Edited

The IP address and interface of an existing IP Address Assignment can no longer be changed, including through the REST API. Delete the assignment and create a new one instead.

#### REST API Maximum `depth` Default

The default maximum value of a REST API `GET` query `depth` parameter has been decreased from 10 to 5, as higher values tend to be extremely expensive to evaluate and are rarely used in practice. If your deployment needs a higher maximum (up to the previous limit of 10) or a lower maximum (to limit the usage of highly expensive REST queries, down to a minimum of 0), an administrator can configure the new [`REST_API_MAX_DEPTH`](../user-guide/administration/configuration/settings.md#rest_api_max_depth) as needed.

#### GraphQL Query Limits

+++ 3.3.1

GraphQL queries are now limited to a nesting depth of 10 and to 50 aliased fields, as deeply nested queries and queries that repeat an expensive field under many aliases can be extremely expensive to evaluate. An administrator can configure the new [`GRAPHQL_MAX_DEPTH`](../user-guide/administration/configuration/settings.md#graphql_max_depth) and [`GRAPHQL_MAX_ALIASES`](../user-guide/administration/configuration/settings.md#graphql_max_aliases) settings to raise, lower, or disable these limits. See [Query Limits](../user-guide/platform-functionality/graphql.md#query-limits) for details.

### Dependencies

As in every Nautobot minor release, 3.3.0 includes updates to many of Nautobot's dependencies. These updates should generally be transparent to end users, but Apps relying on these dependencies may in turn require minor updates for compatibility.
<!-- pyml disable-num-lines 2 blanks-around-headers -->

<!-- towncrier release notes start -->

## v3.3.2 (2026-12-22)

### Added in v3.3.2

- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Added `nautobot.playwright.bulk_operations.BulkOperationsTestCase`, which a model's tests subclass to test bulk edit and bulk delete from its list view.
- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Added `nautobot.playwright.job_result_page.JobResultPage` for the job result detail view.
- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Added the `require_celery_worker` fixture to `nautobot.playwright.fixtures`.
- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Added `nautobot.playwright.bulk_edit_page.BulkEditPage` for the bulk edit form.
- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Added `nautobot.playwright.bulk_delete_page.BulkDeletePage` for the bulk delete confirmation page.
- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Added `wait_for_job_result_redirect`, `expect_select2_field`, `expect_select2_field_hidden` and `expect_select2_field_unset` to `nautobot.playwright.base_page.BasePage`.
- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Added `click_edit_all`, `click_delete_selected`, `click_delete_all`, `select_first_row`, `expect_on_list` and `list_url_path` to `nautobot.playwright.list_page.ListPage`.
- [#9923](https://github.com/nautobot/nautobot/issues/9923) - Added `EDIT_PATH` and `navigate_to_edit()` to `nautobot.playwright.object_form_page.ObjectFormPage`, to open an object's edit form by URL.
- [#9953](https://github.com/nautobot/nautobot/issues/9953) - Added `click_and_wait_for_navigation` to `nautobot.playwright.base_page.BasePage`.

### Changed in v3.3.2

- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Moved `fill_input` from `ObjectFormPage` to `nautobot.playwright.base_page.BasePage`, so every page object has it, including `ObjectFormPage`.

### Deprecated in v3.3.2

- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Deprecated `ListPage.expect_bulk_edit_count`, `ListPage.get_bulk_edit_pks` and `ListPage.apply_bulk_edit`. Call the same methods on `nautobot.playwright.bulk_edit_page.BulkEditPage` instead.
- [#9953](https://github.com/nautobot/nautobot/issues/9953) - Deprecated `nautobot.playwright.base_page.BasePage._click_and_wait_for_navigation` in favor of `click_and_wait_for_navigation`.

### Fixed in v3.3.2

- [#9984](https://github.com/nautobot/nautobot/issues/9984) - Reverted #9937 as it broke a number of Apps that override `Job.as_form()` or `Job.as_form_class()` in 3.3.1.

### Dependencies in v3.3.2

- [#9979](https://github.com/nautobot/nautobot/issues/9979) - Added NPM development dependency `csstree-validator` at `^4.0.1`.

### Housekeeping in v3.3.2

- [#9700](https://github.com/nautobot/nautobot/issues/9700) - Replaced the Selenium device bulk operations tests with their Playwright equivalents.
- [#9923](https://github.com/nautobot/nautobot/issues/9923) - Replaced the Selenium software image description tests with their Playwright equivalents.
- [#9959](https://github.com/nautobot/nautobot/issues/9959) - Added a unit test that confirms custom field validation logs a warning for data left over from a deleted custom field, skips that data, and still validates the remaining custom fields.
- [#9977](https://github.com/nautobot/nautobot/issues/9977) - Extended the device and virtual machine tests to check query counts when rendering primary IP choices and view permissions for NAT addresses.
- [#9979](https://github.com/nautobot/nautobot/issues/9979) - Added a check that fails the UI build when the built CSS files have an unexpected error.

## v3.3.1 (2026-12-21)

### Security in v3.3.1

- [GHSA-cvgw-xvrj-67m9](https://github.com/nautobot/nautobot/security/advisories/GHSA-cvgw-xvrj-67m9) - Fixed user-authored Jinja2 templates being able to test password guesses against other users' accounts.
- [GHSA-gm4p-rj53-r7qg](https://github.com/nautobot/nautobot/security/advisories/GHSA-gm4p-rj53-r7qg) - Fixed URL-type custom field values with a disallowed URL scheme being accepted through the REST API and rendered as clickable links.
- [GHSA-qvwj-3r39-6gv2](https://github.com/nautobot/nautobot/security/advisories/GHSA-qvwj-3r39-6gv2) - Fixed Object Metadata values of URL-type Metadata Types with a disallowed URL scheme being accepted through the REST API and rendered as clickable links.
- [GHSA-48v6-mxrv-mg88](https://github.com/nautobot/nautobot/security/advisories/GHSA-48v6-mxrv-mg88) - Fixed the Metadata Type name not being escaped in the help text of the Object Metadata value field.
- [GHSA-37vj-hj5p-776g](https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-hj5p-776g) - Fixed user-authored Jinja2 templates being able to read the single sign-on provider tokens stored for other users.
- [GHSA-3xc2-mjcm-cm8f](https://github.com/nautobot/nautobot/security/advisories/GHSA-3xc2-mjcm-cm8f) - Fixed user-authored Jinja2 templates being able to read or infer sensitive field values through query and model methods whose field arguments were not checked.
- [#9918](https://github.com/nautobot/nautobot/issues/9918) - Fixed approval workflow stages being approvable or deniable out of sequence order through the REST API and UI.
- [#9938](https://github.com/nautobot/nautobot/issues/9938) - Updated Device and VirtualMachine create/edit forms to omit primary-IP candidates that the user lacks permission to view.
- [#9939](https://github.com/nautobot/nautobot/issues/9939) - Fixed the Text File secrets provider allowing a templated `path` to resolve outside its intended directory when an object attribute used in the template contained `..`.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the "Convert to contact/team record" form for Locations accepting a Status or Role that the user did not have permission to view.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the "Convert to contact/team record" form for Locations allowing users to create a Contact, Team or Contact Association outside their add permission constraints.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Circuit Termination create form loading the parent Circuit from the URL without checking that the user had permission to view it.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Rack Reservation create form loading the Rack from the `rack` query parameter without checking that the user had permission to view it.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed "select all" in the Static Assignment to Dynamic Groups form adding or removing group memberships for objects that the user did not have permission to view.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Image Attachment create form attaching images to objects that the user did not have permission to view.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Static Group Associations REST API returning associations outside the user's view permission constraints when filtered by `dynamic_group`.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the object notes REST API endpoint and the Notes tab listing notes that the user did not have permission to view.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the number on the Notes tab badge including notes that the user did not have permission to view.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the object notes REST API endpoint creating notes outside the user's add permission constraints.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Virtual Chassis "Add Member" form adding Devices that the user did not have permission to change. Adding a member now requires the `dcim.change_device` permission as well as `dcim.change_virtualchassis`.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Saved View edit, "Update Config" and delete actions ignoring the user's permission constraints when changing or deleting another user's Saved View.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Saved Views REST API allowing users to create a global default Saved View outside their change permission constraints.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Job run form pre-filling inputs from a Job Result that the user did not have permission to view.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the API token create, edit and delete forms accepting changes from users without the matching token permission. The UI now requires `users.add_token`, `users.change_token` and `users.delete_token` for these actions, as the REST API already did.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the API token create, edit and delete forms ignoring the user's token permission constraints, which the REST API already enforced.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the New Contact and New Team forms creating a Contact Association without the user's permission to add it, or for an object that the user did not have permission to view.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the approve and deny actions for approval workflow stages, in the UI and the REST API, accepting a decision from a user without change permission on the object under review.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Saved Views REST API and the Saved View edit form allowing users to replace a list view's global default Saved View without permission to change that existing default.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated dependency `urllib3` to `>=2.8.1,<3.0.0` to mitigate multiple vulnerabilities.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated optional dependency `mysqlclient` to `>=2.3.2,<2.4` to mitigate GHSA-m9c3-99x3-77g6.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated development dependency `mkdocs-material` to `~9.8.3` to mitigate multiple vulnerabilities.

### Added in v3.3.1

- [GHSA-37vj-hj5p-776g](https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-hj5p-776g) - Added the `TEMPLATE_ALLOWED_APP_LABELS` setting to let user-authored Jinja2 templates reach the models of additional Django apps.
- [#9757](https://github.com/nautobot/nautobot/issues/9757) - Added `nautobot.playwright.home_page.HomePage`.
- [#9757](https://github.com/nautobot/nautobot/issues/9757) - Added the sidenav methods `expect_nav_tab()`, `expect_no_nav_tab()`, `expand_nav_tab()`, `collapse_nav_tab()`, `expect_nav_tab_expanded()`, `expect_nav_tab_collapsed()`, `expect_nav_group()`, `nav_item_link()` and `expect_nav_item()` to `nautobot.playwright.base_page.BasePage`.
- [#9757](https://github.com/nautobot/nautobot/issues/9757) - Added `nautobot.playwright.base_page.BasePage.PANEL_TITLE`, which a page object overrides when its panels use another title element.
- [#9757](https://github.com/nautobot/nautobot/issues/9757) - Added the `create_view_only_user` fixture to `nautobot.playwright.fixtures`.
- [#9828](https://github.com/nautobot/nautobot/issues/9828) - Added `click_delete` to `nautobot.playwright.detail_page.DetailPage`.
- [#9828](https://github.com/nautobot/nautobot/issues/9828) - Added `nautobot.playwright.object_delete_page.ObjectDeletePage` with `confirm_delete`.
- [#9828](https://github.com/nautobot/nautobot/issues/9828) - Added `pick_choice`, `expect_panel_cell` and `expect_no_panel_cell` to `nautobot.playwright.base_page.BasePage`.
- [#9830](https://github.com/nautobot/nautobot/issues/9830) - Added the `DetailPage` method `expect_tab_panel_to_contain` to `nautobot.playwright`.
- [#9924](https://github.com/nautobot/nautobot/issues/9924) - Added `get_add_another_url` to `nautobot.apps.views`, for apps' views to redirect back to the same form after a "Create and Add Another" submission.
- [#9933](https://github.com/nautobot/nautobot/issues/9933) - Added a `within` argument to `BasePage.select2_filter_search()` and `BasePage.select2_filter_pick()`, which finds the field only inside that locator.
- [#9933](https://github.com/nautobot/nautobot/issues/9933) - Added `nautobot.playwright.embedded_modal.EmbeddedModal` and `ObjectFormPage.embedded_modal()` for the embedded create and search modal of a create form.
- [#9933](https://github.com/nautobot/nautobot/issues/9933) - Added `BasePage.close_modal()`, which waits until a modal has finished hiding.
- [#9937](https://github.com/nautobot/nautobot/issues/9937) - Added embedded search support to Job forms containing `ObjectVar` and `MultiObjectVar` inputs.
- [#9946](https://github.com/nautobot/nautobot/issues/9946) - Added `multiply` template filter to `nautobot.apps.templatetags`.
- [#9946](https://github.com/nautobot/nautobot/issues/9946) - Added `Show Device Full Names` and `Show Images` toggle buttons to the Rack Reservation detail view.

### Changed in v3.3.1

- [GHSA-gm4p-rj53-r7qg](https://github.com/nautobot/nautobot/security/advisories/GHSA-gm4p-rj53-r7qg) - Changed URL-type custom field values to only permit URL schemes listed in the `ALLOWED_URL_SCHEMES` setting (relative URLs are still allowed) on all write paths, including the REST API and CSV import.
- [GHSA-gm4p-rj53-r7qg](https://github.com/nautobot/nautobot/security/advisories/GHSA-gm4p-rj53-r7qg) - Changed the `hyperlinked_field` template filter to render a value as plain text instead of a link when the link's URL scheme is not listed in the `ALLOWED_URL_SCHEMES` setting.
- [GHSA-37vj-hj5p-776g](https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-hj5p-776g) - Changed user-authored Jinja2 templates to only reach the models of an allowlist of apps, which include select Django apps, Nautobot, and any installed Apps.
- [#9924](https://github.com/nautobot/nautobot/issues/9924) - Changed the message returned when failing to parse a CSV, JSON, or YAML import to reduce exposure of internal implementation details; JSON and YAML syntax errors are still reported with their line and column.
- [#9924](https://github.com/nautobot/nautobot/issues/9924) - Changed the REST API error response for an invalid relationship association to report its messages under the `relationships` key.
- [#9924](https://github.com/nautobot/nautobot/issues/9924) - Changed the REST API's HTTP 500 response to no longer include the message of the unhandled exception.
- [#9924](https://github.com/nautobot/nautobot/issues/9924) - Changed the Jinja template rendering REST API to report errors raised outside of Jinja itself, such as by a filter, with a generic message.
- [#9946](https://github.com/nautobot/nautobot/issues/9946) - Changed the Rack Elevation list view to load rack elevation SVGs as they are scrolled into view, instead of loading them all simultaneously when the page is first rendered.
- [#9946](https://github.com/nautobot/nautobot/issues/9946) - Changed rack elevation rendering in the UI to request SVGs from `/dcim/racks/<id>/elevation/` instead of `/api/dcim/racks/<id>/elevation/`. The API endpoint is still supported, but the UI no longer calls it.

### Fixed in v3.3.1

- [#9743](https://github.com/nautobot/nautobot/issues/9743) - Fixed missing tooltip on custom link and job buttons that fail to render, caused by Bootstrap disabling pointer events on disabled buttons.
- [#9878](https://github.com/nautobot/nautobot/issues/9878) - Fixed `invalidate_cache()` not clearing the matching entries of the current `request_cache()` scope, which could make objects saved later in the same request miss a newly created custom field.
- [#9924](https://github.com/nautobot/nautobot/issues/9924) - Fixed potential JavaScript exceptions on the Device "LLDP Neighbors" tab with unusual interface names, or with neighbors reported on interfaces that aren't listed.
- [#9924](https://github.com/nautobot/nautobot/issues/9924) - Fixed some view redirection cases flagged by CodeQL as possible open redirects.
- [#9924](https://github.com/nautobot/nautobot/issues/9924) - Fixed unhandled exceptions in REST API requests not being logged with their traceback unless `django_structlog` was enabled.
- [#9924](https://github.com/nautobot/nautobot/issues/9924) - Fixed various cases where exception handling might result in excessive information being revealed to users about internal implementation details.
- [#9928](https://github.com/nautobot/nautobot/issues/9928) - Fixed the `ETag` header of the cached OpenAPI schema (`/api/swagger/`), which is now derived from the schema, so that it changes when the schema changes and only then.
- [#9930](https://github.com/nautobot/nautobot/issues/9930) - Fixed `ListPage.navigate()` and the Edit Selected selector for a list page whose `LIST_PATH` includes a query string.
- [#9946](https://github.com/nautobot/nautobot/issues/9946) - Fixed incorrect positioning of rack elevation SVGs on the Rack detail view.
- [#9946](https://github.com/nautobot/nautobot/issues/9946) - Fixed the "Show Images" toggle on rack elevation views, which lost its setting when the page was refreshed and did not apply its setting to downloaded SVGs.
- [#9952](https://github.com/nautobot/nautobot/issues/9952) - Fixed contact associations tab bulk edit functionality.
- [#9958](https://github.com/nautobot/nautobot/issues/9958) - Fixed JSON and YAML exports writing an empty relation as a dict of nulls, which the import could not read, when the related model's natural key has only lookups through other relations.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the New Contact and New Team forms returning a server error and saving the new Contact or Team without its association when the association failed validation or the object type did not support contacts.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Fixed the Import Objects job stopping with an unhandled error, instead of reporting a failed row, when saving a row raised a validation error.
- [#9963](https://github.com/nautobot/nautobot/issues/9963) - Fixed object create and edit forms scrolling the page when the mouse moved onto a "+" or filter button next to a field, after the page had been scrolled down.

### Dependencies in v3.3.1

- [#9964](https://github.com/nautobot/nautobot/issues/9964) - Updated NPM dependency `fuse.js` to `^7.5.0`.
- [#9964](https://github.com/nautobot/nautobot/issues/9964) - Updated NPM dependency `jquery` to `^3.8.0`.
- [#9964](https://github.com/nautobot/nautobot/issues/9964) - Updated NPM dependency `redoc` to `2.5.4`.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated dependency `kubernetes` to `>=37.0.3,<38`.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated dependency `Markdown` to `>=3.11.4,<3.12`.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated dependency `pyuwsgi` to `>=2.0.31,<2.1`.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated dependency `PyYAML` to `>=6.0.5,<6.1`.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated dependency `regex` to `>=2026.12.10`.

### Documentation in v3.3.1

- [#9889](https://github.com/nautobot/nautobot/issues/9889) - Documented that object permissions are not enforced when rendering user-authored Jinja2 templates such as Custom Links, Computed Fields, Export Templates and Job Buttons, and added guidance on granting permission to author them.
- [#9944](https://github.com/nautobot/nautobot/issues/9944) - Fixed the v3.3.0 release date and moved the `REST_API_MAX_DEPTH` upgrade action under Administrators in the 3.3 release notes.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Corrected the API tokens section of the permissions guide to state that creating, editing and deleting your own API tokens requires the matching token permission in the UI, as it already did in the REST API.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Corrected the permissions guide, which stated that the API Tokens page displays token keys in clear text; since Nautobot 3.3.0, the page shows only the last 12 characters of each key.

### Housekeeping in v3.3.1

- [#9757](https://github.com/nautobot/nautobot/issues/9757) - Replaced the Selenium home page and navigation menu tests with their Playwright equivalents.
- [#9828](https://github.com/nautobot/nautobot/issues/9828) - Replaced the Selenium custom field tests with their Playwright equivalents.
- [#9873](https://github.com/nautobot/nautobot/issues/9873) - Replaced the Swagger UI Selenium test with a Playwright test.
- [#9920](https://github.com/nautobot/nautobot/issues/9920) - Corrected release-note file structure to avoid needing to manually fix it up for markdownlint each time towncrier runs.
- [#9926](https://github.com/nautobot/nautobot/issues/9926) - Enhanced the `prepare-release` GitHub action to allow manual specification of the new release version string when needed.
- [#9934](https://github.com/nautobot/nautobot/issues/9934) - Updated the pull request template to add an attestation section for AI-assisted pull requests, and new sections for impact, manual testing, alternatives considered, and technical details.
- [#9962](https://github.com/nautobot/nautobot/issues/9962) - Added checks to the generic `NotesURLViewTestCase` API test that the notes endpoint enforces `extras.add_note` and `extras.view_note` permission constraints.
- [#9964](https://github.com/nautobot/nautobot/issues/9964) - Updated NPM development dependency `autoprefixer` to `^10.7.1`.
- [#9964](https://github.com/nautobot/nautobot/issues/9964) - Updated NPM development dependency `axe-core` to `^4.14.1`.
- [#9964](https://github.com/nautobot/nautobot/issues/9964) - Updated NPM development dependency `postcss` to `^8.5.35`.
- [#9964](https://github.com/nautobot/nautobot/issues/9964) - Updated NPM development dependency `prettier` to `^3.10.3`.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated development dependency `pymarkdownlnt` to `~0.9.43`.
- [#9965](https://github.com/nautobot/nautobot/issues/9965) - Updated development dependency `ruff` to `~0.17.8`.

## v3.3.0 (2026-12-07)

No significant changes.

## v3.3.0b2 (2026-12-04)

### Added in v3.3.0b2

- [#9674](https://github.com/nautobot/nautobot/issues/9674) - Added support for `REST_API_MAX_DEPTH` enforcement via `nautobot_config.py` or admin configuration.
- [#9861](https://github.com/nautobot/nautobot/issues/9861) - Added `BasePage.open_modal()` and the `wait_for_job_result` fixture to `nautobot.playwright`.
- [#9876](https://github.com/nautobot/nautobot/issues/9876) - Added `RATE_LIMITING_REST_ROW_COST` setting.

### Changed in v3.3.0b2

- [#9674](https://github.com/nautobot/nautobot/issues/9674) - Changed the default maximum `depth` query parameter value permitted in REST API `GET` requests from 10 to 5. The new `REST_API_MAX_DEPTH` configuration parameter can be set to permit a higher value (up to a maximum of 10) if desired.
- [#9863](https://github.com/nautobot/nautobot/issues/9863) - Changed the "Logs Cleanup" system Job to require permission to delete Job log entries and Job console entries when deleting Job results.
- [#9863](https://github.com/nautobot/nautobot/issues/9863) - Changed the "Archive Old Records" and "Logs Cleanup" system Jobs to skip, and report, records referenced through a foreign key that has no reverse relation (a `related_name` ending in `+`), or through a cascade that refers back to a model already in the cascade.
- [#9876](https://github.com/nautobot/nautobot/issues/9876) - Refined REST rate-limiting cost-estimation algorithm to better handle the `limit` query parameter.
- [#9903](https://github.com/nautobot/nautobot/issues/9903) - Updated REST API serialization for ArchivedObjectChange and ArchivedJobResult to be more similar to the ObjectChange and JobResult serialization.
- [#9913](https://github.com/nautobot/nautobot/issues/9913) - Added a database index on `ArchivedJobResult.date_done`.
- [#9913](https://github.com/nautobot/nautobot/issues/9913) - Added a database index on `ArchivedJobResult.user_name`.
- [#9913](https://github.com/nautobot/nautobot/issues/9913) - Added a database index on `ArchivedJobLogEntry.created`.
- [#9913](https://github.com/nautobot/nautobot/issues/9913) - Added a database index on `ArchivedJobConsoleEntry.timestamp`.
- [#9913](https://github.com/nautobot/nautobot/issues/9913) - Added a database index on `JobConsoleEntry.timestamp`.

### Removed in v3.3.0b2

- [#9876](https://github.com/nautobot/nautobot/issues/9876) - Removed `RATE_LIMITING_REST_PAGINATION_COST` setting.

### Fixed in v3.3.0b2

- [#9639](https://github.com/nautobot/nautobot/issues/9639) - Fixed the "Logs Cleanup" system Job failing with a foreign key violation when a record deleted along with a Job result or change log had many-to-many relationships.
- [#9639](https://github.com/nautobot/nautobot/issues/9639) - Fixed the "Logs Cleanup" system Job deleting, or failing to delete, Job results and change logs whose deletion is blocked by a `PROTECT`, `RESTRICT` or `DO_NOTHING` relationship; these records are now skipped and reported.
- [#9861](https://github.com/nautobot/nautobot/issues/9861) - Fixed `BasePage.open_theme_modal()` returning before the theme modal finished opening, so a Cancel click straight after it could leave the modal open.
- [#9863](https://github.com/nautobot/nautobot/issues/9863) - Fixed the "Archive Old Records" system Job deleting log entries without archiving them, or failing part way through, when a log entry of an archived Job result was referenced by another record.
- [#9863](https://github.com/nautobot/nautobot/issues/9863) - Fixed the "Archive Old Records" system Job archiving records whose deletion would also delete, or be blocked by, records several relationships away.
- [#9863](https://github.com/nautobot/nautobot/issues/9863) - Fixed the "Archive Old Records" system Job skipping records that are only referenced through `SET_NULL`, `SET_DEFAULT` or many-to-many relationships.
- [#9863](https://github.com/nautobot/nautobot/issues/9863) - Fixed the "Archive Old Records" and "Logs Cleanup" system Jobs deleting records that the user running the Job is not permitted to delete, such as Job log entries or records deleted by a cascade; the records whose deletion would delete them are now skipped and reported.
- [#9863](https://github.com/nautobot/nautobot/issues/9863) - Fixed the "Archive Old Records" system Job ignoring object permission constraints on adding archived records; records whose archived copy the user is not permitted to add now stay live and are reported.
- [#9864](https://github.com/nautobot/nautobot/issues/9864) - Fixed Celery beat ignoring the first `ScheduledJob` created on a fresh install until beat restarts; `NautobotDatabaseScheduler.schedule_changed()` now treats the appearance of the `ScheduledJobs` tracking row as a schedule change.
- [#9869](https://github.com/nautobot/nautobot/issues/9869) - Fixed the search box of a multi-select form field growing wider than the field, which hid the end of a long search term as it was typed.
- [#9875](https://github.com/nautobot/nautobot/issues/9875) - Fixed the Jobs list page loading slowly or failing with a 502 error when the database holds many Job Results.
- [#9898](https://github.com/nautobot/nautobot/issues/9898) - Fixed REST write requests and fractional custom costs not being charged to the token's budget in `enforce` rate limiting mode.
- [#9898](https://github.com/nautobot/nautobot/issues/9898) - Fixed GraphQL API requests being charged to the REST rate limiting budget as write requests.
- [#9898](https://github.com/nautobot/nautobot/issues/9898) - Fixed an invalid or failing custom complexity cost function breaking or bypassing rate limiting; Nautobot now logs an error and uses a cost of 0.
- [#9908](https://github.com/nautobot/nautobot/issues/9908) - Fixed the Location filter on the Prefix list view only offering Locations whose Location Type permits VLANs rather than Prefixes.

### Documentation in v3.3.0b2

- [#9861](https://github.com/nautobot/nautobot/issues/9861) - Added a "Writing Playwright Tests" developer guide that covers page objects, test data, assertions and waits for core and App tests.
- [#9898](https://github.com/nautobot/nautobot/issues/9898) - Overhauled the Rate Limiting documentation.
- [#9899](https://github.com/nautobot/nautobot/issues/9899) - Built out Archived Logs documentation.
- [#9910](https://github.com/nautobot/nautobot/issues/9910) - Documented the minimum browser version required for table sticky headers.
- [#9912](https://github.com/nautobot/nautobot/issues/9912) - Add cross link to archive logging documentation in release notes.

### Housekeeping in v3.3.0b2

- [#9883](https://github.com/nautobot/nautobot/issues/9883) - Enabled Ruff preview rules `noqa-comments`, `rule-codes-in-selectors`, and `rule-codes-in-suppression-comments` and addressed all issues flagged by these rules.
- [#9883](https://github.com/nautobot/nautobot/issues/9883) - Disabled for all test files the Ruff rules `hardcoded-password-func-arg`, `hardcoded-password-string`, and `suspicious-non-cryptographic-random-usage`.
- [#9883](https://github.com/nautobot/nautobot/issues/9883) - Enabled Ruff rule group `B` and addressed all issues flagged by that group of rules.
- [#9906](https://github.com/nautobot/nautobot/issues/9906) - Added explicit permissions to the `ci_integration` and `ci_pullrequest` GitHub actions.

## v3.3.0b1 (2026-11-20)

### Added in v3.3.0b1

- [#9669](https://github.com/nautobot/nautobot/issues/9669) - Added long-term retention models for change and job history. `ArchivedObjectChange`, `ArchivedJobResult`, `ArchivedJobLogEntry` and `ArchivedJobConsoleEntry` mirror the existing `ObjectChange`, `JobResult`, `JobLogEntry` and `JobConsoleEntry` models, with foreign keys to other models stored as plain identifier columns.
- [#9669](https://github.com/nautobot/nautobot/issues/9669) - Added a database index on `JobConsoleEntry` for retrieving a job result's console output in timestamp order.
- [#9669](https://github.com/nautobot/nautobot/issues/9669) - Added the `is_custom_field_model` flag to `CustomFieldModel`, which a model can set to `False` to opt out of custom field support.
- [#9717](https://github.com/nautobot/nautobot/issues/9717) - Added the `BasePage` methods `select2_filter_search`, `expect_filter_option_count` and `expect_no_filter_options` to `nautobot.playwright`.
- [#9727](https://github.com/nautobot/nautobot/issues/9727) - Added new System Job `Archive Old Records`, which is used to migrate old `ObjectChange`, `JobResult`, `JobConsoleEntry`, and `JobLogEntry` records to a separate set of database tables.
- [#9769](https://github.com/nautobot/nautobot/issues/9769) - Added read-only UI and REST API support for archived log models.
- [#9824](https://github.com/nautobot/nautobot/issues/9824) - Enhanced the Archived Object Change list view to provide a link to the changed object if it still exists.
- [#9824](https://github.com/nautobot/nautobot/issues/9824) - Added `changed_object_type` filter support for Archived Object Change records.
- [#9833](https://github.com/nautobot/nautobot/issues/9833) - Added a "Difference" panel with Previous/Next navigation to the ArchivedObjectChange detail view.

### Changed in v3.3.0b1

- [#9717](https://github.com/nautobot/nautobot/issues/9717) - Changed `select2_filter_pick` in `nautobot.playwright.base_page` from a module-level function to a `BasePage` method.
- [#9840](https://github.com/nautobot/nautobot/issues/9840) - Renamed the settings variables named `NAUTOBOT_RATE_LIMITING_*` to simply `RATE_LIMITING_*`.

### Removed in v3.3.0b1

- [#9839](https://github.com/nautobot/nautobot/issues/9839) - Removed the legacy pattern (`/<list_url>/?export=<export-template-name>`, deprecated since v2.1) for exporting a list of records via an export-template without running the Export Object List job.

### Fixed in v3.3.0b1

- [#9833](https://github.com/nautobot/nautobot/issues/9833) - Fixed the "Related Changes" table in the ObjectChange detail view always being empty.

### Documentation in v3.3.0b1

- [#9832](https://github.com/nautobot/nautobot/issues/9832) - Update the 3.3 release documentation with the new features.
- [#9839](https://github.com/nautobot/nautobot/issues/9839) - Clarified and corrected the documentation regarding the new and revised import/export features in v3.3.

### Housekeeping in v3.3.0b1

- [#9669](https://github.com/nautobot/nautobot/issues/9669) - Added `JobConsoleEntryFactory`, `ArchivedObjectChangeFactory`, `ArchivedJobResultFactory`, `ArchivedJobLogEntryFactory` and `ArchivedJobConsoleEntryFactory`, and added their records to `nautobot-server generate_test_data`.
- [#9669](https://github.com/nautobot/nautobot/issues/9669) - Changed `ObjectChangeFactory` to group some changes under a shared request, user and change context.
- [#9669](https://github.com/nautobot/nautobot/issues/9669) - Changed `ObjectChangeFactory` and `JobResultFactory` to generate more recent timestamps, with factory-generated archived history always older than the factory-generated `ObjectChange`, `JobResult`, `JobLogEntry` and `JobConsoleEntry` records it mirrors.
- [#9696](https://github.com/nautobot/nautobot/issues/9696) - Ported the tests for embedded create and embedded search on object edit forms from Selenium to Playwright, and added the `EmbeddedModal` page component for Core Playwright tests.
- [#9717](https://github.com/nautobot/nautobot/issues/9717) - Replaced the Selenium tag filter tests with their Playwright equivalents.
- [#9769](https://github.com/nautobot/nautobot/issues/9769) - Enhanced `JobResultFactory` and `ArchivedJobResultFactory` to create canceled (revoked) records as well.
- [#9792](https://github.com/nautobot/nautobot/issues/9792) - Added a test to detect schema drift for the archived models populated by the `Archive Old Records` job.
- [#9812](https://github.com/nautobot/nautobot/issues/9812) - Changed `ObjectChangeFactory` to sometimes create records with a null `object_data`.
- [#9837](https://github.com/nautobot/nautobot/issues/9837) - Changed the default Docker Compose development environment to use PostgreSQL 15, because PostgreSQL 14 has reached end of life. Note that Nautobot itself continues to support PostgreSQL 14 for the time being.
- [#9837](https://github.com/nautobot/nautobot/issues/9837) - Added support for overriding the PostgreSQL version used by `tasks.py`.
- [#9837](https://github.com/nautobot/nautobot/issues/9837) - Changed CI to run the integration tests against PostgreSQL 18. The other CI jobs that use PostgreSQL still run against PostgreSQL 14.

## v3.3.0a2 (2026-11-13)

### Added in v3.3.0a2

- [#9627](https://github.com/nautobot/nautobot/issues/9627) - Added `click_add` to `nautobot.playwright.list_page.ListPage`.
- [#9627](https://github.com/nautobot/nautobot/issues/9627) - Added `expect_heading`, `expect_on_add_form`, `expect_input_value` and `expect_field_error` to `nautobot.playwright.object_form_page.ObjectFormPage`.
- [#9650](https://github.com/nautobot/nautobot/issues/9650) - Added an optional `within` argument to `nautobot.playwright.base_page.BasePage.panel`, which limits the panel search to the given locator.
- [#9650](https://github.com/nautobot/nautobot/issues/9650) - Added `expect_relationship_peer` and `expect_no_relationship_peer` to `nautobot.playwright.detail_page.DetailPage`, which check a detail view's Relationships panel.
- [#9650](https://github.com/nautobot/nautobot/issues/9650) - Added `nautobot.playwright.object_form_page.ObjectFormPage.submit_and_return_pk`, which submits an add form and returns the new object's pk from the detail view it redirects to.
- [#9752](https://github.com/nautobot/nautobot/issues/9752) - Added the `CHANGELOG_LEGACY_OBJECT_DATA` setting, which controls whether new change records store `object_data`, the snapshot format used before Nautobot 1.3.
- [#9776](https://github.com/nautobot/nautobot/issues/9776) - Added a location filter to the cable connection form that restricts the available terminations to the selected location.

### Changed in v3.3.0a2

- [#9627](https://github.com/nautobot/nautobot/issues/9627) - Changed `nautobot.playwright.object_form_page.ObjectFormPage.fill_input` to fill a textarea as well as a text input with the given name.

### Fixed in v3.3.0a2

- [#9799](https://github.com/nautobot/nautobot/issues/9799) - Fixed an issue in which the login page would self-reload every 15 seconds.
- [#9805](https://github.com/nautobot/nautobot/issues/9805) - Fixed Kubernetes Job execution and cancellation failing with HTTP 415 when `urllib3-future` is installed, due to the `kubernetes` 37.x client no longer sending a `Content-Type` header.

### Housekeeping in v3.3.0a2

- [#9627](https://github.com/nautobot/nautobot/issues/9627) - Replaced the Config Context Schema Selenium tests with Playwright tests.
- [#9650](https://github.com/nautobot/nautobot/issues/9650) - Replaced the Selenium relationship tests with a Playwright `RelationshipsTestCase`.
- [#9745](https://github.com/nautobot/nautobot/issues/9745) - Ported the theme modal tests from Selenium to Playwright and added theme modal helpers to the shared `BasePage`.

## v3.3.0a1 (2026-11-09)

### Breaking Changes in v3.3.0a1

- [#4138](https://github.com/nautobot/nautobot/issues/4138) - It is no longer possible to change the `ip_address`, `interface`, or `vm_interface` of an existing IP Address Assignment (`IPAddressToInterface`), including via the REST API; delete the assignment and create a new one instead.

### Added in v3.3.0a1

- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Added `PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT` configuration setting; when disabled, an IP address that is not assigned to any interface can be designated as the primary IP of a Device, Virtual Machine, or Virtual Device Context.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Added "Unassigned primary IPv4" and "Unassigned primary IPv6" fields to the Device, Virtual Machine, and Virtual Device Context create/edit forms when `PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT` is disabled, allowing a primary IP to be set at creation time.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Added `primary_ip4_for_virtual_machines` and `primary_ip6_for_virtual_machines` reverse relations from IP Address to Virtual Machine, including in GraphQL.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Added `assigned` filter to IP Addresses, matching IP addresses that are assigned to an interface or designated as the primary IP of a Device, Virtual Machine, or Virtual Device Context.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Added optional "Primary IP For" column to the IP Address list view.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Added display of the Devices, Virtual Machines, and Virtual Device Contexts using an IP address as their primary IP to the "Assignment" row of the IP Address detail view, when the IP address is not assigned to any interface.
- [#8520](https://github.com/nautobot/nautobot/issues/8520) - Added drag-and-drop reordering for navbar favorite pages.
- [#9386](https://github.com/nautobot/nautobot/issues/9386) - Implemented UI toast component.
- [#9402](https://github.com/nautobot/nautobot/issues/9402) - Added background refresh of Django messages while the browser tab is active.
- [#9408](https://github.com/nautobot/nautobot/issues/9408) - Enhanced `ExportObjectList` system Job to support export to JSON and YAML formats for all models.
- [#9409](https://github.com/nautobot/nautobot/issues/9409) - Added a Playwright-based UI test framework as the forward standard for browser-based test coverage: shared page-object and fixture infrastructure in `nautobot/playwright/`, per-app test suites under `nautobot/<app>/tests/integration/`, an optional `playwright` dependency group, an `invoke playwright` task, and a `playwright-test` CI job. The Locations list view filter Selenium test was replaced by its Playwright equivalent.
- [#9411](https://github.com/nautobot/nautobot/issues/9411) - Added support for rate limiting of REST API requests, with many new configuration options.
- [#9411](https://github.com/nautobot/nautobot/issues/9411) - Added `to_int_or_none` helper function to `nautobot/core/utils/data.py`
- [#9416](https://github.com/nautobot/nautobot/issues/9416) - Added a message to the "Export Object List" job when a many-to-many field has additional data recorded about each association (such as the priority recorded against each of an InterfaceRedundancyGroup's interfaces), noting which values are not included in the export and where to find them.
- [#9420](https://github.com/nautobot/nautobot/issues/9420) - Added an internal `nautobot.extras.conditions` package (comparison operators, event payload builder, and condition preset catalog) with a `condition_presets` registry that Apps can register into via `register_condition_preset()`.
- [#9421](https://github.com/nautobot/nautobot/issues/9421) - Added `ObjectOverviewViewMixin`, providing a per-object overview endpoint on `NautobotUIViewSet`.
- [#9428](https://github.com/nautobot/nautobot/issues/9428) - Added a summary of recent successful run durations to the Job run form and job modal, showing the median and, for jobs whose runtime varies, the longest recent run.
- [#9441](https://github.com/nautobot/nautobot/issues/9441) - Added `RequestPerformanceMeasurementsMiddleware` to measure and report request performance measurements as a `Server-Timing` header in HTTP responses.
- [#9441](https://github.com/nautobot/nautobot/issues/9441) - Added `REQUEST_TOTAL_DURATION_HEADER_ENABLED` settings variable, which when set to true enables a "total request duration" performance measurement on each request/response.
- [#9441](https://github.com/nautobot/nautobot/issues/9441) - Added `REQUEST_DB_DURATION_HEADER_ENABLED` settings variable, which when set to true enables a "database query duration" performance measurement on each request/response.
- [#9448](https://github.com/nautobot/nautobot/issues/9448) - Enhanced `ExportObjectList` system Job with an `export_fields` parameter, restricting an export to the fields named and rendering the columns in that order. Fields may include nested references to related objects that the user has permission to view, such as `status__name` or `device_type__manufacturer__name`, as well as custom fields, such as `cf_my_field`.
- [#9448](https://github.com/nautobot/nautobot/issues/9448) - Added suppression of the `match_fields` import metadata when the selected fields do not cover the entirety of a model's default natural key.
- [#9450](https://github.com/nautobot/nautobot/issues/9450) - Added an expand button on object list rows that reveals an overview of the object's fields without leaving the list.
- [#9455](https://github.com/nautobot/nautobot/issues/9455) - Added `ConditionTypeChoices`.
- [#9455](https://github.com/nautobot/nautobot/issues/9455) - Added `ConditionRow` (preset and raw-expression rows), expression compilation and `check()` to the internal `nautobot.extras.conditions` package.
- [#9462](https://github.com/nautobot/nautobot/issues/9462) - Enhanced the `ExportObjectList` system Job to apply the launching list view's sort order, including a saved view's stored `sort_order`, in addition to its filters.
- [#9462](https://github.com/nautobot/nautobot/issues/9462) - Added a `nautobot-server export_objects` management command that runs the `ExportObjectList` Job locally, for development and manual testing of the export pipeline.
- [#9462](https://github.com/nautobot/nautobot/issues/9462) - Added `NON_FILTER_PARAMS` and `resolve_filter_params()` to `nautobot.apps.utils`, for Apps that need to resolve the filters a list view has applied the way Nautobot's own list views resolve them.
- [#9468](https://github.com/nautobot/nautobot/issues/9468) - Added `ComplexityCostRateLimitingMiddleware` to instrument request complexity costs into response header.
- [#9469](https://github.com/nautobot/nautobot/issues/9469) - Added the `CHANGELOG_SKIP_UNCHANGED_SAVES` setting, which can be set to `False` to keep recording change records for saves that modify none of an object's field values, as Nautobot did before 3.3.0.
- [#9469](https://github.com/nautobot/nautobot/issues/9469) - Exposed `event_topic_has_subscriber()` in `nautobot.apps.events`, which reports whether any registered event broker would receive a given topic, so that an App can skip building a payload that nothing would consume.
- [#9501](https://github.com/nautobot/nautobot/issues/9501) - Added a "Fields to Export" picker to the export dialog and to the `Export Object List` Job's own form, for checking the specific fields to export - including fields of related objects, such as a device's manufacturer, and each custom field - and dragging them into the order the columns should appear in.
- [#9501](https://github.com/nautobot/nautobot/issues/9501) - Added a "Match the list view" button to that picker, which fills the selection in with the columns the list view is displaying, in the order it displays them - those of the saved view in use, else your own table configuration, else the table's defaults - so they can be reviewed and adjusted before the export runs. A related-object-count column is carried across as the relation it counts, where an export can emit that relation; any column with no exportable equivalent is named rather than quietly dropped.
- [#9501](https://github.com/nautobot/nautobot/issues/9501) - Added a download button to the export progress dialog, offering the exported file as soon as the export finishes.
- [#9501](https://github.com/nautobot/nautobot/issues/9501) - Added support for a Job variable's form field to be configured from the rest of the Job form, through a `configure_for_form()` method, so that an App can offer a variable whose choices depend on what another variable is set to.
- [#9513](https://github.com/nautobot/nautobot/issues/9513) - Added a `conditions` field to webhooks and job hooks.
- [#9513](https://github.com/nautobot/nautobot/issues/9513) - Added a condition preset catalog endpoint at `/api/extras/condition-presets/`, so a client building condition rows reads the available presets and their parameters.
- [#9521](https://github.com/nautobot/nautobot/issues/9521) - Added evaluation of conditions on webhooks and job hooks, so an action that carries conditions now runs only for the changes those conditions accept.
- [#9521](https://github.com/nautobot/nautobot/issues/9521) - Added an error log entry naming the action and the condition when a condition cannot be evaluated. The action does not run for that change.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Added `nautobot.apps.utils.mock_wsgi_request` helper function.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Added JSON and YAML support to the `Import Objects` system Job, which previously accepted CSV only. The format is auto-detected from the file extension or content, or can be selected explicitly.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Added support for importing a file that declares its own `model`, in which case the content type need not be specified. A file that declares a different model than the one requested is refused.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Added a `nautobot-server import_objects` management command, which runs the `Import Objects` Job locally.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Added a `ScriptVariable.default` attribute, recording the `default=` a Job variable was declared with.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Added `APIViewTestCases.CreateObjectViewTestCase.test_recreate_object_document`, a generic per-model check that an object exported to the JSON/YAML document format can be imported back from it.
- [#9542](https://github.com/nautobot/nautobot/issues/9542) - Added row selection and bulk edit helpers (`select_row`, `click_edit_selected`, `expect_bulk_edit_count`, `get_bulk_edit_pks`, `apply_bulk_edit`) to `nautobot.playwright.list_page.ListPage`.
- [#9543](https://github.com/nautobot/nautobot/issues/9543) - Added a `searchable` attribute to nav menu items, so they can be excluded from the global search bar's model filters.
- [#9547](https://github.com/nautobot/nautobot/issues/9547) - Added in-place updates to the `Import Objects` system Job: records that match an existing object, by default on its natural key, update that object instead of creating a new one.
- [#9547](https://github.com/nautobot/nautobot/issues/9547) - Added a `Meta.import_match_fields` attribute for REST API serializers, declaring the match fields of a model whose natural key isn't spelled in the serializer's own fields, and declared it for IP addresses (`namespace`, and `address` matched on its host alone), IP address ranges (`namespace`, `start_address`) and prefixes (`prefix`, `namespace`).
- [#9547](https://github.com/nautobot/nautobot/issues/9547) - Added support for `IPAddressRange.objects.filter(start_address=..., end_address=...)` and the equivalent `exclude()`, as with `IPAddress.objects.filter(address=...)`.
- [#9558](https://github.com/nautobot/nautobot/issues/9558) - Added `get_all_saved_views_for_user` to `nautobot.apps.views`.
- [#9559](https://github.com/nautobot/nautobot/issues/9559) - Added request duration and db duration metrics to Prometheus.
- [#9559](https://github.com/nautobot/nautobot/issues/9559) - Added rest complexity cost rate limiting metrics to Prometheus.
- [#9561](https://github.com/nautobot/nautobot/issues/9561) - Added a Conditions section to the webhook and job hook edit forms, and a Conditions panel to their detail views.
- [#9561](https://github.com/nautobot/nautobot/issues/9561) - Added `ColorSelectMultiple` to `nautobot.apps.forms`, a `ColorSelect` for a field that holds several colors at once.
- [#9562](https://github.com/nautobot/nautobot/issues/9562) - Added optional `depth`, `depth_unit`, `weight` and `weight_unit` fields to the Device Type model.
- [#9562](https://github.com/nautobot/nautobot/issues/9562) - Added optional `weight` and `weight_unit` fields to the Module Type model.
- [#9562](https://github.com/nautobot/nautobot/issues/9562) - Added the new depth and weight fields to the single-record YAML/JSON import and export of Device Types and Module Types, which follow the devicetype-library format.
- [#9562](https://github.com/nautobot/nautobot/issues/9562) - Added `WeightUnitChoices` to `nautobot.apps.choices`.
- [#9571](https://github.com/nautobot/nautobot/issues/9571) - Added a `job_form` block to the `extras/htmx/job_form_modal.html` template.
- [#9574](https://github.com/nautobot/nautobot/issues/9574) - Added the `contains` operator for a condition on a many-valued field such as tags.
- [#9584](https://github.com/nautobot/nautobot/issues/9584) - Added Custom Fields in conditions selects.
- [#9588](https://github.com/nautobot/nautobot/issues/9588) - Added support for passing a file object as the `content` of `Job.create_file()`.
- [#9594](https://github.com/nautobot/nautobot/issues/9594) - Added the ability to favorite any page.
- [#9602](https://github.com/nautobot/nautobot/issues/9602) - Added the `NAUTOBOT_RATE_LIMITING_CUSTOM_COMPLEXITY_COST_ESTIMATION_FUNCTION` setting, allowing a deployment to replace Nautobot's built-in rate limiting complexity cost estimation with its own function.
- [#9605](https://github.com/nautobot/nautobot/issues/9605) - Added `DetailPage.click_edit()`, `ListPage.select_all_rows()`, `ListPage.select_all_matching()`, `ListPage.assign_all_matching_to_group()` and the `restore_page_size` fixture to `nautobot.playwright`.
- [#9615](https://github.com/nautobot/nautobot/issues/9615) - Added `ObjectFormPage`, `create_object.track()`, and the `created_location`, `created_device_type` and `created_role` fixtures to `nautobot.playwright`.
- [#9671](https://github.com/nautobot/nautobot/issues/9671) - Added `nautobot.playwright.accessibility.assert_no_accessibility_violations()` and the `axe_core_on_load` fixture for axe-core scans in Playwright tests.
- [#9704](https://github.com/nautobot/nautobot/issues/9704) - Added an "Import Mode" input ("Create/Update", "Create Only", or "Update Only") to the Import Objects system Job, and a matching `--mode` option to `nautobot-server import_objects`.
- [#9704](https://github.com/nautobot/nautobot/issues/9704) - Added a `can_import` filter to the content types REST API endpoint.
- [#9729](https://github.com/nautobot/nautobot/issues/9729) - Added sticky table headers to object list views.
- [#9740](https://github.com/nautobot/nautobot/issues/9740) - Added `export` and `import` model features and `is_exportable_model` and `is_importable_model` class attributes on `BaseModel`, which a model can set to `False` to opt out of support by the "Export Object List" and "Import Objects" system Jobs respectively.
- [#9740](https://github.com/nautobot/nautobot/issues/9740) - Added `FeatureQuery.includes()` method to check whether a given model supports a given feature.
- [#9753](https://github.com/nautobot/nautobot/issues/9753) - Added a search field to the object embedded search form.
- [#9754](https://github.com/nautobot/nautobot/issues/9754) - Added the `namespace` field to IP Address and IP Address Range REST API responses; it was previously accepted on create but not returned.
- [#9754](https://github.com/nautobot/nautobot/issues/9754) - Added the `namespace` property to the IP Address and IP Address Range models.
- [#9754](https://github.com/nautobot/nautobot/issues/9754) - Added the `translate_import_match_field_and_value_to_database_lookup()` serializer method, which an app's serializer can override to control how an import looks up existing records from a given match field.
- [#9754](https://github.com/nautobot/nautobot/issues/9754) - Added the `Meta.related_field_query_paths` serializer option, mapping a related field that exists only on the serializer to the database path it is reached by, for export and import matching.
- [#9754](https://github.com/nautobot/nautobot/issues/9754) - Added the `Meta.derived_fields_omitted_from_default_export` serializer option, listing fields that an export leaves out unless they are explicitly selected.
- [#9778](https://github.com/nautobot/nautobot/issues/9778) - Added `htmx_only` optional kwarg for use by `NautobotViewSetMixin` actions that only respond positively to HTMX requests.

### Changed in v3.3.0a1

- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Changed Virtual Device Context primary IP validation to require that the IP address be assigned to one of the interfaces assigned to the Virtual Device Context, rather than to any of the parent Device's interfaces, and to also permit the NAT outside address of such an IP address.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Changed the "Assigned" column of the IP Address list view to also indicate IP addresses designated as the primary IP of a Device, Virtual Machine, or Virtual Device Context.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Changed the validation of Device, Virtual Machine, and Virtual Device Context primary IP addresses to permit a primary IP that is not assigned to any interface and is unchanged from its saved value, regardless of `PRIMARY_IP_REQUIRES_INTERFACE_ASSIGNMENT`.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Changed the IP Address merge tool to abort with an error, rather than complete, if the merged IP address would not be a valid primary IP for the Devices, Virtual Machines, and Virtual Device Contexts using the merged IP addresses as their primary IP.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Changed IP address to interface assignment validation to reject assigning an IP address to an interface that does not belong to the Device, Virtual Machine, or Virtual Device Context using it as a primary IP without an interface assignment.
- [#9402](https://github.com/nautobot/nautobot/issues/9402) - Changed Django messages to render as toasts by default instead of alerts.
- [#9408](https://github.com/nautobot/nautobot/issues/9408) - Changed the format of CSV exports produced by `ExportObjectList` system Job to include a header comment containing metadata.
- [#9408](https://github.com/nautobot/nautobot/issues/9408) - Changed CSV exports to include more many-to-many fields by default.
- [#9408](https://github.com/nautobot/nautobot/issues/9408) - Changed the `ExportObjectList` system Job `export_format` parameter to distinguish between `yaml` (the new generic YAML export format) and `devicetype_library` (the custom YAML format used specifically for DeviceType and ModuleType interoperability with the [`devicetype-library` repository](https://github.com/nautobot/devicetype-library/)). Previously running the Job with `export_format="yaml"` would generate the latter format, now it generates the new format instead.
- [#9408](https://github.com/nautobot/nautobot/issues/9408) - Added database query optimizations to the `ExportObjectList` system Job to improve performance of exports.
- [#9416](https://github.com/nautobot/nautobot/issues/9416) - Changed JSON/YAML export of many-to-many fields to nest each member's related-object keys (`software_version: {version: ...}`) instead of flattening them (`software_version__version: ...`), matching how other related objects are exported.
- [#9469](https://github.com/nautobot/nautobot/issues/9469) - Changed saving an object that modifies none of its fields to no longer create a change record, and to no longer trigger webhooks, job hooks, or events. The object's `last_updated` timestamp is still written.
- [#9469](https://github.com/nautobot/nautobot/issues/9469) - Changed the `prechange` snapshot in webhook and event payloads to be generated from the stored database row at the time of the save, instead of being retrieved from the object's previous ObjectChange record.
- [#9501](https://github.com/nautobot/nautobot/issues/9501) - Changed the "Export to file" action on object list views to open a dialog in which the export format and the fields to export can be selected, in place of the previous one-click "Export as CSV" and "Export as YAML" entries.
- [#9501](https://github.com/nautobot/nautobot/issues/9501) - Changed the "Export to file" action to be disabled, with an explanatory tooltip, for users who cannot run the "Export Object List" Job, or when that Job is disabled.
- [#9514](https://github.com/nautobot/nautobot/issues/9514) - Changed multiple custom links to be collected into a single dropdown menu.
- [#9514](https://github.com/nautobot/nautobot/issues/9514) - Changed custom link buttons to display a link icon.
- [#9516](https://github.com/nautobot/nautobot/issues/9516) - Changed `ComplexityCostRateLimitingMiddleware` to persist rate limit budget in Redis
- [#9516](https://github.com/nautobot/nautobot/issues/9516) - Renamed `NAUTOBOT_RATE_LIMITING_LIMIT` to `NAUTOBOT_RATE_LIMITING_REST_BUDGET`
- [#9517](https://github.com/nautobot/nautobot/issues/9517) - Lightened borders, dividers, and navigation menu links hover highlight in dark mode.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Changed the `Import Objects` system Job to reject data containing unrecognized fields, including unrecognized `cf_<key>` custom fields, rather than silently ignoring them. Fields that Nautobot generates rather than stores, such as `display` and `object_type`, continue to be accepted and ignored so that an exported file re-imports unchanged.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Changed the object-list "Import" button to read "Import from File", the Job now accepting more than CSV.
- [#9543](https://github.com/nautobot/nautobot/issues/9543) - Excluded the following nav menu items from the global search bar's model filters: Apps Marketplace, Installed Apps, Device Constraints, IP Address Assignments, Wireless Controllers and (Wireless) Device Groups.
- [#9543](https://github.com/nautobot/nautobot/issues/9543) - Renamed the Virtualization "Interfaces" nav menu item to "VM Interfaces".
- [#9547](https://github.com/nautobot/nautobot/issues/9547) - Changed exported `match_fields` metadata to name the object's own fields rather than lookups into related objects, for example `match_fields=manufacturer model` for device types rather than `match_fields=manufacturer__name model`.
- [#9547](https://github.com/nautobot/nautobot/issues/9547) - Changed CSV import, including via the REST API, to treat a related object whose every column reads `NoObject` as null, so that updating an object from such a row clears the relation rather than leaving it unchanged.
- [#9547](https://github.com/nautobot/nautobot/issues/9547) - Changed the `Import Objects` system Job to update, rather than fail on, records that match an existing object, including when no match fields are given. The Job now also returns the counts of created, updated and unchanged objects, and the match fields it used.
- [#9562](https://github.com/nautobot/nautobot/issues/9562) - Renamed the REST API OpenAPI schema component for the Rack `outer_unit` choices from `OuterUnitEnum` to `RackDimensionUnitChoices`, as the same choices now also apply to the Device Type `depth_unit` field.
- [#9571](https://github.com/nautobot/nautobot/issues/9571) - Changed the "Import from file" action on object list views to open the `Import Objects` Job in a dialog.
- [#9571](https://github.com/nautobot/nautobot/issues/9571) - Changed the "Import from file" action to be disabled for users who cannot run the `Import Objects` Job, or when that Job is disabled.
- [#9571](https://github.com/nautobot/nautobot/issues/9571) - Changed the `job_import_button` template tag to require the template context.
- [#9576](https://github.com/nautobot/nautobot/issues/9576) - Changed the default placeholder for dropdown menus from `---------` to a single em-dash.
- [#9587](https://github.com/nautobot/nautobot/issues/9587) - Changed the "Fields to Export" picker so that checking a related object selects the fields that identify it, then all of its fields, then none; added a "Natural key" option where those fields are not all listed, and an "All custom fields" option.
- [#9601](https://github.com/nautobot/nautobot/issues/9601) - Changed webhooks and job hooks to allow more than one hook with the same content type, the same target (payload URL or Job) and a common action. Previously the second such hook was refused with "A webhook already exists" or "A job hook already exists".
- [#9621](https://github.com/nautobot/nautobot/issues/9621) - Changed the styling of expandable table rows.
- [#9670](https://github.com/nautobot/nautobot/issues/9670) - Added a filter box to the Swagger UI REST API documentation page for filtering endpoints by path.
- [#9704](https://github.com/nautobot/nautobot/issues/9704) - Changed object list views and the Import Objects Job form to offer importing to users with either of `add` or `change` permission.
- [#9710](https://github.com/nautobot/nautobot/issues/9710) - Changed the API Tokens view to partially obscure displayed token keys.
- [#9740](https://github.com/nautobot/nautobot/issues/9740) - Changed the "Import Objects" and "Export Object List" system Jobs to only accept content-types for Nautobot core and App models (`BaseModel` subclasses), plus `auth.Group` and (for export only) `contenttypes.ContentType`, rather than any installed model such as those provided by `django-celery-beat` or `django-constance`.
- [#9740](https://github.com/nautobot/nautobot/issues/9740) - Changed object list views to omit the "Import" or "Export" button for models that do not support import or export respectively.
- [#9754](https://github.com/nautobot/nautobot/issues/9754) - Changed the export of IP Addresses and IP Address Ranges to leave out their parent Prefix unless it is explicitly selected, as it is determined by their Namespace and address, so that an exported file can still be imported after the parent Prefix changes.
- [#9754](https://github.com/nautobot/nautobot/issues/9754) - Changed `assertInstanceEqual()` to compare a model instance returned by a non-field attribute, such as a property, by its primary key, as it already compares foreign key fields.
- [#9761](https://github.com/nautobot/nautobot/issues/9761) - Improved the hover and focus appearance of tag links.

### Deprecated in v3.3.0a1

- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Deprecated the `VirtualDeviceContext.validate_primary_ips()` method; primary IP validation is performed by `VirtualDeviceContext.clean()`.
- [#9754](https://github.com/nautobot/nautobot/issues/9754) - Deprecated the `_namespace` property of the IP Address and IP Address Range models in favor of the new `namespace` property.

### Removed in v3.3.0a1

- [#9576](https://github.com/nautobot/nautobot/issues/9576) - Removed default `placeholder` text identical to the form-field `label` from most forms. Form fields with explicitly specified `placeholder` values are unaffected.
- [#9601](https://github.com/nautobot/nautobot/issues/9601) - Removed the `Webhook.check_for_conflicts()` and `JobHook.check_for_conflicts()` class methods.
- [#9671](https://github.com/nautobot/nautobot/issues/9671) - Removed `SeleniumTestCase.assertNoAccessibilityViolations()`. Playwright tests call `nautobot.playwright.accessibility.assert_no_accessibility_violations()` instead.

### Fixed in v3.3.0a1

- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Fixed an exception when removing an IP address from an interface on a module that is not installed in a Device.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Fixed a Virtual Device Context's primary IP not being cleared when the IP address is removed from the Virtual Device Context's interfaces.
- [#4138](https://github.com/nautobot/nautobot/issues/4138) - Fixed the IP Address merge tool clearing, rather than updating, the primary IP of Virtual Device Contexts using one of the merged IP addresses.
- [#9111](https://github.com/nautobot/nautobot/issues/9111) - Fixed duplication of form fields when a NautobotUIViewSet-based embedded "create" modal failed form validation.
- [#9111](https://github.com/nautobot/nautobot/issues/9111) - Fixed an exception being raised when viewing the detail view of an IPAddress with a null `parent`.
- [#9416](https://github.com/nautobot/nautobot/issues/9416) - Fixed CSV export of many-to-many fields whose values contain a comma, double-quote, or newline; such values are now quoted so they can be imported correctly.
- [#9416](https://github.com/nautobot/nautobot/issues/9416) - Fixed CSV import of a many-to-many column exported for related objects that are identified by more than one field, such as a Device's software image files.
- [#9448](https://github.com/nautobot/nautobot/issues/9448) - Fixed representation of nested UUIDs in object-list exports from MySQL.
- [#9462](https://github.com/nautobot/nautobot/issues/9462) - Fixed the `ExportObjectList` system Job discarding a saved view's stored filters when the query string carried only non-filter parameters, such as `sort` or `page`, exporting every object instead of the view's own. Saved-view filters are now resolved exactly as `ObjectListView` resolves them.
- [#9462](https://github.com/nautobot/nautobot/issues/9462) - Fixed the `ExportObjectList` system Job treating a list view's own query parameters as filters, such as `expanded_subtree` on the Prefix and Device list views. An export launched from such a view discarded the saved view's filters; the Job now takes the set of non-filter parameters from the launching view.
- [#9462](https://github.com/nautobot/nautobot/issues/9462) - Fixed the `ExportObjectList` system Job failing to export a content type that has no filterset, or whose model is a plain Django model rather than a Nautobot one - `auth | group` and `contenttypes | content type` are both. Object permissions continue to be applied to these exports, and filters that cannot be applied for want of a filterset now fail the Job with an explanatory message rather than being silently ignored.
- [#9462](https://github.com/nautobot/nautobot/issues/9462) - Fixed the `ExportObjectList` system Job raising an unhandled exception, rather than reporting a clear error, when asked to export a content type whose model no longer exists.
- [#9469](https://github.com/nautobot/nautobot/issues/9469) - Fixed a slow memory leak in change logging, where the captured pre-change state of an object was retained for the lifetime of the worker process instead of the request that captured it.
- [#9514](https://github.com/nautobot/nautobot/issues/9514) - Fixed the "New window" option on custom links having no effect.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Fixed Job `BooleanVar` variables declared with `default=True` (such as `ImportObjects.roll_back_if_error`) being received as `False` when omitted from a REST API job-run request.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Fixed the `Import Objects` system Job being unable to import models whose serializer takes the owning user from the request, such as Tokens and Saved Views; the Job now deserializes under a request carrying the user who ran it.
- [#9524](https://github.com/nautobot/nautobot/issues/9524) - Fixed the export field picker's "Match the list view" button appearing to do nothing for a content type that has no list view, such as `users | token`; it now says so rather than returning an empty selection.
- [#9547](https://github.com/nautobot/nautobot/issues/9547) - Fixed the `Import Objects` system Job failing, before importing anything, for object types whose manager doesn't support object permissions, such as users.
- [#9554](https://github.com/nautobot/nautobot/issues/9554) - Fixed spurious change-log entries being recorded when clearing a many-to-many field (such as an interface's tagged VLANs or a VRF's assigned devices) that was already empty.
- [#9576](https://github.com/nautobot/nautobot/issues/9576) - Fixed incorrect widget for the `type` field when creating/editing Prefixes.
- [#9587](https://github.com/nautobot/nautobot/issues/9587) - Fixed an export field selection naming a related object reached through another one, such as `device_type__manufacturer`, exporting that object's ID instead of the fields that identify it.
- [#9588](https://github.com/nautobot/nautobot/issues/9588) - Fixed the `ExportObjectList` system Job running out of memory when exporting large numbers of records.
- [#9642](https://github.com/nautobot/nautobot/issues/9642) - Fixed webhooks and job hooks accepting a condition on a field path that cannot be referenced in a condition for their content types, such as `location.parent.name` or a deleted custom field or unknown field.
- [#9670](https://github.com/nautobot/nautobot/issues/9670) - Fixed the Redoc REST API documentation page loading the Redocly logo from an external CDN; the logo is now bundled with Nautobot's static files.
- [#9746](https://github.com/nautobot/nautobot/issues/9746) - Fixed navbar favorites accepting external links and malformed data.
- [#9754](https://github.com/nautobot/nautobot/issues/9754) - Fixed the REST API ignoring a `namespace` given when updating an existing IP Address or IP Address Range. The object is now moved into that Namespace and its parent Prefix is resolved again within it, as the edit form already does.
- [#9761](https://github.com/nautobot/nautobot/issues/9761) - Fixed tag links, and the header's search help link,  being too small to satisfy the WCAG 2.2 pointer target minimum.
- [#9763](https://github.com/nautobot/nautobot/issues/9763) - Fixed exported Job console log timestamps not being rendered in the requesting user's configured timezone.

### Dependencies in v3.3.0a1

- [#9315](https://github.com/nautobot/nautobot/issues/9315) - Updated dependency `prometheus-client` to `>=0.26.0,<0.27`.
- [#9518](https://github.com/nautobot/nautobot/issues/9518) - Updated dependency `django-silk` to `>=5.6.0,<5.7`.
- [#9518](https://github.com/nautobot/nautobot/issues/9518) - Updated dependency `emoji` to `>=2.16.0,<2.17`.
- [#9518](https://github.com/nautobot/nautobot/issues/9518) - Updated dependency `mysqlclient` to `>=2.3.0,<2.4`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated dependency `Markdown` to `>=3.11.2,<3.12`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated optional dependency `django-auth-ldap` to `>=5.4.0,<5.5`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated dependency `django-constance` to `>=4.5.0,<4.6`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated dependency `django-filter` to `>=26.2,<26.3`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated dependency `django-tree-queries` to `>=0.28.0,<0.29`.
- [#9612](https://github.com/nautobot/nautobot/issues/9612) - Updated dependency `django-structlog` to `>=11.0,<11.1`.
- [#9612](https://github.com/nautobot/nautobot/issues/9612) - Updated dependency `kubernetes` to `>=37.0.1,<38`.
- [#9612](https://github.com/nautobot/nautobot/issues/9612) - Updated dependency `python-slugify` to `>=9.1.3,<9.2`.
- [#9670](https://github.com/nautobot/nautobot/issues/9670) - Replaced dependency `drf-spectacular-sidecar` with the `swagger-ui-dist` and `redoc` NPM packages, bundled into Nautobot's static files, for the Swagger UI and Redoc REST API documentation pages. Static files under `drf_spectacular_sidecar/` are no longer available to apps or custom templates.
- [#9670](https://github.com/nautobot/nautobot/issues/9670) - Updated Swagger UI to version 5.34.0.

### Documentation in v3.3.0a1

- [#9416](https://github.com/nautobot/nautobot/issues/9416) - Added initial documentation for CSV/JSON/YAML import/export functionality as enhanced in v3.3.
- [#9428](https://github.com/nautobot/nautobot/issues/9428) - Added documentation for the `humanize_duration` template filter.
- [#9448](https://github.com/nautobot/nautobot/issues/9448) - Added documentation for the `export_fields` parameter when exporting records to JSON, YAML, or CSV.
- [#9455](https://github.com/nautobot/nautobot/issues/9455) - Added [Conditions](../user-guide/feature-guides/conditions.md) documentation.
- [#9521](https://github.com/nautobot/nautobot/issues/9521) - Added documentation of conditions to the [Webhooks](../user-guide/platform-functionality/webhook.md) and [Job Hooks](../user-guide/platform-functionality/jobs/jobhook.md) pages.
- [#9521](https://github.com/nautobot/nautobot/issues/9521) - Documented what happens when a condition cannot be checked, in [Conditions](../user-guide/feature-guides/conditions.md).
- [#9576](https://github.com/nautobot/nautobot/issues/9576) - Added notes about form-field `placeholder` values and the use of Select2 widgets to the core developer documentation.
- [#9587](https://github.com/nautobot/nautobot/issues/9587) - Documented what an export contains when no fields are selected.
- [#9603](https://github.com/nautobot/nautobot/issues/9603) - Improved the conditions guide and removed the note about the dry run, which is not available yet.
- [#9638](https://github.com/nautobot/nautobot/issues/9638) - Added documentation for rate limiting.
- [#9638](https://github.com/nautobot/nautobot/issues/9638) - Added documentation for request performance measurements.

### Housekeeping in v3.3.0a1

- [#9111](https://github.com/nautobot/nautobot/issues/9111) - Refactored IPAddress model related UI views to use `NautobotUIViewSet`.
- [#9315](https://github.com/nautobot/nautobot/issues/9315) - Updated development dependency `django-debug-toolbar` to `~7.1.1`.
- [#9315](https://github.com/nautobot/nautobot/issues/9315) - Updated development dependency `time-machine` to `~3.4.0`.
- [#9409](https://github.com/nautobot/nautobot/issues/9409) - Moved the existing Selenium integration tests from `nautobot/<app>/tests/integration/` to `nautobot/<app>/tests/selenium/`.
- [#9457](https://github.com/nautobot/nautobot/issues/9457) - Fixed support for running parallel tests under Python 3.14.
- [#9457](https://github.com/nautobot/nautobot/issues/9457) - Changed the default development environment Python version from 3.13 to 3.14.
- [#9457](https://github.com/nautobot/nautobot/issues/9457) - Updated CI to use Python 3.14 for tests where applicable.
- [#9462](https://github.com/nautobot/nautobot/issues/9462) - Consolidated the duplicated `non_filter_params` declarations and `get_filter_params()` implementations in `ObjectListView`, `ObjectListViewMixin` and the `ExportObjectList` system Job into `nautobot.core.utils.requests.NON_FILTER_PARAMS` and `resolve_filter_params()`.
- [#9469](https://github.com/nautobot/nautobot/issues/9469) - Added `change_has_consumers()`, which answers whether any enabled webhook, job hook, or event broker would act on a given content type and action, so that work done only for those consumers can be skipped.
- [#9470](https://github.com/nautobot/nautobot/issues/9470) - Fixed omission of `pytest` and `playwright` Python packages from the Docker `dev` image.
- [#9479](https://github.com/nautobot/nautobot/issues/9479) - Moved Playwright login out of the auth fixture and into a helper with documentation for using it in a script.
- [#9511](https://github.com/nautobot/nautobot/issues/9511) - Changed Playwright browser contexts to send the `X-Disable-Debug-Toolbar` header, and the development configuration to keep Django-debug-toolbar off pages that carry it or when `NAUTOBOT_SHOW_DJDT_TOOLBAR` is set to a falsy value.
- [#9518](https://github.com/nautobot/nautobot/issues/9518) - Updated development dependency `faker` to `^40.40.0`.
- [#9518](https://github.com/nautobot/nautobot/issues/9518) - Updated development dependency `django-test-migrations` to `~1.7.0`.
- [#9519](https://github.com/nautobot/nautobot/issues/9519) - Updated development dependency `django-debug-toolbar` to `~8.0.0`.
- [#9519](https://github.com/nautobot/nautobot/issues/9519) - Updated development dependency `towncrier` to `~26.9.0` and simplified its configuration in `pyproject.toml`.
- [#9520](https://github.com/nautobot/nautobot/issues/9520) - Replaced the Device detail Selenium tests with Playwright tests and added a shared `DetailPage` page object for detail views.
- [#9529](https://github.com/nautobot/nautobot/issues/9529) - Added a Playwright `AuthenticationEnforcedTestCase` and moved the Django test-client view-authentication sweep into `test_views.py` as a unit test.
- [#9542](https://github.com/nautobot/nautobot/issues/9542) - Ported the radio profile bulk edit Selenium test to Playwright.
- [#9547](https://github.com/nautobot/nautobot/issues/9547) - Added support for `invoke tests --no-color` parameter.
- [#9557](https://github.com/nautobot/nautobot/issues/9557) - Replaced the Selenium computed-field tests with a Playwright `ComputedFieldsTestCase`, added tab helpers to the shared `DetailPage`, table-configuration helpers to the shared `ListPage`, and a shared `created_device` fixture.
- [#9562](https://github.com/nautobot/nautobot/issues/9562) - Fixed a nondeterministic ordering in the Object Metadata `assigned_object_type` filter test.
- [#9564](https://github.com/nautobot/nautobot/issues/9564) - Ported the Notes create and update tests from Selenium to Playwright and added `BasePage.expect_flash_message`.
- [#9605](https://github.com/nautobot/nautobot/issues/9605) - Replaced the Dynamic Group create and edit Selenium test with Playwright tests that verify the group's member count after refreshing its members.
- [#9605](https://github.com/nautobot/nautobot/issues/9605) - Ported the Selenium test for "Update Group Assignment for All" on a filtered device list to Playwright.
- [#9605](https://github.com/nautobot/nautobot/issues/9605) - Added a Celery worker to the Playwright CI job so that tests can run jobs started from the UI, such as Refresh Members.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated development dependency `coverage` to `~7.17.0`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated development dependency `djlint` to `~1.47.1`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated development dependency `mkdocs-material` to `~9.8.0`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated development dependency `playwright` to `~1.64.1`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated development dependency `pylint` to `~4.1.3`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated development dependency `pytest` to `~9.2.0`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated development dependency `pytest-playwright` to `~0.10.0`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated development dependency `ruff` to `~0.17.3`.
- [#9611](https://github.com/nautobot/nautobot/issues/9611) - Updated development dependency `time-machine` to `~3.6.0`.
- [#9612](https://github.com/nautobot/nautobot/issues/9612) - Updated development dependency `watchdog` to `~7.0.0`.
- [#9615](https://github.com/nautobot/nautobot/issues/9615) - Ported the Device create test from Selenium to Playwright.
- [#9620](https://github.com/nautobot/nautobot/issues/9620) - Added a Playwright test asserting the Power Utilization panel is not rendered on a device without power components.
- [#9630](https://github.com/nautobot/nautobot/issues/9630) - Added Playwright tests for the conditions editor on the webhook form.
- [#9647](https://github.com/nautobot/nautobot/issues/9647) - Changed the `playwright` dependency group back to optional, so that a plain `poetry install` works on platforms that Playwright does not publish a wheel for, such as Alpine.
- [#9651](https://github.com/nautobot/nautobot/issues/9651) - Set the toast autohide delay to 5 seconds.
- [#9671](https://github.com/nautobot/nautobot/issues/9671) - Replaced the Selenium accessibility tests with their Playwright equivalents, and made the `playwright-test` job a precondition of the `all-tests-passed` CI check.
- [#9774](https://github.com/nautobot/nautobot/issues/9774) - Updated CI tests to run with `--no-color` flag.
