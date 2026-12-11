"""
Centralized factory for cable termination picker fields.

CableTerminationFieldSet encapsulates the complexity of selecting a cable termination
object of any type. Given a termination type string or an existing termination object,
it produces form fields with correct querysets, query_params, and initial values.
"""

from django import forms as django_forms

from nautobot.circuits.models import Circuit, CircuitTermination
from nautobot.core.forms import DynamicModelChoiceField, StaticSelect2
from nautobot.dcim.models import (
    ConsolePort,
    ConsoleServerPort,
    Device,
    FrontPort,
    Interface,
    Location,
    PowerFeed,
    PowerOutlet,
    PowerPanel,
    PowerPort,
    RearPort,
)


# Maps termination model name → configuration for building form fields
def _device_term_config(term_model, term_label, display, has_filter, extra_query_params=None):
    """Build a config entry for a Device-parented termination type.

    `has_filter` is the corresponding `has_<plural>` boolean filter on `DeviceFilterSet` (e.g.
    `has_front_ports`) used to constrain the parent Device dropdown to devices that can host this
    type of termination.
    """
    query_params = {"device": None}
    if extra_query_params:
        query_params.update(extra_query_params)
    return {
        "parent_model": Device,
        "parent_label": "Device",
        "parent_field_name": "device",
        "parent_query_params": {has_filter: "true", "location": "$termination_location"},
        "location_content_type": "dcim.device",
        "term_model": term_model,
        "term_label": term_label,
        "term_query_params": query_params,
        "display": display,
    }


# Maps termination model name -> configuration for building form fields
TERMINATION_TYPE_CONFIGS = {
    # Device-parented termination types
    "interface": _device_term_config(Interface, "Interface", "Interface", "has_interfaces", {"kind": "physical"}),
    "frontport": _device_term_config(FrontPort, "Front Port", "Front Port", "has_front_ports"),
    "rearport": _device_term_config(RearPort, "Rear Port", "Rear Port", "has_rear_ports"),
    "consoleport": _device_term_config(ConsolePort, "Console Port", "Console Port", "has_console_ports"),
    "consoleserverport": _device_term_config(
        ConsoleServerPort, "Console Server Port", "Console Server Port", "has_console_server_ports"
    ),
    "powerport": _device_term_config(PowerPort, "Power Port", "Power Port", "has_power_ports"),
    "poweroutlet": _device_term_config(PowerOutlet, "Power Outlet", "Power Outlet", "has_power_outlets"),
    # Non-device termination types
    "circuittermination": {
        "parent_model": Circuit,
        "parent_label": "Circuit",
        "parent_field_name": "circuit",
        "parent_query_params": {"has_terminations": "true", "location": "$termination_location"},
        "location_content_type": "circuits.circuittermination",
        "term_model": CircuitTermination,
        "term_label": "Termination",
        "term_query_params": {"circuit": None, "location": "$termination_location"},
        "display": "Circuit Termination",
    },
    "powerfeed": {
        "parent_model": PowerPanel,
        "parent_label": "Power Panel",
        "parent_field_name": "power_panel",
        "parent_query_params": {"has_power_feeds": "true", "location": "$termination_location"},
        "location_content_type": "dcim.powerpanel",
        "term_model": PowerFeed,
        "term_label": "Power Feed",
        "term_query_params": {"power_panel": None},
        "display": "Power Feed",
    },
}

# Choices for the type selector dropdown
TERMINATION_TYPE_CHOICES = [("", "—")] + [(key, config["display"]) for key, config in TERMINATION_TYPE_CONFIGS.items()]


def detect_termination_type(term):
    """
    Detect the termination type string from an existing termination object.

    Returns "interface" when `term` is None (the default starting type for a blank form).
    Raises `ValueError` if `term._meta.model_name` is not a registered termination type, since
    silently substituting "interface" hides a real bug (either the caller passed something that
    isn't a CableTermination subclass, or a new termination type was added without registering
    it in TERMINATION_TYPE_CONFIGS).
    """
    if term is None:
        return "interface"  # default
    model_name = term._meta.model_name
    if model_name not in TERMINATION_TYPE_CONFIGS:
        raise ValueError(
            f"{type(term).__name__} is not a registered cable termination type "
            f"(model_name={model_name!r}, expected one of {sorted(TERMINATION_TYPE_CONFIGS)})"
        )
    return model_name


