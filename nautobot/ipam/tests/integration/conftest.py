"""IPAM Playwright fixtures: thin named fixtures over the shared `create_object` factory.

Shared fixtures, including creation and teardown (create_object, status_for, auth_page, ...)
are provided by nautobot.playwright.fixtures, registered in the repo-root conftest. Run
`pytest --fixtures` to list them.
Fixtures here decide which objects an IPAM test starts from.
"""

import pytest

from nautobot.playwright.helpers import unique_name


@pytest.fixture
def created_prefix_hierarchy(create_object, status_for):
    """A Namespace of its own that contains a /16 container, a /24 container in it and a /30 network in that.

    Nautobot sets each prefix's parent within the namespace. A namespace of its own keeps every other prefix in
    the instance out of the tree. Returns the namespace and the three prefixes as strings, parent first.
    """
    status = status_for("ipam.prefix")["id"]
    namespace = create_object("ipam/namespaces/", name=unique_name())
    prefixes = (("10.0.0.0/16", "container"), ("10.0.0.0/24", "container"), ("10.0.0.0/30", "network"))
    for prefix, prefix_type in prefixes:
        create_object("ipam/prefixes/", prefix=prefix, type=prefix_type, status=status, namespace=namespace["id"])
    return {"namespace": namespace, "prefixes": [prefix for prefix, _ in prefixes]}
