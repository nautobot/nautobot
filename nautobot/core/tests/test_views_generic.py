from itertools import combinations
import urllib.parse

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages.storage.cookie import CookieStorage
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import resolve, reverse

from nautobot.core.testing import TestCase
from nautobot.core.views import generic
from nautobot.dcim.choices import ConsolePortTypeChoices
from nautobot.dcim.forms import ConsolePortCreateForm, ConsolePortForm, LocationTypeForm
from nautobot.dcim.models import ConsolePort, Device, Location, LocationType
from nautobot.dcim.tables import LocationTable
from nautobot.extras.models import Status
from nautobot.ipam.forms import IPAddressBulkAddForm, IPAddressBulkCreateForm
from nautobot.ipam.models import IPAddress, Namespace, Prefix

User = get_user_model()


class TestViewsGeneric(TestCase):
    def test_object_list_template_renders_without_list_url(self):
        """
        Test that `generic/object_list.html` can be rendered by a view that doesn't provide `list_url` in the context.

        This may be the case for an App whose list view overrides `get()` and builds its own template context.
        """
        request = RequestFactory().get("/custom-location-list/")
        request.user = self.user
        context = {
            "content_type": ContentType.objects.get_for_model(Location),
            "model": Location,
            "table": LocationTable(Location.objects.all()),
            "title": "Locations",
        }

        content = render_to_string("generic/object_list.html", context, request=request)

        self.assertIn("Locations", content)
        # Saved Views cannot be offered without knowing which list view they would apply to.
        self.assertNotIn('id="saved_view_modal"', content)
        self.assertNotIn('data-nb-target="#SavedViews_drawer"', content)

    def test_mro_resolve_for_generic_views(self):
        """
        Test if all the generic views can be used extend view class.

        Tries to detect if there is no MRO issues according to the #7829.
        """
        generic_views = [
            generic.GenericView,
            generic.ObjectListView,
            generic.ObjectView,
            generic.ObjectEditView,
            generic.ObjectDeleteView,
            generic.BulkCreateView,
            generic.ObjectImportView,
            generic.BulkImportView,
            generic.BulkEditView,
            generic.BulkRenameView,
            generic.BulkDeleteView,
            generic.ComponentCreateView,
            generic.BulkComponentCreateView,
        ]
        generic_views_pairs = combinations(generic_views, 2)

        for base_view, extension_view in generic_views_pairs:
            with self.subTest("Test different class inheritance."):

                class MyMixin(base_view):
                    pass

                # Defining this class will fail if there is MRO issue
                # pylint: disable=unused-variable
                class MyView(MyMixin, extension_view):
                    queryset = Location.objects.all()

                # pylint: enable=unused-variable


class GenericViewAddAnotherRedirectTest(TestCase):
    """With `_addanother`, each generic create view redirects back to itself, keeping its query string.

    No core route uses these generic views directly, so each test defines a subclass and posts to it as if it were
    served at a route of its model.
    """

    def post(self, view, route, data):
        request = RequestFactory().post(f"{route}?return_url=/foo/", data=data)
        request.resolver_match = resolve(route)
        request.user = User.objects.get(pk=self.user.pk)  # Regenerate the user's permission cache
        request._messages = CookieStorage(request)
        return view(request)

    def test_object_edit_view(self):
        class LocationTypeEditView(generic.ObjectEditView):
            queryset = LocationType.objects.all()
            model_form = LocationTypeForm

        self.add_permissions("dcim.add_locationtype")
        route = reverse("dcim:locationtype_add")
        response = self.post(
            LocationTypeEditView.as_view(),
            route,
            {"name": "Generic View Location Type", "nestable": "on", "_addanother": ""},
        )

        self.assertHttpStatus(response, 302)
        path, query = response.url.split("?")
        self.assertEqual(path, route)
        # The new object's clone_fields pre-populate the next form
        self.assertEqual(urllib.parse.parse_qs(query), {"return_url": ["/foo/"], "nestable": ["True"]})
        self.assertTrue(LocationType.objects.filter(name="Generic View Location Type").exists())

    def test_bulk_create_view(self):
        class IPAddressBulkCreateView(generic.BulkCreateView):
            queryset = IPAddress.objects.all()
            form = IPAddressBulkCreateForm
            model_form = IPAddressBulkAddForm
            pattern_target = "address"

        namespace = Namespace.objects.create(name="Generic View Namespace")
        Prefix.objects.create(
            prefix="192.0.2.0/24", namespace=namespace, status=Status.objects.get_for_model(Prefix).first()
        )
        self.add_permissions("ipam.add_ipaddress")
        route = reverse("ipam:ipaddress_bulk_add")
        response = self.post(
            IPAddressBulkCreateView.as_view(),
            route,
            {
                "pattern": "192.0.2.[1-2]/24",
                "namespace": namespace.pk,
                "status": Status.objects.get_for_model(IPAddress).first().pk,
                "type": "host",
                "_addanother": "",
            },
        )

        self.assertHttpStatus(response, 302)
        self.assertEqual(response.url, f"{route}?return_url=%2Ffoo%2F")
        self.assertEqual(IPAddress.objects.filter(parent__namespace=namespace).count(), 2)

    def test_component_create_view(self):
        class ConsolePortCreateView(generic.ComponentCreateView):
            queryset = ConsolePort.objects.all()
            form = ConsolePortCreateForm
            model_form = ConsolePortForm

        device = Device.objects.first()
        self.add_permissions("dcim.add_consoleport")
        route = reverse("dcim:consoleport_add")
        response = self.post(
            ConsolePortCreateView.as_view(),
            route,
            {
                "device": device.pk,
                "name_pattern": "Generic View Console Port [1-2]",
                "type": ConsolePortTypeChoices.TYPE_RJ45,
                "_addanother": "",
            },
        )

        self.assertHttpStatus(response, 302)
        self.assertEqual(response.url, f"{route}?return_url=%2Ffoo%2F")
        self.assertEqual(
            ConsolePort.objects.filter(device=device, name__startswith="Generic View Console Port").count(), 2
        )
