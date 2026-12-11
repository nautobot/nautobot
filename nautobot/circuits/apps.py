from nautobot.core.apps import NautobotConfig


class CircuitsConfig(NautobotConfig):
    default = True
    name = "nautobot.circuits"
    verbose_name = "Circuits"
    searchable_models = [
        "circuit",
        "provider",
        "providernetwork",
    ]

    def ready(self):
        super().ready()
        import nautobot.circuits.signals  # ruff: ignore[unused-import]  # this import registers the signal handlers
