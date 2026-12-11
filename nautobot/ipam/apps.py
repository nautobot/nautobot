from nautobot.core.apps import NautobotConfig


class IPAMConfig(NautobotConfig):
    default = True
    name = "nautobot.ipam"
    verbose_name = "IPAM"
    searchable_models = [
        "ipaddress",
        "ipaddressrange",
        "namespace",
        "prefix",
        "service",
        "vlan",
        "vrf",
    ]

    def ready(self):
        super().ready()

        from graphene_django.converter import convert_django_field, convert_field_to_string

        from nautobot.ipam.fields import VarbinaryIPField
        import nautobot.ipam.jobs  # ruff: ignore[unused-import]  # this import registers the jobs
        import nautobot.ipam.signals  # ruff: ignore[unused-import]  # this import registers the signal handlers

        # Register VarbinaryIPField to be converted to a string type
        convert_django_field.register(VarbinaryIPField)(convert_field_to_string)
