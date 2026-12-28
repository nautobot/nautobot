"""Page object for the Circuit Termination add form (/circuits/circuits/<pk>/terminations/add/)."""

from nautobot.playwright.object_form_page import ObjectFormPage


class CircuitTerminationFormPage(ObjectFormPage):
    """The Circuit Termination add form.

    Open it with `CircuitDetailPage.click_add_termination()`, not `navigate()`: the add URL contains the pk of the
    circuit that the termination belongs to, so `ADD_PATH` is a template.
    """

    ADD_PATH = "/circuits/circuits/{circuit_pk}/terminations/add/"
