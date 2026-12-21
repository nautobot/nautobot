from nautobot.core.testing import TestCase
from nautobot.vpn.models import VPN
from nautobot.vpn.tables import VPNTable


class VPNTableTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        for vpn_id in ("10", "9", "100", "0100", "abc", "65000:100", ""):
            VPN.objects.create(name=f"VPNTable {vpn_id!r}", vpn_id=vpn_id)
        cls.queryset = VPN.objects.filter(name__startswith="VPNTable ")

    def test_vpn_id_sort(self):
        """Numeric identifiers come first, by value, then the others as text, on every database."""
        for order_by, expected in (
            ("vpn_id", ["9", "10", "0100", "100", "", "65000:100", "abc"]),
            ("-vpn_id", ["100", "0100", "10", "9", "abc", "65000:100", ""]),
        ):
            with self.subTest(order_by=order_by):
                table = VPNTable(self.queryset, order_by=order_by)
                self.assertEqual([vpn.vpn_id for vpn in table.data.data], expected)
