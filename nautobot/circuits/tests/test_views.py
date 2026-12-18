import datetime

from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from nautobot.circuits.models import (
    Circuit,
    CircuitTermination,
    CircuitTerminationSideChoices,
    CircuitType,
    Provider,
    ProviderNetwork,
)
from nautobot.cloud.models import CloudAccount, CloudNetwork, CloudResourceType
from nautobot.core.testing import post_data, TestCase as NautobotTestCase, utils, ViewTestCases
from nautobot.dcim.models.devices import Manufacturer
from nautobot.dcim.models.locations import Location, LocationType
from nautobot.extras.models import Status, Tag


class ProviderTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Provider

    @classmethod
    def setUpTestData(cls):
        cls.form_data = {
            "name": "Provider X",
            "asn": 65123,
            "account": "this-is-a-long-account-number-012345678901234567890123456789",
            "portal_url": "http://example.com/portal",
            "noc_contact": "noc@example.com",
            "admin_contact": "admin@example.com",
            "comments": "Another provider",
            "tags": [t.pk for t in Tag.objects.get_for_model(Provider)],
        }

        cls.bulk_edit_data = {
            "asn": 65009,
            "account": "this-is-a-long-account-number-012345678901234567890123456789",
            "portal_url": "http://example.com/portal2",
            "noc_contact": "noc2@example.com",
            "admin_contact": "admin2@example.com",
            "comments": "New comments",
        }

    def test_provider_contacts_rendered_as_markdown(self):
        """The noc_contact and admin_contact fields are rendered as Markdown on the detail view (#8677)."""
        self.add_permissions("circuits.view_provider")
        provider = Provider.objects.create(
            name="Markdown Provider",
            noc_contact="**NOC bold**",
            admin_contact="*Admin italic*",
        )
        response = self.client.get(provider.get_absolute_url())
        self.assertBodyContains(response, "<strong>NOC bold</strong>", html=True)
        self.assertBodyContains(response, "<em>Admin italic</em>", html=True)


class CircuitTypeTestCase(ViewTestCases.OrganizationalObjectViewTestCase, ViewTestCases.BulkEditObjectsViewTestCase):
    model = CircuitType

    @classmethod
    def setUpTestData(cls):
        cls.form_data = {
            "name": "Circuit Type X",
            "description": "A new circuit type",
        }
        cls.bulk_edit_data = {
            "description": "A new updated circuit type",
        }


class CircuitTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = Circuit

    @classmethod
    def setUpTestData(cls):
        providers = Provider.objects.all()[:2]

        circuittypes = CircuitType.objects.all()[:2]

        statuses = Status.objects.get_for_model(Circuit)

        Circuit.objects.create(
            cid="Circuit 1",
            provider=providers[0],
            circuit_type=circuittypes[0],
            status=statuses[0],
        )
        Circuit.objects.create(
            cid="Circuit 2",
            provider=providers[0],
            circuit_type=circuittypes[0],
            status=statuses[0],
        )
        Circuit.objects.create(
            cid="Circuit 3",
            provider=providers[0],
            circuit_type=circuittypes[0],
            status=statuses[0],
        )

        cls.form_data = {
            "cid": "Circuit X",
            "provider": providers[1].pk,
            "circuit_type": circuittypes[1].pk,
            "status": statuses.last().pk,
            "tenant": None,
            "install_date": datetime.date(2020, 1, 1),
            "commit_rate": 1000,
            "description": "A new circuit",
            "comments": "Some comments",
            "tags": [t.pk for t in Tag.objects.get_for_model(Circuit)],
        }

        cls.bulk_edit_data = {
            "provider": providers[1].pk,
            "circuit_type": circuittypes[1].pk,
            "status": statuses.last().pk,
            "tenant": None,
            "commit_rate": 2000,
            "description": "New description",
            "comments": "New comments",
        }


class ProviderNetworkTestCase(ViewTestCases.PrimaryObjectViewTestCase):
    model = ProviderNetwork

    @classmethod
    def setUpTestData(cls):
        providers = Provider.objects.all()[:2]

        ProviderNetwork.objects.bulk_create(
            [
                ProviderNetwork(name="Provider Network 1", provider=providers[0]),
                ProviderNetwork(name="Provider Network 2", provider=providers[0]),
                ProviderNetwork(name="Provider Network 3", provider=providers[0]),
                ProviderNetwork(name="Provider Network 8", provider=providers[0]),
            ]
        )

        cls.form_data = {
            "name": "ProviderNetwork X",
            "provider": providers[1].pk,
            "description": "A new ProviderNetwork",
            "comments": "Longer description goes here",
            "tags": [t.pk for t in Tag.objects.get_for_model(ProviderNetwork)],
        }

        cls.bulk_edit_data = {
            "provider": providers[1].pk,
            "description": "New description",
            "comments": "New comments",
        }