class CableTerminationFieldSet:
    """
    Factory for producing form fields for a cable termination picker.

    Usage:
        fieldset = CableTerminationFieldSet()
        result = fieldset.get_fields("lane_1_a", existing_term=some_interface)
        form.fields.update(result["fields"])
        form.initial.update(result["initial"])
        # result["meta"] carries the resolved term_type plus the generated field-name mapping
        # ({"type_field", "location_field", "parent_field", "term_field"}) for template rendering.
    """

    def get_fields(self, prefix, term_type=None, existing_term=None, cable_pk=None):
        """
        Produce form fields for selecting a cable termination.

        Args:
            prefix: Field name prefix (e.g., "a_conn_1")
            term_type: Termination type string (e.g., "interface"). Auto-detected if not provided.
            existing_term: Existing termination object for pre-population.
            cable_pk: PK of the cable being edited, if any. When set, the termination dropdown is
                filtered to endpoints that are uncabled *or* already on this cable (via the
                `available_for_cable` filter), so the cable's own endpoints stay pickable and can be
                swapped between lanes/sides. When not set (creating a new cable), the dropdown is
                filtered to uncabled endpoints only (`has_cable=false`).

        Returns:
            dict with keys:
                "fields": dict of field_name → DynamicModelChoiceField
                "initial": dict of field_name → initial value (for form.initial)
                "meta": dict with type info for template rendering
        """
        # Treat an empty string the same as None: this happens when form data carries the
        # "—" choice (value="") from the type dropdown — a legitimate "no type
        # selected" input, not an unknown type.
        if not term_type:
            term_type = detect_termination_type(existing_term)
        elif term_type not in TERMINATION_TYPE_CONFIGS:
            raise ValueError(
                f"{term_type!r} is not a registered cable termination type "
                f"(expected one of {sorted(TERMINATION_TYPE_CONFIGS)})"
            )

        config = TERMINATION_TYPE_CONFIGS[term_type]
        parent = existing_term.parent if existing_term else None

        fields = {}
        initial = {}

        # Type selector field. The form/view layer is expected to attach any HTMX-related widget
        # attrs after the fact — this fieldset is independent of any specific UI flow.
        type_field_name = f"{prefix}_type"
        fields[type_field_name] = django_forms.ChoiceField(
            choices=TERMINATION_TYPE_CHOICES,
            required=False,
            initial=term_type,
            label="Type",
            widget=StaticSelect2(),
        )
        initial[type_field_name] = term_type

        # Location field. Not saved anywhere — it only narrows the parent dropdown below, and is
        # itself limited to locations whose type can hold the parent (or, for circuits, the
        # circuit termination).
        location_field_name = f"{prefix}_location"
        location = getattr(parent, "location", None)
        fields[location_field_name] = DynamicModelChoiceField(
            queryset=Location.objects.all(),
            label="Location",
            required=False,
            initial=location,
            query_params={"content_type": config["location_content_type"]},
            embedded_create=False,
            embedded_search=True,
        )
        if location:
            initial[location_field_name] = location.pk

        # Parent field (Device, Circuit, or PowerPanel). `parent_query_params` constrains the
        # dropdown to parents that can host this termination type (e.g. devices with at least
        # one front port, circuits with at least one termination), within the selected location.
        parent_field_name = f"{prefix}_parent"
        fields[parent_field_name] = DynamicModelChoiceField(
            queryset=config["parent_model"].objects.all(),
            label=config["parent_label"],
            required=False,
            initial=parent if parent else None,
            query_params={**config["parent_query_params"], "location": f"${location_field_name}"},
            embedded_create=False,
            embedded_search=True,
        )
        if parent:
            initial[parent_field_name] = parent.pk

        # Termination field
        term_field_name = f"{prefix}_termination"
        # Build query_params with the parent field reference
        query_params = {}
        for key, value in config["term_query_params"].items():
            if value is None:
                # Replace None with a reference to the parent field
                query_params[key] = f"${parent_field_name}"
            else:
                query_params[key] = value

        # Server-side availability filtering (replaces the old client-side `disabled_indicator`):
        # editing an existing cable → uncabled endpoints plus this cable's own endpoints (so they
        # can be swapped); creating a new cable → uncabled endpoints only.
        if cable_pk is not None:
            query_params["available_for_cable"] = str(cable_pk)
        else:
            query_params["has_cable"] = "false"

        fields[term_field_name] = DynamicModelChoiceField(
            queryset=config["term_model"].objects.all(),
            label=config["term_label"],
            required=False,
            initial=existing_term if existing_term else None,
            query_params=query_params,
            embedded_create=False,
            embedded_search=False,  # disabled due to query_params not all propagating into modal - NAUTOBOT-1415
        )
        if existing_term:
            initial[term_field_name] = existing_term.pk

        meta = {
            "type_field": type_field_name,
            "location_field": location_field_name,
            "parent_field": parent_field_name,
            "term_field": term_field_name,
            "term_type": term_type,
            "config": config,
        }

        return {"fields": fields, "initial": initial, "meta": meta}
