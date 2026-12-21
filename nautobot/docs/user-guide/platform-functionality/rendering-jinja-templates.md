# Rendering Jinja Templates

+++ 2.4.0

Nautobot provides a built-in [Jinja2](https://jinja.palletsprojects.com/) templating engine that can be used to render templates using Nautobot data. This is useful for generating configuration files, reports, or any other text-based output that can be generated from a template. Nautobot uses Jinja2 to render text for multiple features such as [Job Buttons](./jobs/jobbutton.md), [Custom Links](./customlink.md), [Webhooks](./webhook.md), [External Integrations](./externalintegration.md), and more. It's also used by some Nautobot Apps, for example [Golden Config](https://docs.nautobot.com/projects/golden-config/en/latest/) uses Jinja2 to render configuration templates.

## REST API

It's possible to render Jinja2 templates via the Nautobot REST API. You can use the `POST /api/core/render-jinja-template/` endpoint to render a template using Nautobot's Jinja2 environment. The request body should include the template content and the context data to render the template.

```json
{
  "template_code": "Hello, {{ name }}!",
  "context": {
    "name": "World"
  }
}
```

## UI

There is also a UI for rendering Jinja2 templates in the Nautobot web interface. You can access it by navigating to `/render-jinja-template/` or by clicking the "Jinja Renderer" link in the footer of any Nautobot page. The UI provides a form where you can enter the template content and the context data to render the template.

When rendering Jinja templates through the REST API endpoint or UI, the template will have access to all [Django-provided Jinja2 filters](https://docs.djangoproject.com/en/4.2/ref/templates/builtins/#built-in-filter-reference), [Nautobot-specific filters](./template-filters.md), and any [custom filters](https://docs.djangoproject.com/en/4.2/howto/custom-template-tags/#writing-custom-template-filters) that have been registered in the Django Jinja2 environment.

## Template Context Sources

+++ 3.3.1

A record whose template renders Nautobot objects has a **context source**, which selects how the template receives those objects. Currently, [Computed Fields](./computedfield.md) support this setting.

| Context source | The template receives | Object permissions |
| -------------- | --------------------- | ------------------ |
| Serialized     | The data that the REST API returns for the object | Applied to related objects, for the user that the template is rendered for |
| Insecure (deprecated) | The model instance itself | Not applied; see [User-Authored Jinja2 Templates](../administration/guides/permissions.md#user-authored-jinja2-templates) |

When you create a record in the UI, the form selects the serialized source by default. A record created through the REST API without a `context_source` value, and every record that existed before this setting was added, uses the insecure source. The insecure source is deprecated: change each record to the serialized source and adjust its template as described in [Converting a Template](#converting-a-template). To find out how many records still use the insecure source, run `nautobot-server check --database default`, which reports system check warning `nautobot.core.W009` for each type of record that does. `nautobot-server migrate` and `nautobot-server post_upgrade` also report this warning, but only once the migrations that add the context source have been applied, so not during the upgrade to the release that adds it.

### The Serialized Context Source

With the serialized source, the object in the template context (`obj`, for example) is a dictionary that contains what a `GET` request to the object's REST API endpoint would return to the user that the template is rendered for. For example, `{{ obj.name }}` works as before, and `{{ obj.custom_fields.color }}` reads a custom field.

The data differs from a REST API response in a few ways:

- The `url` and `notes_url` fields are removed from the object and from every related object. To link to an object in the UI, use the `url()` function, for example `{{ url("dcim:device", pk=obj.id) }}`.
- Dates, times, decimal numbers, UUIDs and IP addresses are Python values, not strings, so filters such as `date` keep working: `{{ obj.created | date("Y-m-d") }}`. IP addresses and networks are `netaddr` objects, so `{{ obj.address.ip }}` works as before. Values inside a field that the REST API serializer computes with a method, such as a generic foreign key, remain strings.
- Fields that the REST API includes only on request, such as `computed_fields` and `config_context`, are never included.

The record's **context depth** sets how many levels of related objects are included in full, like the REST API's [`depth` query parameter](./rest-api/overview.md#depth-query-parameter). At depth 0, a related object contains only its `id` and `object_type`. At depth 1, it contains all of its own fields, and the objects related to it contain only their `id` and `object_type`. The maximum depth is 1 for Computed Fields.

A related object that the user cannot view is reduced to its `id`, `object_type` and `display`, as in the REST API. Templates never receive reverse relations (for example, the Devices of a Location) or many-to-many relations that the REST API omits by default.

### Converting a Template

| Insecure template | Serialized template |
| ----------------- | ------------------- |
| `{{ obj.location.name }}` | `{{ obj.location.name }}`, with a context depth of 1 |
| `{{ obj.cf.color }}` | `{{ obj.custom_fields.color }}` |
| `{{ obj.get_absolute_url() }}` | `{{ url("dcim:device", pk=obj.id) }}` |
| `{{ obj.status }}` | `{{ obj.status.display }}`, with a context depth of 1 |
| `{{ obj.type }}` or `{{ obj.get_type_display() }}` | `{{ obj.type.value }}` or `{{ obj.type.label }}` |
| `{{ obj.tenant.devices.all() }}` | Not available |

To see the data that a template receives, request the object from the REST API with the same `depth`, for example `GET /api/dcim/devices/<id>/?depth=1`.