class CircuitTerminationTestCase(
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    ViewTestCases.GetObjectNotesViewTestCase,
    # create/edit views are special cases, not currently tested
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
    ViewTestCases.BulkEditObjectsViewTestCase,
):
    model = CircuitTermination

    @classmethod
    def setUpTestData(cls):
        provider = Provider.objects.first()

        # Set up Manufacturer for cloud account
        manufacturer = Manufacturer.objects.create(name="Test Manufacturer")

        # Provider Network
        provider_network = ProviderNetwork.objects.create(
            name="Test Provider Network 1",
            provider=provider,
        )

        # Cloud account and resource type
        cloud_account = CloudAccount.objects.create(
            name="Test Cloud Account",
            provider=manufacturer,
        )
        cloud_resource_type = CloudResourceType.objects.create(
            name="VPC Network",
            provider=manufacturer,
        )
        cloud_network = CloudNetwork.objects.create(
            name="Test Cloud Network",
            cloud_account=cloud_account,
            cloud_resource_type=cloud_resource_type,
        )

        # Location Type and Location
        location_type = LocationType.objects.get(name="Building")
        location_type.content_types.add(ContentType.objects.get_for_model(CircuitTermination))
        status = Status.objects.get_for_model(Location).first()
        location = Location.objects.create(name="NYC02", location_type=location_type, status=status)

        # Circuit setup
        circuit_type = CircuitType.objects.first()
        status = Status.objects.get_for_model(Circuit).first()

        circuit1 = Circuit.objects.create(
            cid="Test Circuit 1",
            provider=provider,
            circuit_type=circuit_type,
            status=status,
        )
        circuit2 = Circuit.objects.create(
            cid="Test Circuit 2",
            provider=provider,
            circuit_type=circuit_type,
            status=status,
        )

        # Terminations
        CircuitTermination.objects.create(
            circuit=circuit1,
            term_side=CircuitTerminationSideChoices.SIDE_A,
            location=location,
            port_speed=1000000,
            upstream_speed=1000000,
            xconnect_id="XC-001",
            pp_info="Patch-01",
            description="Initial termination A",
        )
        CircuitTermination.objects.create(
            circuit=circuit1,
            term_side=CircuitTerminationSideChoices.SIDE_Z,
            provider_network=provider_network,
            port_speed=1000000,
            upstream_speed=1000000,
            xconnect_id="XC-002",
            pp_info="Patch-02",
            description="Initial termination Z",
        )
        CircuitTermination.objects.create(
            circuit=circuit2,
            term_side=CircuitTerminationSideChoices.SIDE_A,
            cloud_network=cloud_network,
            port_speed=1000000,
            upstream_speed=1000000,
            xconnect_id="XC-003",
            pp_info="Patch-03",
            description="Initial termination cloud A",
        )

        cls.bulk_edit_data = {
            "location": location.pk,
            "provider_network": None,
            "cloud_network": None,
            "port_speed": 2000000,
            "upstream_speed": 1500000,
            "xconnect_id": "Updated XConnect Location",
            "pp_info": "Updated Patch Panel Info Location",
            "description": "Updated description for Location",
        }

    def test_create_termination_requires_view_permission_on_circuit(self):
        circuit_fields = {
            "provider": Provider.objects.first(),
            "circuit_type": CircuitType.objects.first(),
            "status": Status.objects.get_for_model(Circuit).first(),
        }
        permitted_circuit = Circuit.objects.create(cid="Permitted Circuit", **circuit_fields)
        forbidden_circuit = Circuit.objects.create(cid="Forbidden Circuit", **circuit_fields)
        self.add_permissions("circuits.add_circuittermination", "dcim.view_location")
        self.add_permissions("circuits.view_circuit", constraints={"pk": str(permitted_circuit.pk)})
        form_data = {
            "term_side": CircuitTerminationSideChoices.SIDE_A,
            "location": Location.objects.get(name="NYC02").pk,
        }

        for circuit, get_status, post_status in ((forbidden_circuit, 404, 404), (permitted_circuit, 200, 302)):
            with self.subTest(circuit=circuit.cid):
                url = reverse("circuits:circuittermination_add", kwargs={"circuit": circuit.pk})
                self.assertHttpStatus(self.client.get(url), get_status)
                self.assertHttpStatus(self.client.post(url, data=post_data(form_data)), post_status)
                self.assertEqual(circuit.circuit_terminations.exists(), circuit == permitted_circuit)

    def test_circuit_termination_detail_200(self):
        """
        This tests that a circuit termination's detail page (with a provider
        network instead of a site) returns a 200 response and doesn't contain the connect menu button.
        """
        self.user.is_superuser = True
        self.user.save()

        # Set up the required objects:
        provider = Provider.objects.first()
        provider_network = ProviderNetwork.objects.create(
            name="Test Provider Network",
            provider=provider,
        )
        circuit_type = CircuitType.objects.first()
        status = Status.objects.get_for_model(Circuit).first()
        circuit = Circuit.objects.create(
            cid="Test Circuit",
            provider=provider,
            circuit_type=circuit_type,
            status=status,
        )
        termination = CircuitTermination.objects.create(
            circuit=circuit, provider_network=provider_network, term_side=CircuitTerminationSideChoices.SIDE_A
        )

        # Visit the termination detail page and assert responses:
        response = self.client.get(reverse("circuits:circuittermination", kwargs={"pk": termination.pk}))
        self.assertBodyContains(response, "Test Provider Network")
        self.assertNotIn("</span> Connect", utils.extract_page_body(response.content.decode(response.charset)))

        # Visit the circuit object detail page and check there is no connect button present:
        response = self.client.get(reverse("circuits:circuit", kwargs={"pk": circuit.pk}))
        self.assertNotIn("</span> Connect", utils.extract_page_body(response.content.decode(response.charset)))

    def test_circuit_termination_detail_shows_connected_endpoints(self):
        """A circuit termination cabled to an interface shows it in an "Interface Endpoints" panel."""
        from nautobot.dcim.models import Cable, Interface
        from nautobot.dcim.tests.test_views import create_test_device

        self.user.is_superuser = True
        self.user.save()

        # Far-end endpoint to connect to.
        device = create_test_device("Connected Endpoint Device")
        interface = Interface.objects.create(
            device=device, name="eth0", status=Status.objects.get_for_model(Interface).first()
        )

        # Circuit termination with a location, so it can be cabled.
        location_type = LocationType.objects.get(name="Building")
        location_type.content_types.add(ContentType.objects.get_for_model(CircuitTermination))
        location = Location.objects.create(
            name="Connected Endpoint Location",
            location_type=location_type,
            status=Status.objects.get_for_model(Location).first(),
        )
        circuit = Circuit.objects.create(
            cid="Connected Endpoint Circuit",
            provider=Provider.objects.first(),
            circuit_type=CircuitType.objects.first(),
            status=Status.objects.get_for_model(Circuit).first(),
        )
        termination = CircuitTermination.objects.create(
            circuit=circuit, term_side=CircuitTerminationSideChoices.SIDE_A, location=location
        )
        Cable.objects.create(
            termination_a=termination,
            termination_b=interface,
            status=Status.objects.get_for_model(Cable).first(),
        )

        # The "Interface Endpoints" panel should list the connected interface.
        response = self.client.get(reverse("circuits:circuittermination", kwargs={"pk": termination.pk}))
        self.assertBodyContains(response, "Interface Endpoints")
        self.assertBodyContains(response, interface.get_absolute_url())


