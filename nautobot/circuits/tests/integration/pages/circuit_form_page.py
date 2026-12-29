"""Page object for the Circuit add form (/circuits/circuits/add/)."""

from nautobot.playwright.object_form_page import ObjectFormPage


class CircuitFormPage(ObjectFormPage):
    """The Circuit add form."""

    ADD_PATH = "/circuits/circuits/add/"
