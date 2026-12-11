# Nautobot v3.2

This document describes all new features and changes in Nautobot 3.2.

+**Security Note:** Several CVE fixes in this release introduce [Breaking Changes](#breaking-changes). These changes most commonly surface as unexpected `TypeError`, `AttributeError`, or `KeyError` responses for REST API and GraphQL clients.

## Upgrade Actions

### Administrators

#### Migrate Job Execution and Scheduled Jobs

This release introduces a behavioral change to job execution APIs. The `job_kwargs` parameter is now required for the following functions: `create_schedule`, `enqueue_job`, `execute_job` and `run_job_for_testing`.

Previously, job arguments could be omitted or passed implicitly. This behavior is deprecated and will be removed in a future release. A temporary backward-compatible fallback remains in place but will emit warnings when used.

Action Required:

1. Update all job invocations to explicitly pass `job_kwargs` (e.g `job_kwargs={}`)
2. Recreate all Scheduled jobs which has `kwargs=None`, because now may fail at runtime due to stricter validation.

!!! tip
    Treat any warnings `"Using deprecated **job_kwargs pattern, please instead switch to passing job_kwargs as a single parameter"` as indicators that your code should be updated to the new explicit pattern.

### App Developers

#### Review Device Component Lookups

The behavior of the [Device component `device` foreign key](#device-component-device-foreign-key) has been changed, such that components (Interface, etc.) belonging to a Module installed in a Device's Module Bay now automatically set each component's `device` foreign key to point to the Device, instead of leaving it as `NULL`/`None` as it was in previous Nautobot versions. As a result, queries such as `Device.interfaces.all()` will now return records that belong to child Modules as well as those that belong directly to the Device, whereas in previous versions this query would only return records that belong directly to the Device. In many cases the new behavior will be more desirable and more intuitive to App and Job authors, but maintainers of existing App and Job code should review their logic to identify possible impacts.

#### Migrate Cable Termination Queries

To support [breakout cables](../user-guide/feature-guides/breakout-cables.md), the association between a [`Cable`](../user-guide/core-data-model/dcim/cable.md) and its terminations has been re-implemented. The `cable` `ForeignKey` that previously existed on each `CableTermination` subclass (`Interface`, `FrontPort`, `RearPort`, `CircuitTermination`, `PowerPort`, etc.) has been removed in favor of a new [`CableToCableTermination`](../user-guide/core-data-model/dcim/cabletocabletermination.md) join model, exposed on each termination via the `cable_termination` reverse one-to-one relationship. App and Job code that queries or traverses cables may need to be updated.

**The `cable` attribute is preserved** as a read-only property on each termination instance (e.g. `interface.cable`), so attribute access continues to work. Assignments to `Cable.termination_a` / `Cable.termination_b` (and their `*_type` / `*_type_id` / `*_id` counterparts) on **unsaved** `Cable` instances also continue to work and are materialized into `CableToCableTermination` rows on save.

**ORM queries** filtering CableTermination subclasses by `cable` are automatically translated to the new `cable_termination__cable[...]` paths, emitting a `DeprecationWarning` for each. The following patterns are translated:

| Deprecated | Translated to |
|------------|---------------|
| `Interface.objects.filter(cable=...)` | `cable_termination__cable=...` |
| `.filter(cable=None)` | `cable_termination__isnull=True` |
| `.filter(cable_id=...)`, `.filter(cable__isnull=...)`, `.filter(cable__<lookup>=...)` | `cable_termination__cable...` equivalents |
| `.select_related("cable")`, `.select_related("cable__<field>")` | `cable_termination__cable...` equivalents |

The following patterns are **not** translated and will break — rewrite them explicitly:

| Not translated | Use instead |
|----------------|-------------|
| `Q(cable=...)` | `Q(cable_termination__cable=...)` |
| `.order_by("cable")` | `.order_by("cable_termination__cable")` |
| `.values("cable")` / `.values_list("cable")` | `cable_termination__cable` |

**Querying `Cable` by its terminations:** in the same way, the legacy `termination_a_type` / `termination_a_id` (and b-side) fields are no longer database columns on `Cable` — the terminations now live on the `terminations` (`CableToCableTermination`) relation. `Cable.objects` translates lookups using the old `*_type` / `*_id` names into the equivalent `terminations__...` join paths (constrained to connector 1 to match the properties), emitting a `DeprecationWarning` for each, so `Cable.objects.filter(...)`, `.get(...)`, and `.get_or_create(...)` continue to work for legacy callers. The `*_type` `ContentType` may be supplied either as a `ContentType` instance (`termination_a_type=<ct>`) or as an integer `ContentType` PK (`termination_a_type_id=<ct.pk>`). The lookup half is translated by the queryset and, for `get_or_create()`, the same kwargs flow through `Cable(...)` and are materialized into `CableToCableTermination` rows on save.

| Deprecated | Translated to |
|------------|---------------|
| `Cable.objects.get(termination_a_type=<ct>, termination_a_id=<pk>)` | `terminations__<fk>_id=<pk>` with `terminations__cable_end="A"` |
| `.get(termination_a_type_id=<ct.pk>, termination_a_id=<pk>)` (integer `ContentType` PK) | same as above |
| `.filter(termination_a_id=<pk>)` (no `_type` / `_type_id` given) | `<pk>` matched against every per-type termination FK |
| `Cable.objects.get_or_create(termination_a_type=..., termination_a_id=..., ...)` | lookup translated as above; creation flows through `Cable(...)` |

The following are **not** translated — rewrite them against the `terminations` relation explicitly:

| Not translated | Use instead |
|----------------|-------------|
| `Q(termination_a_id=...)`, `.order_by("termination_a_id")`, `.values("termination_a_id")` | `terminations__...` equivalents |
| transformed lookups, e.g. `.filter(termination_a_id__in=[...])` | `terminations__<fk>_id__in=[...]` with `terminations__cable_end="A"` |
| `.exclude(termination_a_id=..., termination_b_id=...)` combining **both** ends | separate `.exclude()` calls, or an explicit `terminations__...` `Q`. The shim applies each end independently (`exclude(A) AND exclude(B)`), which is **not** equivalent to negating the combined condition, because the A-side and B-side match different `CableToCableTermination` rows. Single-end `exclude()` is exact. |

!!! tip "Finding affected code with `pylint-nautobot`"
    With [`pylint-nautobot`](https://github.com/nautobot/pylint-nautobot) 1.1.0 or later installed, you can scan your own code for the patterns described above.
    These checks are static and do not require Nautobot 3.2 to be installed, so run them while you are still on Nautobot 3.1 or earlier to determine the work before you upgrade.

    Code that will **break** on Nautobot 3.2:

    ```bash
    pylint --rcfile=/dev/null --load-plugins=pylint_nautobot \
        --disable=all \
        --enable=nb-removed-cable-field,nb-removed-termination-a-b-field,nb-removed-cable-path-field,nb-removed-cable-peer-field,nb-readonly-cable-attribute,nb-termination-a-b-exclude-both-ends \
        --score=n --reports=n --output-format=parseable --recursive=y .
    ```

    Code that still works but is **deprecated**:

    ```bash
    pylint --rcfile=/dev/null --load-plugins=pylint_nautobot \
        --disable=all \
        --enable=nb-deprecated-cable-lookup,nb-deprecated-termination-a-b-lookup \
        --score=n --reports=n --output-format=parseable --recursive=y .
    ```

!!! warning
    Queries using `termination_[a|b]_[id|type]` **only match the first connector on each side of a Cable by design**. Code that needs to support any additional connectors on a breakout cable **must** use the new access patterns.

**Cable paths:** the private `_path` `ForeignKey` on `PathEndpoint` has been replaced with a `cable_paths` `GenericRelation` (resolving through `CablePath.origin`). The public `path`, `trace()`, and `connected_endpoint` accessors are unchanged. Rewrite any `_path__...` query usages as `cable_paths__...`; because this is now a multi-row reverse relation (one `CablePath` per breakout lane), `distinct()` is typically required on `filter()` / `count()` / `exclude()`.

**Other notes:**

- The private `_cable_peer`, `_cable_peer_type`, and `_cable_peer_id` cache fields have been removed from `CableTermination`. The public peer accessors (`get_cable_peer()`, REST `cable_peer` / `cable_peer_type`, GraphQL `cable_peer_*`) are unchanged; `get_cable_peer()` now accepts an optional `peer_connector` argument for breakout-lane-specific lookups.
- New helpers are available for working with multi-termination cables: `Cable.add_termination(termination, cable_end, connector=1)`, the typed many-to-many reverse accessors on `Cable` (`cable.interfaces`, `cable.front_ports`, etc.), the singular `cable_termination` reverse accessor on each termination, and `PathEndpoint.get_connected_endpoints()` (returning the resolved destinations of all cable paths, one per breakout lane).

## Release Overview

### Breaking Changes

#### REST API Permissions Enforcement on Related Objects

As a part of the fix for security advisory [GHSA-h8rv-c7c8-cvmx](https://github.com/nautobot/nautobot/security/advisories/GHSA-h8rv-c7c8-cvmx), the REST API now enforces object-level `view` permissions when traversing from a requested object to its related objects via the [`?depth` query parameter](../user-guide/platform-functionality/rest-api/overview.md#depth-query-parameter). At `?depth=1` and beyond, a related object that the requesting user does not have permission to view is no longer serialized in full, but is instead restricted to a brief representation containing only its `id`, `object_type`, `url`, and `display` values. See [REST API Object Permissions](../user-guide/platform-functionality/rest-api/object-permissions.md) for full details.

REST API clients operating with limited permissions may now receive the brief representation where a fully serialized related object was previously returned, client code that assumes the presence of other nested fields will typically surface this as a `TypeError`, `AttributeError`, or `KeyError`.

For example, consider a user with `view` permission on `Devices` but not on `Locations` requesting `GET /api/dcim/devices/<uuid>/?depth=1`. Previously, the device's location was serialized in full:

```json
{
    "name": "device1",
    "location": {
        "id": "8badf00d-0000-0000-0000-000000000000",
        "object_type": "dcim.location",
        "url": "https://nautobot.example.com/api/dcim/locations/8badf00d-0000-0000-0000-000000000000/",
        "name": "AMER",
        "description": "North and South America",
        "...": "..."
    }
}
```

Now, because the user lacks permission to view the Location, only the brief representation is returned:

```json
{
    "name": "device1",
    "location": {
        "id": "8badf00d-0000-0000-0000-000000000000",
        "object_type": "dcim.location",
        "url": "https://nautobot.example.com/api/dcim/locations/8badf00d-0000-0000-0000-000000000000/",
        "display": "AMER"
    }
}
```

Client code such as `response["location"]["name"]` that previously worked will now raise a `KeyError`. To restore the previous behavior, grant the requesting user `view` permission on the related model (in this example, `dcim.location`), with [constraints](../user-guide/platform-functionality/users/objectpermission.md) as appropriate. Alternatively, update the client code to tolerate the brief representation, for example by falling back to the `display` value or by retrieving the related object separately via its `url`.

#### GraphQL Permissions Enforcement on Related Objects

As a part of the fix for security advisory [GHSA-mfwj-pjgx-22v2](https://github.com/nautobot/nautobot/security/advisories/GHSA-mfwj-pjgx-22v2), GraphQL queries now enforce object-level `view` permissions when traversing the object graph into related models, not just at the root of the query. A query field resolving to a single related object now returns `null` if the user lacks permission to view that object, and a field resolving to a list of objects now includes only the objects the user is permitted to view. See [GraphQL Permissions Enforcement](../user-guide/platform-functionality/graphql.md#permissions-enforcement) for full details.

GraphQL clients operating with limited permissions may now receive `null` values or shorter lists where full data was previously returned. Client code that assumes a related object is present will typically surface as a `TypeError`, `AttributeError`, or `KeyError`.

For example, consider a user with `view` permission on `Devices` but not on `Locations` or `Interfaces` running the following query:

```graphql
query {
  devices {
    name
    location {
      name
    }
    interfaces {
      name
    }
  }
}
```

Previously, the related objects were returned in full:

```json
{
  "data": {
    "devices": [
      {
        "name": "device1",
        "location": {
          "name": "AMER"
        },
        "interfaces": [
          {"name": "Ethernet1"},
          {"name": "Ethernet2"}
        ]
      }
    ]
  }
}
```

Now, the single related object resolves to `null` and the list contains only viewable objects:

```json
{
  "data": {
    "devices": [
      {
        "name": "device1",
        "location": null,
        "interfaces": []
      }
    ]
  }
}
```

Client code such as `devices[0]["location"]["name"]` that previously worked will now raise a `TypeError`. To restore the previous behavior, grant the requesting user `view` permission on the related models (in this example, `dcim.location` and `dcim.interface`), with [constraints](../user-guide/platform-functionality/users/objectpermission.md) as appropriate. Alternatively, update the client code to handle `null` related objects and filtered lists.

#### Jinja2 Template Rendering Restrictions

As a part of the fix for security advisory [GHSA-6jmc-h6f2-46j4](https://github.com/nautobot/nautobot/security/advisories/GHSA-6jmc-h6f2-46j4), Nautobot's Jinja rendering of user-configurable Jinja2 templates (computed fields, custom links, webhooks, etc.) is now more restrictive. Jinja template snippets may no longer read arbitrary values from the Django `settings` object.

#### Cable Data Model Changes

To support breakout cables (see below), the way a [`Cable`](../user-guide/core-data-model/dcim/cable.md) associates to its terminations has changed. The `cable` `ForeignKey` previously present on each `CableTermination` (`Interface`, `FrontPort`, etc.) has been replaced by a new [`CableToCableTermination`](../user-guide/core-data-model/dcim/cabletocabletermination.md) join model, allowing a cable to have more than two terminations. Similarly, the `Cable.termination_a` and `Cable.termination_b` `GenericForeignKey` fields have been similarly migrated to use the reverse-foreign-key-relation `Cable.terminations` to `CableToCableTermination` records.

Backward-compatibility shims are provided for the most common access patterns (including ongoing support for the REST API and UI query parameters `?termination_a_type=`, `?termination_a_id=`, etc.), but App and Job authors who interact with cables programmatically may need to make updates to support the updated data model. See [Upgrade Actions for App Developers](#app-developers) above for details.

### Added

#### Breakout Cables

Nautobot now models [breakout cables](../user-guide/feature-guides/breakout-cables.md) — multi-lane cable assemblies where a single physical cable splits into multiple individual connections (for example a 400G QSFP-DD port broken out into 4×100G SFP lanes). A new [`CableType`](../user-guide/core-data-model/dcim/cabletype.md) model defines the physical structure of a cable (connectors per side, internal lanes, and the connector-to-lane mapping), and a [`Cable`](../user-guide/core-data-model/dcim/cable.md) assigned a breakout cable type may have more than two terminations, each recorded as a [`CableToCableTermination`](../user-guide/core-data-model/dcim/cabletocabletermination.md). Breakout cables are fully supported across the UI (cable type and cable forms, connection tables, SVG lane-mapping and trace diagrams), the REST API, and lane-aware cable path tracing. `Interface` records gain an optional [`breakout_position`](../user-guide/core-data-model/dcim/interface.md) field to map a subinterface to a position on its parent interface's breakout trunk connector.

#### Partially-Connected, Disconnected, and Repurposed Cables

A [`Cable`](../user-guide/core-data-model/dcim/cable.md) is no longer required to have both of its endpoints defined, and its terminations are no longer fixed at creation time. A cable may now be partially-connected (a termination on only one side, or on a subset of a breakout cable's connectors) or fully-disconnected (no terminations at all), and a cable's terminations may be added, changed, or removed after the cable is created — through the UI, the REST API, or programmatically — without deleting and recreating the cable.

#### IP Address Ranges

A new [`IPAddressRange`](../user-guide/core-data-model/ipam/ipaddressrange.md) model represents a contiguous span of IP addresses within a parent Prefix without needing to create an individual `IPAddress` record for each address in the span. Views include standard (list, detail, edit, delete), "IP Address Ranges" tab on the Prefix detail view, and inline rendering of ranges within the Prefix "IP Addresses" tab.

`IPAddress.clean()` now rejects addresses that fall within an "exclusive" range, `Prefix.clean()` rejects network edits that would orphan a contained range, and `Prefix.save()` reparents contained ranges to the closest fully containing Prefix. Prefix utilization calculations now account for IP address ranges when "mark as utilized" is set.

!!! tip
    Setting a range to "exclusive" may change your workflow — for example, you will no longer be able to create an IP address that falls within an exclusive IP address range. This is by design, but may be surprising if the implications of enabling exclusivity were not considered.

#### Job Cancel

Jobs that are actively running, pending a run, or abandoned, can now be cancelled from both the UI and REST API, with support for both Celery and Kubernetes jobs. You will now be able to see a Job Cancel button on the job result list and detail views (for jobs not in a terminal state.)

The "Cancel Job" action will perform slightly different actions depending on the current state of the job, all of which end up with the Job Result in a terminal state. For technical details refer to the documentation for [Job cancel](../user-guide/platform-functionality/jobs/job-cancel.md).

Job Cancel requires the `extras.run_job` permission; additionally, non-staff users with this permission may cancel only jobs they submitted, while staff users with this permission may cancel any user's jobs.

#### Homepage Stickiness

The homepage now saves the location and collapsing of each panel. You can re-arrange them to your liking, and see it the same on any browser. Additionally, when resizing your browser window, the panels will be automatically and sanely rearranged to four, three, two, or one column as appropriate.

#### Search Enhancements

The header search bar gains two distinct capabilities. First, model-name typeahead: as you type an `in:` phrase, matching model names are suggested (e.g. typing `in:dev` suggests `in:devices`). Second, once you begin searching, live results appear as you type, showing up to the first 10 matches.

#### Object Metadata UI

`ObjectMetadata` records can now be created, edited, and deleted directly through the web UI (previously read-only). Metadata is added from the parent object's **Metadata** tab, which opens a pre-filled create form. The value input adapts to the selected `MetadataType` data type, and detail/list views render values appropriately for each type — clickable links for URLs, parsed HTML for Markdown, pretty-printed JSON for JSON, etc. The primary intent is still that metadata is managed by integrations (SSoTs, REST API), but users with the appropriate permissions can now manage individual records through the UI.

#### Other Additions

- Computed Fields can now optionally be rendered as Markdown.
- A reusable `copy_button` template tag renders hover copy-to-clipboard buttons.
- Added opt-in support for OpenTelemetry traces, metrics, and logs, disabled by default.

### Changed

#### Cable Termination REST API

The [`Cable`](../user-guide/core-data-model/dcim/cable.md) REST API serializer adds a single `terminations` field keyed by side (`a`/`b`) and then by 1-indexed connector number, mirroring the physical structure of the cable. This field is writable on POST and PATCH, and uncabled connectors on breakout cables are surfaced as explicit `null` slots. The legacy `termination_a` / `termination_b` (and `*_type` / `*_id`) fields remain for backward compatibility and refer to connector 1 on each side. The nested `terminations` field is omitted from CSV exports; use the [`CableToCableTermination`](../user-guide/core-data-model/dcim/cabletocabletermination.md) endpoint for per-connector CSV detail.

#### Device Component Default Ordering

The default sort ordering of device-component models (Interface, Front Port, Rear Port, Module Bay, etc.) has been changed to group and sort records by their associated `device_id` (UUID) rather than by the associated device's `name`, as the prior behavior (requiring a join across database tables) performed poorly at high data scale. This change affects the default behavior of the following:

- `/dcim/interfaces/` UI list view (and `/dcim/front-ports/`, `/dcim/rear-ports/`, etc.)
- `/api/dcim/interfaces/` REST API list view (and `/api/dcim/front-ports/`, `/api/dcim/rear-ports/`, etc.)
- GraphQL query responses that invole listing any of these models

For the UI and REST API list views, if ordering by device name is desired, the prior behavior may be achieved by explicitly specifying a `?sort=device` query parameter when requesting these views, but users are encouraged to be aware of the performance implications of doing so.

#### Device Component `device` Foreign Key

When device components (Interface, Front Port, Rear Port, Module Bay, etc.) belong to a Module, and that Module is installed in a Module Bay belonging to a Device, the `device` foreign key on each such device component is now automatically set to point to the Device in question. This is a behavior change from previous Nautobot versions, in which the `device` foreign key would remain as `NULL`/`None` for device components belonging to a Module even when that Module was installed into a Device's Module Bay. This change was made to improve the performance and self-consistency of Device component lookups, such as the `Device.all_interfaces()` method and `Device.interfaces.all()` queryset manager.

#### Device Module Bays Tree View

The Device detail view "Module Bays" tab now supports a hierarchical view with asynchronous loading of each nested module level as you expand it. Optionally, you can expand or collapse all levels to show or hide the entire nested structure.

### Dependencies

As usual for Nautobot minor-version releases, 3.2.0 includes updates to many of Nautobot's dependencies, including in some cases major-version updates to these dependencies. These updates should generally be transparent to end users, but Apps relying on these dependencies may in turn require minor updates for compatibility.

<!-- pyml disable-num-lines 2 blanks-around-headers -->
<!-- towncrier release notes start -->

## v3.2.11 (2026-12-02)

### Security in v3.2.11

- [#9880](https://github.com/nautobot/nautobot/issues/9880) - Updated dependency `netutils` to `>=1.19.3,<2` to mitigate GHSA-pmc7-66pj-9r9q.
- [#9882](https://github.com/nautobot/nautobot/issues/9882) - Updated development NPM dependency `cross-spawn` to `7.1.2` to mitigate Windows-specific vulnerability CVE-2026-137199.
- [#9885](https://github.com/nautobot/nautobot/issues/9885) - Updated development NPM dependency `terser` to `5.51.4` to mitigate CVE-2026-140012.
- [#9888](https://github.com/nautobot/nautobot/issues/9888) - Updated dependency `social-auth-core` to `>=7.3.0,<7.4` to mitigate many security vulnerabilities.
- [#9888](https://github.com/nautobot/nautobot/issues/9888) - Updated dependency `social-auth-app-django` to `>=8.2.0,<8.3`.
- [#9894](https://github.com/nautobot/nautobot/issues/9894) - Updated dependency `django` to `>=5.2.20,<5.3` to mitigate multiple vulnerabilities.

### Changed in v3.2.11

- [#9888](https://github.com/nautobot/nautobot/issues/9888) - As a consequence of the update to `social-auth-core` 7.x, IdP-initiated SAML logins are now disabled by default. Administrators who wish to allow this feature must now explicitly set `SOCIAL_AUTH_SAML_ALLOW_IDP_INITIATED = True` in their `nautobot_config.py`.
- [#9890](https://github.com/nautobot/nautobot/issues/9890) - Updated marketplace manifest with upcoming 3.3 Release Cycle new apps: Lifecycle Planner, Custom Dashboards, Automated Topology, SSoT Enterprise, Agentic Governance, NautobotAI

### Fixed in v3.2.11

- [#9862](https://github.com/nautobot/nautobot/issues/9862) - Fixed bulk delete, bulk rename and bulk disconnect failing to apply when the selection included an object that the user does not have permission to delete or change.
- [#9865](https://github.com/nautobot/nautobot/issues/9865) - Fixed missing sidebar and tree icons caused by invalid CSS in the built stylesheet.
- [#9866](https://github.com/nautobot/nautobot/issues/9866) - Fixed the Device and Virtual Machine edit and detail pages running extra database queries for every interface IP assignment when building the primary IP choices.
- [#9893](https://github.com/nautobot/nautobot/issues/9893) - Fixed an `AttributeError` when rendering an object list view filtered by a multi-value filter, such as `/extras/object-changes/?time__lte=...`, whose filter form field accepts only a single value.

### Dependencies in v3.2.11

- [#9871](https://github.com/nautobot/nautobot/issues/9871) - Updated NPM dependency `bootstrap` to `^5.3.9`.
- [#9871](https://github.com/nautobot/nautobot/issues/9871) - Updated NPM dependency `graphql-ws` to `^6.4.3`.
- [#9872](https://github.com/nautobot/nautobot/issues/9872) - Updated dependency `pyyaml` to `>=6.0.4,<6.1`.
- [#9872](https://github.com/nautobot/nautobot/issues/9872) - Updated dependency `nh3` to `>=0.3.8,<0.4`.
- [#9872](https://github.com/nautobot/nautobot/issues/9872) - Updated dependency `regex` to `>=2026.11.30`.

### Housekeeping in v3.2.11

- [#9838](https://github.com/nautobot/nautobot/issues/9838) - Enhanced the `prepare_release` GitHub workflow to allow explicitly providing a previous tag to compare against.
- [#9838](https://github.com/nautobot/nautobot/issues/9838) - Fixed the `prepare_release` GitHub workflow not bumping the version when creating a prerelease. It still skips bumping the version **if** the version is a non-"0" prerelease number **and** a corresponding GitHub release tag doesn't already exist.
- [#9859](https://github.com/nautobot/nautobot/issues/9859) - Updated the `pypa/gh-action-pypi-publish` action used in publishing releases to PyPI to v1.14.3.
- [#9871](https://github.com/nautobot/nautobot/issues/9871) - Updated NPM development dependency `postcss` to `^8.5.34`.
- [#9871](https://github.com/nautobot/nautobot/issues/9871) - Updated NPM development dependency `postcss-loader` to `^8.2.2`.
- [#9872](https://github.com/nautobot/nautobot/issues/9872) - Updated development dependency `faker` to `^40.63.0`.
- [#9872](https://github.com/nautobot/nautobot/issues/9872) - Updated development dependency `mkdocstrings-python` to `~2.0.11`.
- [#9872](https://github.com/nautobot/nautobot/issues/9872) - Updated development dependency `pymarkdownlnt` to `~0.9.42`.

## v3.2.10 (2026-11-23)

### Security in v3.2.10

- [GHSA-f79c-pvw4-9rw3](https://github.com/nautobot/nautobot/security/advisories/GHSA-f79c-pvw4-9rw3) - Fixed the `connected-device` REST API endpoint to render the connected device in a brief `{id, object_type, url, display}` form when the requesting user does not have permission to view it.
- [GHSA-gfqr-fp2c-h495](https://github.com/nautobot/nautobot/security/advisories/GHSA-gfqr-fp2c-h495) - Fixed Custom Links rendering a target URL with a disallowed scheme (such as `javascript:`), which could execute script in the browser of a user who clicked the link.
- [GHSA-v8x2-8vhg-5vc3](https://github.com/nautobot/nautobot/security/advisories/GHSA-v8x2-8vhg-5vc3) - Fixed Git repository sync following a symbolic link that points outside the repository checkout, which could read a worker-local file and store its contents in records such as Export Templates or Config Contexts.
- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Updated NPM dependency `linkify-it` to `6.1.0` to mitigate several security vulnerabilities.
- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Updated NPM dependency `markdown-it` to `15.0.3` to mitigate multiple security vulnerabilities.
- [#9779](https://github.com/nautobot/nautobot/issues/9779) - Fixed the REST API job-run endpoint treating a string `dryrun` value such as `"false"` as truthy, which let a user bypass an applicable approval workflow and run a job immediately.
- [#9780](https://github.com/nautobot/nautobot/issues/9780) - Fixed user-authored Jinja2 templates (Custom Links, Job Buttons, etc.) being able to call several state-changing model methods, such as cancelling an approval workflow or triggering its scheduled-job callbacks.
- [#9781](https://github.com/nautobot/nautobot/issues/9781) - Fixed the object approval-workflow view displaying approval stages and responses that the user did not have permission to view.
- [#9793](https://github.com/nautobot/nautobot/issues/9793) - Fix VM Interface detail page showing information about untagged VLANs to users without VLAN view permission.
- [#9804](https://github.com/nautobot/nautobot/issues/9804) - Fixed a Saved View with a non-integer `pagination_count` or a non-object `config` causing a server error on list views it was applied to, and added validation that rejects such configuration when a Saved View is created or edited.
- [#9854](https://github.com/nautobot/nautobot/issues/9854) - Fixed approval workflow stage and approval workflow states being directly modifiable through the REST API, which allowed bypassing approval requirements.

### Added in v3.2.10

- [#9801](https://github.com/nautobot/nautobot/issues/9801) - Added the `window.nb.editor.create()` and `window.nb.editor.dispose()` JavaScript functions, allowing Apps to use the Monaco-based code and diff editor in content that is added to a page after it has loaded.
- [#9809](https://github.com/nautobot/nautobot/issues/9809) - Added the `DATABASE_HEALTH_CHECK_READ_ONLY` setting to run a read-only `SELECT 1` database health check without enabling maintenance mode.

### Changed in v3.2.10

- [GHSA-gfqr-fp2c-h495](https://github.com/nautobot/nautobot/security/advisories/GHSA-gfqr-fp2c-h495) - Changed Custom Link target URLs to only permit URL schemes listed in the `ALLOWED_URL_SCHEMES` setting (relative URLs are still allowed); a link whose rendered URL uses any other scheme, such as `javascript:`, is now rendered disabled.
- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Migrated the GraphiQL UI from GraphiQL v2.x to v5.x.
- [#9494](https://github.com/nautobot/nautobot/issues/9494) - Changed DistinctViewTabs to not render at all, if user lacks permission to view their content.
- [#9735](https://github.com/nautobot/nautobot/issues/9735) - Changed dynamic dropdowns in forms to sort choices by name by default for models whose default ordering groups records by a related object.
- [#9735](https://github.com/nautobot/nautobot/issues/9735) - Changed the Circuit dropdown in the Circuit Termination filter form to sort by circuit ID.
- [#9809](https://github.com/nautobot/nautobot/issues/9809) - Changed the read-only database health check (used in maintenance mode) to run `SELECT 1`, so it confirms that the database answers a query rather than only that it accepts a connection.

### Fixed in v3.2.10

- [#8702](https://github.com/nautobot/nautobot/issues/8702) - Fixed `parse_redis_connection()` producing an invalid Redis URL when `NAUTOBOT_REDIS_USERNAME` or `NAUTOBOT_REDIS_PASSWORD` contains URL-reserved characters such as `#`, `/`, `@` or `:`.
- [#8892](https://github.com/nautobot/nautobot/issues/8892) - Fixed the `audit_graphql_queries` management command failing with `AttributeError` because it called the nonexistent `ExecutionResult.to_dict()`, and made it report GraphQL syntax errors instead of crashing.
- [#9747](https://github.com/nautobot/nautobot/issues/9747) - Fixed live Job search results opening the Job detail page instead of the Run/Schedule page.
- [#9759](https://github.com/nautobot/nautobot/issues/9759) - Fixed an error when saving a Custom Field scope filter that filters by content type.
- [#9759](https://github.com/nautobot/nautobot/issues/9759) - Fixed Dynamic Group filters rejecting content type selections for models such as Role and Status.
- [#9763](https://github.com/nautobot/nautobot/issues/9763) - Fixed exported Job console log timestamps not being rendered in the requesting user's configured timezone.
- [#9788](https://github.com/nautobot/nautobot/issues/9788) - Fixed errors and change log entries with a null `id` and `url` when objects are deleted under deferred change logging, such as during a bulk edit.
- [#9807](https://github.com/nautobot/nautobot/issues/9807) - Fixed permission name preventing users to run Jobs from Job detail page
- [#9818](https://github.com/nautobot/nautobot/issues/9818) - Fixed scheduled Jobs being sent to a Job Queue's old name after the Job Queue was renamed.
- [#9818](https://github.com/nautobot/nautobot/issues/9818) - Fixed dry-runs of scheduled Jobs failing after the scheduled Job's Job Queue was renamed.
- [#9818](https://github.com/nautobot/nautobot/issues/9818) - Fixed scheduled Jobs being sent to a deleted Job Queue instead of the Job's default Job Queue.
- [#9820](https://github.com/nautobot/nautobot/issues/9820) - Fixed GraphQL queries for nested generic relations, such as `associated_contacts`, `associated_data_compliance`, and `associated_object_metadata`, performing two additional database queries for every related object.
- [#9821](https://github.com/nautobot/nautobot/issues/9821) - Fixed the embedded create and search buttons on object forms, whose accessible names included the icon character.
- [#9822](https://github.com/nautobot/nautobot/issues/9822) - Fixed embedded-action "Add" and "Search" button tooltips remaining visible after opening the modal.
- [#9847](https://github.com/nautobot/nautobot/issues/9847) - Fixed `run_job_for_testing()` and `create_job_result_and_run_job()` failing to run a job when a test passes a queryset for a `MultiObjectVar` or a model instance for an `ObjectVar`.

### Dependencies in v3.2.10

- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Updated NPM dependency `@graphiql/plugin-explorer` to `^5.1.5`.
- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Updated NPM dependency `graphiql` to `^5.4.0`.
- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Updated NPM dependency `graphql-ws` to `^6.4.2`.
- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Updated NPM dependency `react` to `^19.3.1`.
- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Updated NPM dependency `react-dom` to `^19.3.1`.
- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Removed NPM dependency `whatwg-fetch`.

### Housekeeping in v3.2.10

- [#9425](https://github.com/nautobot/nautobot/issues/9425) - Updated NPM development dependency `webpack` to `^5.112.2`.
- [#9783](https://github.com/nautobot/nautobot/issues/9783) - Fixed OpenTelemetry exporter tests leaking periodic metric reader threads throughout the rest of the test run.
- [#9789](https://github.com/nautobot/nautobot/issues/9789) - Added a CODEOWNERS file with the `nautobot/product-open-source` team as code owner.
- [#9820](https://github.com/nautobot/nautobot/issues/9820) - Split the GraphQL N+1 query test into one test class per app so that the parallel test runner can distribute it across processes.
- [#9835](https://github.com/nautobot/nautobot/issues/9835) - Patched `invoke.runners.bytes_to_read` to prevent a hang when running Invoke developer commands under Python 3.14 and later.
- [#9841](https://github.com/nautobot/nautobot/issues/9841) - Added optional `artifactory_username` and `artifactory_password` secrets to the upstream app testing workflow, so that apps with private Network to Code dependencies can install those dependencies.

## v3.2.9 (2026-11-09)

### Breaking Changes in v3.2.9

- [#9741](https://github.com/nautobot/nautobot/issues/9741) - Due to updating `social-auth-core` and `social-auth-app-django`, deployments that override the `SOCIAL_AUTH_PIPELINE` setting may need to update their configuration to add an entry for `"social_core.pipeline.social_auth.social_names"`. If this is not added, some SSO backends may no longer automatically populate the `first_name` and `last_name` fields when creating new User records in Nautobot.

### Security in v3.2.9

- [GHSA-h3qx-qrj8-q6wf](https://github.com/nautobot/nautobot/security/advisories/GHSA-h3qx-qrj8-q6wf) - Fixed a vulnerability in which the "Export Object List" system Job, and any other code that applied object permissions to API tokens, allowed a user to read the keys of other users' API tokens. Applying object permissions to tokens now always limits every user, including superusers, to their own tokens; staff users with the appropriate permissions can still manage all users' tokens in the Django admin interface.
- [GHSA-h3qx-qrj8-q6wf](https://github.com/nautobot/nautobot/security/advisories/GHSA-h3qx-qrj8-q6wf) - Changed the "Export Object List" and "Import Objects" system Jobs to refuse to export or import API tokens, as doing so would write token keys to a file that other users may be able to download.
- [GHSA-546w-cg72-vf5w](https://github.com/nautobot/nautobot/security/advisories/GHSA-546w-cg72-vf5w) - Fixed a bypass of the `sensitive_fields` control where a user-authored Jinja2 template could infer a sensitive field's value by filtering a queryset on it.
- [GHSA-w2v9-g37h-x98j](https://github.com/nautobot/nautobot/security/advisories/GHSA-w2v9-g37h-x98j) - Fixed a bypass of the `sensitive_fields` control where the `hyperlinked_object` and `hyperlinked_object_target_new_tab` template filters could read a sensitive field or private attribute of an object.
- [GHSA-w2v9-g37h-x98j](https://github.com/nautobot/nautobot/security/advisories/GHSA-w2v9-g37h-x98j) - Fixed a bypass of the `sensitive_fields` control where a user-authored Jinja2 template could read a sensitive field through a model or field method that reads a field by name, such as `serializable_value()`.
- [#9716](https://github.com/nautobot/nautobot/issues/9716) - Fixed the "Non-Racked Devices" table on the Rack detail view displaying devices that the user did not have permission to view.
- [#9741](https://github.com/nautobot/nautobot/issues/9741) - Updated dependency `social-auth-core` to `>=6.2.0,<6.3` to mitigate CVE-2026-115910.
- [#9751](https://github.com/nautobot/nautobot/issues/9751) - Fixed the circuit "Swap Terminations" view not enforcing the `circuits.change_circuittermination` permission or object-level permission constraints on the circuit terminations being modified.
- [#9764](https://github.com/nautobot/nautobot/issues/9764) - Updated dependency `django` to `>=5.2.19,<5.3` to mitigate multiple security vulnerabilities.
- [#9765](https://github.com/nautobot/nautobot/issues/9765) - Updated dependency `oauthlib` to 4.0.1 to mitigate CVE-2026-49272. As this is not a direct dependency, it will not auto-update when upgrading. Please be sure to upgrade your local environment.

### Added in v3.2.9

- [#9714](https://github.com/nautobot/nautobot/issues/9714) - Added the `PERSISTENT_CACHE_TIMEOUT` setting to optionally expire custom field, relationship, and similar caches that are otherwise only refreshed when their underlying data changes.

### Changed in v3.2.9

- [GHSA-w2v9-g37h-x98j](https://github.com/nautobot/nautobot/security/advisories/GHSA-w2v9-g37h-x98j) - Changed the `meta` filter in Jinja2 templates to return only the attributes that identify a model, such as `app_label` and `verbose_name`; any other `_meta` attribute now raises an error.
- [#9762](https://github.com/nautobot/nautobot/issues/9762) - Updated Marketplace entries for Apps no longer relevant in 3.2.

### Removed in v3.2.9

- [#9676](https://github.com/nautobot/nautobot/issues/9676) - Removed support for `--database` parameter from `nautobot-server generate_test_data` command, as it did not generally work correctly for non-default databases.

### Fixed in v3.2.9

- [#3146](https://github.com/nautobot/nautobot/issues/3146) - Added bulk rename/edit/delete buttons to the Interfaces panel on the Virtual Machine detail view, matching the Device detail view behavior.
- [#6475](https://github.com/nautobot/nautobot/issues/6475) - Fixed custom fields, relationships, and notes not being available when assigning an existing contact or team to an object.
- [#8497](https://github.com/nautobot/nautobot/issues/8497) - Added REST API validation that a device being installed in a device bay must be assigned to the same location and rack as the parent device, matching the existing UI behavior.
- [#9684](https://github.com/nautobot/nautobot/issues/9684) - Fixed long JSON and YAML values overflowing panels and tables, including exception messages on Job Result detail pages.
- [#9692](https://github.com/nautobot/nautobot/issues/9692) - Fixed the Device LLDP Neighbors tab issuing database queries for each cabled interface to render its connected endpoint.
- [#9714](https://github.com/nautobot/nautobot/issues/9714) - Fixed a race condition where persistent caches could stay stale indefinitely after their underlying data was changed while other requests were in flight.
- [#9730](https://github.com/nautobot/nautobot/issues/9730) - Fixed the "Data Compliance" tab not appearing on detail views that use a legacy HTML template, such as Module and Cable, and its page showing the object's main tab instead of its compliance results.
- [#9731](https://github.com/nautobot/nautobot/issues/9731) - Fixed incorrect positioning of bulk-action buttons in a small number of object-table panels.
- [#9758](https://github.com/nautobot/nautobot/issues/9758) - Fixed an unhandled exception in bulk-rename views resulting in an HTTP 500 error.
- [#9758](https://github.com/nautobot/nautobot/issues/9758) - Changed some leftover `print()` calls in custom field provisioning background tasks to proper logger `debug()` calls.
- [#9767](https://github.com/nautobot/nautobot/issues/9767) - Fixed the Job detail page not loading the code of a JOBS_ROOT or Git repository Job when the web worker serving the request had not yet imported it.
- [#9767](https://github.com/nautobot/nautobot/issues/9767) - Fixed a 500 error on the Job detail page for a Job with an overridden time limit when the Job's code could not be loaded. The default time limit is now shown as unknown.
- [#9767](https://github.com/nautobot/nautobot/issues/9767) - Fixed the Job detail page repeating "default is" for overridden fields on a Job that is not installed.

### Dependencies in v3.2.9

- [#9599](https://github.com/nautobot/nautobot/issues/9599) - Updated npm dependency `postcss` to `^8.5.32`.
- [#9705](https://github.com/nautobot/nautobot/issues/9705) - Dropped support for Python 3.10 as it has reached end-of-life.
- [#9741](https://github.com/nautobot/nautobot/issues/9741) - Updated dependency `social-auth-app-django` to `>=7.2.0,<7.3`.
- [#9744](https://github.com/nautobot/nautobot/issues/9744) - Updated dependency `django-tables2` to `>=3.0.1,<3.1`.
- [#9744](https://github.com/nautobot/nautobot/issues/9744) - Updated the set of `opentelemetry` dependencies to `>=1.45.2,<1.46` and `>=0.66b2,<0.67`.

### Documentation in v3.2.9

- [GHSA-w2v9-g37h-x98j](https://github.com/nautobot/nautobot/security/advisories/GHSA-w2v9-g37h-x98j) - Added guidance for App and core developers on writing Jinja2 template filters that do not bypass the template sandbox.
- [#9739](https://github.com/nautobot/nautobot/issues/9739) - Restructured App developer migration documentation to more clearly delineate v1-to-v2 guides from v2-to-v3 guides.

### Housekeeping in v3.2.9

- [#9676](https://github.com/nautobot/nautobot/issues/9676) - Fixed `nautobot-server test` execution potentially deleting or overwriting preexisting files in the development environment's `GIT_ROOT`, `MEDIA_ROOT`, and `STATIC_ROOT` directories.
- [#9676](https://github.com/nautobot/nautobot/issues/9676) - Fixed `nautobot-server generate_test_data` cached output file omitting data for non-static DynamicGroup members.
- [#9730](https://github.com/nautobot/nautobot/issues/9730) - Added a test that checks that the tabs of an object's detail view do not render the object's main detail template in place of their own content.
- [#9744](https://github.com/nautobot/nautobot/issues/9744) - Updated development dependency `faker` to `^40.44.0`.
- [#9744](https://github.com/nautobot/nautobot/issues/9744) - Updated development dependency `mkdocs-glightbox` to `~0.5.3`.
- [#9744](https://github.com/nautobot/nautobot/issues/9744) - Updated development dependency `mkdocstrings` to `~1.0.8`.
- [#9744](https://github.com/nautobot/nautobot/issues/9744) - Updated development dependency `mkdocstrings-python` to `~2.0.10`.
- [#9758](https://github.com/nautobot/nautobot/issues/9758) - Fixed and consolidated test case cleanup logic in OpenTelemetry test cases to avoid state leakage into other tests that could result in intermittent test failures.
- [#9768](https://github.com/nautobot/nautobot/issues/9768) - Fixed an intermittent failure in the `test_modal_rendered` integration test.

## v3.2.8 (2026-10-27)

### Security in v3.2.8

- [GHSA-gpjq-54xp-rrj5](https://github.com/nautobot/nautobot/security/advisories/GHSA-gpjq-54xp-rrj5) - Fixed a stored XSS vulnerability when rendering custom field labels and choice values on the Import Objects page.
- [GHSA-hjmc-4p4r-6fhx](https://github.com/nautobot/nautobot/security/advisories/GHSA-hjmc-4p4r-6fhx) - Fixed the `Import Objects` system Job allowing imported objects to reference related objects that the importing user did not have permission to view, which also revealed whether such objects existed.
- [GHSA-mqq2-g399-v4mp](https://github.com/nautobot/nautobot/security/advisories/GHSA-mqq2-g399-v4mp) - Fixed a stored XSS vulnerability when rendering a Required Validation Rule's custom error message into object create and edit forms.
- [GHSA-mw4m-fgfr-qc98](https://github.com/nautobot/nautobot/security/advisories/GHSA-mw4m-fgfr-qc98) - Fixed Job object variables, and the objects that job button receivers act on, accepting objects that the user submitting the job did not have permission to view, which also revealed whether such objects existed.
- [GHSA-mw4m-fgfr-qc98](https://github.com/nautobot/nautobot/security/advisories/GHSA-mw4m-fgfr-qc98) - Fixed the REST API's dry run of a scheduled job not enforcing the constraints of the requesting user's permission to view scheduled jobs.
- [GHSA-5qqh-654x-4g4q](https://github.com/nautobot/nautobot/security/advisories/GHSA-5qqh-654x-4g4q) - Fixed a stored XSS vulnerability when rendering device type and software version names in the software image summary on the Device, Virtual Machine and Inventory Item forms.
- [GHSA-rg7h-q6c5-hr4h](https://github.com/nautobot/nautobot/security/advisories/GHSA-rg7h-q6c5-hr4h) - Fixed the REST API and the `Import Objects` system Job allowing objects to reference users and groups that the requesting user did not have permission to view.
- [GHSA-rg7h-q6c5-hr4h](https://github.com/nautobot/nautobot/security/advisories/GHSA-rg7h-q6c5-hr4h) - Fixed web UI forms accepting users and groups that the requesting user did not have permission to view.
- [GHSA-rg7h-q6c5-hr4h](https://github.com/nautobot/nautobot/security/advisories/GHSA-rg7h-q6c5-hr4h) - Fixed `WritableNestedSerializer` and `SerializedPKRelatedField`, as used by App serializers, accepting related objects that the requesting user did not have permission to view.
- [GHSA-37vj-5gff-ww9c](https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-5gff-ww9c) - Fixed related objects in REST API requests, `Import Objects` data, and Job inputs being looked up by attributes that could reveal data the requesting user did not have permission to view, including other users' API tokens.
- [#9606](https://github.com/nautobot/nautobot/issues/9606) - Changed the IP address merge tool to require the `ipam.add_ipaddress` and `ipam.delete_ipaddress` permissions in addition to `ipam.change_ipaddress`.
- [#9606](https://github.com/nautobot/nautobot/issues/9606) - Fixed the IP address merge tool not enforcing object-level `add`, `change`, and `delete` permission constraints on the IP addresses it merges and creates.
- [#9626](https://github.com/nautobot/nautobot/issues/9626) - Updated dependency `djangorestframework` to `>=3.18.3,<3.19` to mitigate several vulnerabilities.
- [#9640](https://github.com/nautobot/nautobot/issues/9640) - Updated dependency `certifi` to `2026.10.23` to mitigate several security vulnerabilities. As this is not a direct dependency, it will not auto-update when upgrading. Please be sure to upgrade your local environment.
- [#9640](https://github.com/nautobot/nautobot/issues/9640) - Updated dependency `gitpython` to `>=3.2.1,<3.3` to mitigate CVE-2026-114145.
- [#9644](https://github.com/nautobot/nautobot/issues/9644) - Fixed the REST API `available-vlans` endpoint of VLAN groups revealing the existence and name of another VLAN group that the requesting user did not have permission to view.
- [#9687](https://github.com/nautobot/nautobot/issues/9687) - Updated dependency `pillow` (only for Python 3.11 and later) to `>=13.0.0,<14` to mitigate multiple vulnerabilities. Note that version 13 of `pillow` does not support Python 3.10, which is nearing end-of-life; while Nautobot _currently_ continues to support Python 3.10, it is not possible to mitigate this and other security vulnerabilities while remaining on Python 3.10. Installations on Python 3.10 are strongly encouraged to update to a newer supported version of Python at the earliest opportunity.
- [#9702](https://github.com/nautobot/nautobot/issues/9702) - Updated dependency `opentelemetry-sdk` and associated dependencies to `>=1.45.1,<1.46` and `>=0.66b1,<0.67` respectively to mitigate CVE-2026-114603.
- [#9706](https://github.com/nautobot/nautobot/issues/9706) - Updated development npm dependency `serialize-javascript` to `7.1.4` to mitigate CVE-2026-115897.
- [#9707](https://github.com/nautobot/nautobot/issues/9707) - Updated development npm dependency `fast-uri` to `3.1.9` to mitigate several security vulnerabilities.

### Added in v3.2.8

- [GHSA-mw4m-fgfr-qc98](https://github.com/nautobot/nautobot/security/advisories/GHSA-mw4m-fgfr-qc98) - Added `restrict_queryset()` to `nautobot.apps.models`, to restrict any queryset, including of users and groups, to the objects that a user has permission to act on.
- [GHSA-mw4m-fgfr-qc98](https://github.com/nautobot/nautobot/security/advisories/GHSA-mw4m-fgfr-qc98) - Added `mock_wsgi_request()` to `nautobot.apps.utils`, to construct a minimal request, such as to carry a user, outside of handling an actual HTTP request.
- [#9660](https://github.com/nautobot/nautobot/issues/9660) - Added `CHANGELOG_M2M_EXCLUDED_ASSOCIATIONS` setting to exclude selected sides of many-to-many association models from automatic change logging, for improved performance when an object has many associations.
- [#9715](https://github.com/nautobot/nautobot/issues/9715) - Added an `is_multi_connector` filter to `CableTypeFilterSet` and an `is_multi_connector` column to `CableTypeTable`.

### Changed in v3.2.8

- [GHSA-mw4m-fgfr-qc98](https://github.com/nautobot/nautobot/security/advisories/GHSA-mw4m-fgfr-qc98) - Changed Job object variables to accept, in the Job form and the REST API, only objects that the user submitting the job has permission to view.
- [GHSA-mw4m-fgfr-qc98](https://github.com/nautobot/nautobot/security/advisories/GHSA-mw4m-fgfr-qc98) - Changed job button receivers to act only on objects of a type that one of their enabled job buttons applies to; App tests that run a job button receiver directly may need to create a `JobButton` for that job and content type.
- [GHSA-rg7h-q6c5-hr4h](https://github.com/nautobot/nautobot/security/advisories/GHSA-rg7h-q6c5-hr4h) - Changed the REST API and the `Import Objects` system Job to require `users.view_user` permission to reference a user other than the requesting user, and `auth.view_group` permission to reference a group; App tests based on `APIViewTestCases` whose data references other users or groups may need to grant these permissions, as `EXEMPT_VIEW_PERMISSIONS = ["*"]` does not cover them.
- [GHSA-rg7h-q6c5-hr4h](https://github.com/nautobot/nautobot/security/advisories/GHSA-rg7h-q6c5-hr4h) - Changed `WritableNestedSerializer` and `SerializedPKRelatedField`, as used by App serializers, to accept only related objects that the requesting user has permission to view.
- [GHSA-rg7h-q6c5-hr4h](https://github.com/nautobot/nautobot/security/advisories/GHSA-rg7h-q6c5-hr4h) - Changed `restrict_form_fields()` to also restrict users and groups to those that the user has permission to view, a user always being permitted to view themselves; as for any other related object, editing an object in the web UI therefore requires permission to view the users and groups it references, and App tests based on `ViewTestCases` whose form data references other users or groups may likewise need to grant these permissions.
- [GHSA-37vj-5gff-ww9c](https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-5gff-ww9c) - Changed the lookup of a related object by attributes, in the REST API and the `Import Objects` system Job, to accept only exact matches on its fields and forward relations, and to match through other related objects only where the requesting user may view them or the attributes are part of the object's natural key.
- [GHSA-37vj-5gff-ww9c](https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-5gff-ww9c) - Changed Job object variables given as a dictionary of attributes, such as when running a Job through the REST API, to accept only exact matches on the object's fields and forward relations.
- [#9616](https://github.com/nautobot/nautobot/issues/9616) - Changed object detail views to not show the "Data Compliance" tab when no relevant data-compliance records exist.
- [#9661](https://github.com/nautobot/nautobot/issues/9661) - Changed accessibility assertions in integration tests to run against a downloaded copy of axe-core rather than being skipped when it is not installed locally.

### Fixed in v3.2.8

- [GHSA-mqq2-g399-v4mp](https://github.com/nautobot/nautobot/security/advisories/GHSA-mqq2-g399-v4mp) - Fixed Required Validation Rule custom error messages leaving a field invalid after the user filled it in.
- [#7052](https://github.com/nautobot/nautobot/issues/7052) - Fixed a `ValueError` raised when rendering `generic/object_list.html` from a view that does not provide `list_url` in the template context, such as an App list view that overrides `get()`.
- [#8222](https://github.com/nautobot/nautobot/issues/8222) - Fixed the Virtual Server REST API incorrectly requiring the `protocol` field.
- [#9256](https://github.com/nautobot/nautobot/issues/9256) - Added graceful handling in the UI when creating a Scheduled Job fails validation.
- [#9486](https://github.com/nautobot/nautobot/issues/9486) - Fixed the "Edit", "Delete", "Connect", and similar buttons in tables on some object detail views and tabs generating a `return_url` that was missing the path of the current page.
- [#9507](https://github.com/nautobot/nautobot/issues/9507) - Fixed App metric functions being registered and evaluated during `nautobot-server migrate` and `post_upgrade` even when `METRICS_ENABLED` is `False`.
- [#9606](https://github.com/nautobot/nautobot/issues/9606) - Fixed the IP address merge tool's change log entries for `Device` and `VirtualMachine` objects showing an empty primary IP instead of the merged IP address.
- [#9606](https://github.com/nautobot/nautobot/issues/9606) - Fixed the IP address merge tool recording the merged IP address as updated rather than created when tags were selected.
- [#9613](https://github.com/nautobot/nautobot/issues/9613) - Changed Device detail view to no longer show the "Dynamic Groups" tab when no relevant dynamic groups exist or the user lacks permission.
- [#9613](https://github.com/nautobot/nautobot/issues/9613) - Fixed missing "Dynamic Groups" tab in most detail views.
- [#9628](https://github.com/nautobot/nautobot/issues/9628) - Fixed canceled Jobs still running when they were canceled while waiting in a busy Celery queue.
- [#9634](https://github.com/nautobot/nautobot/issues/9634) - Fixed "Update Group Assignment for All" in object list views assigning every object of that type to the selected group(s) instead of only the objects matching the current filters.
- [#9643](https://github.com/nautobot/nautobot/issues/9643) - Fixed deleting a Cable not creating a changelog entry, and therefore not firing webhooks, job hooks, and events for its disconnected terminations.
- [#9646](https://github.com/nautobot/nautobot/issues/9646) - Fixed the dynamic groups API returning HTTP 500 when a filter that takes one value, such as `has_primary_ip`, was given a list.
- [#9656](https://github.com/nautobot/nautobot/issues/9656) - Fixed the IP address merge tool returning a server error when a `Device` or `VirtualMachine` fails validation.
- [#9656](https://github.com/nautobot/nautobot/issues/9656) - Fixed the IP address merge tool listing IP addresses outside the user's `delete` permission constraints.
- [#9663](https://github.com/nautobot/nautobot/issues/9663) - Fixed examples on the Constance configuration page rendering on a single line instead of as formatted JSON.
- [#9668](https://github.com/nautobot/nautobot/issues/9668) - Fixed N+1 database queries when rendering primary IP addresses in the device list view.
- [#9680](https://github.com/nautobot/nautobot/issues/9680) - Fixed table columns showing content types issuing one database query per row.
- [#9680](https://github.com/nautobot/nautobot/issues/9680) - Fixed table columns whose accessor follows a foreign key to a to-many relation issuing one database query per row.
- [#9680](https://github.com/nautobot/nautobot/issues/9680) - Fixed relationship table columns issuing several database queries per row.
- [#9682](https://github.com/nautobot/nautobot/issues/9682) - Fixed the Front Ports and Rear Ports REST API issuing one database query per row to serialize the cable peer.
- [#9682](https://github.com/nautobot/nautobot/issues/9682) - Fixed the Jobs REST API issuing one database query per row to serialize `task_queues`.
- [#9682](https://github.com/nautobot/nautobot/issues/9682) - Fixed REST API list endpoints at `depth=1` issuing one database query per row to retrieve the parent bay of each nested Device, for example on the Interfaces and Device Bays endpoints.
- [#9685](https://github.com/nautobot/nautobot/issues/9685) - Fixed the missing "Data Compliance" tab on the Module Family detail view.
- [#9685](https://github.com/nautobot/nautobot/issues/9685) - Fixed a server error when directly browsing to the "Data Compliance" URL of a Module Family.
- [#9698](https://github.com/nautobot/nautobot/issues/9698) - Fixed job buttons running their job on the first of the job's queues instead of on its default job queue.
- [#9715](https://github.com/nautobot/nautobot/issues/9715) - Fixed `CableTermination.get_cable_peer()`, `cable_peer`, and `get_cable_peers()` ignoring the lane mapping on multi-connector cables with the same number of connectors on both sides.
- [#9715](https://github.com/nautobot/nautobot/issues/9715) - Fixed `CablePath` creation, `CablePath.interface_connections()`, and the `trace_paths` command to create and list one path per mapped far connector on multi-connector cables with the same number of connectors on both sides. Deployments with existing multi-connector cables may need to run `nautobot-server trace_paths --force`.

### Dependencies in v3.2.8

- [#9600](https://github.com/nautobot/nautobot/issues/9600) - Updated dependency `social-auth-core` to `>=5.2.0,<5.3`.

### Documentation in v3.2.8

- [#9606](https://github.com/nautobot/nautobot/issues/9606) - Documented the special permission behaviors of the IP address merge tool in the permissions guide and the IP address merge tool guide.
- [#9665](https://github.com/nautobot/nautobot/issues/9665) - Added a High Availability guide describing how to deploy Nautobot across multiple servers.

### Housekeeping in v3.2.8

- [#9486](https://github.com/nautobot/nautobot/issues/9486) - Added a test that checks that every link with a `return_url` on an object's detail view and its tabs points back to a valid path.
- [#9600](https://github.com/nautobot/nautobot/issues/9600) - Updated development dependency `faker` to `^40.43.0`.
- [#9600](https://github.com/nautobot/nautobot/issues/9600) - Updated development dependency `pymarkdownlnt` to `~0.9.41`.

## v3.2.7 (2026-10-13)

### Security in v3.2.7

- [GHSA-8894-x54w-hhpm](https://github.com/nautobot/nautobot/security/advisories/GHSA-8894-x54w-hhpm) - Added a timeout to regular expression evaluation in the data validation engine, to protect against denial of service (REDoS) due to an overly-complex or maliciously crafted regular expression.
- [GHSA-9fgc-m542-2g84](https://github.com/nautobot/nautobot/security/advisories/GHSA-9fgc-m542-2g84) - Fixed a Jinja2 template sandbox escape that allowed a user-authored template to execute arbitrary read queries against the database.
- [GHSA-gffr-x2x7-7fgh](https://github.com/nautobot/nautobot/security/advisories/GHSA-gffr-x2x7-7fgh) - Added a timeout to the evaluation of custom field `validation_regex` values, to protect against denial of service (REDoS) due to an overly-complex or maliciously crafted regular expression.
- [GHSA-5q66-3x3p-rxmh](https://github.com/nautobot/nautobot/security/advisories/GHSA-5q66-3x3p-rxmh) - Fixed a bypass of the `sensitive_fields` control where a user-authored Jinja2 template could read sensitive fields through a queryset projection.
- [GHSA-w9cw-3w8f-phq4](https://github.com/nautobot/nautobot/security/advisories/GHSA-w9cw-3w8f-phq4) - Stopped the data being validated from influencing the structure of a `RegularExpressionValidationRule` regular expression that uses Jinja2 context processing, to protect against bypass of a validation rule.
- [#9565](https://github.com/nautobot/nautobot/issues/9565) - Updated dependency `gitpython` to `>=3.2.0,<3.3` to mitigate multiple vulnerabilities.
- [#9565](https://github.com/nautobot/nautobot/issues/9565) - Updated dependency `urllib3` to `>=2.8.0,<3.0` to mitigate multiple vulnerabilities.
- [#9567](https://github.com/nautobot/nautobot/issues/9567) - Updated dependency `django` to `>=5.2.18,<5.3` to mitigate multiple vulnerabilities.
- [#9568](https://github.com/nautobot/nautobot/issues/9568) - Updated development npm dependency `brace-expansion` to `1.1.21` to mitigate multiple vulnerabilities.
- [#9596](https://github.com/nautobot/nautobot/issues/9596) - Updated development npm dependency `source-map-js` to `1.2.2` to mitigate CVE-2026-93749.
- [#9597](https://github.com/nautobot/nautobot/issues/9597) - Updated development npm dependency `shell-quote` to `1.12.0` to mitigate CVE-2026-102422.
- [#9598](https://github.com/nautobot/nautobot/issues/9598) - Updated development npm dependency `postcss-selector-parser` to `7.1.6` to mitigate CVE-2026-104844.

### Added in v3.2.7

- [GHSA-gffr-x2x7-7fgh](https://github.com/nautobot/nautobot/security/advisories/GHSA-gffr-x2x7-7fgh) - Added utilities, exceptions, and model validators to the `nautobot.apps` API for App developers to use when evaluating user-supplied regular expressions.
- [#9551](https://github.com/nautobot/nautobot/issues/9551) - Added `get_saved_views_for_user` to `nautobot.apps.views`.

### Changed in v3.2.7

- [GHSA-w9cw-3w8f-phq4](https://github.com/nautobot/nautobot/security/advisories/GHSA-w9cw-3w8f-phq4) - Values interpolated into a `RegularExpressionValidationRule` regular expression via Jinja2 context processing are now escaped and treated as literal text, so that the data being validated can no longer alter the structure of the pattern. Rules that deliberately drew regular expression syntax from a field value will no longer behave the same way.
- [#9590](https://github.com/nautobot/nautobot/issues/9590) - Changed form-control styling to show placeholder text in italic to reduce the likelihood of confusing it for an entered value.

### Fixed in v3.2.7

- [#8616](https://github.com/nautobot/nautobot/issues/8616) - Fixed the REST API GraphQL endpoint (`/api/graphql/`) ignoring middleware configured in the `GRAPHENE["MIDDLEWARE"]` setting.
- [#9062](https://github.com/nautobot/nautobot/issues/9062) - Fixed duplicated parent form dropdowns when an embedded "Add a new ..." modal was submitted with a validation error and then dismissed, for views based on `NautobotUIViewSet`.
- [#9376](https://github.com/nautobot/nautobot/issues/9376) - Fixed VLAN Group detail view not allowing pagination through available and assigned VLANs.
- [#9424](https://github.com/nautobot/nautobot/issues/9424) - Fixed `FileNotFoundError` when running Jobs with console-logging enabled on installs where `nautobot-server` is not on the Celery worker's `PATH`, by falling back to the entry point next to the running Python executable.
- [#9461](https://github.com/nautobot/nautobot/issues/9461) - Fixed Job Results for Kubernetes Jobs staying in `PENDING` status while the Job was running.
- [#9497](https://github.com/nautobot/nautobot/issues/9497) - Fixed issue where `nautobot-server -c` CLI argument shadowed subcommand arguments such as `nautobot-server shell -c`.
- [#9539](https://github.com/nautobot/nautobot/issues/9539) - Fixed an exception when removing an invalid content-type from a LocationType where it had been added in error.
- [#9539](https://github.com/nautobot/nautobot/issues/9539) - Fixed an exception when calling `ContentType.location_types.remove()` or `ContentType.location_types.clear()`.
- [#9539](https://github.com/nautobot/nautobot/issues/9539) - Added missing validation on `LocationType.content_types.clear()`.
- [#9539](https://github.com/nautobot/nautobot/issues/9539) - Added missing validation on `VRF.devices.clear()`, `VRF.virtual_machines.clear()`, `Device.vrfs.clear()`, and `VirtualMachine.vrfs.clear()`.
- [#9539](https://github.com/nautobot/nautobot/issues/9539) - Added missing validation on `VirtualDeviceContext.vrfs.remove()`, `VRF.virtual_device_contexts.remove()`, `VirtualDeviceContext.vrfs.clear()`, and `VRF.virtual_device_contexts.clear()`.
- [#9544](https://github.com/nautobot/nautobot/issues/9544) - Fixed missing banners on the Approval Dashboard and prevented dashboard info messages from leaking to subsequent pages.
- [#9548](https://github.com/nautobot/nautobot/issues/9548) - Fixed incorrect permissions logic when rendering job-modal buttons.
- [#9591](https://github.com/nautobot/nautobot/issues/9591) - Restored but marked as deprecated some logic for serialization and deserialization of in-memory `Model` objects to and from JSON (previously removed in v3.2.2) that turned out to be depended upon by a number of Apps.
- [#9595](https://github.com/nautobot/nautobot/issues/9595) - Fixed warnings from `highlight.js` when rendering the browsable REST API.
- [#9595](https://github.com/nautobot/nautobot/issues/9595) - Fixed jQuery exception when rendering the browsable REST API.
- [#9595](https://github.com/nautobot/nautobot/issues/9595) - Fixed a CodeQL warning against the browsable REST API page template.
- [#9609](https://github.com/nautobot/nautobot/issues/9609) - Fixed an HTTP 500 when deleting an object while a concurrent request deleted a dynamic group that had cached it.

### Dependencies in v3.2.7

- [#9567](https://github.com/nautobot/nautobot/issues/9567) - Updated dependency `regex` to `>=2026.9.29`.
- [#9619](https://github.com/nautobot/nautobot/issues/9619) - Pinned dependency `drf-spectacular-sidecar` to `>=2026.9.1,<2026.10.1`.

### Documentation in v3.2.7

- [#9570](https://github.com/nautobot/nautobot/issues/9570) - Updated developer documentation about changelog fragment best practices.
- [#9582](https://github.com/nautobot/nautobot/issues/9582) - Updated `SECURITY.md` to remove outdated instructions for sending security reports.
- [#9593](https://github.com/nautobot/nautobot/issues/9593) - Added security considerations to the Kubernetes Job Support documentation describing the risk of Job pods having Kubernetes API access and recommending least-privilege service accounts and RBAC.

### Housekeeping in v3.2.7

- [#9555](https://github.com/nautobot/nautobot/issues/9555) - Fixed the upstream app testing workflow failing to lock apps against the `develop` and `next` branches, caused by the `--python` flag on `poetry add` triggering a poetry solver error.
- [#9567](https://github.com/nautobot/nautobot/issues/9567) - Updated development dependency `ruff` to `~0.16.10`.
- [#9570](https://github.com/nautobot/nautobot/issues/9570) - Updated `invoke markdownlint` to also include changelog fragments not yet added to the docs.
- [#9575](https://github.com/nautobot/nautobot/issues/9575) - Changed various imports to use internal API vs `nautobot.apps` public API.

## v3.2.6 (2026-09-28)

### Breaking Changes in v3.2.6

- [#9540](https://github.com/nautobot/nautobot/issues/9540) - As a consequence of the upgrade to `social-auth-app-django` 6.x, the "Continue with SSO" login action has changed from an HTTP GET to an HTTP POST, and bookmarked SSO login URLs such as `/login/saml?idp=...` will no longer work. Bookmark the main login page `/login/` instead.

### Security in v3.2.6

- [GHSA-m6h7-g92h-9p44](https://github.com/nautobot/nautobot/security/advisories/GHSA-m6h7-g92h-9p44) - Fixed the cable `trace` and `paths` API endpoints to now render objects that the requesting user does not have permission to view in a brief `{id, object_type, url, display}` form instead.
- [#9454](https://github.com/nautobot/nautobot/issues/9454) - Updated dependency `gitpython` to `>=3.1.62,<3.2` to mitigate GHSA-59cr-6r3x-644w.
- [#9503](https://github.com/nautobot/nautobot/issues/9503) - Fixed a Nautobot API permission bypass where `/job-results/{id}/logs/` ignored the absence of `view_joblogentry` permission, leaking job log entries.
- [#9540](https://github.com/nautobot/nautobot/issues/9540) - Updated dependency `social-auth-core` to `>=5.1.1,<5.2` to mitigate multiple vulnerabilities.

### Changed in v3.2.6

- [GHSA-m6h7-g92h-9p44](https://github.com/nautobot/nautobot/security/advisories/GHSA-m6h7-g92h-9p44) - Changed the Cable representation returned by the cable `trace` REST API endpoint to use Nautobot's standard serializer fields, adding `display`, `natural_slug`, `object_type`, and `url` and removing private fields and the per-model termination lists (`interfaces`, `front_ports`, etc.).
- [#9413](https://github.com/nautobot/nautobot/issues/9413) - Changed `User.set_config()` and `User.clear_config()` to do nothing while `MAINTENANCE_MODE` is enabled, so user preferences are not saved in that mode.

### Fixed in v3.2.6

- [#2046](https://github.com/nautobot/nautobot/issues/2046) - Fixed the login page appearing inside a modal or table, instead of redirecting to it, after a session expired.
- [#8981](https://github.com/nautobot/nautobot/issues/8981) - Fixed dropdown (Select2) fields not hiding when their "Set null" checkbox is checked on bulk-edit forms.
- [#9413](https://github.com/nautobot/nautobot/issues/9413) - Fixed an HTTP 500 error when viewing pages that save a user preference, such as the home page, while `MAINTENANCE_MODE` is enabled and the database is read-only.
- [#9418](https://github.com/nautobot/nautobot/issues/9418) - Fixed circular import between DCIM, IPAM, and Circuits during startup that caused Circuits navigation menu items to be missing.
- [#9465](https://github.com/nautobot/nautobot/issues/9465) - Fixed `ValueError` when saving a cable with a length unit of miles.
- [#9484](https://github.com/nautobot/nautobot/issues/9484) - Fixed HTTP 500 `FieldError` when filtering `VPNTunnelEndpoint` by `source_ipaddress`.
- [#9485](https://github.com/nautobot/nautobot/issues/9485) - Fixed HTTP 500 `TypeError` during POST to `/api/vpn/vpn-profile-phase-1-policy-assignments/` and `/api/vpn/vpn-profile-phase-2-policy-assignments/` by using `ValidatedModelSerializer`.
- [#9510](https://github.com/nautobot/nautobot/issues/9510) - Fixed progress bar percentage labels being drawn inside the filled portion of the bar, making them unreadable at low utilization.
- [#9526](https://github.com/nautobot/nautobot/issues/9526) - Fixed stale changelog snapshots when clearing all tags or other many-to-many relationships.

### Dependencies in v3.2.6

- [#9453](https://github.com/nautobot/nautobot/issues/9453) - Updated npm dependency `htmx.org` to `^2.0.11`.
- [#9454](https://github.com/nautobot/nautobot/issues/9454) - Updated dependency `psycopg2-binary` to `>=2.9.13,<2.10`.
- [#9454](https://github.com/nautobot/nautobot/issues/9454) - Updated dependency `regex` to `>=2026.9.10`.
- [#9540](https://github.com/nautobot/nautobot/issues/9540) - Updated dependency `social-auth-app-django` to `>=6.0.1,<6.1`.

### Documentation in v3.2.6

- [#9413](https://github.com/nautobot/nautobot/issues/9413) - Added a best-practices note stating that HTTP GET handlers must not perform database writes.
- [#9540](https://github.com/nautobot/nautobot/issues/9540) - Fixed a typo in the development guide to testing with Keycloak.

### Housekeeping in v3.2.6

- [#9453](https://github.com/nautobot/nautobot/issues/9453) - Updated development npm dependency `css-loader` to `^7.1.5`.
- [#9453](https://github.com/nautobot/nautobot/issues/9453) - Updated development npm dependency `postcss` to `^8.5.28`.
- [#9454](https://github.com/nautobot/nautobot/issues/9454) - Updated development dependency `mkdocstrings-python` to `~2.0.8`.
- [#9454](https://github.com/nautobot/nautobot/issues/9454) - Updated development dependency `pylint` to `~4.0.8`.
- [#9454](https://github.com/nautobot/nautobot/issues/9454) - Updated development dependency `ruff` to `~0.16.8`.
- [#9500](https://github.com/nautobot/nautobot/issues/9500) - Updated development dependency `pymarkdownlnt` to `~0.9.40`, added configuration for some of its new rules, and updated documentation Markdown as needed to conform to those rules.
- [#9512](https://github.com/nautobot/nautobot/issues/9512) - Updated development dependency `mkdocstrings-python` to `~2.0.9`.
- [#9512](https://github.com/nautobot/nautobot/issues/9512) - Updated development dependency `pylint` to `~4.0.9`.
- [#9512](https://github.com/nautobot/nautobot/issues/9512) - Updated development dependency `ruff` to `~0.16.9`.
- [#9522](https://github.com/nautobot/nautobot/issues/9522) - Excluded the `meraki` extra of `nautobot-app-chatops` from the `dependencies-check` CI job, as its `meraki` version constraint is incompatible with the one required by `nautobot-app-ssot`.

## v3.2.5 (2026-09-14)

### Security in v3.2.5

- [GHSA-8f2w-54mq-66gg](https://github.com/nautobot/nautobot/security/advisories/GHSA-8f2w-54mq-66gg) - Fixed disclosure of API token keys and user password hashes to user-authored Jinja2 templates, such as those in Custom Links and Job Buttons, which are rendered against the viewing user's own context.
- [GHSA-2v7j-x3g6-qj94](https://github.com/nautobot/nautobot/security/advisories/GHSA-2v7j-x3g6-qj94) - Fixed an incomplete fix for GHSA-p99c-c9qx-34fw where the Jinja2 template sandbox still allowed a template author to execute arbitrary read queries, reach arbitrary models, and perform certain database writes via the Django ORM.
- [#9439](https://github.com/nautobot/nautobot/issues/9439) - Updated development npm dependency `postcss-selector-parser` to `7.1.5` to mitigate CVE-2026-9358.
- [#9446](https://github.com/nautobot/nautobot/issues/9446) - Updated development npm dependency `fast-uri` to `3.1.7` to mitigate multiple vulnerabilities.
- [#9480](https://github.com/nautobot/nautobot/issues/9480) - Updated development npm dependency `js-yaml` to `4.3.2` to mitigate CVE-2026-84375.

### Added in v3.2.5

- [GHSA-8f2w-54mq-66gg](https://github.com/nautobot/nautobot/security/advisories/GHSA-8f2w-54mq-66gg) - Added support for a `sensitive_fields` model attribute, declaring fields whose values the ORM will not return and that user-authored Jinja2 templates may not read.
- [GHSA-8f2w-54mq-66gg](https://github.com/nautobot/nautobot/security/advisories/GHSA-8f2w-54mq-66gg) - Added a `STRICT_SENSITIVE_FIELDS` settings variable, defaulting to `False`, controlling whether the ORM refuses to return those values.
- [#9444](https://github.com/nautobot/nautobot/issues/9444) - Added an "Object Data v2" panel to the Change Log detail view, displaying the change's `object_data_v2`.
- [#9444](https://github.com/nautobot/nautobot/issues/9444) - Added a `collapsed` keyword argument to `Panel` and its subclasses, to render a panel with its body initially collapsed.

### Changed in v3.2.5

- [#9444](https://github.com/nautobot/nautobot/issues/9444) - The "Object Data" panel on the Change Log detail view is now initially collapsed.

### Fixed in v3.2.5

- [#9209](https://github.com/nautobot/nautobot/issues/9209) - Fixed `NautobotHyperlinkedRelatedField` deriving `object_type` from the declaring model instead of the related model when the field is read-only.
- [#9459](https://github.com/nautobot/nautobot/issues/9459) - Fixed missing "Power Path" field when creating/editing a Power Feed.
- [#9459](https://github.com/nautobot/nautobot/issues/9459) - Fixed missing "Virtual Device Contexts" field when creating/edting a VRF.
- [#9459](https://github.com/nautobot/nautobot/issues/9459) - Fixed missing "Devices" field when creating/editing a Cluster.
- [#9481](https://github.com/nautobot/nautobot/issues/9481) - Fixed field `has_tenants`, of `TenantGroupFilterForm`, being required because of a typo.

### Documentation in v3.2.5

- [#9460](https://github.com/nautobot/nautobot/issues/9460) - Refreshed the project README and documentation landing page to describe Nautobot as the open source Network Source of Truth and Network Automation Platform, and to introduce Nautobot Apps and commercial editions.

### Housekeeping in v3.2.5

- [#9437](https://github.com/nautobot/nautobot/issues/9437) - Removed `docs` symlink (to `nautobot/docs`) from the repository root as it was causing Docker build failures in some environments.
- [#9437](https://github.com/nautobot/nautobot/issues/9437) - Added `**/node_modules` to `.dockerignore` to prevent unnecessarily copying locally installed modules into the Docker build environment.
- [#9449](https://github.com/nautobot/nautobot/issues/9449) - Fixed missing permissions on GitHub workflows `ci_integration`, `release`, and `lock`.
- [#9449](https://github.com/nautobot/nautobot/issues/9449) - Removed obsolete GitHub workflows `build_dependency_image` and `build_dependency_image_conditional`.
- [#9449](https://github.com/nautobot/nautobot/issues/9449) - Updated GitHub workflow `lock` to use v6.0.2 of the `dessant/lock-threads` action.

## v3.2.4 (2026-08-31)

### Security in v3.2.4

- [#9404](https://github.com/nautobot/nautobot/issues/9404) - Updated dependency `gitpython` to `>=3.1.59,<3.2` to mitigate multiple vulnerabilities.
- [#9422](https://github.com/nautobot/nautobot/issues/9422) - Updated dependency `gitpython` to `>=3.1.61,<3.2` to mitigate multiple vulnerabilities.

### Added in v3.2.4

- [#7553](https://github.com/nautobot/nautobot/issues/7553) - Added `SSO_SYNC_GROUPS` setting to restrict which groups are synced into Nautobot from the SSO group claim.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Added a `/api/extras/saved-views/<uuid>/set-default/` REST API endpoint, allowing a user to set (`POST`) or clear (`DELETE`) their own default Saved View without requiring any Saved View permissions.
- [#9394](https://github.com/nautobot/nautobot/issues/9394) - Added `NAUTOBOT_EXTERNAL_AUTH_DEFAULT_GROUPS` environment variable support for the `EXTERNAL_AUTH_DEFAULT_GROUPS` setting.
- [#9419](https://github.com/nautobot/nautobot/issues/9419) - Added `nautobot.apps.filters.AutoDistinctFilterMixin`, `nautobot.apps.filters.BooleanFilter`, and `nautobot.apps.filters.MultipleChoiceFilter`.
- [#9419](https://github.com/nautobot/nautobot/issues/9419) - Added a `test_filters_distinct` test to `nautobot.apps.testing.FilterTestCases.FilterTestCase`, asserting that each filter applies `.distinct()` if and only if it traverses a to-many relation. App FilterSet test cases inherit this test automatically but it will currently report as skipped for apps outside Nautobot core so as to not break current app CI.
- [#9419](https://github.com/nautobot/nautobot/issues/9419) - Added a `q` (search) filter to the `CableToCableTermination`, `UserSavedViewAssociation`, `VirtualServerCertificateProfileAssignment`, and `LoadBalancerPoolMemberCertificateProfileAssignment` REST API and UI filtersets.

### Changed in v3.2.4

- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Changed the REST API `owner` field on Saved Views to be read-only; it is now always set to the requesting user, matching the UI.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Changed the REST API `view` field on Saved Views to be settable only when creating a Saved View.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Changed Saved Views and Saved View Associations to be excluded when setting `EXEMPT_VIEW_PERMISSIONS` to the implicit all (`"*"`) value.
- [#9394](https://github.com/nautobot/nautobot/issues/9394) - Changed SSO group sync to properly revoke group memberships and staff/superuser status when the group claim changes from non-empty to empty.
- [#9419](https://github.com/nautobot/nautobot/issues/9419) - Changed Nautobot's `MultiValue<type>Filter`, `MultipleChoiceFilter`, `ModelMultipleChoiceFilter`, and derived filter classes to automatically derive their `distinct` flag from the filter's field path, rather than always defaulting to `distinct=True`.

### Deprecated in v3.2.4

- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Deprecated the `/api/extras/user-saved-view-associations/` REST API endpoints in favor of `/api/extras/saved-views/<uuid>/set-default/`.

### Fixed in v3.2.4

- [#8807](https://github.com/nautobot/nautobot/issues/8807) - Fixed the browser tab title on saved view list pages showing the saved view name twice, and displaying raw HTML tags when there were unsaved changes.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Fixed the Saved View edit form to apply the same ownership and permission checks as the other Saved View operations.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Fixed enforcement of the documented `extras.change_savedview` permission requirement for setting or clearing the global default Saved View.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Fixed a server error when an invalid or unknown `saved_view` UUID was supplied as a query parameter on an object list view.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Fixed the table configuration form not taking its column ordering from the applied Saved View, inconsistently with the columns of the rendered table.
- [#9419](https://github.com/nautobot/nautobot/issues/9419) - Fixed a number of model filters that traverse a to-many relation, such as `CircuitFilterSet.provider_network` and `TenantGroupFilterSet.children`, returning duplicate objects.
- [#9419](https://github.com/nautobot/nautobot/issues/9419) - Fixed `<field>__isnull=False` filters returning duplicate objects when the field is a many-to-many, reverse foreign key, or generic relation, such as `?tags__isnull=False`.
- [#9419](https://github.com/nautobot/nautobot/issues/9419) - Improved the performance of many UI/REST/GraphQL filters by no longer applying an unnecessary `.distinct()` to the filtered query.
- [#9419](https://github.com/nautobot/nautobot/issues/9419) - Fixed `LoadBalancerPoolMemberCertificateProfileAssignmentFilterSet.load_balancer_pool_member` raising a `FieldError` when given a non-UUID value, as `LoadBalancerPoolMember` has no `name` field to match against.

### Dependencies in v3.2.4

- [#9406](https://github.com/nautobot/nautobot/issues/9406) - Updated dependency `django-silk` to `>=5.5.2,<5.6`.
- [#9406](https://github.com/nautobot/nautobot/issues/9406) - Updated dependency `nh3` to `>=0.3.7,<0.4`.

### Documentation in v3.2.4

- [#7553](https://github.com/nautobot/nautobot/issues/7553) - Added documentation on writing a custom SSO group sync function and using it in place of the built-in one.
- [#7553](https://github.com/nautobot/nautobot/issues/7553) - Clarified that enabling SSO group syncing replaces a user's entire set of group memberships on each login, including groups that were assigned manually.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Added guidance to the permissions documentation explaining that no Saved View permissions are needed for users to make use of Saved Views, and that they should only be granted to users who manage Saved Views for other users.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Added documentation of the REST API behavior for Saved Views.
- [#9381](https://github.com/nautobot/nautobot/issues/9381) - Clarified in the Saved Views documentation that a non-shared Saved View is still visible to users holding the `extras.view_savedview` permission.
- [#9389](https://github.com/nautobot/nautobot/issues/9389) - Added security notice for GHSA-x69f-q4wj-vx72.
- [#9403](https://github.com/nautobot/nautobot/issues/9403) - Updated 3.2 release note documentation to include `pylint-nautobot` helper command.
- [#9419](https://github.com/nautobot/nautobot/issues/9419) - Added guidance to the development best practices documentation regarding the `distinct` flag on filterset filters.

### Housekeeping in v3.2.4

- [#9356](https://github.com/nautobot/nautobot/issues/9356) - Added `dependencies-check` action to `ci_pullrequest` workflow to verify dependency compatibility with existing open-source Nautobot Apps.
- [#9406](https://github.com/nautobot/nautobot/issues/9406) - Updated development dependency `mkdocstrings-python` to `~2.0.7`.
- [#9406](https://github.com/nautobot/nautobot/issues/9406) - Updated development dependency `djlint` to `~1.44.2`.
- [#9406](https://github.com/nautobot/nautobot/issues/9406) - Updated development dependency `pylint` to `~4.0.7`.
- [#9406](https://github.com/nautobot/nautobot/issues/9406) - Updated development dependency `ruff` to `~0.16.4`.
- [#9422](https://github.com/nautobot/nautobot/issues/9422) - Updated development dependency `ruff` to `~0.16.5`.
- [#9426](https://github.com/nautobot/nautobot/issues/9426) - Added Open Telemetry observability docker compose example to invoke.yml.example file.

## v3.2.3 (2026-08-17)

### Security in v3.2.3

- [GHSA-x69f-q4wj-vx72](https://github.com/nautobot/nautobot/security/advisories/GHSA-x69f-q4wj-vx72) - Fixed missing object-level permission enforcement on the legacy `/api/dcim/console-connections/` and `/api/dcim/power-connections/` REST API endpoints.
- [#9354](https://github.com/nautobot/nautobot/issues/9354) - Updated development NPM dependency `postcss` to `^8.5.23` to mitigate CVE-2026-69153.
- [#9354](https://github.com/nautobot/nautobot/issues/9354) - Updated development NPM dependency `fast-uri` to `3.1.5` to mitigate CVE-2026-18446.
- [#9354](https://github.com/nautobot/nautobot/issues/9354) - Updated development NPM dependency `brace-expansion` to `1.1.18` to mitigate CVE-2026-14257 and CVE-2026-69152.
- [#9358](https://github.com/nautobot/nautobot/issues/9358) - Updated dependency `cryptography` to `>=50.0.0,<51` to mitigate CVE-2026-69247.
- [#9358](https://github.com/nautobot/nautobot/issues/9358) - Updated dependency `gitpython` to `>=3.1.57,<3.2` to mitigate multiple security vulnerabilities.
- [#9370](https://github.com/nautobot/nautobot/issues/9370) - Updated NPM development dependency `js-yaml` to `4.3.1` to mitigate GHSA-5p4m-2wfm-xmqj.
- [#9371](https://github.com/nautobot/nautobot/issues/9371) - Updated dependency `django` to `>=5.2.17,<5.3` to mitigate multiple vulnerabilities.
- [#9371](https://github.com/nautobot/nautobot/issues/9371) - Updated dependency `gitpython` to `>=3.1.58,<3.2` to mitigate multiple vulnerabilities.

### Added in v3.2.3

- [#9366](https://github.com/nautobot/nautobot/issues/9366) - Added a note on the Device creation form about the necessary steps to assign a management IP.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Added a "Skip to main content" bypass link to all base templates so that keyboard and screen reader users can jump past the navigation sidebar (WCAG 2.4.1).
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Added live regions so that messages appended via HTMX and pagination range changes are announced by screen readers.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Added an accessible name and fallback content to rack elevations, which previously offered no text alternative to the embedded SVG.

### Changed in v3.2.3

- [#9346](https://github.com/nautobot/nautobot/issues/9346) - Changed validation of interfaces to allow putting a breakout sub-interface into a LAG.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Increased the stroke width of the checkbox check mark and indeterminate mark for better visibility.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Underlined links inside form help text so that they are distinguishable from the surrounding text by more than color alone (WCAG 1.4.1).
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Changed status, role and tag badge text colors to be chosen by actual WCAG contrast ratio instead of a perceived-brightness heuristic that could fall below the AA 4.5:1 minimum.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Raised the contrast of disabled rows on the Jobs list so that the run link meets the WCAG AA minimum.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Reserved scroll padding in each scrolling container that can hold a sticky form footer -- the page, drawers and modals -- so that the footer cannot obscure a field the browser scrolls into view on focus.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Increased form control and Select2 font size to 16px on touch devices so that iOS Safari no longer auto-zooms on focused fields, with vertical padding reduced correspondingly to keep control heights unchanged.

### Fixed in v3.2.3

- [#8449](https://github.com/nautobot/nautobot/issues/8449) - Fixed REST API returning an HTTP 500 error instead of an HTTP 400 when an invalid `depth` query parameter (outside the range 0-10) was provided.
- [#9282](https://github.com/nautobot/nautobot/issues/9282) - Fixed an `AttributeError` raised when editing an Interface belonging to a Module that has no parent Device while its 802.1Q mode was set to "Tagged".
- [#9341](https://github.com/nautobot/nautobot/issues/9341) - Fixed the peer-side columns rendering as empty placeholders on the Console Connections and Power Connections list views.
- [#9343](https://github.com/nautobot/nautobot/issues/9343) - Fixed incorrect HTML template being used for Power Feed, Rack Reservation, VRF, and Cluster create/edit forms.
- [#9362](https://github.com/nautobot/nautobot/issues/9362) - Fixed a N+1 issue in the Interface Connections list view and REST API endpoint.
- [#9367](https://github.com/nautobot/nautobot/issues/9367) - Fixed Jobs List Page to correctly persist Collapse/Expand Data for job groups on reload and across page navigation.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Fixed the viewport meta tag disabling pinch-zoom and text scaling, which prevented users from magnifying any page.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Added missing accessible names to various HTML UI elements.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Fixed various screen-reader compatibility issues related to page structure and semantics.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Fixed images missing `alt` attributes.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Fixed keyboard navigation issues, including the header search dialog trapping users inside it and hidden bulk-action controls remaining reachable.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Fixed various touch targets that were smaller than the WCAG 2.5.8 minimum.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - Fixed submitting the Location create form without a Location Type raising `RelatedObjectDoesNotExist` from `Location.clean()` instead of reporting the field as required.

### Dependencies in v3.2.3

- [#9370](https://github.com/nautobot/nautobot/issues/9370) - Updated NPM development dependency `postcss` to `^8.5.26`.
- [#9371](https://github.com/nautobot/nautobot/issues/9371) - Updated dependency `markdown` to `>=3.10.3,<3.11`.

### Documentation in v3.2.3

- [#9346](https://github.com/nautobot/nautobot/issues/9346) - Changed documentation of interfaces to say that a breakout sub-interface can be member of a LAG.
- [#9359](https://github.com/nautobot/nautobot/issues/9359) - Corrected the documented Celery worker queue flag from `--queue` to `--queues` in the Celery Queues administration guide.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Added an Accessibility section to the UI Best Practices developer documentation, covering accessible names, hiding mechanisms, forms, tables, dialogs, color and live regions.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Added guidance on scanning pages by hand with a browser extension, including why such a scan should be run with `DEBUG` off.
- [#9374](https://github.com/nautobot/nautobot/issues/9374) - Updated various Python code snippets in the documentation to follow formatting standards.
- [#9378](https://github.com/nautobot/nautobot/issues/9378) - Updated documentation for Secrets and Security to clarify the potential for privilege escalation when granting users permission to create or edit Secrets.
- [#9388](https://github.com/nautobot/nautobot/issues/9388) - Added a section to the permissions guide clarifying how Object Metadata permissions are evaluated.

### Housekeeping in v3.2.3

- [#4502](https://github.com/nautobot/nautobot/issues/4502) - Removed the unused `PasswordInputWithPlaceholder` form widget, which had been orphaned since support for storing Git repository credentials in the database was removed.
- [#9343](https://github.com/nautobot/nautobot/issues/9343) - Removed leftover references to unused `slugify_prefer_underscores` JavaScript variable.
- [#9343](https://github.com/nautobot/nautobot/issues/9343) - Removed leftover `ServiceEditView`, unused since 3.0.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Re-enabled the djlint `H013` ("img tag should have an alt attribute") and `H016` ("missing title tag") accessibility rules so that regressions are caught in CI.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Moved the icon on the "filter to descendants" links in the Location and Prefix list views into its own `<span>`, matching how icons are rendered everywhere else in the UI rather than applying the `mdi` classes to the link itself.
- [#9369](https://github.com/nautobot/nautobot/issues/9369) - [a11y] Added axe-core accessibility regression tests covering the home page, every core list view, detail, edit and error-state form, search and login pages, gating on the WCAG 2.2 Level A and AA rule tags apart from `color-contrast`, which is left off pending a decision on the theme palette.
- [#9371](https://github.com/nautobot/nautobot/issues/9371) - Updated development dependency `coverage` to `~7.15.4`.
- [#9371](https://github.com/nautobot/nautobot/issues/9371) - Updated development dependency `faker` to `^40.36.0`.
- [#9374](https://github.com/nautobot/nautobot/issues/9374) - Updated development dependency `djlint` to `~1.44.1`.
- [#9374](https://github.com/nautobot/nautobot/issues/9374) - Updated development dependency `pylint-django` to `~2.8.0`.
- [#9374](https://github.com/nautobot/nautobot/issues/9374) - Updated development dependency `ruff` to `~0.16.2`.
- [#9374](https://github.com/nautobot/nautobot/issues/9374) - Updated development dependency `django-test-migrations` to `~1.6.0`.
- [#9380](https://github.com/nautobot/nautobot/issues/9380) - Fixed state leakage from `OtelWithSilkProfilingTest` that could cause failures in other tests due to Silk profiling being unexpectedly enabled.
- [#9384](https://github.com/nautobot/nautobot/issues/9384) - Fixed the `hadolint` download in the development Docker image to use `curl --fail`, so that an HTTP error during the download fails the build instead of installing the error response as the `hadolint` binary.
- [#9387](https://github.com/nautobot/nautobot/issues/9387) - [a11y] Removed redundant sort state information from sortable table column headers.

## v3.2.2 (2026-08-03)

### Added in v3.2.2

- [#9323](https://github.com/nautobot/nautobot/issues/9323) - Added support for `termination_id` filter to CableFilterSet.

### Changed in v3.2.2

- [#9204](https://github.com/nautobot/nautobot/issues/9204) - Changed change logging of many-to-many associations declared with an explicit `through` model so that both associated objects now receive a change log entry.

### Fixed in v3.2.2

- [#4783](https://github.com/nautobot/nautobot/issues/4783) - Fixed GraphQL OpenTelemetry span attributes: request spans now use the OpenTelemetry GraphQL semantic-convention keys (`graphql.document`, `graphql.operation.type`), and schema-build spans are namespaced under `nautobot.core.graphql.schema.`.
- [#4783](https://github.com/nautobot/nautobot/issues/4783) - Fixed GraphQL operation-type detection so a leading comment in the query no longer prevents the operation type from being recorded.
- [#4783](https://github.com/nautobot/nautobot/issues/4783) - Fixed API-token GraphQL requests recording `enduser.id` as `anonymous` instead of the authenticated user.
- [#6887](https://github.com/nautobot/nautobot/issues/6887) - Fixed SSO group syncing to also read group attributes from SAML responses.
- [#9204](https://github.com/nautobot/nautobot/issues/9204), [#9270](https://github.com/nautobot/nautobot/issues/9270) - Fixed missing change log entries, webhooks, job hooks, and events when creating or deleting many-to-many association records via the REST API.
- [#9320](https://github.com/nautobot/nautobot/issues/9320) - Fixed `Device.get_cables()` and `Module.get_cables()` raising a `FieldError` after the 3.2 cable data model changes.
- [#9325](https://github.com/nautobot/nautobot/issues/9325) - Fixed breakout subinterfaces to change colors and icons correctly when a cable status is changed.
- [#9326](https://github.com/nautobot/nautobot/issues/9326) - Added additional `select_related` for device bays in device API view set.
- [#9328](https://github.com/nautobot/nautobot/issues/9328) - Reduced redundant Redis cache lookups for `CustomField.choices` when constructing FilterSets, by building the choice widget once per CustomField instead of once per generated filter (base filter plus lookup-expression variants).
- [#9329](https://github.com/nautobot/nautobot/issues/9329) - Fixed missing JobResult when a scheduled job fires while no Celery worker is running. The scheduler (Celery Beat) now creates a PENDING JobResult before publishing the task to the broker, and marks it as FAILURE if publishing fails.
- [#9332](https://github.com/nautobot/nautobot/issues/9332) - Fixed segmentation faults in uWSGI worker processes when OpenTelemetry tracing used the OTLP gRPC exporter together with `django-silk` request profiling, by creating the OTLP exporters in each worker after fork instead of in the master process before fork.
- [#9333](https://github.com/nautobot/nautobot/issues/9333) - Implemented in-process per-request cache to prevent duplicate Redis lookups.
- [#9335](https://github.com/nautobot/nautobot/issues/9335) - Fixed OpenTelemetry log correlation duplicating and reformatting log lines when `OTEL_PYTHON_LOG_CORRELATION` was enabled, by injecting the trace and span IDs onto log records instead of overriding the root logging configuration; the default console logging now surfaces the trace and span IDs when correlation is enabled.
- [#9336](https://github.com/nautobot/nautobot/issues/9336) - Fixed the REST API schema for several structured JSON fields that previously rendered as untyped objects.
- [#9337](https://github.com/nautobot/nautobot/issues/9337) - Fixed `Job.task_queues` property returning a deferred-evaluation QuerySet instead of the documented list of strings. This in turn fixes a potential database deadlock when bulk-deleting Job records.
- [#9342](https://github.com/nautobot/nautobot/issues/9342) - Fixed `CustomFieldManager.populate_list_caches()` writing the custom field listing under the wrong cache key, causing cache misses during GraphQL schema generation.

### Documentation in v3.2.2

- [#978](https://github.com/nautobot/nautobot/issues/978) - Added a warning to the SSO documentation that only a single SAML identity provider is supported at a time.
- [#4783](https://github.com/nautobot/nautobot/issues/4783) - Corrected the local observability stack documentation to note that host ports 4317/4318 are published by Tempo, while the OpenTelemetry Collector is reachable only as `otel:4317` on the internal Docker network.
- [#6834](https://github.com/nautobot/nautobot/issues/6834) - Fixed the Okta SAML documentation example to set `requestedAuthnContext` via `SOCIAL_AUTH_SAML_SECURITY_CONFIG` instead of the unsupported per-IdP `requested_authn_context`, `force_authn`, and `allow_unsolicited` keys.
- [#9324](https://github.com/nautobot/nautobot/issues/9324) - Enhanced the ["Permissions" administrator guide](../user-guide/administration/guides/permissions.md) with guidance about which permissions should be restricted to highly-trusted users, which permissions are generally safe to grant to all users, etc.

### Housekeeping in v3.2.2

- [#4783](https://github.com/nautobot/nautobot/issues/4783) - Fixed the local development observability stack so it starts cleanly, including Mimir no longer exiting on startup, Grafana anonymous users being able to use Explore, and Promtail only scraping the Nautobot stack's containers.
- [#9337](https://github.com/nautobot/nautobot/issues/9337) - Removed some no-longer-used custom logic for serialization/deserialization of Nautobot records to/from JSON.

## v3.2.1 (2026-07-28)

### Added in v3.2.1

- [#9302](https://github.com/nautobot/nautobot/issues/9302) - Added `BOOLEAN_CHOICES` and `BOOLEAN_WITH_BLANK_CHOICES` to the `nautobot.apps.constants` public API.

### Dependencies in v3.2.1

- [#9313](https://github.com/nautobot/nautobot/issues/9313) - Widened the range of acceptable `cryptography` versions to `>=48.0.1,<50` due to some App dependencies not yet supporting v49 of `cryptography`.

## v3.2.0 (2026-07-27)

### Breaking Changes in v3.2.0

- [GHSA-6jmc-h6f2-46j4](https://github.com/nautobot/nautobot/security/advisories/GHSA-6jmc-h6f2-46j4) - It is no longer possible to pass an `app_name` argument to the `settings_or_config` **Jinja** template filter; this functionality is still supported in Django templates.

### Security in v3.2.0

- [GHSA-h8rv-c7c8-cvmx](https://github.com/nautobot/nautobot/security/advisories/GHSA-h8rv-c7c8-cvmx) - Fixed a REST API information-disclosure issue where the `?depth=N` query parameter exposed the full detail of related objects that the requesting user did not have permission to view. Related objects that the user cannot view are now rendered in a brief `{id, object_type, url, display}` form instead of full detail. The `display` value is included for parity with the UI, where a related object's display value is visible without requiring full view permission on that object. Additionally, the Notes REST API now enforces `view` permission on the object a note is being assigned to on write (POST/PATCH), consistent with other object references.
- [GHSA-6jmc-h6f2-46j4](https://github.com/nautobot/nautobot/security/advisories/GHSA-6jmc-h6f2-46j4) - Restricted the `settings_or_config` template filter and the template `settings` context to a non-sensitive allowlist of Django settings and Constance configuration values.
- [GHSA-6jmc-h6f2-46j4](https://github.com/nautobot/nautobot/security/advisories/GHSA-6jmc-h6f2-46j4) - Removed the ability to pass an `app_name` argument to the `settings_or_config` filter to retrieve values from an app's `PLUGINS_CONFIG` in Jinja templates (this is still supported in Django templates).
- [GHSA-mfwj-pjgx-22v2](https://github.com/nautobot/nautobot/security/advisories/GHSA-mfwj-pjgx-22v2) - Fixed GraphQL not enforcing object-level permissions when traversing to related objects: filtering related objects (e.g. `locations { racks(...) }`), traversing Relationship associations (e.g. `rel_*` fields), forward foreign-key traversal (e.g. `racks { location }`), reverse relations (reverse foreign keys such as `*_set` fields and reverse one-to-one relations such as `module_bay { installed_module }`), and other custom/property-backed related-object accessors (e.g. a Device's `all_interfaces`, cable/connection peers, dynamic group memberships, assigned tags, and legacy `location` accessors on `Prefix`/`VLAN`) now respect the requesting user's view permissions on the related model ([GHSA-mfwj-pjgx-22v2](https://github.com/nautobot/nautobot/security/advisories/GHSA-mfwj-pjgx-22v2)).
- [GHSA-mfwj-pjgx-22v2](https://github.com/nautobot/nautobot/security/advisories/GHSA-mfwj-pjgx-22v2) - Changed GraphQL schema to represent all forward foreign-key fields as nullable (even if not actually nullable as database fields), since a related object the user is not permitted to view is now returned as `null`.
- [GHSA-p99c-c9qx-34fw](https://github.com/nautobot/nautobot/security/advisories/GHSA-p99c-c9qx-34fw) - Fixed a Jinja2 template sandbox escape that allowed users to reach the database cursor via the Django ORM and execute arbitrary SQL.
- [GHSA-p99c-c9qx-34fw](https://github.com/nautobot/nautobot/security/advisories/GHSA-p99c-c9qx-34fw) - Fixed a Jinja2 template sandbox escape that allowed users to reach arbitrary models via the Django application registry.
- [GHSA-qr7c-g3j2-hw5q](https://github.com/nautobot/nautobot/security/advisories/GHSA-qr7c-g3j2-hw5q) - Added enforcement of the `run` permission on the Job Hook dispatch path, fixing a privilege escalation in which a user without the run permission could execute a Job by triggering a Job Hook.
- [#9293](https://github.com/nautobot/nautobot/issues/9293) - Updated development NPM dependency `postcss` to `^8.5.22` to mitigate GHSA-r28c-9q8g-f849.
- [#9294](https://github.com/nautobot/nautobot/issues/9294) - Updated dependency `gitpython` to `>=3.1.55,<3.2` to mitigate GHSA-94p4-4cq8-9g67.
- [#9294](https://github.com/nautobot/nautobot/issues/9294) - Updated documentation dependency `mkdocs-material` to `~9.7.7` to mitigate GHSA-xvg9-69gf-fjrf.

### Added in v3.2.0

- [GHSA-mfwj-pjgx-22v2](https://github.com/nautobot/nautobot/security/advisories/GHSA-mfwj-pjgx-22v2) - Added GraphQL type-definition helper methods `permission_safe_resolver` and `permission_safe_attribute_resolver`. Apps defining custom GraphQL type classes may need to use these methods in some cases to prevent object-permission enforcement gaps similar to GHSA-mfwj-pjgx-22v2.
- [#9281](https://github.com/nautobot/nautobot/issues/9281) - Added a loading spinner to HTMX-driven buttons while their request is in flight.

### Deprecated in v3.2.0

- [#9285](https://github.com/nautobot/nautobot/issues/9285) - Deprecated `check_and_call_git_repository_function` in favor of `git_repository_sync_view`.

### Fixed in v3.2.0

- [#9174](https://github.com/nautobot/nautobot/issues/9174) - Fixed the OpenAPI schema for the Cable `terminations` field.
- [#9252](https://github.com/nautobot/nautobot/issues/9252) - Fixed the action button showing a caret when `add` is present but neither `import` nor `export` is.
- [#9285](https://github.com/nautobot/nautobot/issues/9285) - Fixed GitRepository sync REST API endpoint not applying object-level permission restrictions (`restrict()`) when retrieving the repository.
- [#9295](https://github.com/nautobot/nautobot/issues/9295) - Fixed `contains` filter on IP Address Ranges matching ranges of the wrong IP family due to raw byte comparison without IP version scoping.
- [#9299](https://github.com/nautobot/nautobot/issues/9299) - Fixed an `IndentationError` in the generated `nautobot_config.py` caused by an uncommented `EMAIL_SSL_KEYFILE` line in the configuration template.
- [#9300](https://github.com/nautobot/nautobot/issues/9300) - Fixed `JobConsoleEntry` model incorrectly being flagged as supporting object-metadata and data-compliance features.

### Dependencies in v3.2.0

- [#9294](https://github.com/nautobot/nautobot/issues/9294) - Updated dependency `kubernetes` to `>=36.0.3,<37`.
- [#9294](https://github.com/nautobot/nautobot/issues/9294) - Updated dependency `packaging` to `>=23.2`.
- [#9294](https://github.com/nautobot/nautobot/issues/9294) - Updated dependency `regex` to `>=2026.7.19`.

### Documentation in v3.2.0

- [GHSA-h8rv-c7c8-cvmx](https://github.com/nautobot/nautobot/security/advisories/GHSA-h8rv-c7c8-cvmx) - Added documentation describing the behavior of the REST API with respect to object permissions.
- [GHSA-qr7c-g3j2-hw5q](https://github.com/nautobot/nautobot/security/advisories/GHSA-qr7c-g3j2-hw5q) - Added documentation clarifying that a Job Hook is only dispatched when the user responsible for the triggering change has permission to run the target Job.
- [#9285](https://github.com/nautobot/nautobot/issues/9285) - Clarified that managing a Git repository (create, change, sync) grants arbitrary code execution on the worker and that syncing repository-provided Jobs does not require the Job run permission.
- [#9291](https://github.com/nautobot/nautobot/issues/9291) - Fixed a minor documentation issue with the 3.2 release notes.
- [#9303](https://github.com/nautobot/nautobot/issues/9303) - Update `notices.md` release notes.

### Housekeeping in v3.2.0

- [#9285](https://github.com/nautobot/nautobot/issues/9285) - Refactored GitRepository sync/dry-run logic so that both the UI and REST API views share a common validation helper (`get_git_repository_for_sync()`) and enqueue jobs exclusively through the `GitRepository.sync()` model method, instead of calling the `enqueue_*` datasource functions directly.
- [#9293](https://github.com/nautobot/nautobot/issues/9293) - Updated development NPM dependencies `eslint` and `@eslint/js` to `^9.39.5`.
- [#9293](https://github.com/nautobot/nautobot/issues/9293) - Updated development NPM dependency `autoprefixer` to `^10.5.4`.
- [#9294](https://github.com/nautobot/nautobot/issues/9294) - Updated development dependency `coverage` to `~7.15.2`.
- [#9294](https://github.com/nautobot/nautobot/issues/9294) - Updated development dependency `faker` to `^40.35.0`.
- [#9294](https://github.com/nautobot/nautobot/issues/9294) - Updated documentation dependency `mkdocstrings` to `~1.0.6`.
- [#9294](https://github.com/nautobot/nautobot/issues/9294) - Updated development dependency `pymarkdownlnt` to `~0.9.39`.

## v3.2.0b2 (2026-07-23)

### Security in v3.2.0b2

- [#8930](https://github.com/nautobot/nautobot/issues/8930) - Updated npm development dependency `brace-expansion` to `1.1.16` to mitigate CVE-2026-13149.
- [#8930](https://github.com/nautobot/nautobot/issues/8930) - Updated npm development dependency `fast-uri` to `3.1.4` to mitigate CVE-2026-16221 and CVE-2026-13676.
- [#8930](https://github.com/nautobot/nautobot/issues/8930) - Updated npm development dependency `immutable` to `5.1.9` to mitigate CVE-2026-59879 and CVE-2026-59880.
- [#8930](https://github.com/nautobot/nautobot/issues/8930) - Updated npm development dependency `js-yaml` to `4.3.0` to mitigate CVE-2026-59869.
- [#8930](https://github.com/nautobot/nautobot/issues/8930) - Updated npm development dependency `shell-quote` to `1.10.0` to mitigate CVE-2026-13311.
- [#9218](https://github.com/nautobot/nautobot/issues/9218) - Updated dependency `django` to `>=5.2.16,<5.3` to mitigate CVE-2026-48588, CVE-2026-53877, and CVE-2026-53878.
- [#9219](https://github.com/nautobot/nautobot/issues/9219) - Updated dependency `Pillow` to `>=12.3.0,<13` to mitigate multiple CVEs.
- [#9278](https://github.com/nautobot/nautobot/issues/9278) - Updated dependency `gitpython` to `>=3.1.54,3.2.0` to mitigate multiple security vulnerabilities.

### Added in v3.2.0b2

- [#4783](https://github.com/nautobot/nautobot/issues/4783) - Added opt-in support for [OpenTelemetry](https://opentelemetry.io/) traces, metrics, and logs, disabled by default and enabled via the `OTEL_PYTHON_DJANGO_INSTRUMENT` setting.
- [#4783](https://github.com/nautobot/nautobot/issues/4783) - Added the `NAUTOBOT_OTEL_EXTRA_INSTRUMENTORS` setting to enable additional OpenTelemetry library instrumentors at startup.
- [#7494](https://github.com/nautobot/nautobot/issues/7494) - Added `source_version` property to the `Job` model, exposing the version of the source code providing the job — the Nautobot version for system Jobs, the App version for App-provided Jobs, or the `current_head` commit hash for Jobs provided by a Git repository.
- [#7494](https://github.com/nautobot/nautobot/issues/7494) - Added the Job's source version to the "Running job" log entry recorded at the start of each Job run.
- [#7494](https://github.com/nautobot/nautobot/issues/7494) - Added display of the Job source version to the Job detail view and as an optional column on the Jobs list view.
- [#8870](https://github.com/nautobot/nautobot/issues/8870) - Added ability to add VirtualDeviceContext objects to a ControllerManagedDeviceGroup.
- [#9045](https://github.com/nautobot/nautobot/issues/9045) - Added a `vm_interfaces` filter to `VLANFilterSet`, allowing VLANs to be filtered by the VM interface(s) they are assigned to (tagged or untagged).
- [#9221](https://github.com/nautobot/nautobot/issues/9221) - Added a link to the IP Address Range name column, falling back to the range's string representation for ranges without a name.
- [#9232](https://github.com/nautobot/nautobot/issues/9232) - Added a "Searchable Fields by Model" documentation page and a search bar tooltip, both listing the fields matched by each model's list-view search bar. The documentation page is generated from each model's `SearchFilter` via the new `generate_searchable_fields` management command, and the tooltip appears when hovering over the help icon in the search bar.
- [#9236](https://github.com/nautobot/nautobot/issues/9236) - Added `has_cable` filter to "basic" filter forms for all cable termination models.
- [#9243](https://github.com/nautobot/nautobot/issues/9243) - Added `kind` filter to Interface "basic" filter form.
- [#9245](https://github.com/nautobot/nautobot/issues/9245) - Added IP Address Ranges to Stats in Tenant detail view.
- [#9254](https://github.com/nautobot/nautobot/issues/9254) - Added Cloud as an edition of Nautobot.
- [#9255](https://github.com/nautobot/nautobot/issues/9255) - Added the ability to set Django email settings via `NAUTOBOT_EMAIL_*` environment variables.
- [#9262](https://github.com/nautobot/nautobot/issues/9262) - Added `size` Property To `IPAddressRange` Model And `IPAddressRangeUIViewSet`
- [#9265](https://github.com/nautobot/nautobot/issues/9265) - Added bulk edit to IP Address Ranges list view.
- [#9265](https://github.com/nautobot/nautobot/issues/9265) - Added `IP Address Ranges` tab to Namespace detail view.
- [#9271](https://github.com/nautobot/nautobot/issues/9271) - Added `SavedView` support to `ObjectChange` list view.

### Changed in v3.2.0b2

- [#9045](https://github.com/nautobot/nautobot/issues/9045) - Changed the device/module component bulk-create form (`name_pattern`/`label_pattern`) to render and validate custom fields, relationships, object notes, and dynamic group assignments by borrowing those fields onto the create form from the per-instance model form.
- [#9196](https://github.com/nautobot/nautobot/issues/9196) - Updated Device detail view "Module Bays" tab to render a tree view with interactive expanding and collapsing of child modules and module bays.
- [#9223](https://github.com/nautobot/nautobot/issues/9223) - Renamed the feature from `Job Revocation` to `Job Cancel`. All user-facing terminology now uses `cancel` instead of `revoke`.
- [#9223](https://github.com/nautobot/nautobot/issues/9223) - The cancel API preview (`GET` on the cancel endpoint) no longer returns the `action` and `action_description` fields.
- [#9223](https://github.com/nautobot/nautobot/issues/9223) - Reworked the Cancel Job confirmation popup.
- [#9223](https://github.com/nautobot/nautobot/issues/9223) - Renamed Job Result columns to use "cancel" terminology and Title Case.
- [#9223](https://github.com/nautobot/nautobot/issues/9223) - `ButtonsColumn` now treats `buttons=()` as "no buttons" instead of falling back to the default set.
- [#9236](https://github.com/nautobot/nautobot/issues/9236) - Changed behavior of Cable create/edit form to entirely omit endpoints that are already connected to a different cable, instead of the previous behavior of displaying them but disabling them as options.
- [#9241](https://github.com/nautobot/nautobot/issues/9241) - Job cancellation now requires the new `extras.cancel_job` permission instead of `extras.run_job`. The submitter of a job can still cancel their own job with only `extras.view_jobresult` (no `cancel_job` needed). Any other user needs `extras.cancel_job` scoped (object-level) to the specific Job. Staff status no longer grants the ability to cancel another user's job.
- [#9243](https://github.com/nautobot/nautobot/issues/9243) - Changed Cable create/edit form to not present "embedded search" options for the individual terminations (interface, front port, etc.).
- [#9245](https://github.com/nautobot/nautobot/issues/9245) - Changed the Add IP Address Range button to also pre-fill `end_address` (first three octets of start, IPv4 only).
- [#9265](https://github.com/nautobot/nautobot/issues/9265) - Changed ProtectedError message when Prefix is deleted and IP Address or IP Address Ranges are left without a parent.
- [#9277](https://github.com/nautobot/nautobot/issues/9277) - Changed `Prefix.get_available_ips()` to exclude only exclusive IP Address Ranges, aligning availability with IPAddress validation. The `/available-ips/` API endpoint now lists and allocates addresses inside non-exclusive ranges. Removed the unused `exclude_child_ips` parameter.
- [#9286](https://github.com/nautobot/nautobot/issues/9286) - Updated Marketplace entries for Apps introduced in 3.2.

### Removed in v3.2.0b2

- [#9223](https://github.com/nautobot/nautobot/issues/9223) - Removed the delete action button from running or pending Job Results. A running or pending job now offers only Cancel Job.

### Fixed in v3.2.0b2

- [#8677](https://github.com/nautobot/nautobot/issues/8677) - Fixed Provider `noc_contact` and `admin_contact` fields no longer being rendered as Markdown on the Provider detail view.
- [#9062](https://github.com/nautobot/nautobot/issues/9062) - Fixed duplicated parent form dropdowns when an embedded "Add a new ..." modal was submitted with a validation error and then dismissed.
- [#9120](https://github.com/nautobot/nautobot/issues/9120) - Fixed negation (`__n`) filtering of multi-select custom fields, which previously matched all records instead of excluding records containing the specified value.
- [#9194](https://github.com/nautobot/nautobot/issues/9194) - Fixed UI horizontal "wiggle" when opening/closing various modal dialogs.
- [#9208](https://github.com/nautobot/nautobot/issues/9208) - Fixed the Worker and Traceback sections on the Job Result "Advanced" tab not updating without a manual page refresh while a job runs or after it completes.
- [#9229](https://github.com/nautobot/nautobot/issues/9229) - Fixed a race condition in the cable type creation form where submitting immediately after changing the connector counts or total lanes could fail validation because the lane mapping table had not finished regenerating.
- [#9236](https://github.com/nautobot/nautobot/issues/9236) - Fixed inability to swap or reassign a saved cable's terminations in the cable edit form by filtering termination dropdowns server-side to endpoints that are uncabled or already on the cable being edited.
- [#9245](https://github.com/nautobot/nautobot/issues/9245) - Fixed IP Address Ranges from descendant Prefixes not displaying correctly on a parent Prefix.
- [#9245](https://github.com/nautobot/nautobot/issues/9245) - Fixed incorrect `start_address` pre-fill on the Add IP Address Range button.
- [#9246](https://github.com/nautobot/nautobot/issues/9246) - Fixed bulk IP address creation silently doing nothing (raising an uncaught `IntegrityError`) when a pattern collided with an existing address. The collision is now reported as a validation error on the form.
- [#9249](https://github.com/nautobot/nautobot/issues/9249) - Extended the `Cable.objects` backward-compatibility shims to also accept `termination_[a|b]_type_id` (integer `ContentType` PK) in lookups such as `filter()`, `get()`, and `get_or_create()`, as well as in `Cable(...)` construction, matching the existing `termination_[a|b]_type`/`termination_[a|b]_id` support.
- [#9253](https://github.com/nautobot/nautobot/issues/9253) - Fixed job cancel revoked jobs recovery on Redis Sentinel/cluster by using Celery's broker connection instead of parsing the broker URL.
- [#9263](https://github.com/nautobot/nautobot/issues/9263) - Improved performance of "live search" feature.
- [#9264](https://github.com/nautobot/nautobot/issues/9264) - Fixed bulk "Select All" delete and edit operations ignoring a view's implicit `alter_queryset()` scoping.
- [#9266](https://github.com/nautobot/nautobot/issues/9266) - Fixed `ComputedFieldColumn` rendering its fallback value on non-matching row types in interleaved tables (e.g. Prefix > IP Addresses). Such cells now render a placeholder.
- [#9273](https://github.com/nautobot/nautobot/issues/9273) - Fixed the worker liveness probe file to be updated based on the consumer's connection.
- [#9276](https://github.com/nautobot/nautobot/issues/9276) - Fixed an N+1 query problem on the Interfaces REST API.
- [#9277](https://github.com/nautobot/nautobot/issues/9277) - Improved performance of "ip address ranges" feature.
- [#9283](https://github.com/nautobot/nautobot/issues/9283) - Fixed docs link pointing to an authenticated link when on an unauthenticated page.

### Dependencies in v3.2.0b2

- [#8000](https://github.com/nautobot/nautobot/issues/8000) - Updated dependency `cryptography` to `>=49.0.0,<50`.
- [#8000](https://github.com/nautobot/nautobot/issues/8000) - Updated dependency `django-redis` to `>=7.0.0,<7.1`.
- [#8000](https://github.com/nautobot/nautobot/issues/8000) - Updated dependency `django-tables2` to `>=3.0.0,<3.1`. Note that this is a new major version of this dependency and includes a small number of breaking changes which may impact Nautobot Apps. Review the [change log](https://github.com/jieter/django-tables2/blob/v3.0.0/CHANGELOG.md#300-2026-04-13) for details.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated dependency `django-celery-beat` to `==2.9.0`.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated dependency `django-prometheus` to `>=2.5.0,<2.6`.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated dependency `django-structlog` to `>=10.1.0,<10.2`.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated dependency `django-tree-queries` to `>=0.24.0,<0.25`.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated dependency `drf-spectacular` to `>=0.29.0,<0.30`.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated dependency `kubernetes` to `>=36.0.2,<37`.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated dependency `prometheus-client` to `>=0.25.0,<0.26`.
- [#8930](https://github.com/nautobot/nautobot/issues/8930) - Updated NPM dependency `echarts` to `^6.1.0`.
- [#9219](https://github.com/nautobot/nautobot/issues/9219) - Updated dependency `regex` to `>=2026.6.28`.

### Documentation in v3.2.0b2

- [#7319](https://github.com/nautobot/nautobot/issues/7319) - Added documentation clarifying that the `extras.view_fileproxy` permission is required to download a job's output files.
- [#7475](https://github.com/nautobot/nautobot/issues/7475) - Added documentation noting that app-provided `DatasourceContent` callbacks are always called when a Git repository is synced and should always check `repository_record.provided_contents` before taking action.
- [#9223](https://github.com/nautobot/nautobot/issues/9223) - Clarified that canceling a job is not a rollback. It does not add atomic transactions and does not undo work already completed.
- [#9239](https://github.com/nautobot/nautobot/issues/9239) - Updated HA documentation with recommendations for virtual chassis and device redundancy group models.
- [#9275](https://github.com/nautobot/nautobot/issues/9275) - Added workflows diagram to job cancel documention.
- [#9284](https://github.com/nautobot/nautobot/issues/9284) - Update release note docs for 3.2 to include OpenTelemetry and Module Bay view.

### Housekeeping in v3.2.0b2

- [#8000](https://github.com/nautobot/nautobot/issues/8000) - Updated development dependency `django-debug-toolbar` to `~7.0.0`.
- [#8000](https://github.com/nautobot/nautobot/issues/8000) - Updated development dependency `invoke` to `~3.0.3`.
- [#8000](https://github.com/nautobot/nautobot/issues/8000) - Updated development dependency `rich` to `~15.0.0`.
- [#8000](https://github.com/nautobot/nautobot/issues/8000) - Updated development dependency `requests` to `~2.34.2`.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated development dependency `djlint` to `~1.40.4`.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated development dependency `coverage` to `~7.15.0`.
- [#8264](https://github.com/nautobot/nautobot/issues/8264) - Updated development dependency `openapi-spec-validator` to `~0.9.0`.
- [#8930](https://github.com/nautobot/nautobot/issues/8930) - Updated development NPM dependency `autoprefixer` to `^10.5.2`.
- [#8930](https://github.com/nautobot/nautobot/issues/8930) - Updated development NPM dependency `postcss` to `^8.5.16`.
- [#8930](https://github.com/nautobot/nautobot/issues/8930) - Updated development NPM dependency `sass-loader` to `^16.0.8`.
- [#9045](https://github.com/nautobot/nautobot/issues/9045) - Refactored VMInterfaceUIViewSet model related UI views to use `NautobotUIViewSet` and `UI Component Framework`.
- [#9084](https://github.com/nautobot/nautobot/issues/9084) - Refactored Interface model related UI views to use `NautobotUIViewSet`.
- [#9143](https://github.com/nautobot/nautobot/issues/9143) - Refactored ScheduleJob model related UI views to use `UI component framework`.
- [#9170](https://github.com/nautobot/nautobot/issues/9170) - Refactored Interface model related UI views to use `UI component framework`.
- [#9219](https://github.com/nautobot/nautobot/issues/9219) - Updated development dependency `faker` to `^40.28.1`.
- [#9219](https://github.com/nautobot/nautobot/issues/9219) - Updated development dependency `mkdocstrings` to `~1.0.5`.
- [#9219](https://github.com/nautobot/nautobot/issues/9219) - Updated development dependency `ruff` to `~0.15.21`.
- [#9258](https://github.com/nautobot/nautobot/issues/9258) - Updated the CableTerminations migration to be bulk friendly.
- [#9265](https://github.com/nautobot/nautobot/issues/9265) - Refactored NamespaceUIViewSet - changed DistinctViewTab to use UI framework instead of as a separate HTML template.
- [#9287](https://github.com/nautobot/nautobot/issues/9287) - Fixed the development observability stack to work on a fresh clone.

## v3.2.0b1 (2026-07-09)

### Added in v3.2.0b1

- [#5743](https://github.com/nautobot/nautobot/issues/5743) - Added feature to optionally render Computed-Fields as Markdown
- [#8610](https://github.com/nautobot/nautobot/issues/8610) - Added UI views for creating, editing, and deleting `ObjectMetadata` records directly in the web UI.
- [#8610](https://github.com/nautobot/nautobot/issues/8610) - Added "Add metadata" entry point from a model's Metadata tab that opens a pre-filled create form, with the value input adapting to the selected `MetadataType` data type.
- [#8610](https://github.com/nautobot/nautobot/issues/8610) - Added type-aware value rendering in the `ObjectMetadata` list and detail views (linkified URLs, parsed Markdown, pretty-printed JSON, etc.).
- [#8902](https://github.com/nautobot/nautobot/issues/8902) - Added `CableBreakoutType` data model, initial UI, and tests.
- [#8910](https://github.com/nautobot/nautobot/issues/8910) - Added typeahead functionality to header search bar. Results for best matching models show when "in:{model}" search phrase is entered.
- [#8913](https://github.com/nautobot/nautobot/issues/8913) - Added `revoked_by`, `revoked_by_user_name` and `terminated_at` fields to `JobResult`.
- [#8913](https://github.com/nautobot/nautobot/issues/8913) - Added support for terminating running and pending jobs with backend-agnostic strategies for Celery and Kubernetes.
- [#8924](https://github.com/nautobot/nautobot/issues/8924) - Added `manufacturer`, `part_number`, and `has_embedded_transceivers` to `CableType` model.
- [#8927](https://github.com/nautobot/nautobot/issues/8927) - Implemented search bar live search per model.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - Added `Revocation` ObjectFieldsPanel to Advanced Tab in detail JobResult view.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - Added `revoke-job` endpoint to terminate a running or pending Job, or reap it if its worker is gone.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - Added column `Revocation Type` to JobResult list view to see what kind of revoke type was executed.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - Added filter `Revocation Type` to JobResult list view to permit filtering by revocation type Terminated or Reaped.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - Added `Revoke Job` button to JobResult detail view to execute revoke action.
- [#8946](https://github.com/nautobot/nautobot/issues/8946) - Added `GET` and `POST /api/extras/job-results/{id}/revoke/` API endpoints for revoking a running or pending job.
- [#8946](https://github.com/nautobot/nautobot/issues/8946) - Added `celery_kwargs` to `JobResultFactory`.
- [#8946](https://github.com/nautobot/nautobot/issues/8946) - Added `UnknownStrategy` for `RevokeFactory`. Jobs whose `queue_type` is not registered in `RevokeFactory.strategies` now fall back to a reap-only strategy that marks the `JobResult` as revoked without sending a backend signal.
- [#8946](https://github.com/nautobot/nautobot/issues/8946) - Added `Revoke Job` to `JOB_RESULT_BUTTONS`.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added the `CableToCableTermination` model (exposed via `nautobot.dcim.models`), a join table between `Cable` and `CableTermination` instances that allows a cable to have more than two terminations (breakout-cable support). The model is exposed at REST API endpoint `/api/dcim/cables-to-cable-terminations/`.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added an `is_disconnected` boolean filter to `CableFilterSet` for selecting cables with no termination on one or both sides.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added a "Cables" detail tab on `CableType` (`/dcim/cable-types/<pk>/cables/`) listing all cables of that type, and a `cable_count` column to `CableTypeTable`.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added `q` search filter support to `ConsoleConnectionFilterSet`, `InterfaceConnectionFilterSet`, and `PowerConnectionFilterSet`.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added `Cable.add_termination(termination, cable_end, connector=None)` for attaching a `CableTermination` to a saved `Cable` after creation (e.g. for additional breakout connectors that the single A/B `Cable.__init__` kwargs can't express).
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added typed `ManyToManyField` reverse accessors to `Cable` (`cable.interfaces`, `cable.front_ports`, `cable.power_ports`, etc.), and a singular `cable_termination` reverse accessor on each `CableTermination` instance (e.g. `interface.cable_termination`) returning the connected join row.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added `PathEndpoint.get_connected_endpoints()`, returning the resolved destinations of all `CablePath` rows originating from the endpoint (one per breakout lane).
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added a "Cable Status" row to the "Connection" panel on device-component detail views, and extended the "Edit cable / Detach / Delete cable / Mark connected/planned" dropdown (previously only on `Interface`) to the `ConsolePort`, `ConsoleServerPort`, `PowerPort`, `PowerOutlet`, `FrontPort`, and `RearPort` detail views.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added row-action dropdowns to the standalone list views for `ConsolePort`, `ConsoleServerPort`, `PowerPort`, `PowerOutlet`, `Interface`, `FrontPort`, `RearPort`, `DeviceBay`, and `ModuleBay` (previously only the per-device/per-module embedded tables exposed these actions).
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Added abstract `perform_reap` method to `JobRevokeStrategy` class.
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Added implementation for K8s revoke job.
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Added `revocation_type` to `JobResult` model to track which type of revocation was done.
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Added `TYPE_ABANDONED` to `JobRevocationTypeChoices`.
- [#9019](https://github.com/nautobot/nautobot/issues/9019) - Added a `select_related` on every per-type FK column to the `CableViewSet`, `CableToCableTerminationViewSet`, and `CableUIViewSet` querysets and switched `Cable._get_termination_attr` / `terminations_a` / `terminations_b` to iterate the prefetched `terminations` cache so listing cables (both REST API and UI) no longer runs an N+1 of queries per join row.
- [#9019](https://github.com/nautobot/nautobot/issues/9019) - Added a `Meta.default_m2m_fields` extension to `nautobot.core.api.serializers.OptInFieldsMixin`. Subclasses can list ListSerializer / ManyRelatedField source names that should be included in API responses by default (alongside the global `DEFAULT_M2M_FIELDS` of `tags`/`content_types`/`object_types`) without requiring callers to pass `?exclude_m2m=False`.
- [#9019](https://github.com/nautobot/nautobot/issues/9019) - Added writability to the `terminations` field on the `Cable` REST API serializer. POST and PATCH on `/api/dcim/cables/` now accept a `terminations` object keyed by side (`a`/`b`) then 1-indexed connector number; each slot value is either `{"object_type": "<app.model>", "id": "<uuid>"}` to plug in (or replace) that connector's termination, or `null` to delete the existing row at that connector. Sides and connectors omitted from the payload are left untouched (PATCH-style merge semantics, with explicit `null` as the delete sentinel). The entire payload is applied in a single transaction; per-row validation is delegated to `CableToCableTerminationSerializer` so model-level errors come back as 400.
- [#9051](https://github.com/nautobot/nautobot/issues/9051) - Added `nautobot-server create_breakout_demo_data` command.
- [#9065](https://github.com/nautobot/nautobot/issues/9065) - Added the `IPAddressRange` model to represent a contiguous span of IP addresses within a parent Prefix, without creating individual IPAddress records for each address.
- [#9078](https://github.com/nautobot/nautobot/issues/9078) - Reworked the "Connection" panel on `Interface`, `ConsolePort`, `ConsoleServerPort`, `PowerPort`, `PowerOutlet`, `FrontPort`, `RearPort`, `CircuitTermination`, and `PowerFeed` detail views to show _all_ cable peers and _all_ connected endpoints of a multi-termination ("breakout") cable rather than only the first. Each line shows a type icon and the resolved-path reachability where applicable.
- [#9078](https://github.com/nautobot/nautobot/issues/9078) - Added per-type `<Type> Endpoints` panels to the `Interface`, `ConsolePort`, `ConsoleServerPort`, `PowerPort`, and `PowerOutlet` detail views, listing the details of every connected endpoint grouped by type.
- [#9078](https://github.com/nautobot/nautobot/issues/9078) - Added a reusable `nautobot.apps.ui.ConnectionPanel` UI component that renders a `CableTermination`'s cable, cable peers, and connected endpoints as a detail panel.
- [#9078](https://github.com/nautobot/nautobot/issues/9078) - Added a reusable `nautobot.apps.ui.ConnectedEndpointsPanel` UI component, and used it to add per-type connected-endpoint tables to the `CircuitTermination` detail view.
- [#9093](https://github.com/nautobot/nautobot/issues/9093) - Added "Cable Peer" and "Connection" columns to `CircuitTerminationTable`.
- [#9095](https://github.com/nautobot/nautobot/issues/9095) - Added standard CRUD UI views (list, detail, add/edit, delete, bulk edit/delete) for the IPAddressRange model.
- [#9095](https://github.com/nautobot/nautobot/issues/9095) - Added an "IP Address Ranges" tab to the Prefix detail view listing the ranges contained within a Prefix.
- [#9095](https://github.com/nautobot/nautobot/issues/9095) - Added an IP Address Ranges panel to the Role detail view for roles associated with the IPAddressRange content type.
- [#9095](https://github.com/nautobot/nautobot/issues/9095) - Added REST API for the IPAddressRange model.
- [#9095](https://github.com/nautobot/nautobot/issues/9095) - Added IPAddressRange filtering by name, namespace, parent Prefix, start/end address, and by an address contained within a range.
- [#9105](https://github.com/nautobot/nautobot/issues/9105) - Added graphql type object `IPAddressRangeType`.
- [#9108](https://github.com/nautobot/nautobot/issues/9108) - Added a `breakout_position` field to `Interface` to map a child (sub-)interface to a specific position on its parent interface's breakout-cable trunk connector.
- [#9108](https://github.com/nautobot/nautobot/issues/9108) - Added indication of breakout child-interface position mapping in the cable-peer and connection table columns, the parent and child interface detail views, and the cable trace SVG renderer.
- [#9108](https://github.com/nautobot/nautobot/issues/9108) - Added support for path tracing from a trunk interface's subinterface.
- [#9110](https://github.com/nautobot/nautobot/issues/9110) - Added utilization reporting for IP Address Ranges, showing the percentage of addresses within a range occupied by IP Addresses.
- [#9121](https://github.com/nautobot/nautobot/issues/9121) - Added a reusable `copy_button` template tag for rendering hover copy-to-clipboard buttons.
- [#9126](https://github.com/nautobot/nautobot/issues/9126) - Added a `NAUTOBOT_EDITION` setting reflecting the installed edition (Community, Professional, or Enterprise).
- [#9126](https://github.com/nautobot/nautobot/issues/9126) - Added a `navbar_icon` branding key to `BRANDING_FILEPATHS` for customizing the navbar icon independently of the favicon.
- [#9147](https://github.com/nautobot/nautobot/issues/9147) - Added rendering of IP Ranges inline within the IP Addresses tab of the Prefix detail view, including nested available-IP blocks and subtree indentation for contained addresses.
- [#9158](https://github.com/nautobot/nautobot/issues/9158) - Added a utilization bar to the IP Address Range detail view, showing the percentage of addresses in the range that are assigned to IPAddress objects.
- [#9158](https://github.com/nautobot/nautobot/issues/9158) - Added a table of contained IP Addresses to the IP Address Range detail view, with an "Add IP Address" button pre-filled with the first available address in the range; the table is hidden for exclusive ranges and button "Add IP Address" is hidden when no addresses remain available.
- [#9171](https://github.com/nautobot/nautobot/issues/9171) - Added "More..." button to the live search results list if there are more entries to be displayed.
- [#9177](https://github.com/nautobot/nautobot/issues/9177) - Updated the login page appearance and added the Nautobot edition to the About page.

### Changed in v3.2.0b1

- [#8610](https://github.com/nautobot/nautobot/issues/8610) - Changed `ObjectMetadata.assigned_object_type` to `on_delete=CASCADE`; deleting a `ContentType` now cascades to its `ObjectMetadata` records instead of nulling them out.
- [#8911](https://github.com/nautobot/nautobot/issues/8911) - Moved `nautobot.dcim.elevations` module to `nautobot.dcim.svg.rack_elevation`.
- [#8911](https://github.com/nautobot/nautobot/issues/8911) - Moved `nautobot.dcim.breakout_diagram` module to `nautobot.dcim.svg.cable_breakout`.
- [#8911](https://github.com/nautobot/nautobot/issues/8911) - Changed `/dcim/cable-breakout-types/mapping-editor/` HTMX endpoint from GET to POST to avoid problems with complex mappingst.
- [#8921](https://github.com/nautobot/nautobot/issues/8921) - `job_kwargs` is now a required parameter for `create_schedule`, `enqueue_job`, `execute_job` and `run_job_for_testing`. Previously optional, this argument is now mandatory to ensure consistent job configuration and avoid implicit defaults. Calls that rely on `**extra_kwargs` to provide job inputs will still work, but will emit a warning. This fallback will be removed in a future release.
- [#8921](https://github.com/nautobot/nautobot/issues/8921) - Updated `runjob` command data behavior. The default value is now `{}` instead of allowing `None`.
- [#8921](https://github.com/nautobot/nautobot/issues/8921) - Added stricter validation for job inputs in `validate_job_and_job_data`. Now raises ValueError if `data=None`.
- [#8921](https://github.com/nautobot/nautobot/issues/8921) - Added stricter validation for job inputs in `apply_sync`. Now raises ValueError if `entry.kwargs=None`.
- [#8924](https://github.com/nautobot/nautobot/issues/8924) - Renamed `CableBreakoutType` model to `CableType` to reflect a broader scope; renamed associated classes, URL paths, and permissions accordingly.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - Recreated migrations file due to change filed `terminated_at` to `date_terminated` in JobResult model.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - Changed job result log level to FAILURE from INFO in revoke flow.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - Changed `job_label.html`. Added handling for all other current JobResultStatusChoices values.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - Changed `render_jobresult_status`. Added handling for all other current JobResultStatusChoices values.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - `Result Data` in `Summary of Result` panel on JobResult detail view is only rendered when job result status is SUCCESS.
- [#8935](https://github.com/nautobot/nautobot/issues/8935) - `Duration` in `Summary of Result` panel on JobResult detail view is only rendered when `date_done` and `date_started` are set.
- [#8946](https://github.com/nautobot/nautobot/issues/8946) - Job revocation (both UI and API) now requires the `extras.run_job` permission.
- [#8946](https://github.com/nautobot/nautobot/issues/8946) - All users must have the `extras.run_job` permission to revoke a job. Non-staff users can only revoke jobs they themselves submitted. Staff users can additionally revoke jobs submitted by other users.
- [#8946](https://github.com/nautobot/nautobot/issues/8946) - `RevokeFactory.get_strategy()` no longer raises `ValueError` for unknown queue types. It returns an `UnknownStrategy` instance instead.
- [#8963](https://github.com/nautobot/nautobot/issues/8963) - Changed homepage layout from CSS `columns` to Bootstrap grid.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Replaced the `cable` `ForeignKey` on the `CableTermination` abstract model with a new `CableToCableTermination` join table, allowing more than two terminations per cable for breakout-cable support. The `cable` attribute is preserved as a read-only property; backward-compatibility query translation for `Interface.objects.filter(cable=...)`, `select_related("cable")`, etc. is provided with a `DeprecationWarning` pointing at the new `cable_termination__cable[...]` paths. Note: `Q(cable=...)`, `order_by("cable")`, and `values("cable")` are not translated. Assignments to `Cable.termination_a`/`Cable.termination_b` (and their `*_type`/`*_id` counterparts) on unsaved instances continue to work and are materialized into `CableToCableTermination` rows on save.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Removed the private `_cable_peer`, `_cable_peer_type`, and `_cable_peer_id` cache fields from the `CableTermination` abstract model; cable peers are now resolved on demand via the `CableToCableTermination` join table. Public APIs (`get_cable_peer()`, REST `cable_peer`/`cable_peer_type`, GraphQL `cable_peer_*` fields) are unchanged.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Replaced the private `_path` `ForeignKey` on the `PathEndpoint` abstract model with a `cable_paths` `GenericRelation` resolving through `CablePath.origin`. The public `path`, `trace()`, and `connected_endpoint` accessors are unchanged. Query usages of `_path__...` should be rewritten as `cable_paths__...` (a multi-row reverse relation, so `distinct()` is typically required for `filter()` / `count()` / `exclude()`).
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Extended `CablePath` to support breakout cables. Each row now records a `peer_connector` integer identifying which lane it represents, and `CablePath.from_origin()` / `get_cable_peer()` accept a `peer_connector=<int>` kwarg for lane-specific peer lookup. `disconnect_termination()` and `rebuild_paths()` are lane-aware. The `CableType.mapping`-driven fan-out was reworked to iterate distinct peer-side connectors, eliminating redundant `CablePath` rows for cable shapes like 1×N → M×K where multiple lanes land on the same peer-side connector.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - With the addition of breakout-cable support, `Cable.termination_a`/`termination_b` (and `connected_lanes`, `get_lanes()`) now specifically refer to connector 1 on each side rather than "the" termination on that side; for non-breakout cables this is the same termination as before. `Cable.total_lanes` returns `1` for non-breakout cables. Callers that need to enumerate every termination on a breakout cable should iterate `cable.terminations` (or the typed M2M fields like `cable.interfaces`) instead.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Changed `CableType` to reject edits to `a_connectors`, `b_connectors`, or `total_lanes` (and related breakout attributes) once any `Cable` of that type exists, since changing the connector layout would invalidate existing terminations and paths. The fields remain editable while no cables reference the `CableType`.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Reworked `InterfaceConnectionsListView` (UI), `InterfaceConnectionViewSet` (REST API), `InterfaceConnectionTable`, `InterfaceConnectionFilterSet`, and the homepage "Interfaces" connection counter to operate over `CablePath` rows rather than `Interface` rows. Each breakout-cable lane now surfaces as its own connection row (previously only the primary lane was shown), and filter parameters (`device_id`, `device`, `location`) now match either endpoint of a connection rather than only the canonical "A" side. The REST API JSON response shape (`interface_a`, `interface_b`, `connected_endpoint_reachable`) is unchanged.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Replaced the per-component `ConnectCableTo*Form` classes (one per termination type) and the `dcim/cable_connect.html` template with a single unified `cable_add` form. The per-port `<port>_connect` URLs still exist but now redirect into `cable_add` with A-side identity and an optional B-side type pre-selection. The unified form is HTMX-driven (previously jQuery-based) and selects a B-side termination type compatible with the A-side as the default (e.g. `PowerPort` → `PowerOutlet`) rather than always defaulting to `Interface`.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Consolidated the per-termination-type "Connect to …" entries in device-component row-action dropdowns and in the "Connection" panel of device-component, power-feed, and circuit-termination detail views into a single "Add Cable" action linking into the unified `cable_add` form. The cable-actions dropdown renames `Disconnect` to `Detach cable from <termination>` and refreshes icons to avoid clashes with the surrounding `Edit/Delete <component>` entries.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Reworked the `Cable` list view's `CableTable`: added a `cable_type` column, added multi-termination `terminations_a`/`terminations_b` columns that render every termination on each side of the cable, and added an `actions` column. The single-termination columns `termination_a` (etc.) remain available for backwards compatibility as opt-in column choices.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Changed the UI-framework `components/panel/footer_content_table.html` partial to default the `return_url` on footer-button bulk actions to the current page (preserving query string), so submitting a bulk action from a detail-view panel returns to that panel rather than the model's generic list view. Existing `action-url` values that already specify `return_url` are left untouched.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Changed the seeded default "AOC Fanout" `CableType` records (1x2, 1x4, 1x8, 2x4) to set `has_embedded_transceivers=True`.
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Updated extras migration 0143 so that all changes related to the “revoke” action would be included in a single file.
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Changed `is_alive` to `liveness` with 3 state: `JobLiveness.RUNNING`, `JobLiveness.NOT_RUNNING` and `JobLiveness.UNKNOWN`.
- [#9019](https://github.com/nautobot/nautobot/issues/9019) - Replaced the per-type many-to-many fields (`interfaces`, `front_ports`, `rear_ports`, `circuit_terminations`, `console_ports`, `console_server_ports`, `power_feeds`, `power_outlets`, `power_ports`) on the `Cable` REST API serializer with a single `terminations` field keyed by side (`a`/`b`) then 1-indexed connector number, mirroring the physical structure of the cable. Each slot value is the brief representation (default depth) or the full nested serializer (`?depth>=1`) of the termination at that connector — polymorphic across Interface / CircuitTermination / ConsolePort / FrontPort / RearPort / PowerPort / PowerOutlet / PowerFeed — and uncabled connectors on breakout cables are surfaced as explicit `null` slots. `terminations` is suppressed in CSV exports (the format can't meaningfully flatten the nested per-slot structure); use `/api/dcim/cables-to-cable-terminations/?cable=<pk>` for per-row CSV detail. Extended `BaseModelSerializer.get_field_names` to drop reverse-FK (one-to-many) model accessors alongside many-to-many accessors when a serializer is rendered as nested or for CSV — previously only forward `ManyToManyDescriptor` fields were filtered.
- [#9051](https://github.com/nautobot/nautobot/issues/9051) - The cable path trace view now renders the trace as a single server-side SVG diagram, replacing the previous per-object-type HTML templates.
- [#9051](https://github.com/nautobot/nautobot/issues/9051) - Cable path trace diagrams now depict breakout cable fan-outs, rendering each downstream lane as its own branch, including unconnected lanes.
- [#9060](https://github.com/nautobot/nautobot/issues/9060) - Module Bays and Modular Components (Interfaces, FrontPorts, etc) set root device at every level in the hierarchy.
- [#9065](https://github.com/nautobot/nautobot/issues/9065) - Changed `IPAddress.clean()` to reject creating an IP address that falls within an exclusive IPAddressRange.
- [#9065](https://github.com/nautobot/nautobot/issues/9065) - Changed `Prefix.clean()` to reject network/prefix-length edits that would leave a contained IPAddressRange no longer fully within the Prefix.
- [#9093](https://github.com/nautobot/nautobot/issues/9093) - Improved rendering of `terminations_a` and `terminations_b` columns in `CableTable`.
- [#9093](https://github.com/nautobot/nautobot/issues/9093) - Adjusted rendering of `cable_peer` and `connection` columns in cable termination tables.
- [#9093](https://github.com/nautobot/nautobot/issues/9093) - Standardized device component icons across various tables and menus.
- [#9093](https://github.com/nautobot/nautobot/issues/9093) - Updated styling of populated rows in device DeviceBay and ModuleBay tables.
- [#9095](https://github.com/nautobot/nautobot/issues/9095) - Changed `related_name` on Tenant and Prefix models from `ip_ranges` to `ip_address_ranges`.
- [#9110](https://github.com/nautobot/nautobot/issues/9110) - Changed Prefix utilization to include IP Address Ranges marked as fully utilized, without double-counting IP Addresses that fall within such a range.
- [#9110](https://github.com/nautobot/nautobot/issues/9110) - Changed the Prefix available-IP calculation to exclude addresses covered by exclusive IP Address Ranges.
- [#9110](https://github.com/nautobot/nautobot/issues/9110) - Changed Prefix saves to reparent contained IP Address Ranges when a Prefix's network is created or modified, keeping each range attached to the closest Prefix that fully contains it.
- [#9126](https://github.com/nautobot/nautobot/issues/9126) - Changed the navbar icon and favicon to reflect the installed Nautobot edition when no custom branding is configured.
- [#9147](https://github.com/nautobot/nautobot/issues/9147) - Changed `add_available_ipaddresses` to interleave IP Range rows and to account for exclusive ranges when computing available IP blocks.
- [#9158](https://github.com/nautobot/nautobot/issues/9158) - Changed text in `ButtonsColumn` to include model verbose name in "details" and "change log" actions.
- [#9159](https://github.com/nautobot/nautobot/issues/9159) - Changed default sorting of ModularComponentModels to `device_id`, `module_id`, `_name` to avoid full table scan of `dcim_device`.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Changed `Cable.get_lanes()` and `Interface.get_breakout_lane()` to return `CableLane` and `BreakoutLane` dataclasses instead of dicts.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Removed redundant tooltip from Cable breakout diagram.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Made the termination labels in the Cable breakout diagram clickable, linking each connector to its connected termination and its parent.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Refined rendering of breakout cables in trace SVG.
- [#9167](https://github.com/nautobot/nautobot/issues/9167) - Updated homepage panels wrapping order in two-column layout, for screens between 1008px and 1440px.
- [#9169](https://github.com/nautobot/nautobot/issues/9169) - Improved performance of `IPAddress` and `IPAddressRange` validation by memoizing closest-parent Prefix lookups per namespace and host, avoiding redundant database queries between `clean()` and `save()`.
- [#9174](https://github.com/nautobot/nautobot/issues/9174) - Change `CableSerializer` `get_terminations` and `_parse_terminations_payload` Structure. New json structure pushes nested connectors up a level and combine with the side key.
- [#9180](https://github.com/nautobot/nautobot/issues/9180) - Updated the default breakout cable types to the most basic set.
- [#9187](https://github.com/nautobot/nautobot/issues/9187) - Changed how the active Nautobot edition is determined.
- [#9193](https://github.com/nautobot/nautobot/issues/9193) - Re-organized `result` field in JobResult UI to ensure consistency with the API.
- [#9197](https://github.com/nautobot/nautobot/issues/9197) - Changed the Interface Connections list view and REST API (`/dcim/interface-connections/`) to group a breakout cable's lanes together: the trunk interface is canonicalized onto the A side (shown once in the UI) and its fan-out endpoints are returned as consecutive rows on the B side, instead of being scattered. Added `origin_fans_out` and `destination_fans_out` fields to `CablePath` to support this without per-row queries, and standardized the shared queryset/ordering via `CablePath.interface_connections()`.

### Deprecated in v3.2.0b1

- [#8921](https://github.com/nautobot/nautobot/issues/8921) - Deprecated passing job parameters as loose `**extra_kwargs` to `JobResult.enqueue_job()`, `JobResult.execute_job()`, and `nautobot.apps.testing.run_job_for_testing()`. Job parameters must now be passed as a single `job_kwargs` dict argument. The legacy calling style still works for backward compatibility but logs a warning, and will be removed in a future release.

### Removed in v3.2.0b1

- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Removed `should_reap` method from `JobRevokeStrategy` class.
- [#9199](https://github.com/nautobot/nautobot/issues/9199) - Removed `CableToCableTermination._termination_device`, not needed any more.

### Fixed in v3.2.0b1

- [#8454](https://github.com/nautobot/nautobot/issues/8454) - Fixed "Too many tables" exception when exporting certain models to CSV from MySQL.
- [#8911](https://github.com/nautobot/nautobot/issues/8911) - Fixed `BreakoutDiagramSVG` to render multiple lanes between a pair of connectors when appropriate.
- [#8911](https://github.com/nautobot/nautobot/issues/8911) - Fixed `BreakoutDiagramSVG` to better render wide lane labels.
- [#8913](https://github.com/nautobot/nautobot/issues/8913) - Fixed `store_result` writing null instead of empty collections for `task_args`, `task_kwargs`, and `celery_kwargs` when no arguments were provided.
- [#8982](https://github.com/nautobot/nautobot/issues/8982) - Fixed a case where the Revoke Job button on the Job Result detail view wouldn't correctly refresh once status is ready.
- [#9001](https://github.com/nautobot/nautobot/issues/9001) - Fixed the `GET` revoke API behavior for JobResult objects already in a terminal state. The endpoint now returns `200 OK` with a `None` preview instead of presenting a `REAP` or `TERMINATE` action. `POST` requests against completed jobs continue to return `409 Conflict`.
- [#9036](https://github.com/nautobot/nautobot/issues/9036) - Fixed missing `form-control` styling on the `Value` and `Assigned object` fields in the ObjectMetadata create/edit form.
- [#9051](https://github.com/nautobot/nautobot/issues/9051) - Fixed cable path tracing through a mid-path breakout cable so that a lane returning to a single trunk peer is followed through, rather than always reporting the path as split.
- [#9051](https://github.com/nautobot/nautobot/issues/9051) - Fixed the list of selectable next hops shown for a split cable path when the split originates at a front port; previously only splits at a rear port were handled.
- [#9093](https://github.com/nautobot/nautobot/issues/9093) - Fixed incorrect logic for selecting variant icons for Interfaces in `DeviceModuleInterfaceTable`.
- [#9130](https://github.com/nautobot/nautobot/issues/9130) - Fixed an error when trying to serialize a many-to-many relationship to a model that supports cable terminations.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed errors when creating extremely long cables.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed the `trace_paths` management command (run by `nautobot-server post_upgrade`) not regenerating missing breakout cable fan-out lane paths.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed the `trace_paths` management command aborting partway through when it encountered inconsistent existing cable data (such as a cabling loop); it now skips the affected origin and continues.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed layout of connection tables (in both the cable detail view and the HTMX connection-edit form) for breakout cables with a meshed connector mapping, such as a polarity-shuffled 2x2.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed missing validation that allowed a multi-connector (breakout) cable type to be attached to termination types that don't support breakout (such as console or power terminations).
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed the cable edit form disallowing all cable types for cables with non-breakout-eligible terminations; single-connector cable types are now permitted.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed the per-row cable actions (mark cable connected/planned, detach cable) not working in the device-component list views (interfaces, console/power ports, front/rear ports).
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed cable-status row coloring not being applied in the device-component list views.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed an exception when attempting to improperly create an Interface with a `breakout_position` but no `parent_interface`.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed missing `breakout_position` form field when editing an existing Interface.
- [#9160](https://github.com/nautobot/nautobot/issues/9160) - Fixed an exception when tracing a path including a partially-disconnected cable.
- [#9178](https://github.com/nautobot/nautobot/issues/9178) - Added backward-compatibility translation of legacy `termination_[a|b]_type`/`termination_[a|b]_id`) lookups on `Cable.objects` queries such as `filter()`, `get()`, and `get_or_create()`.
- [#9178](https://github.com/nautobot/nautobot/issues/9178) - Corrected incorrect `stacklevel` value for DeprecationWarnings emitted by cable-query backwards-compatibility logic.
- [#9185](https://github.com/nautobot/nautobot/issues/9185) - Fixed job revocation incorrectly overwriting an already-completed job's status (e.g. SUCCESS to REVOKED); the revoke write is now guarded against the job's terminal state under a row lock.
- [#9195](https://github.com/nautobot/nautobot/issues/9195) - Fixed an exception when rendering IP Address detail view "Interfaces" tab.
- [#9195](https://github.com/nautobot/nautobot/issues/9195) - Fixed missing interface-type icons in IP Address detail view "Interfaces" tab table.
- [#9195](https://github.com/nautobot/nautobot/issues/9195) - Fixed missing "actions" column in IP Address detail view "Interfaces" tab table.
- [#9195](https://github.com/nautobot/nautobot/issues/9195) - Fixed inability to scroll horizontally in IP Address detail view "Interfaces" and "VM Interfaces" tabs tables.
- [#9202](https://github.com/nautobot/nautobot/issues/9202) - Fixed `AttributeError` in `cable_status_color_css()` when rendering a virtual sub-interface whose parent has a cable but which is not a breakout child.

### Dependencies in v3.2.0b1

- [#8910](https://github.com/nautobot/nautobot/issues/8910) - Added Fuse.js as a UI dependency.
- [#8963](https://github.com/nautobot/nautobot/issues/8963) - Added `htmx-ext-json-enc` as a UI dependency.
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Updated dependency `kubernetes` to `>=36.0.1,<37`.

### Documentation in v3.2.0b1

- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Replaced core development guide `Minikube Dev Environment for K8s Jobs` by `Running a Nautobot Job on a Local Kubernetes Cluster` that walks through running a Nautobot Job inside a Kubernetes job pod while the rest of the dev stack (Django, Postgres, Redis) runs locally in Docker Compose.
- [#9065](https://github.com/nautobot/nautobot/issues/9065) - Added documentation about new `IPAddressRange` model.
- [#9065](https://github.com/nautobot/nautobot/issues/9065) - Updated `Prefix` and `IPAddress` documentation.
- [#9164](https://github.com/nautobot/nautobot/issues/9164) - Added documentation and release-note content about the enhancements and changes to the cable data model.
- [#9167](https://github.com/nautobot/nautobot/issues/9167) - Added Homepage Panels documentation under User Guide → Getting Started.
- [#9200](https://github.com/nautobot/nautobot/issues/9200) - Update the 3.2 release documentation with the new features.

### Housekeeping in v3.2.0b1

- [#8610](https://github.com/nautobot/nautobot/issues/8610) - Refactored ObjectMetadataUIViewSet model related UI views to use `NautobotUIViewSet` and `UI Component Framework`.
- [#8789](https://github.com/nautobot/nautobot/issues/8789) - Refactored ConsolePortTemplate model related UI views to use `NautobotUIViewSet`.
- [#8936](https://github.com/nautobot/nautobot/issues/8936) - Refactored ConsolePort model related UI views to use `NautobotUIViewSet`.
- [#8974](https://github.com/nautobot/nautobot/issues/8974) - Added `get_display_verbose_name_plural()`, `get_instance_display_text_content(instance)`, and `get_instance_display_strings(instance)` override hooks to `ViewTestCases.ListObjectsViewTestCase` for test cases whose list view's underlying queryset is over a different model than `self.model`. All three default to the previous hard-coded behavior, so existing test cases need no changes.
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Added helper method `build_kubernetes_api_client` to `extras.utils` to avoid duplication.
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Added `--env`/`-e` option to `invoke start`, `invoke debug` and `invoke restart` to pass environment variables to docker compose (e.g. `-e KEY=VALUE`, can be repeated).
- [#8991](https://github.com/nautobot/nautobot/issues/8991) - Added internal `NAUTOBOT_KUBERNETES_VERIFY_SSL_INTERNAL` environment variable to opt out of TLS verification on the Kubernetes API connection during local development.
- [#8992](https://github.com/nautobot/nautobot/issues/8992) - Refactored ConsoleServerPortTemplate model related UI views to use `NautobotUIViewSet`.
- [#9023](https://github.com/nautobot/nautobot/issues/9023) - Refactored PowerPortTemplate model related UI views to use `NautobotUIViewSet`.
- [#9033](https://github.com/nautobot/nautobot/issues/9033) - Refactored InventoryItem model related UI views to use `NautobotUIViewSet` and `UI Component Framework`.
- [#9034](https://github.com/nautobot/nautobot/issues/9034) - Refactored DeviceBay and DeviceBayTemplate model related UI views to use `NautobotUIViewSet`, and migrated the DeviceBay detail view to the `UI component framework`.
- [#9051](https://github.com/nautobot/nautobot/issues/9051) - Enhanced `invoke cli` task to support an optional `--command 'command'` parameter.
- [#9053](https://github.com/nautobot/nautobot/issues/9053) - Moved the ObjectMetadata value-widget to a detail action on `MetadataTypeUIViewSet`.
- [#9064](https://github.com/nautobot/nautobot/issues/9064) - Refactored InterfaceTemplate model related UI views to use `NautobotUIViewSet`.
- [#9073](https://github.com/nautobot/nautobot/issues/9073) - Refactored PowerPort model related UI views to use `NautobotUIViewSet`.
- [#9074](https://github.com/nautobot/nautobot/issues/9074) - Refactored FrontPortTemplate model related UI views to use `NautobotUIViewSet`.
- [#9075](https://github.com/nautobot/nautobot/issues/9075) - Refactored ConsolePort model related UI views to use `UI component framework`.
- [#9076](https://github.com/nautobot/nautobot/issues/9076) - Refactored RearPortTemplate model related UI views to use `NautobotUIViewSet`
- [#9083](https://github.com/nautobot/nautobot/issues/9083) - Refactored PowerOutletTemplate model related UI views to use `NautobotUIViewSet`.
- [#9085](https://github.com/nautobot/nautobot/issues/9085) - Refactored ConsoleServerPort model related UI views to use `NautobotUIViewSet`.
- [#9087](https://github.com/nautobot/nautobot/issues/9087) - Refactored FrontPort model related UI views to use `NautobotUIViewSet`.
- [#9092](https://github.com/nautobot/nautobot/issues/9092) - Refactored PowerOutlet model related UI views to use `NautobotUIViewSet`.
- [#9093](https://github.com/nautobot/nautobot/issues/9093) - Consolidated most icon-selection logic for device component rendering in tables and menus.
- [#9093](https://github.com/nautobot/nautobot/issues/9093) - Changed `termination_type_icon` template-tag method from a tag to a filter for simpler usage.
- [#9104](https://github.com/nautobot/nautobot/issues/9104) - Refactored PowerPort model related UI views to use `UI component framework`.
- [#9106](https://github.com/nautobot/nautobot/issues/9106) - Refactored RearPort model related UI views to use `NautobotUIViewSet`.
- [#9109](https://github.com/nautobot/nautobot/issues/9109) - Refactored PowerOutlet model related UI views to use `UI component framework`.
- [#9112](https://github.com/nautobot/nautobot/issues/9112) - Updated `testing/views.py` logic to account for nullable name field.
- [#9137](https://github.com/nautobot/nautobot/issues/9137) - Fixed various causes of inconsistent factory data being produced by the `generate_test_data` management command.
- [#9163](https://github.com/nautobot/nautobot/issues/9163) - Fixed some incorrect logic in the generic bulk delete view test.
- [#9168](https://github.com/nautobot/nautobot/issues/9168) - Refactored ConsoleServerPort model related UI views to use `UI component framework`.
- [#9169](https://github.com/nautobot/nautobot/issues/9169) - Extracted shared namespace and parent-Prefix resolution logic from `IPAddress` and `IPAddressRange` into a reusable `NamespaceParentedModelMixin`.
- [#9169](https://github.com/nautobot/nautobot/issues/9169) - Improved performance of the prefix IP Addresses view for prefixes with many IP Address Ranges.
- [#9175](https://github.com/nautobot/nautobot/issues/9175) - Refactored RearPort model related UI views to use `UI component framework`.
- [#9184](https://github.com/nautobot/nautobot/issues/9184) - Refactored FrontPort model related UI views to use `UI component framework`.