class CircuitSwapTerminationsTestCase(NautobotTestCase):
    def setUp(self):
        super().setUp()
        provider = Provider.objects.first()
        self.provider_networks = (
            ProviderNetwork.objects.create(name="Test Provider Network 1", provider=provider),
            ProviderNetwork.objects.create(name="Test Provider Network 2", provider=provider),
        )
        self.circuit = Circuit.objects.create(
            cid="Test Circuit",
            provider=provider,
            circuit_type=CircuitType.objects.first(),
            status=Status.objects.get_for_model(Circuit).first(),
        )
        self.termination_a = CircuitTermination.objects.create(
            circuit=self.circuit,
            provider_network=self.provider_networks[0],
            term_side=CircuitTerminationSideChoices.SIDE_A,
        )
        self.termination_z = CircuitTermination.objects.create(
            circuit=self.circuit,
            provider_network=self.provider_networks[1],
            term_side=CircuitTerminationSideChoices.SIDE_Z,
        )
        self.url = reverse("circuits:circuit_terminations_swap", kwargs={"pk": self.circuit.pk})

    def _post_swap(self):
        return self.client.post(self.url, data=post_data({"confirm": True}))

    def assertSwapped(self, swapped):
        self.termination_a.refresh_from_db()
        self.termination_z.refresh_from_db()
        if swapped:
            self.assertEqual(self.termination_a.term_side, CircuitTerminationSideChoices.SIDE_Z)
            self.assertEqual(self.termination_z.term_side, CircuitTerminationSideChoices.SIDE_A)
        else:
            self.assertEqual(self.termination_a.term_side, CircuitTerminationSideChoices.SIDE_A)
            self.assertEqual(self.termination_z.term_side, CircuitTerminationSideChoices.SIDE_Z)

    def test_swap_circuit_termination(self):
        self.user.is_superuser = True
        self.user.save()

        response = self._post_swap()
        self.assertHttpStatus(response, 302)

        circuit_termination_a = CircuitTermination.objects.get(
            circuit=self.circuit, term_side=CircuitTerminationSideChoices.SIDE_A
        )
        circuit_termination_z = CircuitTermination.objects.get(
            circuit=self.circuit, term_side=CircuitTerminationSideChoices.SIDE_Z
        )

        # Assert Swap
        self.assertEqual(circuit_termination_a.provider_network, self.provider_networks[1])
        self.assertEqual(circuit_termination_z.provider_network, self.provider_networks[0])

    def test_swap_with_required_permissions(self):
        self.add_permissions("circuits.change_circuit", "circuits.change_circuittermination")

        self.assertHttpStatus(self.client.get(self.url), 200)
        self.assertHttpStatus(self._post_swap(), 302)
        self.assertSwapped(True)

    def test_swap_requires_change_circuittermination_permission(self):
        self.add_permissions("circuits.change_circuit")

        self.assertHttpStatus(self.client.get(self.url), 403)
        self.assertHttpStatus(self._post_swap(), 403)
        self.assertSwapped(False)

    def test_swap_requires_change_circuit_permission(self):
        self.add_permissions("circuits.change_circuittermination")

        self.assertHttpStatus(self.client.get(self.url), 403)
        self.assertHttpStatus(self._post_swap(), 403)
        self.assertSwapped(False)

    def test_swap_denied_when_termination_not_permitted(self):
        """User may change only one of the circuit's terminations, so the swap must not happen."""
        self.add_permissions("circuits.change_circuit")
        self.add_permissions("circuits.change_circuittermination", constraints={"pk": str(self.termination_a.pk)})

        self.assertHttpStatus(self.client.get(self.url), 302)
        self.assertHttpStatus(self._post_swap(), 302)
        self.assertSwapped(False)

    def test_swap_denied_when_result_violates_constraints(self):
        """User may change both terminations only while they are on side A/Z respectively; swapping would violate that."""
        self.add_permissions("circuits.change_circuit")
        self.add_permissions(
            "circuits.change_circuittermination",
            constraints=[
                {"pk": str(self.termination_a.pk), "term_side": CircuitTerminationSideChoices.SIDE_A},
                {"pk": str(self.termination_z.pk), "term_side": CircuitTerminationSideChoices.SIDE_Z},
            ],
        )

        self.assertHttpStatus(self._post_swap(), 302)
        self.assertSwapped(False)

    def test_swap_single_termination_moves_to_other_side(self):
        self.add_permissions("circuits.change_circuit", "circuits.change_circuittermination")
        self.termination_z.delete()

        self.assertHttpStatus(self._post_swap(), 302)
        self.termination_a.refresh_from_db()
        self.assertEqual(self.termination_a.term_side, CircuitTerminationSideChoices.SIDE_Z)

        self.assertHttpStatus(self._post_swap(), 302)
        self.termination_a.refresh_from_db()
        self.assertEqual(self.termination_a.term_side, CircuitTerminationSideChoices.SIDE_A)

    def test_swap_circuit_without_terminations_redirects(self):
        self.add_permissions("circuits.change_circuit", "circuits.change_circuittermination")
        self.circuit.circuit_terminations.all().delete()

        for response in (self.client.get(self.url), self._post_swap()):
            self.assertHttpStatus(response, 302)
            self.assertRedirects(response, self.circuit.get_absolute_url(), fetch_redirect_response=False)

    def test_swap_without_confirmation_rerenders_form(self):
        self.add_permissions("circuits.change_circuit", "circuits.change_circuittermination")

        response = self.client.post(self.url, data={})
        self.assertHttpStatus(response, 200)
        self.assertSwapped(False)
