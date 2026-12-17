from django_test_migrations.contrib.unittest_case import MigratorTestCase


class VPNIdNumericMigrationTestCase(MigratorTestCase):
    """VPNs that existed before vpn_id_numeric was added get it filled in, by the same rule as VPN.save()."""

    migrate_from = ("vpn", "0004_vpn_overlay_support")
    migrate_to = ("vpn", "0006_vpn_id_numeric_data")

    # vpn_id -> expected vpn_id_numeric
    vpn_ids = {
        "100": 100,
        "0100": 100,
        "": None,
        "abc": None,
        "+100": None,
        "9223372036854775807": 9223372036854775807,  # the largest value the column can hold
        "9223372036854775808": None,  # too large for the column
    }

    def prepare(self):
        VPN = self.old_state.apps.get_model("vpn", "VPN")
        for vpn_id in self.vpn_ids:
            VPN.objects.create(name=f"VPN {vpn_id!r}", vpn_id=vpn_id)

    def test_migration(self):
        VPN = self.new_state.apps.get_model("vpn", "VPN")
        for vpn_id, expected in self.vpn_ids.items():
            with self.subTest(vpn_id=vpn_id):
                self.assertEqual(VPN.objects.get(vpn_id=vpn_id).vpn_id_numeric, expected)
